import pytest
from pathlib import Path
import subprocess
from deb_dev_builder.core.chroot_manager import ChrootManager
from deb_dev_builder.core.apt_manager import APTManager
from deb_dev_builder.core.apt_manager import APTManagerError


@pytest.mark.parametrize("missing_archive", [False, True])
def test_offline_grub_sets_resolve_dependencies_even_when_installed(tmp_path, monkeypatch, missing_archive):
    root = tmp_path / "chroot"
    status = root / "var/lib/dpkg/status"
    status.parent.mkdir(parents=True)
    original = "Package: grub-efi-amd64\nStatus: install ok installed\n"
    status.write_text(original)
    chroot = ChrootManager(root, mode="real")
    manager = APTManager(chroot, {"system": {"apt_cache": str(tmp_path / "cache")}})
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        assert "--download-only" in command
        guest_status = next(value.split("=", 1)[1] for value in command if value.startswith("Dir::State::status="))
        assert (root / guest_status.lstrip("/")).read_text() == ""
        selected = command[command.index("install") + 1:]
        assert len(selected) == 1  # Conflicting BIOS/EFI metapackages stay separate.
        filenames = [selected[0] + "_1_amd64.deb", "dependency_1_all.deb"]
        if "--print-uris" in command:
            output = "\n".join(f"'https://example.test/{filename}' {filename} 7 SHA256:unused" for filename in filenames)
            return subprocess.CompletedProcess(command, 0, stdout=output)
        archives = next(value.split("=", 1)[1] for value in command if value.startswith("Dir::Cache::archives="))
        for filename in filenames:
            if not missing_archive:
                (root / archives.lstrip("/") / filename).write_bytes(b"archive")
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(chroot, "run_in_chroot", run)
    monkeypatch.setattr(manager, "create_repository_metadata", lambda directory: (directory / "Packages").write_text("indexed"))
    destination = tmp_path / "repo"
    if missing_archive:
        with pytest.raises(APTManagerError, match="archive missing"):
            manager.download_offline_package_sets([["grub-efi-amd64"], ["grub-pc"]], destination)
        assert not (destination / "Packages").exists()
    else:
        manager.download_offline_package_sets([["grub-efi-amd64"], ["grub-pc"]], destination)
        assert {path.name for path in destination.glob("*.deb")} == {"grub-efi-amd64_1_amd64.deb", "grub-pc_1_amd64.deb", "dependency_1_all.deb"}
        assert len(calls) == 4
    assert status.read_text() == original
    assert not list((root / "tmp").glob("deb-dev-offline-*"))


class IsolatedToolchain:
    use_isolated = True

    @staticmethod
    def _tool_in_build_host(tool):
        return tool == "mmdebstrap"

