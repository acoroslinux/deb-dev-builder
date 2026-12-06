"""Native-firmware Raspberry Pi images and their installed boot-file updater.

This module is also installed as an executable in the target. Its build-side
functions never mount filesystems or write a physical storage device.
"""
import json
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import sys
from uuid import UUID, uuid4


SETTINGS = 'etc/deb-dev-builder/raspberry-pi.json'
UPDATER = 'usr/lib/deb-dev-builder/rpi-update-boot'


def pi_policy(config):
    return config.get('hardware', {}).get('raspberry_pi')


def validate_pi_profile(hardware):
    policy = hardware.get('raspberry_pi')
    if policy is None:
        return
    if not isinstance(policy, dict) or set(policy) != {'dtb', 'firmware_files', 'supported_distros'}:
        raise ValueError('Raspberry Pi policy requires dtb, firmware_files and supported_distros')
    if not re.fullmatch(r'bcm[0-9]+-rpi-[a-z0-9+-]+\.dtb', str(policy['dtb'])):
        raise ValueError('Invalid Raspberry Pi DTB filename')
    files = policy['firmware_files']
    if not isinstance(files, list) or not files or any(
        not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_.-]+', name) or '..' in name
        for name in files
    ):
        raise ValueError('Invalid Raspberry Pi firmware filenames')
    if not isinstance(policy['supported_distros'], list) or not policy['supported_distros'] or not all(
        isinstance(name, str) and re.fullmatch(r'(debian|devuan)-[0-9]+', name)
        for name in policy['supported_distros']
    ):
        raise ValueError('Raspberry Pi profiles require explicit supported distributions')
    if hardware.get('architecture') != 'aarch64' or hardware.get('bootloader', {}).get('type') != 'rpi-firmware':
        raise ValueError('Native Raspberry Pi profiles require aarch64 and rpi-firmware')
    if hardware.get('partition_table') != 'msdos':
        raise ValueError('Native Raspberry Pi profiles require the MBR disk layout')


def validate_pi_config(config):
    policy = pi_policy(config)
    if not policy:
        return
    validate_pi_profile(config['hardware'])
    if config.get('distro') not in policy['supported_distros']:
        raise ValueError('This Raspberry Pi profile has not been integrated for the selected distribution')
    if config.get('kernel', 'generic') != 'generic':
        raise ValueError('Raspberry Pi images currently require the generic ARM64 kernel')
    if config.get('init_system', 'systemd') not in {'systemd', 'sysvinit'}:
        raise ValueError('Raspberry Pi first boot currently supports systemd and sysvinit')
    if config.get('output_format', 'img') not in {'img', 'raw'} or config.get('fs_type', 'ext4') != 'ext4':
        raise ValueError('Raspberry Pi images currently require IMG/RAW output and ext4')
    if config.get('bootloader', {}).get('type') != 'rpi-firmware':
        raise ValueError('Raspberry Pi hardware requires the native firmware bootloader')
    user = config.get('live_user', {})
    if not user.get('password') or 'sudo' not in user.get('groups', []) or 'sudo' not in config.get('software', []):
        raise ValueError('Raspberry Pi images require a password-enabled sudo account profile and the sudo package')


def target_path(root, relative):
    """Resolve target paths without following aliases outside the target tree."""
    root = Path(root).resolve()
    path = root / relative
    if not path.resolve().is_relative_to(root):
        raise ValueError(f'Raspberry Pi path escapes target root: {relative}')
    return path


def write_file(root, name, content, mode=0o644):
    path = target_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    path.chmod(mode)


