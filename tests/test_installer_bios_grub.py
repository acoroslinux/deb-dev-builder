"""Reproduce native BIOS GRUB cleanup against real dpkg dependency checks."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from deb_dev_builder.core.installer_grub import bootloader_prepare_entries
from deb_dev_builder.core.installer_media import LiveInstallerMedia, preseed_archive
from deb_dev_builder.core.initrd_editor import unpack_initrd
from deb_dev_builder.core.runtime_config import load_runtime


def package_database(root, *, blocked=False):
    database = root / 'var/lib/dpkg'
    (database / 'updates').mkdir(parents=True)
    (database / 'info').mkdir()
    (root / 'var/log').mkdir()
    (root / 'etc').mkdir()
    packages = [('shim-signed', 'grub-efi-ia32-bin'), ('grub-efi-ia32-bin', ''), ('grub-pc-bin', '')]
    if blocked:
        packages.append(('custom-efi-policy', 'shim-signed'))
    records = []
    for name, dependency in packages:
        records.append(f'Package: {name}\nStatus: install ok installed\nArchitecture: i386\nMulti-Arch: same\nVersion: 1\nMaintainer: Test <test@example.invalid>\nDescription: Test package\n' + (f'Depends: {dependency}\n' if dependency else ''))
        (database / 'info' / (name + ':i386.list')).write_text('')
    (database / 'status').write_text('\n'.join(records))
    (database / 'arch').write_text('i386\n')
    return database


def purge(root, *packages):
    return subprocess.run(['dpkg', '--force-not-root', '--force-bad-path', '--no-act', '--root=' + str(root),
                           '--log=' + str(root / 'var/log/dpkg.log'), '--purge', *packages],
                          text=True, capture_output=True)


@pytest.mark.parametrize('firmware,blocked', [('bios', False), ('uefi', False), ('forced-bios', False), ('bios', True)])
def test_prepare_removes_shim_only_for_bios_without_forcing_dependencies(tmp_path, firmware, blocked):
    target = tmp_path / 'target'
    database = package_database(target, blocked=blocked)
    # Native grub-installer's EFI purge fails exactly as in the reported VM.
    original = purge(target, 'grub-efi-ia32-bin:i386')
    assert original.returncode != 0
    assert 'shim-signed' in original.stderr and 'dependency problems' in original.stderr
    config = {'architecture': 'i386', 'runtime': {'installer': {'target_root': str(target)}}}
    runtime = load_runtime(config)
    policy = runtime['installer']['bootloader_prepare']
    policy['efi_directory'] = str(tmp_path / 'efi')
    policy['ignore_efi_marker'] = str(tmp_path / 'ignore-efi')
    if firmware != 'bios':
        Path(policy['efi_directory']).mkdir()
    if firmware == 'forced-bios':
        Path(policy['ignore_efi_marker']).touch()
    status_helper = tmp_path / 'commit-test-status.py'
    status_helper.write_text("""import sys