class TestAPTManager:
    def test_target_update_repairs_tmp_and_rejects_stale_indexes(self, tmp_path, monkeypatch):
        chroot = ChrootManager(tmp_path / 'target', mode='real')
        manager = APTManager(chroot, {})
        monkeypatch.setattr(manager, 'sync_cache_to_target', lambda: None)
        def run(command, **options):
            assert (chroot.target_root / 'tmp').stat().st_mode & 0o7777 == 0o1777
            assert (chroot.target_root / 'var/tmp').stat().st_mode & 0o7777 == 0o1777
            assert 'APT::Update::Error-Mode=any' in command
            assert options['check'] is True
            raise subprocess.CalledProcessError(100, command)
        monkeypatch.setattr(chroot, 'run_in_chroot', run)
        with pytest.raises(subprocess.CalledProcessError):
            manager.update_apt_cache()

    @pytest.mark.parametrize("release", [None, "trixie"])
    @pytest.mark.parametrize("returncode", [0, 100])
    def test_upgrade_refreshes_seed_packages_and_propagates_failure(self, tmp_path, monkeypatch, release, returncode):
        chroot = ChrootManager(tmp_path / "chroot", mode="real")
        manager = APTManager(chroot, {"apt_target_release": release})
        calls = []
        saved = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, returncode)

        monkeypatch.setattr(chroot, "run_in_chroot", run)
        monkeypatch.setattr(manager, "sync_cache_from_target", lambda: saved.append(True))
        if returncode:
            with pytest.raises(APTManagerError, match="upgrade failed with exit code 100"):
                manager.upgrade_installed_packages()
        else:
            manager.upgrade_installed_packages()
        command, options = calls[0]
        assert command == ["apt-get", *(["-t", release] if release else []), "dist-upgrade", "-y", "--no-remove"]
        assert options["env"]["DEBIAN_FRONTEND"] == "noninteractive"
        assert saved == ([] if returncode else [True])

    def test_mock_upgrade_does_not_execute_apt(self, tmp_path, monkeypatch):
        chroot = ChrootManager(tmp_path / "chroot", mode="mock")
        monkeypatch.setattr(chroot, "run_in_chroot", lambda *args, **kwargs: pytest.fail("Mock build executed APT"))
        APTManager(chroot, {}).upgrade_installed_packages()

    def test_empty_exclusions_remove_stale_builder_preferences(self, tmp_path):
        chroot = ChrootManager(tmp_path / "chroot", mode="real")
        preferences = chroot.target_root / "etc/apt/preferences.d/99deb-dev-builder-excludes"
        preferences.parent.mkdir(parents=True)
        preferences.write_text("Package: desktop-base\nPin: version *\nPin-Priority: -1\n")
        APTManager(chroot, {"exclude_packages": []}).install_packages([])
        assert not preferences.exists()

    def test_real_chroot_unmounts_recursive_virtual_mounts(self, tmp_path, monkeypatch):
        root = tmp_path / "chroot"
        for name in ("dev", "sys", "proc"):
            (root / name).mkdir(parents=True)
        chroot = ChrootManager(root, mode="real")
        chroot.is_mounted = True
        unmounted = []

        monkeypatch.setattr(
            "deb_dev_builder.core.chroot_manager.unmount_all_under",
            lambda path: unmounted.append(path),
        )
        monkeypatch.setattr(
            "deb_dev_builder.core.chroot_manager.subprocess.run",
            lambda command, **kwargs: subprocess.CompletedProcess(command, 0),
        )

        chroot.umount_virtual_fs()

        assert unmounted == [root / "dev", root / "sys", root / "proc"]
        assert chroot.is_mounted is False

    def test_default_cache_is_kept_outside_the_workspace(self, tmp_path):
        target_root = tmp_path / "workdir" / "amd64" / "chroot"
        chroot = ChrootManager(target_root, mode="mock", arch="amd64")
        cache_dir = APTManager(chroot, config={"base_distro": "debian", "suite": "trixie"}).resolve_cache_dir()
        assert cache_dir == tmp_path / "cache" / "debian" / "trixie" / "amd64" / "apt"

    def test_cache_isolated_between_debian_and_devuan(self, tmp_path):
        target_root = tmp_path / "workdir" / "amd64" / "chroot"
        chroot = ChrootManager(target_root, mode="mock", arch="amd64")
        debian = APTManager(chroot, {"base_distro": "debian", "suite": "trixie"}).resolve_cache_dir()
        devuan = APTManager(chroot, {"base_distro": "devuan", "suite": "daedalus"}).resolve_cache_dir()
        assert debian != devuan

    def test_mock_bootstrap(self, tmp_path):
        target_root = tmp_path / "chroot"
        chroot = ChrootManager(target_root, mode="mock")
        apt = APTManager(chroot, config={"suite": "bookworm", "architecture": "amd64"})
        apt.bootstrap_rootfs("bookworm", "amd64")
        assert target_root.exists()

    def test_mmdebstrap_receives_an_empty_target_directory(self, tmp_path, monkeypatch):
        target_root = tmp_path / "chroot"
        chroot = ChrootManager(target_root, mode="real", arch="amd64")
        apt = APTManager(chroot, config={"distro": "debian-13", "suite": "trixie", "mirror": "http://example.invalid", "components": ["main"]})
        seen = []

        monkeypatch.setattr("deb_dev_builder.core.apt_manager.shutil.which", lambda tool: "/usr/bin/mmdebstrap" if tool == "mmdebstrap" else None)

        def fake_run(command, **kwargs):
            if command[0] == "mmdebstrap":
                seen.append(list(target_root.iterdir()) if target_root.exists() else [])
                target_root.mkdir(parents=True, exist_ok=True)
                (target_root / "etc" / "apt").mkdir(parents=True, exist_ok=True)
                (target_root / "etc" / "os-release").write_text("ID=debian\n")
                status = target_root / "var" / "lib" / "dpkg" / "status"
                status.parent.mkdir(parents=True, exist_ok=True)
                status.write_text("Package: base-files\nStatus: install ok installed\n\n")
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr("deb_dev_builder.core.apt_manager.subprocess.run", fake_run)
        monkeypatch.setattr(apt, "sync_cache_from_target", lambda: None)
        apt.bootstrap_rootfs("trixie", "amd64", use_seed=False)

        assert seen == [[]]
        # Desktop roots must retain package recommendations; only language
        # downloads are optimized away later in the build.
        assert "--aptopt=APT::Install-Recommends=true" in getattr(apt, "_last_bootstrap_command", [])

    def test_configure_sources_list_debian(self, tmp_path):
        target_root = tmp_path / "chroot_deb"
        chroot = ChrootManager(target_root, mode="real")
        config = {
            "distro": "debian-12",
            "suite": "bookworm",
            "mirror": "http://deb.debian.org/debian",
            "security_mirror": "http://security.debian.org/debian-security",
            "updates_mirror": "http://deb.debian.org/debian",
            "components": ["main", "contrib", "non-free-firmware"],
        }
        apt = APTManager(chroot, config=config)
        apt.configure_sources_list()

        sources = (target_root / "etc" / "apt" / "sources.list").read_text()
        assert "deb http://deb.debian.org/debian bookworm main contrib non-free-firmware" in sources
        assert "deb http://security.debian.org/debian-security bookworm-security main contrib non-free-firmware" in sources
        assert "deb http://deb.debian.org/debian bookworm-updates main contrib non-free-firmware" in sources

    def test_configure_sources_list_devuan(self, tmp_path):
        target_root = tmp_path / "chroot_devuan"
        chroot = ChrootManager(target_root, mode="real")
        config = {
            "distro": "devuan-5",
            "suite": "daedalus",
            "mirror": "http://deb.devuan.org/merged",
            "components": ["main", "contrib", "non-free"],
        }
        apt = APTManager(chroot, config=config)
        apt.configure_sources_list()

        sources = (target_root / "etc" / "apt" / "sources.list").read_text()
        assert "deb http://deb.devuan.org/merged daedalus main contrib non-free" in sources
        assert "security.debian.org" not in sources
        assert "updates" not in sources

    def test_configure_sources_list_sid(self, tmp_path):
        target_root = tmp_path / "chroot_sid"
        chroot = ChrootManager(target_root, mode="real")
        config = {
            "distro": "debian-sid",
            "suite": "sid",
            "mirror": "http://deb.debian.org/debian",
            "components": ["main", "contrib", "non-free-firmware"],
        }
        apt = APTManager(chroot, config=config)
        apt.configure_sources_list()

        sources = (target_root / "etc" / "apt" / "sources.list").read_text()
        assert "deb http://deb.debian.org/debian sid main contrib non-free-firmware" in sources
        assert "sid-security" not in sources

    def test_configure_sources_list_extra_repos(self, tmp_path):
        target_root = tmp_path / "chroot_extra"
        chroot = ChrootManager(target_root, mode="real")
        config = {
            "distro": "debian-12",
            "suite": "bookworm",
            "mirror": "http://deb.debian.org/debian",
            "backports_mirror": "http://deb.debian.org/debian",
            "components": ["main"],
            "extra_repos": [
                "deb http://packages.custom.org/repo bookworm main",
                {"url": "http://fasttrack.debian.net/debian", "suite": "bookworm-fasttrack", "components": ["main"]}
            ]
        }
        apt = APTManager(chroot, config=config)
        apt.configure_sources_list()

        sources = (target_root / "etc" / "apt" / "sources.list").read_text()
        assert "bookworm-backports" in sources
        assert "deb http://packages.custom.org/repo bookworm main" in sources
        assert "deb http://fasttrack.debian.net/debian bookworm-fasttrack main" in sources

    def test_download_offline_packages_creates_packages_gz(self, tmp_path):
        target_root = tmp_path / "chroot"
        chroot = ChrootManager(target_root, mode="mock", arch="amd64")
        apt = APTManager(chroot, config={})
        dest_dir = tmp_path / "offline_repo"

        result = apt.download_offline_packages(["gparted", "git"], dest_dir)
        assert result.exists()
        assert (dest_dir / "Packages.gz").exists()
        assert (dest_dir / "Release").exists()
