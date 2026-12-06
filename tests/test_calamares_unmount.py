"""Check finalization timeouts and mount boundaries without root or real mounts."""
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from deb_dev_builder.core import calamares_unmount
from deb_dev_builder.core.calamares_compat import configure_target_unmount
from deb_dev_builder.core.runtime_config import load_runtime


def mount_table(path, mounts):
    escaped = lambda value: value.replace('\\', r'\134').replace(' ', r'\040')
    path.write_text(''.join(f'{i} 1 8:1 / {escaped(mount)} rw - ext4 /dev/test rw\n'
                            for i, mount in enumerate(mounts, 10)))


def test_unmount_waits_with_longer_timeout_and_never_touches_neighbor(tmp_path):
    root = tmp_path / 'installed system'
    root.mkdir()
    table = tmp_path / 'mountinfo'
    mounts = [str(root), str(root / 'dev'), str(root / 'dev/pts'), str(root / 'boot/efi'),
              str(root) + '-neighbor', '/', '/run']
    mount_table(table, mounts)
    calls = []
    def runner(args, **kwargs):
        calls.append((args, kwargs))
        assert kwargs == {'check': True, 'timeout': 300, 'cwd': '/'}
        if args[0] == 'umount':
            assert args[:2] == ['umount', '--']
            assert args[-1] == str(root) or args[-1].startswith(str(root) + '/')
            mounts.remove(args[-1])
            mount_table(table, mounts)
        return subprocess.CompletedProcess(args, 0)
    calamares_unmount.unmount_target(str(root), mountinfo=str(table), runner=runner)
    unmounted = [args[-1] for args, _ in calls if args[0] == 'umount']
    assert unmounted[-1] == str(root)
    assert unmounted.index(str(root / 'dev/pts')) < unmounted.index(str(root / 'dev'))
    assert str(root) + '-neighbor' in mounts and '/' in mounts and '/run' in mounts
    before = list(calls)
    calamares_unmount.unmount_target(str(root), mountinfo=str(table), runner=runner)
    assert calls == before  # Emergency/retry after successful detach is harmless.


@pytest.mark.parametrize('failure', ['busy', 'timeout', 'still-mounted'])
def test_unmount_failure_is_never_reported_as_success(tmp_path, failure):
    root = tmp_path / 'target'
    root.mkdir()
    table = tmp_path / 'mountinfo'
    mount_table(table, [str(root)])
    def runner(args, **kwargs):
        if args[0] == 'umount':
            if failure == 'busy':
                raise subprocess.CalledProcessError(32, args)
            if failure == 'timeout':
                raise subprocess.TimeoutExpired(args, kwargs['timeout'])
        return subprocess.CompletedProcess(args, 0)
    with pytest.raises((subprocess.SubprocessError, RuntimeError)):
        calamares_unmount.unmount_target(str(root), mountinfo=str(table), runner=runner)


@pytest.mark.parametrize('root', ['', '/', 'relative', '/missing-target'])
def test_invalid_target_cannot_unmount_anything(root):
    with pytest.raises(ValueError):
        calamares_unmount.unmount_target(root, runner=lambda *_args, **_kwargs: pytest.fail('Unsafe unmount'))


def test_arm_only_module_deployment_preserves_native_job_identity(tmp_path):
    root = tmp_path / 'root'
    directory = root / 'usr/lib/aarch64-linux-gnu/calamares/modules/umount'
    directory.mkdir(parents=True)
    descriptor = directory / 'module.desc'
    original = 'type: job\nname: umount\ninterface: qtplugin\nload: native.so\n'
    descriptor.write_text(original)
    (root / 'etc/calamares/modules').mkdir(parents=True)
    runtime = load_runtime()
    configure_target_unmount(root, {'architecture': 'amd64'}, runtime)
    assert descriptor.read_text() == original
    configure_target_unmount(root, {'architecture': 'arm64'}, runtime)
    metadata = json.loads(descriptor.read_text())
    assert metadata == {'type': 'job', 'name': 'umount', 'interface': 'python',
                        'script': 'deb_dev_unmount.py', 'emergency': True}
    script = directory / metadata['script']
    compile(script.read_text(), str(script), 'exec')
    assert json.loads((root / 'etc/calamares/modules/umount.conf').read_text())['timeout'] == 300


def test_job_propagates_real_errors_to_calamares(monkeypatch):
    module = SimpleNamespace(globalstorage=SimpleNamespace(value=lambda _: '/test'),
                             job=SimpleNamespace(configuration={'timeout': 300}))
    monkeypatch.setitem(sys.modules, 'libcalamares', module)
    def failed(*args, **kwargs):
        raise subprocess.TimeoutExpired(['umount'], 300)
    monkeypatch.setattr(calamares_unmount, 'unmount_target', failed)
    result = calamares_unmount.run()
    assert result and '300' in result[1]


def test_job_retains_native_best_effort_zfs_export(monkeypatch):
    storage = {'rootMountPoint': '/test', 'zfsPoolInfo': [{'poolName': 'installed-pool'}, {}]}
    monkeypatch.setitem(sys.modules, 'libcalamares', SimpleNamespace(
        globalstorage=SimpleNamespace(value=storage.get), job=SimpleNamespace(configuration={})))
    monkeypatch.setattr(calamares_unmount, 'unmount_target', lambda *args, **kwargs: None)
    calls = []
    def runner(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(calamares_unmount.subprocess, 'run', runner)
    assert calamares_unmount.run() is None
    assert calls == [['zpool', 'export', 'installed-pool']]