from pathlib import Path
root = Path(sys.argv[1])
wanted = {value.split(':')[0] for value in sys.argv[2:] if not value.startswith('-')}
status = root / 'var/lib/dpkg/status'
records = status.read_text().strip().split('\\n\\n')
records = [record for record in records if record.splitlines()[0].removeprefix('Package: ') not in wanted]
status.write_text('\\n\\n'.join(records) + '\\n')
""")
    tools = tmp_path / 'tools'
    tools.mkdir()
    # Validate purges with real dpkg in dry-run mode, then model only its
    # status-file commit. Host dpkg hooks and maintainer scripts never run.
    command = tools / 'chroot'
    command.write_text('''#!/bin/sh
root=$1
shift
if [ "$1" = /usr/bin/env ]; then
    shift
    [ "$1" = -i ] || exit 96
    shift
    # Model env -i without replacing the host test process's PATH.
    unset DEBIAN_HAS_FRONTEND DEBCONF_REDIR DEBCONF_USE_CDEBCONF
    unset DEBCONF_READFD DEBCONF_WRITEFD DEBCONF_DB_REPLACE
    while [ "$1" != dpkg ]; do shift; done
    isolated=true
fi
case "$1" in
    dpkg-query) shift; exec dpkg-query --admindir="$root/var/lib/dpkg" "$@" ;;
    dpkg)
        [ "${isolated:-}" = true ] || exit 97
        shift
        dpkg --force-not-root --force-bad-path --no-act --root="$root" --log="$root/var/log/dpkg.log" "$@" || exit $?
        exec python3 "$STATUS_HELPER" "$root" "$@" ;;

    *) exit 99 ;;
esac
''')
    command.chmod(0o755)
    entry = bootloader_prepare_entries(config, runtime)[0]
    env = {**os.environ, 'STATUS_HELPER': str(status_helper), 'PATH': str(tools) + os.pathsep + os.environ['PATH']}
    script = entry.data.decode()
    subprocess.run(['sh', '-n'], input=script, text=True, check=True)
    result = subprocess.run(['sh'], input=script, text=True, capture_output=True, env=env)
    marker = target / policy['marker']
    if blocked:
        assert result.returncode == 10
        assert not marker.exists()
        return
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    result = purge(target, 'grub-efi-ia32-bin:i386')
    assert (result.returncode == 0) is (firmware != 'uefi')
    status = subprocess.check_output(['dpkg-query', '--admindir=' + str(database), '-W', '-f=${db:Status-Status}', 'grub-pc-bin'], text=True)
    assert status == 'installed'
    # Retries are harmless; UEFI retains shim, BIOS does not reinstall it.
    result = subprocess.run(['sh'], input=script, text=True, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr


def test_bios_preparation_is_before_grub_and_required_by_final_gate(tmp_path):
    config = {'architecture': 'i386', 'suite': 'bookworm', 'base_distro': 'debian'}
    runtime = load_runtime(config)
    policy = runtime['installer']
    install = tmp_path / 'install'
    install.mkdir()
    (install / 'initrd.gz').write_bytes(preseed_archive(''))
    LiveInstallerMedia(config, policy).embed_preseed(install)
    entries = unpack_initrd((install / 'initrd.gz').read_bytes())
    hook = policy['bootloader_prepare']['hook']
    assert hook.startswith('usr/lib/post-base-installer.d/')
    assert entries[hook].mode & 0o111
    assert policy['bootloader_prepare']['marker'].encode() in entries[policy['target_boot_hook']].data
    assert bootloader_prepare_entries({'architecture': 'aarch64'}, runtime) == []
    policy['bootloader_prepare']['enabled'] = False
    assert bootloader_prepare_entries(config, runtime) == []


def test_bios_purge_isolates_installer_debconf_environment_and_protocol(tmp_path):
    target = tmp_path / 'target'
    (target / 'etc').mkdir(parents=True)
    config = {'architecture': 'i386', 'runtime': {'installer': {'target_root': str(target)}}}
    runtime = load_runtime(config)
    policy = runtime['installer']['bootloader_prepare']
    policy['efi_directory'] = str(tmp_path / 'absent-efi')
    policy['ignore_efi_marker'] = str(tmp_path / 'absent-ignore')
    tools = tmp_path / 'tools'
    tools.mkdir()
    chroot = tools / 'chroot'
    # Execute the real env binary and inspect the resulting child, with no
    # root privileges, package changes or access to the host debconf database.
    probe = tmp_path / 'probe.py'
    probe.write_text('''import os, sys
assert not any(k.startswith('DEBCONF_') for k in os.environ)
assert 'DEBIAN_HAS_FRONTEND' not in os.environ
assert os.environ['DEBIAN_FRONTEND'] == 'noninteractive'
assert os.read(0, 1) == b''
try:
    os.fstat(3)
except OSError:
    pass
else:
    raise AssertionError('Installer protocol descriptor is still open')
assert sys.argv[1:] == ['dpkg', '--purge', 'shim-signed:i386']
''')
    dispatch = tmp_path / 'dispatch.py'
    chroot.write_text('''#!/bin/sh
shift
if [ "$1" = dpkg-query ]; then
    echo 'shim-signed:i386 installed'
    exit 0
fi
shift
''' + 'exec ' + shlex.quote(shutil.which('python3')) + ' ' + shlex.quote(str(dispatch)) + ' "$@"\n')
    # Keep the generated env arguments; replace dpkg with our probe so no
    # host package command or maintainer script can run.
    dispatch.write_text('''import os, sys
args = sys.argv[1:]
i = args.index('dpkg')
os.execv('/usr/bin/env', ['env', *args[:i], sys.executable, ''' + repr(str(probe)) + ''', *args[i:]])
''')
    chroot.chmod(0o755)
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'],
           'DEBIAN_HAS_FRONTEND': '1', 'DEBCONF_REDIR': '1',
           'DEBCONF_USE_CDEBCONF': '1', 'DEBCONF_READFD': '0',
           'DEBCONF_WRITEFD': '3', 'DEBCONF_DB_REPLACE': 'installer-test'}
    script = bootloader_prepare_entries(config, runtime)[0].data.decode()
    # Supply a writable fd 3 just like a live d-i confmodule.
    result = subprocess.run(['sh', '-c', 'exec 3>/dev/null\n' + script],
                            env=env, input='installer protocol\n', text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert (target / policy['marker']).exists()
