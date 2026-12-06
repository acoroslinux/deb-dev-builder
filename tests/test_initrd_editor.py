"""Insert installer hooks safely into split and merged /usr initramfs layouts."""
import stat

import pytest

from deb_dev_builder.core.initrd_editor import Entry, customize_initrd, pack_initrd, unpack_initrd
from deb_dev_builder.core.installer_media import LiveInstallerMedia
from deb_dev_builder.core.runtime_config import load_runtime


@pytest.mark.parametrize('target', [None, b'usr/lib', b'/usr/lib'])
@pytest.mark.parametrize('frontend', ['text', 'gtk'])
def test_generated_partman_hooks_preserve_native_directory_alias(tmp_path, target, frontend):
    native = Entry('usr/lib/partman/init.d/10native', b'native', stat.S_IFREG | 0o755)
    entries = {native.name: native}
    if target:
        entries['lib'] = Entry('lib', target, stat.S_IFLNK | 0o777)
    else:
        entries['lib'] = Entry('lib', b'', stat.S_IFDIR | 0o755)
    initrd = tmp_path / 'initrd.gz'
    initrd.write_bytes(pack_initrd(entries))
    policy = {'enabled': False, 'compression_level': 9}
    hook = Entry('lib/partman/init.d/09custom', b'#!/bin/sh\nexit 0\n', stat.S_IFREG | 0o755)
    customize_initrd(initrd, policy, frontend, generated=[hook])
    result = unpack_initrd(initrd.read_bytes())
    prefix = 'usr/lib' if target else 'lib'
    assert result[prefix + '/partman/init.d/09custom'].data == hook.data
    assert result['lib'] == entries['lib']
    assert result[native.name] == native
    assert not target or 'lib/partman' not in result


@pytest.mark.parametrize('aliases', [
    {'lib': b'../outside'},
    {'lib': b'/../../outside'},
    {'lib': b'lib'},
    {'lib': b'alias', 'alias': b'lib'},
    {'lib': b''},
])
def test_unsafe_directory_aliases_fail_without_replacing_initrd(tmp_path, aliases):
    initrd = tmp_path / 'initrd.gz'
    entries = {name: Entry(name, target, stat.S_IFLNK | 0o777) for name, target in aliases.items()}
    original = pack_initrd(entries)
    initrd.write_bytes(original)
    with pytest.raises(ValueError):
        customize_initrd(initrd, {'enabled': False, 'compression_level': 9}, 'text',
                         generated=[Entry('lib/partman/hook', b'content', stat.S_IFREG | 0o755)])
    assert initrd.read_bytes() == original


@pytest.mark.parametrize('distro,suite', [('debian', 'trixie'), ('devuan', 'excalibur')])
def test_full_live_installer_embedding_supports_merged_usr(tmp_path, distro, suite):
    config = {'architecture': 'aarch64', 'dpkg_arch': 'arm64', 'suite': suite, 'base_distro': distro}
    runtime = load_runtime(config)
    install = tmp_path / 'install'
    native = {'lib': Entry('lib', b'usr/lib', stat.S_IFLNK | 0o777),
              'usr': Entry('usr', b'', stat.S_IFDIR | 0o755),
              'usr/lib': Entry('usr/lib', b'', stat.S_IFDIR | 0o755)}
    for path in [install / 'initrd.gz', install / 'gtk/initrd.gz']:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pack_initrd(native))
    LiveInstallerMedia(config, runtime['installer']).embed_preseed(install)
    for path in [install / 'initrd.gz', install / 'gtk/initrd.gz']:
        entries = unpack_initrd(path.read_bytes())
        assert entries['lib'] == native['lib']
        for hook in runtime['installer']['partition_media_cleanup']['hooks']:
            assert entries['usr/' + hook].mode & 0o111
        assert 'preseed.cfg' in entries