def prepare_pi_root(root, config):
    """Configure native package hooks before installing kernel and firmware."""
    if not pi_policy(config):
        return
    validate_pi_config(config)
    root_uuid = str(uuid4())
    boot_id = uuid4().hex[:8].upper()
    settings = {**pi_policy(config), 'root_uuid': root_uuid, 'boot_id': boot_id,
                'model': config['hardware_profile']}
    write_file(root, SETTINGS, json.dumps(settings, indent=2) + '\n')
    write_file(root, 'run/deb-dev-builder-rpi-build', 'Image assembly in progress\n')
    # Supply the image's root, never the build host/chroot's detected root.
    write_file(root, 'etc/default/raspi-firmware',
               f'ROOTPART=UUID={root_uuid}\nKERNEL_ARCH=arm64\nKERNEL=auto\n'
               'INITRAMFS=auto\nCONSOLES=tty1\nCMA=0\n')
    write_file(root, 'etc/default/raspi-firmware-custom',
               f'device_tree={settings["dtb"]}\ninclude usercfg.txt\n')


def read_settings(root):
    settings = json.loads(target_path(root, SETTINGS).read_text())
    UUID(settings['root_uuid'])
    if not re.fullmatch(r'[0-9A-F]{8}', settings['boot_id']):
        raise ValueError('Invalid Raspberry Pi FAT volume identifier')
    validate_pi_profile({'raspberry_pi': {key: settings[key] for key in
                                        ('dtb', 'firmware_files', 'supported_distros')},
                         'architecture': 'aarch64', 'bootloader': {'type': 'rpi-firmware'},
                         'partition_table': 'msdos'})
    return settings


def selected_kernel(root):
    boot = target_path(root, 'boot')
    candidates = [path.name[8:] for path in boot.glob('vmlinuz-*')
                  if re.fullmatch(r'[a-zA-Z0-9.+~_-]+', path.name[8:])
                  and not path.name.endswith(('.old', '.dpkg-bak', '.old-dkms'))]
    # Version ordering must follow Debian versions, including backports and RCs.
    from functools import cmp_to_key

    def compare(a, b):
        result = subprocess.run(['dpkg', '--compare-versions', a, 'gt', b], check=False)
        if result.returncode not in (0, 1):
            raise ValueError('Cannot compare installed kernel versions')
        return -1 if result.returncode == 0 else (0 if a == b else 1)

    if not candidates:
        raise ValueError('No installed Raspberry Pi kernel found')
    version = sorted(candidates, key=cmp_to_key(compare))[0]
    paths = [target_path(root, f'boot/vmlinuz-{version}'),
             target_path(root, f'boot/initrd.img-{version}'),
             target_path(root, f'lib/modules/{version}')]
    if not all(path.exists() for path in paths) or not all(path.stat().st_size for path in paths[:2]):
        raise ValueError(f'Incomplete kernel, initramfs or modules for {version}')
    return version


