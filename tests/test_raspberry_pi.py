"""Board integration checks without building images or mounting filesystems."""
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from deb_dev_builder.core import raspberry_pi as pi
from deb_dev_builder.core.config_loader import ConfigLoader, ConfigLoaderError
from deb_dev_builder.core.disk_engine import DiskEngine
from deb_dev_builder.core.runtime_config import load_runtime


def configuration(model='rpi4', distro='debian-13'):
    loader = ConfigLoader()
    config = loader.assemble_build_config(
        loader.config_root / 'global_build.json', architecture='aarch64',
        distro=distro, kernel='generic', hardware_profile=model,
        init_system='sysvinit' if distro.startswith('devuan') else 'systemd')
    config.update(output_format='img', fs_type='ext4',
                  bootloader=config['hardware']['bootloader'])
    return config


@pytest.mark.parametrize('model', ['rpi4', 'rpi400', 'rpi3', 'rpi3bplus', 'rpizero2w'])
@pytest.mark.parametrize('distro', ['debian-12', 'debian-13', 'devuan-5', 'devuan-6'])
def test_profiles_select_native_packages_and_distinct_board(model, distro):
    config = configuration(model, distro)
    pi.validate_pi_config(config)
    assert {'raspi-firmware', 'firmware-brcm80211', 'python3', 'linux-image-arm64'} <= set(config['software'])
    assert config['hardware']['partition_table'] == 'msdos'
    assert config['hardware']['raspberry_pi']['dtb'].endswith('.dtb')


@pytest.mark.parametrize('override', [
    {'fs_type': 'btrfs'}, {'output_format': 'iso'}, {'init_system': 'runit'},
    {'kernel': 'rt'}, {'bootloader': {'type': 'grub2-uefi'}},
])
def test_unsupported_combinations_fail_before_boot_file_creation(override):
    config = configuration()
    config.update(override)
    with pytest.raises(ValueError):
        pi.validate_pi_config(config)


def test_moving_suites_are_not_silently_claimed_supported():
    with pytest.raises(ConfigLoaderError, match='selected distribution'):
        configuration(distro='debian-testing')


@pytest.fixture
def board(tmp_path):
    root = tmp_path / 'root'
    config = configuration()
    pi.prepare_pi_root(root, config)
    settings = pi.read_settings(root)
    for name in settings['firmware_files']:
        pi.write_file(root, 'usr/lib/raspi-firmware/' + name, 'firmware')
    return root, config, settings


def kernel(root, settings, version):
    pi.write_file(root, 'boot/vmlinuz-' + version, 'kernel-' + version)
    pi.write_file(root, 'boot/initrd.img-' + version, 'initrd-' + version)
    (root / 'lib/modules' / version).mkdir(parents=True)
    pi.write_file(root, f'usr/lib/linux-image-{version}/broadcom/{settings["dtb"]}', 'dtb-' + version)


def test_update_preserves_user_config_and_selects_matching_kernel_dtb(board):
    root, _, settings = board
    kernel(root, settings, '6.12.9-arm64')
    pi.sync_pi_boot(root, require_mount=False)
    pi.write_file(root, 'boot/firmware/usercfg.txt', 'dtparam=audio=on\n')
    kernel(root, settings, '6.12.100-arm64')
    pi.sync_pi_boot(root, require_mount=False)
    boot = root / 'boot/firmware'
    assert (boot / 'vmlinuz-6.12.9-arm64').exists()
    assert (boot / 'dtbs/6.12.9-arm64' / settings['dtb']).exists()
    assert (boot / 'dtbs/6.12.100-arm64' / settings['dtb']).read_text() == 'dtb-6.12.100-arm64'
    assert 'kernel=vmlinuz-6.12.100-arm64' in (boot / 'config.txt').read_text()
    assert 'initramfs initrd.img-6.12.100-arm64 followkernel' in (boot / 'config.txt').read_text()
    assert (boot / 'usercfg.txt').read_text() == 'dtparam=audio=on\n'
    assert 'root=UUID=' + settings['root_uuid'] in (boot / 'cmdline.txt').read_text()
    assert 'boot=live' not in (boot / 'cmdline.txt').read_text()
    evidence = json.loads((root / 'var/lib/deb-dev-builder/rpi-boot.json').read_text())
    assert len(evidence['sha256']['vmlinuz-6.12.100-arm64']) == 64


@pytest.mark.parametrize('missing', ['initrd', 'dtb', 'firmware', 'modules'])
def test_incomplete_update_fails_without_replacing_boot_config(board, missing):
    root, _, settings = board
    kernel(root, settings, '6.12.1-arm64')
    pi.sync_pi_boot(root, require_mount=False)
    original = (root / 'boot/firmware/config.txt').read_text()
    kernel(root, settings, '6.12.2-arm64')
    paths = {'initrd': root / 'boot/initrd.img-6.12.2-arm64',
             'dtb': root / 'usr/lib/linux-image-6.12.2-arm64/broadcom' / settings['dtb'],
             'firmware': root / 'usr/lib/raspi-firmware' / settings['firmware_files'][0],
             'modules': root / 'lib/modules/6.12.2-arm64'}
    path = paths[missing]
    path.rmdir() if path.is_dir() else path.unlink()
    with pytest.raises(ValueError):
        pi.sync_pi_boot(root, require_mount=False)
    assert (root / 'boot/firmware/config.txt').read_text() == original


def test_installed_updates_refuse_unmounted_fat(board):
    with pytest.raises(ValueError, match='not mounted'):
        pi.sync_pi_boot(board[0])


