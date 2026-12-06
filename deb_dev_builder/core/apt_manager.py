import os
import json
import hashlib
import shutil
import subprocess
import shlex
import tempfile
from pathlib import Path
from typing import List, Dict, Any, Optional
import logging
from deb_dev_builder.core.runtime_config import load_runtime
from deb_dev_builder.core.chroot_manager import ChrootManager
from deb_dev_builder.core.path_utils import resolve_from_project, prepare_rootfs_temp_dirs

logger = logging.getLogger("apt_manager")

class APTManagerError(Exception):
    pass

class APTManager:
    def __init__(self, chroot: ChrootManager, config: Dict[str, Any], toolchain=None):
        self.chroot = chroot
        self.config = config
        self.target_root = chroot.target_root
        self.toolchain = toolchain
        self.runtime = load_runtime(config)

    def resolve_cache_dir(self) -> Path:
        arch = getattr(self.chroot, "arch", "amd64")
        distro = str(self.config.get("base_distro") or self.config.get("distro") or "debian").lower()
        suite = str(self.config.get("suite") or "stable").lower()
        configured_cache = self.config.get("system", {}).get("apt_cache")
        # target_root is <project>/workdir/<arch>/chroot; cache survives
        # disposable workdir cleanup at the project root.
        workspace_cache = self.target_root.parents[2] / "cache" / distro / suite / arch / "apt"
        cache_path_str = configured_cache or str(workspace_cache)
        candidate = Path(cache_path_str)
        if not candidate.is_absolute():
            from deb_dev_builder.core.path_utils import resolve_from_project
            candidate = resolve_from_project(candidate)

        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except Exception:
            import tempfile
            fallback = Path(tempfile.gettempdir()) / "deb-dev-builder-cache" / "apt" / distro / suite / arch
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback

    def _is_bootstrapped_rootfs(self, suite: str, arch: str) -> bool:
        """Detect whether target root already contains a usable base system."""
        checks = [
            self.target_root / "etc" / "os-release",
            self.target_root / "usr" / "bin" / "dpkg",
            self.target_root / "usr" / "bin" / "apt-get",
            self.target_root / "etc" / "apt",
        ]
        if not all(path.exists() for path in checks):
            return False
        marker = self.target_root / ".deb-dev-builder-bootstrap.json"
        try:
            metadata = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return metadata == self._bootstrap_identity(suite, arch)

    def _base_files_is_installed(self) -> bool:
        """Return whether dpkg records the required base-files package."""
        status = self.target_root / "var" / "lib" / "dpkg" / "status"
        if not status.is_file():
            return False
        return any(
            "Package: base-files\n" in block and "Status: install ok installed" in block
            for block in status.read_text(errors="replace").split("\n\n")
        )

    def _write_bootstrap_marker(self, suite: str, arch: str) -> None:
        marker = self.target_root / ".deb-dev-builder-bootstrap.json"
        marker.write_text(json.dumps(self._bootstrap_identity(suite, arch), sort_keys=True) + "\n", encoding="utf-8")

    def _bootstrap_identity(self, suite, arch):
        return {"suite": suite, "arch": arch,
                "distro": self.config.get("base_distro", self.config.get("distro")),
                "mirror": self.config.get("mirror", self.runtime["apt"]["mirror"]),
                "components": sorted(self.config.get("components", self.runtime["apt"]["components"]))}

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _seed_is_verified(self, seed_cache: Path) -> bool:
        checksum_path = seed_cache.with_name(f"{seed_cache.name}.sha256")
        if not seed_cache.is_file() or not checksum_path.is_file():
            return False
        fields = checksum_path.read_text(encoding="utf-8").strip().split(maxsplit=1)
        return len(fields) == 2 and fields[1].lstrip("*") == seed_cache.name and fields[0].lower() == self._sha256(seed_cache)

    def configure_sources_list(self):
        sources_dir = self.target_root / "etc" / "apt"
        sources_dir.mkdir(parents=True, exist_ok=True)
        if self.chroot.mode == "mock":
            try:
                (sources_dir / "sources.list").touch()
            except Exception:
                pass
            return

        sources_list_dir = sources_dir / "sources.list.d"
        if sources_list_dir.exists():
            for old_source in list(sources_list_dir.glob("*.list")) + list(sources_list_dir.glob("*.sources")):
                old_source.unlink()

        # Read configuration directly from the loaded distro profile
        mirror = self.config.get("mirror", self.runtime["apt"]["mirror"])
        suite = self.config.get("suite", self.runtime["apt"]["suite"])
        components = self.config.get("components", self.runtime["apt"]["components"])
        if not isinstance(components, list) or not components or not all(isinstance(c, str) and c for c in components):
            raise APTManagerError("Repository components must be a non-empty list of strings")
        if not mirror or not suite:
            raise APTManagerError("Both repository mirror and suite must be configured")
        comp_str = " ".join(components)

        sources_lines = [
            f"# Primary repository",
            f"deb {mirror} {suite} {comp_str}",
        ]

        # Security updates repository (if configured for this distro profile)
        if self.config.get("security_mirror"):
            sec_mirror = self.config["security_mirror"]
            sec_suite = self.config.get("security_suite", f"{suite}-security")
            sources_lines.append(f"deb {sec_mirror} {sec_suite} {comp_str}")

        # Updates / Proposed repository (if configured for this distro profile)
        if self.config.get("updates_mirror"):
            up_mirror = self.config["updates_mirror"]
            up_suite = self.config.get("updates_suite", f"{suite}-updates")
            sources_lines.append(f"deb {up_mirror} {up_suite} {comp_str}")

        # Backports repository (if configured for this distro profile)
        if self.config.get("backports_mirror"):
            bp_mirror = self.config["backports_mirror"]
            bp_suite = self.config.get("backports_suite", f"{suite}-backports")
            sources_lines.append(f"deb {bp_mirror} {bp_suite} {comp_str}")

        # Extra / third-party repositories
        extra_repos = list(self.config.get("extra_repos", []))
        for repo in self.config.get("repos", []):
            if repo not in extra_repos:
                extra_repos.append(repo)
        if extra_repos:
            sources_lines.append("")
            sources_lines.append("# Extra repositories")
            for repo in extra_repos:
                if isinstance(repo, str):
                    sources_lines.append(repo)
                elif isinstance(repo, dict):
                    repo_url = repo.get("url", "")
                    if not repo_url:
                        raise APTManagerError("Extra repository entry is missing its URL")
                    repo_suite = repo.get("suite", suite)
                    repo_comps = " ".join(repo.get("components", components))
                    options = []
                    if repo.get("signed_by"):
                        options.append(f"signed-by={repo['signed_by']}")
                    if repo.get("key_source"):
                        from deb_dev_builder.core.path_utils import resolve_from_project
                        key_path = Path(repo.get("signed_by", ""))
                        if not key_path.is_absolute() or ".." in key_path.parts or not any(
                            key_path.is_relative_to(directory)
                            for directory in (Path("/usr/share/keyrings"), Path("/etc/apt/keyrings"))
                        ):
                            raise APTManagerError("Repository key_source requires signed_by below /usr/share/keyrings or /etc/apt/keyrings")
                        source = resolve_from_project(repo["key_source"])
                        destination = self.target_root / key_path.relative_to("/")
                        if not source.is_file():
                            raise APTManagerError(f"Repository signing key not found: {source}")
                        if not destination.resolve().is_relative_to(self.target_root.resolve()):
                            raise APTManagerError("Repository signing key destination escapes the target rootfs")
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(source, destination)
                        destination.chmod(0o644)
                    if repo.get("architectures"):
                        options.append(f"arch={','.join(repo['architectures'])}")
                    prefix = f"[{' '.join(options)}] " if options else ""
                    sources_lines.append(f"deb {prefix}{repo_url} {repo_suite} {repo_comps}")

        sources_content = "\n".join(sources_lines) + "\n"
        with open(sources_dir / "sources.list", "w") as f:
            f.write(sources_content)

        # Enforce keeping downloaded .deb packages in APT cache
        apt_conf_dir = sources_dir / "apt.conf.d"
        apt_conf_dir.mkdir(parents=True, exist_ok=True)
        (apt_conf_dir / "01keep-debs").write_text(
            'Binary::apt::APT::Keep-Downloaded-Packages "true";\n'
            'APT::Keep-Downloaded-Packages "true";\n'
            'DPkg::Options { "--force-confdef"; "--force-confold"; };\n'
        )

    def bootstrap_rootfs(self, suite: str, arch: str, use_seed: bool = True, recreate_seed: bool = False, reuse_existing: bool = False):
        if self.chroot.mode == "mock":
            try:
                self.target_root.mkdir(parents=True, exist_ok=True)
                for d in ["etc/apt", "boot", "usr/bin", "var/cache/apt"]:
                    (self.target_root / d).mkdir(parents=True, exist_ok=True)
            except PermissionError:
                logger.debug("Mock rootfs creation ignored due to permissions.")
            return

        configured_suite = self.config.get("suite", suite)
        if reuse_existing and self._is_bootstrapped_rootfs(configured_suite, arch) and self._base_files_is_installed():
            logger.info("♻️ Reusing existing rootfs because --no-clean was requested.")
            return
        if reuse_existing and (self.target_root / "etc" / "os-release").exists():
            raise APTManagerError(
                "Existing rootfs does not match the selected suite/architecture; rerun with --clean"
            )

        distro = self.config.get("distro", "debian-12")
        seeds_dir = self.resolve_cache_dir().parent / "seeds"
        seeds_dir.mkdir(parents=True, exist_ok=True)
        seed_cache = seeds_dir / f"seed-{distro}-{arch}.tar.gz"

        if use_seed and not recreate_seed and self._seed_is_verified(seed_cache):
            logger.info(f"⚡ Fast-bootstrapping rootfs from local seed tarball: {seed_cache}")
            self.target_root.mkdir(parents=True, exist_ok=True)
            runner = self.toolchain.run_in_build_host if self.toolchain else subprocess.run
            res = runner(["tar", "xzpf", str(seed_cache), "-C", str(self.target_root), "--numeric-owner"], check=False)
            if res.returncode == 0 and self._is_bootstrapped_rootfs(configured_suite, arch) and self._base_files_is_installed():
                self._write_bootstrap_marker(configured_suite, arch)
                logger.info("⚡ Successfully bootstrapped rootfs from local seed tarball in under 3 seconds!")
                self.sync_cache_to_target()
                return
            else:
                logger.warning("Local seed tarball extraction failed. Falling back to network bootstrap.")
                from deb_dev_builder.core.path_utils import safe_remove_tree, resolve_from_project
                safe_remove_tree(self.target_root, allowed_root=resolve_from_project("workdir"))
                self.target_root.mkdir(parents=True, exist_ok=True)
        elif use_seed and not recreate_seed and seed_cache.exists():
            logger.warning("Ignoring unverified rootfs seed cache: %s", seed_cache)

        mirror = self.config.get("mirror", self.runtime["apt"]["mirror"])
        suite = configured_suite
        components = ",".join(self.config.get("components", self.runtime["apt"]["components"]))
        is_devuan = str(self.config.get("distro", "")).startswith("devuan-")
        devuan_keyring = next((path for path in (
            Path("/usr/share/keyrings/devuan-archive-keyring.gpg"),
            Path("/usr/share/keyrings/devuan-archive-keyring.pgp"),
            Path("/usr/share/keyrings/devuan-keyring.gpg"),
        ) if path.is_file()), None)
        isolated = self.toolchain is not None
        available = self.toolchain._tool_in_build_host if isolated else shutil.which
        if isolated:
            devuan_keyring = Path("/usr/share/keyrings/devuan-archive-keyring.pgp") if is_devuan else None

        # Prefer mmdebstrap if available, fallback to debootstrap
        if available("mmdebstrap"):
            cmd = [
                "mmdebstrap",
                f"--architectures={arch}",
                f"--components={components}",
                "--variant=essential",
                "--include=apt",
                "--aptopt=APT::Install-Recommends=true",
                suite,
                str(self.target_root),
                mirror,
            ]
            if is_devuan:
                cmd.insert(1, "--include=devuan-keyring")
                if devuan_keyring:
                    cmd.insert(1, f"--keyring={devuan_keyring}")
                else:
                    raise APTManagerError("Devuan bootstrap requires a verified devuan-keyring")
        elif available("debootstrap"):
            cmd = [
                "debootstrap",
                f"--arch={arch}",
                f"--components={components}",
                suite,
                str(self.target_root),
                mirror,
            ]
            if is_devuan:
                cmd.insert(1, "--include=devuan-keyring")
                if devuan_keyring:
                    cmd.insert(1, f"--keyring={devuan_keyring}")
                else:
                    raise APTManagerError("Devuan bootstrap requires a verified devuan-keyring")
        else:
            raise APTManagerError("Neither mmdebstrap nor debootstrap is available in the build environment")

        self._last_bootstrap_command = list(cmd)
        if self.toolchain is not None:
            # The target path is exposed through the project bind mount in the
            # isolated build_host; do not execute bootstrap helpers on host.
            res = self.toolchain.run_in_build_host(cmd, check=False)
        else:
            res = subprocess.run(cmd)
        if res.returncode != 0 and cmd[0] == "mmdebstrap" and available("debootstrap"):
            logger.warning("mmdebstrap failed; retrying with debootstrap in a clean target")
            from deb_dev_builder.core.path_utils import safe_remove_tree, unmount_all_under, mountpoints_under
            unmount_all_under(self.target_root)
            if mountpoints_under(self.target_root):
                raise APTManagerError("Cannot retry bootstrap while target mounts remain active")
            safe_remove_tree(self.target_root, allowed_root=self.target_root.parent)
            self.target_root.mkdir(parents=True, exist_ok=True)
            cmd = ["debootstrap", f"--arch={arch}", f"--components={components}"]
            if is_devuan:
                cmd += ["--include=devuan-keyring", f"--keyring={devuan_keyring}"]
            cmd += [suite, str(self.target_root), mirror]
            self._last_bootstrap_command = list(cmd)
            runner = self.toolchain.run_in_build_host if self.toolchain else subprocess.run
            res = runner(cmd, check=False)
        if res.returncode != 0:
            log_file = self.target_root / "debootstrap" / "debootstrap.log"
            err_detail = ""
            if log_file.exists():
                try:
                    lines = log_file.read_text().splitlines()
                    err_detail = "\n--- debootstrap.log (last 25 lines) ---\n" + "\n".join(lines[-25:])
                except Exception:
                    pass
            raise APTManagerError(f"Bootstrap failed with exit code: {res.returncode}{err_detail}")
        if not self._base_files_is_installed():
            raise APTManagerError("Bootstrap completed without an installed base-files package")

        # mmdebstrap requires an empty target directory. Prepare these mount
        # points only after the base rootfs has been created.
        dev_dir = self.target_root / "dev"
        dev_dir.mkdir(parents=True, exist_ok=True)
        (self.target_root / "proc").mkdir(parents=True, exist_ok=True)
        (self.target_root / "sys").mkdir(parents=True, exist_ok=True)
        fd_dir = dev_dir / "fd"
        if fd_dir.is_symlink():
            fd_dir.unlink()
        fd_dir.mkdir(parents=True, exist_ok=True)

        host_resolv = Path("/etc/resolv.conf")
        target_resolv = self.target_root / "etc" / "resolv.conf"
        if host_resolv.exists():
            target_resolv.parent.mkdir(parents=True, exist_ok=True)
            if target_resolv.is_symlink():
                target_resolv.unlink()
            shutil.copy2(host_resolv, target_resolv)

        self.configure_sources_list()
        self._write_bootstrap_marker(suite, arch)

        if not use_seed:
            return

        # Save seed tarball for future instant builds (excluding virtual kernel filesystems)
        try:
            seed_cache.parent.mkdir(parents=True, exist_ok=True)
            logger.info(f"⚡ Fast-caching rootfs seed tarball to {seed_cache}...")
            partial_seed = seed_cache.with_name(f"{seed_cache.name}.partial")
            partial_seed.unlink(missing_ok=True)
            runner = self.toolchain.run_in_build_host if self.toolchain else subprocess.run
            result = runner([
                "tar", "czpf", str(partial_seed),
                "--exclude=./proc/*", "--exclude=./sys/*", "--exclude=./dev/*", "--exclude=./tmp/*", "--exclude=./run/*",
                "-C", str(self.target_root), "."
            ], check=False)
            if result.returncode != 0 or not partial_seed.is_file() or partial_seed.stat().st_size == 0:
                raise APTManagerError("Could not create rootfs seed tarball")
            partial_seed.replace(seed_cache)
            checksum = self._sha256(seed_cache)
            seed_cache.with_name(f"{seed_cache.name}.sha256").write_text(
                f"{checksum}  {seed_cache.name}\n", encoding="utf-8"
            )
            logger.info(f"Successfully saved seed tarball cache ({seed_cache.stat().st_size} bytes)")
        except Exception as e:
            logger.warning(f"Could not save seed tarball cache: {e}")

        self.sync_cache_from_target()

    def sync_cache_to_target(self):
        """Populate target_root/var/cache/apt/archives from local project cache."""
        if self.chroot.mode == "mock":
            return
        local_cache = self.resolve_cache_dir() / "archives"
        if not local_cache.exists():
            return
        target_archives = self.target_root / "var" / "cache" / "apt" / "archives"
        target_archives.mkdir(parents=True, exist_ok=True)
        for deb in local_cache.glob("*.deb"):
            dest = target_archives / deb.name
            if not dest.exists():
                try:
                    shutil.copy2(deb, dest)
                except Exception:
                    pass

    def sync_cache_from_target(self):
        """Save downloaded .deb packages from target_root/var/cache/apt/archives to local project cache."""
        if self.chroot.mode == "mock":
            return
        target_archives = self.target_root / "var" / "cache" / "apt" / "archives"
        if not target_archives.exists():
            return
        local_cache = self.resolve_cache_dir() / "archives"
        local_cache.mkdir(parents=True, exist_ok=True)
        for deb in target_archives.glob("*.deb"):
            dest = local_cache / deb.name
            if not dest.exists():
                try:
                    shutil.copy2(deb, dest)
                except Exception:
                    pass

    def update_apt_cache(self):
        if self.chroot.mode == "mock":
            return
        prepare_rootfs_temp_dirs(self.target_root)
        self.sync_cache_to_target()
        self.chroot.run_in_chroot(["apt-get", "update", "-y", "-o", "APT::Update::Error-Mode=any"],
                                  check=True, env={"DEBIAN_FRONTEND": "noninteractive"})

    def upgrade_installed_packages(self):
        """Refresh installed packages, including packages restored from a seed."""
        if self.chroot.mode == "mock":
            return
        logger.info("Updating installed packages from the configured APT repositories...")
        command = ["apt-get"]
        if self.config.get("apt_target_release"):
            command.extend(["-t", self.config["apt_target_release"]])
        # Allow dependency transitions but fail rather than remove image packages.
        command.extend(["dist-upgrade", "-y", "--no-remove"])
        result = self.chroot.run_in_chroot(
            command, check=False,
            env={"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a"},
        )
        if result.returncode != 0:
            raise APTManagerError(f"APT package upgrade failed with exit code {result.returncode}")
        self.sync_cache_from_target()

    def prepare_package_inputs(self):
        """Register multiarch and a temporary local APT repository in the target."""
        policy = self.runtime["build"]["packages"]
        if self.chroot.mode == "mock":
            return []
        if policy["build_only_sources"]:
            source = self.target_root / policy["build_sources_path"]
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("\n".join(policy["build_only_sources"]) + "\n")
        for arch in policy["foreign_architectures"]:
            self.chroot.run_in_chroot(["dpkg", "--add-architecture", arch])
        if not policy["local_debs"]:
            return []
        if self.toolchain is None:
            raise APTManagerError("Local DEB indexing requires an isolated toolchain")
        destination = self.target_root / policy["local_repository"]
        if not destination.resolve().is_relative_to(self.target_root.resolve()):
            raise APTManagerError("Local repository escapes the target rootfs")
        marker = destination / ".deb-dev-local-repository"
        if destination.exists():
            if not marker.is_file():
                raise APTManagerError(f"Refusing to overwrite an unmanaged local repository: {destination}")
            shutil.rmtree(destination)
        destination.mkdir(parents=True, exist_ok=True)
        marker.touch()
        names = []
        for source in policy["local_debs"]:
            source = resolve_from_project(source)
            if not source.is_file() or source.suffix != ".deb":
                raise APTManagerError(f"Local DEB not found: {source}")
            archive = destination / (self._sha256(source) + ".deb")
            shutil.copy2(source, archive)
            relative = "/" + archive.relative_to(self.target_root).as_posix()
            probe = self.chroot.run_in_chroot(["dpkg-deb", "-f", relative, "Package", "Architecture"],
                                              capture_output=True, text=True)
            fields = dict(line.split(": ", 1) for line in probe.stdout.splitlines() if ": " in line)
            if fields.get("Architecture") not in {"all", self.config.get("dpkg_arch", self.chroot.arch), *policy["foreign_architectures"]}:
                raise APTManagerError(f"Local DEB architecture is not enabled: {source}")
            if not fields.get("Package"):
                raise APTManagerError(f"Invalid local DEB metadata: {source}")
            names.append(fields["Package"] + (":" + fields["Architecture"] if fields["Architecture"] != "all" else ""))
        self.toolchain.run_in_build_host(["/bin/sh", "-ec",
            f"cd {shlex.quote(str(destination))} && apt-ftparchive packages . > Packages && apt-ftparchive release . > Release"])
        source = self.target_root / policy["local_source"]
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(f"deb [trusted=yes] file:/{policy['local_repository']} ./\n")
        return names

    def remove_package_inputs(self):
        """Do not publish the temporary local-repository source in the live OS."""
        if self.chroot.mode == "mock":
            return
        policy = self.runtime["build"]["packages"]
        (self.target_root / policy["local_source"]).unlink(missing_ok=True)
        (self.target_root / policy["build_sources_path"]).unlink(missing_ok=True)
        destination = self.target_root / policy["local_repository"]
        if policy["local_debs"] and (destination / ".deb-dev-local-repository").is_file():
            shutil.rmtree(destination)

    def install_packages(self, packages: List[str]):

        # Optimize apt for speed
        if self.chroot.mode == 'real':
            apt_conf_dir = self.chroot.target_root / "etc" / "apt" / "apt.conf.d"
            apt_conf_dir.mkdir(parents=True, exist_ok=True)
            optimize_conf = apt_conf_dir / "99optimize"
            optimize_conf.write_text(
                'Acquire::http::Pipeline-Depth "10";\n'
                'Acquire::Languages "none";\n'
                'APT::Install-Recommends "true";\n'
            )
            excluded = [p for p in self.config.get("exclude_packages", []) if isinstance(p, str) and p]
            preferences = self.chroot.target_root / "etc" / "apt" / "preferences.d" / "99deb-dev-builder-excludes"
            if excluded:
                preferences.parent.mkdir(parents=True, exist_ok=True)
                preferences.write_text("".join(f"Package: {package}\nPin: version *\nPin-Priority: -1\n\n" for package in excluded))
            else:
                preferences.unlink(missing_ok=True)

        if not packages or self.chroot.mode == "mock":
            return
        real_pkgs = [p for p in packages if p]
        if not real_pkgs:
            return

        self.sync_cache_to_target()

        cmd = ["apt-get"]
        if self.config.get("apt_target_release"):
            cmd.extend(["-t", self.config["apt_target_release"]])
        cmd.extend(["install", "-y", *real_pkgs])
        res = self.chroot.run_in_chroot(cmd, check=False, env={"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "a"})
        if res.returncode != 0:
            raise APTManagerError(f"APT package installation failed with exit code {res.returncode}")

        self.sync_cache_from_target()

    def clean_cache(self):
        if self.chroot.mode == "mock":
            return
        self.sync_cache_from_target()

    def download_offline_packages(self, packages: List[str], dest_dir: Path) -> Path:
        """
        Downloads the specified packages (and dependencies) into dest_dir and creates Packages.gz index.
        """
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if self.chroot.mode == "mock":
            (dest_dir / "Packages.gz").touch()
            (dest_dir / "Release").touch()
            return dest_dir

        real_pkgs = [p for p in packages if p]
        if real_pkgs:
            logger.info(f"📦 Downloading {len(real_pkgs)} offline packages into {dest_dir}...")
            # Seed the target APT archive and repository directly from the
            # persistent project cache before contacting the network.  APT
            # will reuse matching .debs and only fetch missing versions.
            self.sync_cache_to_target()
            cmd = ["apt-get", "install", "-y", "--download-only"] + real_pkgs
            result = self.chroot.run_in_chroot(cmd, check=False, env={"DEBIAN_FRONTEND": "noninteractive"})
            if result.returncode != 0:
                raise APTManagerError(f"Offline package download failed with exit code {result.returncode}")

            # Copy any packages from target archive cache
            target_archives = self.target_root / "var" / "cache" / "apt" / "archives"
            if target_archives.exists():
                for deb in target_archives.glob("*.deb"):
                    try:
                        dst = dest_dir / deb.name
                        if not dst.exists():
                            shutil.copy2(deb, dst)
                    except Exception:
                        pass
            self.sync_cache_from_target()

        self.create_repository_metadata(dest_dir)
        return dest_dir

    def download_offline_package_sets(self, package_sets: List[List[str]], dest_dir: Path) -> Path:
        """Resolve full dependency closures, even for already-installed packages.

        EFI and BIOS GRUB metapackages conflict, so resolve each set separately
        against an empty status database without installing anything in the live
        rootfs. Only the resolver's selected archives enter the repository.
        """
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        if self.chroot.mode == "mock":
            self.create_repository_metadata(dest_dir)
            return dest_dir
        temp_root = self.target_root / "tmp"
        temp_root.mkdir(parents=True, exist_ok=True)
        cache = self.resolve_cache_dir() / "archives"
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="deb-dev-offline-", dir=temp_root) as directory:
            temporary = Path(directory)
            temporary.chmod(0o755)
            status = temporary / "status"
            status.touch()
            for number, packages in enumerate(package_sets):
                if not packages:
                    continue
                archives = temporary / str(number)
                archives.mkdir()
                guest_status = "/" + status.relative_to(self.target_root).as_posix()
                guest_archives = "/" + archives.relative_to(self.target_root).as_posix()
                command = ["apt-get", "-o", f"Dir::State::status={guest_status}", "-o", f"Dir::Cache::archives={guest_archives}", "-o", "Debug::NoLocking=true", "--no-install-recommends", "--download-only", "-y"]
                plan = self.chroot.run_in_chroot([*command, "--print-uris", "install", *packages], check=True, capture_output=True, text=True)
                selected = []
                for line in plan.stdout.splitlines():
                    if not line.startswith("'"):
                        continue
                    fields = shlex.split(line)
                    if len(fields) < 3 or Path(fields[1]).name != fields[1] or not fields[1].endswith(".deb"):
                        raise APTManagerError(f"Invalid archive in offline dependency plan: {line}")
                    filename = fields[1]
                    selected.append(filename)
                    cached = cache / filename
                    if cached.is_file():
                        shutil.copy2(cached, archives / filename)
                if not selected:
                    raise APTManagerError(f"Empty offline dependency plan for {', '.join(packages)}")
                self.chroot.run_in_chroot([*command, "install", *packages], check=True)
                for filename in selected:
                    archive = archives / filename
                    if not archive.is_file() or not archive.stat().st_size:
                        raise APTManagerError(f"Offline dependency archive missing: {filename}")
                    shutil.copy2(archive, dest_dir / filename)
                    shutil.copy2(archive, cache / filename)
        self.create_repository_metadata(dest_dir)
        return dest_dir

    def create_repository_metadata(self, repo_dir: Path):
        import gzip
        from email.utils import formatdate
        repo_dir = Path(repo_dir)
        repo_dir.mkdir(parents=True, exist_ok=True)
        if self.chroot.mode == "mock":
            (repo_dir / "Packages.gz").touch()
            (repo_dir / "Release").touch()
            return

        packages_file = repo_dir / "Packages"
        if self.toolchain is not None:
            self.toolchain.run_in_build_host(["/bin/sh", "-c", f"cd {shlex.quote(str(repo_dir))} && apt-ftparchive packages . > Packages"], check=True)
        elif shutil.which("dpkg-scanpackages"):
            res = subprocess.run(["dpkg-scanpackages", ".", "/dev/null"], cwd=str(repo_dir), capture_output=True, text=True, check=False)
            if res.returncode == 0:
                packages_file.write_text(res.stdout)
        elif shutil.which("apt-ftparchive"):
            res = subprocess.run(["apt-ftparchive", "packages", "."], cwd=str(repo_dir), capture_output=True, text=True, check=False)
            if res.returncode == 0:
                packages_file.write_text(res.stdout)

        if packages_file.exists():
            with open(packages_file, "rb") as f_in, gzip.open(repo_dir / "Packages.gz", "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        else:
            (repo_dir / "Packages.gz").touch()

        release_file = repo_dir / "Release"
        indexed_files = [path for path in (repo_dir / "Packages", repo_dir / "Packages.gz") if path.is_file()]
        md5_lines = [f" {hashlib.md5(path.read_bytes()).hexdigest()} {path.stat().st_size:>12} {path.name}" for path in indexed_files]
        sha256_lines = [f" {self._sha256(path)} {path.stat().st_size:>12} {path.name}" for path in indexed_files]
        release_content = (
            f"Date: {formatdate(usegmt=True)}\n"
            "Suite: stable\n"
            "Codename: offline\n"
            "Component: main\n"
            "Origin: Offline-ISO\n"
            "Label: Offline ISO Repository\n"
            "Architectures: amd64 arm64 armhf i386 ppc64el riscv64\n"
            "Components: main\n"
            f"Architecture: {self.config.get('dpkg_arch', 'amd64')}\n"
            "MD5Sum:\n" + "\n".join(md5_lines) + "\n"
            "SHA256:\n" + "\n".join(sha256_lines) + "\n"
        )
        release_file.write_text(release_content)