def sync_pi_boot(root, *, require_mount=True):
    """Stage a complete kernel/DTB set before switching the boot configuration."""
    settings = read_settings(root)
    boot = target_path(root, 'boot/firmware')
    if require_mount and not os.path.ismount(boot):
        raise ValueError('Raspberry Pi boot partition is not mounted at /boot/firmware')
    if require_mount:
        volume = subprocess.run(['findmnt', '-nro', 'UUID,FSTYPE', '--target', str(boot)],
                                check=True, capture_output=True, text=True).stdout.split()
        boot_uuid = settings['boot_id'][:4] + '-' + settings['boot_id'][4:]
        if len(volume) != 2 or volume[0].upper() != boot_uuid or volume[1] != 'vfat':
            raise ValueError('Mounted boot filesystem does not match this Raspberry Pi image')
    boot.mkdir(parents=True, exist_ok=True)
    version = selected_kernel(root)
    kernel = target_path(root, f'boot/vmlinuz-{version}')
    initrd = target_path(root, f'boot/initrd.img-{version}')
    dtb = target_path(root, f'usr/lib/linux-image-{version}/broadcom/{settings["dtb"]}')
    if not dtb.is_file() or dtb.stat().st_size == 0:
        raise ValueError(f'Selected kernel lacks board DTB: {settings["dtb"]}')
    firmware = target_path(root, 'usr/lib/raspi-firmware')
    for name in settings['firmware_files']:
        source = target_path(root, f'usr/lib/raspi-firmware/{name}')
        if not source.is_file() or source.stat().st_size == 0:
            raise ValueError(f'Missing Raspberry Pi firmware: {name}')
    # Versioned assets keep the old config usable if copying is interrupted.
    for source in [kernel, initrd, dtb,
                   *[firmware / name for name in settings['firmware_files']]]:
        target_path(root, source.relative_to(Path(root).resolve()))
        suffix = f'dtbs/{version}/{source.name}' if source == dtb else source.name
        destination = target_path(root, 'boot/firmware/' + suffix)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=boot, prefix='.rpi-', delete=False) as stream:
            pending = Path(stream.name)
            try:
                with source.open('rb') as input_file:
                    shutil.copyfileobj(input_file, stream)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(pending, destination)
            finally:
                pending.unlink(missing_ok=True)
    # Empty by default; user changes belong here rather than generated config.
    usercfg = target_path(root, 'boot/firmware/usercfg.txt')
    if not usercfg.exists():
        usercfg.write_text('# Additional Raspberry Pi firmware settings\n')
    config = ('# Generated by deb-dev-builder; customize usercfg.txt instead.\n'
              f'arm_64bit=1\nupstream_kernel=1\nenable_uart=1\n'
              f'kernel={kernel.name}\ninitramfs {initrd.name} followkernel\n'
              f'device_tree=dtbs/{version}/{settings["dtb"]}\ninclude usercfg.txt\n')
    cmdline = f'console=tty1 root=UUID={settings["root_uuid"]} rootfstype=ext4 rw rootwait fsck.repair=yes\n'
    for name, content in [('cmdline.txt', cmdline), ('config.txt', config)]:
        destination = target_path(root, 'boot/firmware/' + name)
        with tempfile.NamedTemporaryFile(mode='w', dir=boot, prefix='.rpi-', delete=False) as stream:
            pending = Path(stream.name)
            try:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(pending, destination)
            finally:
                pending.unlink(missing_ok=True)
    inventory = {}
    for name in [kernel.name, initrd.name, f'dtbs/{version}/{settings["dtb"]}',
                 *settings['firmware_files'], 'config.txt', 'cmdline.txt']:
        digest = hashlib.sha256()
        with (boot / name).open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        inventory[name] = digest.hexdigest()
    write_file(root, 'var/lib/deb-dev-builder/rpi-boot.json',
               json.dumps({'model': settings['model'], 'kernel': version,
                           'dtb': settings['dtb'], 'sha256': inventory}) + '\n')


def install_pi_hooks(root):
    """Install a final validator/updater after native raspi-firmware hooks."""
    write_file(root, UPDATER, Path(__file__).read_text(), 0o755)
    path = target_path(root, UPDATER)
    path.write_text('#!/usr/bin/python3\n' + path.read_text())
    hook = ('#!/bin/sh\nset -eu\n'
            '[ ! -e /run/deb-dev-builder-rpi-build ] || exit 0\nexec /' + UPDATER + '\n')
    for directory in ('etc/kernel/postinst.d', 'etc/kernel/postrm.d', 'etc/initramfs/post-update.d'):
        write_file(root, directory + '/zz-deb-dev-rpi', hook, 0o755)


def first_boot(*, runner=subprocess.run):
    """Expand only the actual ext4 root partition and initialize host identity."""
    marker = Path('/var/lib/deb-dev-builder/rpi-first-boot.done')
    if marker.exists():
        return
    settings = read_settings('/')

    def output(command):
        return runner(command, check=True, capture_output=True, text=True).stdout.strip()

    source = os.path.realpath(output(['findmnt', '-nro', 'SOURCE', '/']))
    if not re.fullmatch(r'/dev/[a-zA-Z0-9]+', source):
        raise ValueError('Cannot expand a mapped or unrecognized root device')
    if output(['blkid', '-s', 'UUID', '-o', 'value', source]) != settings['root_uuid']:
        raise ValueError('Root device does not match this Raspberry Pi image')
    if output(['findmnt', '-nro', 'FSTYPE', '/']) != 'ext4':
        raise ValueError('First-boot expansion requires ext4')
    parent = output(['lsblk', '-ndo', 'PKNAME', source])
    if not re.fullmatch(r'[a-zA-Z0-9]+', parent):
        raise ValueError('Cannot identify the root partition parent')
    number = Path('/sys/class/block', Path(source).name, 'partition').read_text().strip()
    if number != '2':
        raise ValueError('First-boot expansion expects root partition 2')
    growth = runner(['growpart', '/dev/' + parent, number], check=False, capture_output=True, text=True)
    if growth.returncode != 0 and not (growth.returncode == 1 and growth.stdout.startswith('NOCHANGE:')):
        raise RuntimeError('Could not expand the root partition: ' + growth.stderr)
    runner(['resize2fs', source], check=True)
    if shutil.which('dbus-uuidgen'):
        machine_id = Path('/etc/machine-id')
        if machine_id.exists() and machine_id.stat().st_size == 0:
            machine_id.unlink()
        runner(['dbus-uuidgen', '--ensure=/etc/machine-id'], check=True)
    if shutil.which('ssh-keygen'):
        runner(['ssh-keygen', '-A'], check=True)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('First boot completed\n')