def test_installed_updates_refuse_another_mounted_boot_filesystem(board, monkeypatch):
    monkeypatch.setattr(pi.os.path, 'ismount', lambda path: True)
    monkeypatch.setattr(pi.subprocess, 'run', lambda *args, **kwargs: SimpleNamespace(stdout='DEAD-BEEF ext4'))
    with pytest.raises(ValueError, match='does not match'):
        pi.sync_pi_boot(board[0])


def test_boot_staging_and_fstab_agree_on_image_ids(board, tmp_path):
    root, config, settings = board
    kernel(root, settings, '6.12.1-arm64')
    pi.write_file(root, 'etc/fstab', '# Keep comment\nLABEL=EFI /boot/efi vfat defaults 0 2\n')
    engine = DiskEngine(tmp_path / 'stage', root, 'not-built', config, 'real')
    engine._configure_fstab()
    engine._stage_boot_files()
    fstab = (root / 'etc/fstab').read_text()
    assert f'UUID={settings["root_uuid"]} / ext4' in fstab
    fat_id = settings['boot_id'][:4] + '-' + settings['boot_id'][4:]
    assert f'UUID={fat_id} /boot/firmware vfat' in fstab
    assert '/boot/efi' not in fstab
    assert (tmp_path / 'stage/efi_tmp/config.txt').is_file()
    assert not (tmp_path / 'stage/efi_tmp/EFI').exists()


def test_paths_and_firmware_configuration_cannot_escape_target(board, tmp_path):
    root, _, settings = board
    kernel(root, settings, '6.12.1-arm64')
    external = tmp_path / 'external'
    external.mkdir()
    (root / 'boot/firmware').symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match='escapes'):
        pi.sync_pi_boot(root, require_mount=False)
    assert not list(external.iterdir())
    settings['dtb'] = '../escape'
    (root / pi.SETTINGS).write_text(json.dumps(settings))
    with pytest.raises(ValueError, match='DTB'):
        pi.read_settings(root)


@pytest.mark.parametrize('init', ['systemd', 'sysvinit'])
def test_target_hooks_and_login_policy_are_installed_without_running_services(board, init):
    root, config, _ = board
    config['init_system'] = init
    runtime = load_runtime(config)
    mask = root / runtime['customization']['identity']['commit_mask']
    mask.parent.mkdir(parents=True, exist_ok=True)
    mask.symlink_to('/dev/null')
    calls = []
    chroot = SimpleNamespace(target_root=root, mode='real',
                             run_in_chroot=lambda command, **kwargs: calls.append(command))
    pi.configure_pi_target(chroot, config, runtime)
    assert not mask.is_symlink()
    assert ['chage', '-d', '0', 'liveuser'] in calls
    assert (root / pi.UPDATER).read_text().startswith('#!/usr/bin/python3\n')
    compile((root / pi.UPDATER).read_text(), str(root / pi.UPDATER), 'exec')
    for directory in ('etc/kernel/postinst.d', 'etc/kernel/postrm.d', 'etc/initramfs/post-update.d'):
        subprocess.run(['sh', '-n', str(root / directory / 'zz-deb-dev-rpi')], check=True)
    assert (root / 'etc/init.d/deb-dev-rpi-firstboot').stat().st_mode & 0o111
    assert (['update-rc.d', 'deb-dev-rpi-firstboot', 'defaults'] in calls) == (init == 'sysvinit')


@pytest.mark.parametrize('uuid_matches', [False, True])
@pytest.mark.parametrize('growth_result', [0, 1, 2])
def test_firstboot_only_grows_matching_root_and_records_success(tmp_path, monkeypatch, uuid_matches, growth_result):
    actual_path = Path
    def mapped_path(*args):
        path = actual_path(*args)
        if str(path).startswith(('/sys/', '/etc/', '/var/')):
            return tmp_path / path.relative_to('/')
        return path
    monkeypatch.setattr(pi, 'Path', mapped_path)
    monkeypatch.setattr(pi, 'read_settings', lambda root: {'root_uuid': 'expected'})
    monkeypatch.setattr(pi.shutil, 'which', lambda name: None)
    partition = tmp_path / 'sys/class/block/mmcblk0p2/partition'
    partition.parent.mkdir(parents=True)
    partition.write_text('2\n')
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        outputs = {('findmnt', '-nro', 'SOURCE', '/'): '/dev/mmcblk0p2',
                   ('findmnt', '-nro', 'FSTYPE', '/'): 'ext4',
                   ('blkid', '-s', 'UUID', '-o', 'value', '/dev/mmcblk0p2'): 'expected' if uuid_matches else 'wrong',
                   ('lsblk', '-ndo', 'PKNAME', '/dev/mmcblk0p2'): 'mmcblk0'}
        if command[0] == 'growpart':
            return SimpleNamespace(returncode=growth_result, stdout='NOCHANGE: already full', stderr='failure')
        return SimpleNamespace(returncode=0, stdout=outputs.get(tuple(command), ''), stderr='')
    if not uuid_matches or growth_result == 2:
        with pytest.raises((ValueError, RuntimeError)):
            pi.first_boot(runner=runner)
    else:
        pi.first_boot(runner=runner)
        count = len(calls)
        pi.first_boot(runner=runner)
        assert len(calls) == count
        assert ['resize2fs', '/dev/mmcblk0p2'] in calls
    if not uuid_matches:
        assert not any(command[0] in {'growpart', 'resize2fs'} for command in calls)
    marker = tmp_path / 'var/lib/deb-dev-builder/rpi-first-boot.done'
    assert marker.exists() == (uuid_matches and growth_result != 2)
