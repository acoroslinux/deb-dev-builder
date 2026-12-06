"""Exercise host checks and service failures without modifying host state."""
import os
from pathlib import Path
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'tools' / 'setup_host_build_env.sh'


def run_function(body, *args, env=None):
    return subprocess.run(['bash', '-c', 'source "$1"; ' + body, 'test', str(SCRIPT), *map(str, args)],
                          env=env, text=True, capture_output=True)


@pytest.mark.parametrize('name,state,flags,success', [
    ('qemu-aarch64', 'enabled', 'OPF', True),
    ('qemu-aarch64-static', 'enabled', 'F', True),
    ('qemu-aarch64', 'disabled', 'OPF', False),
    ('qemu-aarch64', 'enabled', 'OP', False),
    ('qemu-arm', 'enabled', 'OPF', False),
])
def test_checks_actual_target_handler_and_chroot_flag(tmp_path, name, state, flags, success):
    (tmp_path / 'status').write_text('enabled\n')
    (tmp_path / name).write_text(f'{state}\ninterpreter /test/qemu\nflags: {flags}\n')
    # Model an x86 host so this check remains meaningful on native ARM CI.
    tools = tmp_path / 'tools'
    tools.mkdir()
    uname = tools / 'uname'
    uname.write_text('#!/bin/sh\necho x86_64\n')
    uname.chmod(0o755)
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH']}
    result = run_function('check_binfmt "$2" arm64', tmp_path, env=env)
    assert (result.returncode == 0) is success, result.stderr


@pytest.mark.parametrize('status', [None, 'disabled'])
def test_unavailable_or_disabled_kernel_interface_is_not_reported_ready(tmp_path, status):
    if status:
        (tmp_path / 'status').write_text(status + '\n')
    result = run_function('check_binfmt "$2"', tmp_path)
    assert result.returncode != 0
    assert 'unavailable or disabled' in result.stderr


@pytest.mark.parametrize('systemd,systemd_status,update_status,success', [
    (True, 0, 99, True),
    (True, 1, 0, True),
    (False, 99, 0, True),
    (True, 1, 1, False),
])
def test_registration_backend_and_failure_propagation(tmp_path, systemd, systemd_status, update_status, success):
    tools = tmp_path / 'tools'
    tools.mkdir()
    log = tmp_path / 'calls'
    for name, status in [('systemctl', systemd_status), ('update-binfmts', update_status)]:
        path = tools / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "$SETUP_TEST_LOG"\nexit {status}\n')
        path.chmod(0o755)
    runtime = tmp_path / 'systemd'
    if systemd:
        runtime.mkdir()
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'], 'SETUP_TEST_LOG': str(log)}
    result = run_function('configure_binfmt "$2"', runtime, env=env)
    assert (result.returncode == 0) is success
    calls = log.read_text()
    assert ('systemctl restart systemd-binfmt.service' in calls) is systemd
    assert ('update-binfmts --enable' in calls) is (not systemd or systemd_status != 0)
    assert 'enable --now' not in calls


def test_arm_vm_packages_are_optional_and_use_noninteractive_apt_interface(tmp_path):
    tools = tmp_path / 'tools'
    tools.mkdir()
    log = tmp_path / 'packages'
    apt = tools / 'apt-get'
    apt.write_text('#!/bin/sh\necho "$*" >> "$SETUP_TEST_LOG"\n')
    apt.chmod(0o755)
    env = {**os.environ, 'PATH': str(tools) + os.pathsep + os.environ['PATH'], 'SETUP_TEST_LOG': str(log)}
    result = run_function('install_packages false', env=env)
    assert result.returncode == 0, result.stderr
    assert 'qemu-efi-aarch64' not in log.read_text()
    log.write_text('')
    result = run_function('install_packages true', env=env)
    assert result.returncode == 0, result.stderr
    assert 'qemu-efi-aarch64' in log.read_text()
    assert 'qemu-system-arm' in log.read_text()


def test_read_only_check_rejects_install_option():
    result = subprocess.run(['bash', str(SCRIPT), '--check', '--with-arm-vm'], text=True, capture_output=True)
    assert result.returncode != 0
    assert '--check cannot be combined' in result.stderr