def configure_pi_target(chroot, config, runtime):
    """Install update/first-boot integration without inheriting live autologin."""
    if not pi_policy(config) or chroot.mode == 'mock':
        return
    root = chroot.target_root
    install_pi_hooks(root)
    user = config['live_user']['name']
    # Account profiles supply initial credentials; require a new password at
    # first login and use regular sudo authentication on installed devices.
    chroot.run_in_chroot(['chage', '-d', '0', user], check=True)
    target_path(root, runtime['users']['sudoers_path']).unlink(missing_ok=True)
    # Installed images must persist the identity generated by PID 1. The live
    # customizer deliberately masks this unit; remove only that exact mask.
    mask_name = Path(runtime['customization']['identity']['commit_mask'])
    mask = target_path(root, str(mask_name.parent)) / mask_name.name
    if mask.is_symlink() and os.readlink(mask) == '/dev/null':
        mask.unlink()
    for manager in runtime['desktop']['display_managers'].values():
        for relative in manager['files']:
            target_path(root, relative).unlink(missing_ok=True)
    target_path(root, runtime['desktop']['console_autologin']['path']).unlink(missing_ok=True)
    write_file(root, 'etc/systemd/system/deb-dev-rpi-firstboot.service',
               '[Unit]\nDescription=Initialize Raspberry Pi image\n'
               'After=local-fs.target\nBefore=ssh.service sshd.service display-manager.service\n'
               'ConditionPathExists=!/var/lib/deb-dev-builder/rpi-first-boot.done\n'
               '[Service]\nType=oneshot\nExecStart=/' + UPDATER + ' --first-boot\n'
               'TimeoutStartSec=600\nRemainAfterExit=yes\n'
               '[Install]\nWantedBy=multi-user.target\n')
    write_file(root, 'etc/init.d/deb-dev-rpi-firstboot',
               '#!/bin/sh\n### BEGIN INIT INFO\n# Provides: deb-dev-rpi-firstboot\n'
               '# Required-Start: $local_fs\n# Required-Stop:\n'
               '# X-Start-Before: dbus ssh lightdm\n# Default-Start: 2 3 4 5\n'
               '# Default-Stop:\n# Short-Description: Initialize Raspberry Pi image\n'
               '### END INIT INFO\ncase "${1:-}" in\n'
               'start) exec /' + UPDATER + ' --first-boot ;;\n'
               'stop|status) exit 0 ;;\nesac\n', 0o755)
    if config.get('init_system', 'systemd') == 'systemd':
        link = target_path(root, 'etc/systemd/system/multi-user.target.wants/deb-dev-rpi-firstboot.service')
        link.parent.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        link.symlink_to('../deb-dev-rpi-firstboot.service')
    else:
        chroot.run_in_chroot(['update-rc.d', 'deb-dev-rpi-firstboot', 'defaults'], check=True)


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--first-boot']:
            first_boot()
        elif not sys.argv[1:]:
            sync_pi_boot(Path('/'))
        else:
            raise ValueError('Unsupported Raspberry Pi updater arguments')
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(f'Raspberry Pi boot update failed: {error}')
