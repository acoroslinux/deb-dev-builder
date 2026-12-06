"""Partman must release stale probe mounts while retaining installation media."""
import os
from pathlib import Path
import subprocess

import pytest

from deb_dev_builder.core.installer_partition import partition_media_script
from deb_dev_builder.core.installer_media import LiveInstallerMedia, preseed_archive
from deb_dev_builder.core.initrd_editor import unpack_initrd
from deb_dev_builder.core.runtime_config import load_runtime, RuntimeConfigError


@pytest.mark.parametrize('scenario,unmount', [
    ('stale', True), ('unmounted', False), ('usb', False), ('usb-alias', False),
    ('loop-media', False), ('loop-unknown', False), ('loop-other', True),
    ('hd-media', False), ('child-mount', False), ('no-installer', False),
    ('non-device', False), ('stacked', False), ('escaped', False), ('busy', True),
])
def test_cleanup_only_releases_independent_auxiliary_media(tmp_path, scenario, unmount):
    policy = load_runtime()['installer']['partition_media_cleanup']
    policy['mount'] = str(tmp_path / 'media')
    policy['mounts_file'] = str(tmp_path / 'mounts')
    policy['device_directory'] = str(tmp_path / 'dev')
    policy['sysfs'] = str(tmp_path / 'sys')
    policy['installation_mounts'] = [str(tmp_path / name) for name in ['cdrom', 'hd-media', 'isodevice', 'live-medium']]
    policy['installer_marker'] = str(tmp_path / 'cdrom/.disk/info')
    devices = Path(policy['device_directory'])
    devices.mkdir()
    for device in ['sda1', 'sr0', 'loop0', 'alias']:
        if device == 'alias':
            (devices / device).symlink_to('sda1')
        else:
            (devices / device).touch()
    medium = policy['mount']
    cdrom = policy['installation_mounts'][0]
    source = str(devices / 'sda1')
    records = [f'{source} {medium} vfat rw 0 0', f'{devices}/sr0 {cdrom} iso9660 ro 0 0']
    if scenario == 'unmounted':
        records = records[1:]
    elif scenario == 'usb':
        records[1] = f'{source} {cdrom} vfat ro 0 0'
    elif scenario == 'usb-alias':
        records[1] = f'{devices}/alias {cdrom} vfat ro 0 0'
    elif scenario.startswith('loop-'):
        records[1] = f'{devices}/loop0 {cdrom} iso9660 ro 0 0'
        if scenario != 'loop-unknown':
            backing = Path(policy['sysfs']) / 'class/block/loop0/loop/backing_file'
            backing.parent.mkdir(parents=True)
            backing.write_text((medium + '/installer.iso' if scenario == 'loop-media' else '/another/filesystem/installer.iso') + '\n')
    elif scenario == 'hd-media':
        records.append(f'{source} {policy["installation_mounts"][1]} vfat ro 0 0')
    elif scenario == 'child-mount':
        records.append(f'{devices}/sr0 {medium}/nested iso9660 ro 0 0')
    elif scenario == 'non-device':
        records[0] = f'server:/firmware {medium} nfs rw 0 0'
    elif scenario == 'stacked':
        records.append(records[0])
    elif scenario == 'escaped':
        records[0] = records[0].replace('sda1', r'sda\0401')
    mounts = Path(policy['mounts_file'])
    mounts.write_text('\n'.join(records) + '\n')
    if scenario != 'no-installer':
        marker = Path(policy['installer_marker'])
        marker.parent.mkdir(parents=True)
        marker.touch()
    tools = tmp_path / 'tools'
    tools.mkdir()
    executable = tools / 'umount'
    executable.write_text('''#!/bin/sh
printf '%s\\n' "$*" >> "$EVENTS"
[ "$1" = "$MEDIA" ] || exit 99
[ "$BUSY" = false ] || exit 1
awk -v path="$MEDIA" '$2!=path' "$MOUNTS" > "$MOUNTS.new"
mv "$MOUNTS.new" "$MOUNTS"
''')
    executable.chmod(0o755)
    logger = tools / 'logger'
    logger.write_text('#!/bin/sh\nexit 0\n')
    logger.chmod(0o755)
    script = partition_media_script(policy)
    subprocess.run(['sh', '-n'], input=script, text=True, check=True)
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'],
           'EVENTS': str(tmp_path / 'events'), 'MEDIA': medium, 'MOUNTS': str(mounts),
           'BUSY': 'true' if scenario == 'busy' else 'false'}
    result = subprocess.run(['sh'], input=script, text=True, env=env, capture_output=True)
    assert (result.returncode != 0) is (scenario == 'busy'), result.stderr
    events = tmp_path / 'events'
    assert events.exists() is unmount
    if unmount:
        assert events.read_text() == medium + '\n'
    if scenario != 'busy':
        subprocess.run(['sh'], input=script, text=True, env=env, check=True)
        if unmount:
            assert events.read_text() == medium + '\n'
    assert records[1] in mounts.read_text() if len(records) > 1 else True


@pytest.mark.parametrize('family,suite', [('debian', 'bookworm'), ('devuan', 'daedalus')])
def test_partition_hooks_are_embedded_for_both_native_installer_frontends(tmp_path, family, suite):
    config = {'architecture': 'i386', 'base_distro': family, 'suite': suite}
    policy = load_runtime(config)['installer']
    for relative in ['initrd.gz', 'gtk/initrd.gz']:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(preseed_archive(''))
    LiveInstallerMedia(config, policy).embed_preseed(tmp_path)
    cleanup = policy['partition_media_cleanup']
    for relative in ['initrd.gz', 'gtk/initrd.gz']:
        entries = unpack_initrd((tmp_path / relative).read_bytes())
        for path in [cleanup['helper'], *cleanup['hooks']]:
            assert entries[path].mode & 0o111
        assert Path(cleanup['hooks'][0]).name < '10umount_target'
        assert Path(cleanup['hooks'][1]).name < '30parted'
        assert ('/' + cleanup['helper']).encode() in entries[cleanup['hooks'][0]].data


def test_cleanup_can_be_disabled():
    from deb_dev_builder.core.installer_partition import partition_media_entries
    policy = load_runtime()['installer']['partition_media_cleanup']
    policy['enabled'] = False
    assert partition_media_entries(policy) == []


@pytest.mark.parametrize('override', [
    {'installation_mounts': []}, {'mount': '/'}, {'helper': '../outside'},
    {'hooks': ['usr/lib/finish-install.d/cleanup']}, {'installer_marker': '/unprotected/info'},
])
def test_invalid_cleanup_policy_is_rejected(override):
    with pytest.raises(RuntimeConfigError):
        load_runtime({'runtime': {'installer': {'partition_media_cleanup': override}}})
