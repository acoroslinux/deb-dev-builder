"""Check persistent ARM VM state without launching a graphical session."""
import os
from pathlib import Path
import shlex
import subprocess


RUNNER = Path(__file__).resolve().parents[1] / 'tools' / 'qemu' / 'run_qemu_aarch64.sh'


def test_arm_runner_preserves_disk_and_nvram_across_install_and_disk_boot(tmp_path):
    tools = tmp_path / 'tools'
    tools.mkdir()
    for name, script in {
        'qemu-system-aarch64': '#!/bin/sh\nprintf "%s\\n" "$@" > "$VM_TEST_ARGS"\n',
        'qemu-img': '#!/bin/sh\n[ "$1" = create ] || exit 1\nprintf disk > "$4"\n',
    }.items():
        path = tools / name
        path.write_text(script)
        path.chmod(0o755)
    code = tmp_path / 'code.fd'
    template = tmp_path / 'vars.fd'
    code.write_bytes(b'firmware')
    template.write_bytes(b'initial variables')
    iso = tmp_path / 'arm64.iso'
    iso.touch()
    state = tmp_path / 'VM with spaces'
    recorded = tmp_path / 'args'
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'],
           'QEMU_AARCH64_CODE': str(code), 'QEMU_AARCH64_VARS': str(template),
           'VM_TEST_ARGS': str(recorded)}
    base = ['bash', str(RUNNER), '--state-dir', str(state), '--no-kvm']
    preview = subprocess.run([*base, '--iso', str(iso), '--dry-run'], env=env, check=True, text=True, capture_output=True)
    assert not state.exists()
    args = shlex.split(preview.stdout)
    assert 'qemu-system-aarch64' == args[0]
    assert 'virtio-gpu-pci' in args and 'virt' in args
    assert 'pa,id=audio0' in args and 'hda-output,audiodev=audio0' in args
    subprocess.run([*base, '--iso', str(iso)], env=env, check=True, capture_output=True)
    assert 'scsi-cd' in recorded.read_text()
    nvram = state / 'AAVMF_VARS.fd'
    disk = state / 'disk.qcow2'
    assert nvram.read_bytes() == b'initial variables'
    nvram.write_bytes(b'installed boot entry')
    disk.write_bytes(b'installed OS')
    subprocess.run(base, env=env, check=True, capture_output=True)
    assert nvram.read_bytes() == b'installed boot entry'
    assert disk.read_bytes() == b'installed OS'
    assert 'scsi-cd' not in recorded.read_text()
    subprocess.run([*base, '--audio', 'none'], env=env, check=True, capture_output=True)
    assert '-audiodev' not in recorded.read_text()
    assert 'intel-hda' not in recorded.read_text()


def test_arm_runner_rejects_missing_option_value():
    result = subprocess.run(['bash', str(RUNNER), '--iso'], text=True, capture_output=True)
    assert result.returncode != 0
    assert 'Missing value' in result.stderr


def test_raw_image_import_preserves_source_and_refuses_existing_disk(tmp_path):
    tools = tmp_path / 'tools'
    tools.mkdir()
    for name, script in {
        'qemu-system-aarch64': '#!/bin/sh\nexit 0\n',
        'qemu-img': '#!/bin/sh\n[ "$1" = convert ] || exit 1\ncp -- "$6" "$7"\n',
    }.items():
        path = tools / name
        path.write_text(script)
        path.chmod(0o755)
    firmware = tmp_path / 'firmware.fd'
    firmware.write_bytes(b'firmware')
    source = tmp_path / 'source.img'
    source.write_bytes(b'original disk')
    state = tmp_path / 'state'
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'],
           'QEMU_AARCH64_CODE': str(firmware), 'QEMU_AARCH64_VARS': str(firmware)}
    command = ['bash', str(RUNNER), '--state-dir', str(state), '--image', str(source)]
    subprocess.run([*command, '--dry-run'], env=env, check=True, capture_output=True)
    assert not state.exists()
    subprocess.run(command, env=env, check=True, capture_output=True)
    disk = state / 'disk.qcow2'
    assert disk.read_bytes() == source.read_bytes() == b'original disk'
    disk.write_bytes(b'guest changes')
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode != 0 and 'already contains a disk' in result.stderr
    assert disk.read_bytes() == b'guest changes'
    assert source.read_bytes() == b'original disk'

    # Failed conversion must not publish a partial disk or leave import files.
    (tools / 'qemu-img').write_text('#!/bin/sh\nprintf partial > "$7"\nexit 1\n')
    failed_state = tmp_path / 'failed'
    command[3] = str(failed_state)
    result = subprocess.run(command, env=env, capture_output=True)
    assert result.returncode != 0
    assert not (failed_state / 'disk.qcow2').exists()
    assert not list(failed_state.glob('.import-*'))
