"""A temporary early GPU rule must preserve normal real-root driver loading."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from deb_dev_builder.core.early_graphics import configure_early_graphics, early_graphics_script
from deb_dev_builder.core.runtime_config import load_runtime


@pytest.mark.parametrize('product,efi,framebuffer,active', [
    ('VirtualBox', True, True, True), ('VirtualBox', False, True, True),
    ('VirtualBox', True, False, False), ('VirtualBox', False, False, False),
    ('VMware Virtual Platform', True, True, False),
    ('Physical computer', True, True, False), ('Physical computer', False, True, False),
])
def test_runtime_detection_only_defers_virtualbox_with_firmware_framebuffer(tmp_path, product, efi, framebuffer, active):
    policy = load_runtime()['customization']['plymouth']['early_graphics']
    early = tmp_path / 'initramfs'
    root = tmp_path / 'installed'
    root.mkdir()
    product_file = early / policy['product_file'].lstrip('/')
    product_file.parent.mkdir(parents=True)
    product_file.write_text(product + '\n')
    for directory, present in [('/sys/firmware/efi', efi), ('/sys/class/graphics/fb0', framebuffer)]:
        if present:
            (early / directory.lstrip('/')).mkdir(parents=True)
    # Execute generated shell against a synthetic initramfs, with real sysfs
    # conditions and separate roots; no commands load a kernel module.
    script = early_graphics_script(policy)
    script = script.replace('/sys/', str(early / 'sys') + '/')
    script = script.replace('/etc/modprobe.d', str(early / 'etc/modprobe.d'))
    subprocess.run(['sh', '-n'], input=script, text=True, check=True)
    for _ in range(2):
        subprocess.run(['sh'], input=script, text=True, check=True)
    rule = early / policy['module_config']
    assert rule.exists() is active
    assert not (root / policy['module_config']).exists()
    if active:
        assert 'blacklist vmwgfx\ninstall vmwgfx true\n' in rule.read_text()
        modprobe = Path('/usr/sbin/modprobe')
        if modprobe.exists():
            result = subprocess.run([str(modprobe), '--dry-run', '--verbose', '--config', str(rule), 'vmwgfx'],
                                    text=True, capture_output=True, check=True)
            assert 'install true' in result.stdout


@pytest.mark.parametrize('arch,suite,enabled,active', [
    ('i386', 'bookworm', True, True), ('i686', 'daedalus', True, True),
    ('amd64', 'bookworm', True, False), ('i386', 'trixie', True, False),
    ('i386', 'bookworm', False, False),
])
def test_only_affected_builds_receive_early_script(tmp_path, arch, suite, enabled, active):
    runtime = load_runtime()
    policy = runtime['customization']['plymouth']['early_graphics']
    policy['enabled'] = enabled
    configure_early_graphics(tmp_path, {'architecture': arch, 'suite': suite}, runtime)
    script = tmp_path / policy['script']
    assert script.exists() is active
    assert not (tmp_path / policy['module_config']).exists()
    if active:
        assert os.access(script, os.X_OK)
        policy['enabled'] = False
        configure_early_graphics(tmp_path, {'architecture': arch, 'suite': suite}, runtime)
        assert not script.exists()


def test_native_initramfs_order_runs_workaround_before_udev(tmp_path):
    helper = Path('/usr/share/initramfs-tools/hook-functions')
    if not helper.exists():
        pytest.skip('Native initramfs-tools helper required')
    runtime = load_runtime()
    policy = runtime['customization']['plymouth']['early_graphics']
    configure_early_graphics(tmp_path, {'architecture': 'i386', 'suite': 'bookworm'}, runtime)
    scripts = tmp_path / 'scripts/init-top'
    scripts.mkdir(parents=True)
    shutil.copy2(tmp_path / policy['script'], scripts / Path(policy['script']).name)
    for name in ['all_generic_ide', 'blacklist', 'keymap', 'udev']:
        script = scripts / name
        script.write_text('#!/bin/sh\ncase "${1:-}" in prereqs) exit 0 ;; esac\n')
        script.chmod(0o755)
    command = '\n'.join([
        '. ' + shlex.quote(str(helper)),
        'scriptdir=""', 'initdir=' + shlex.quote(str(scripts)), 'verbose=n',
        'get_prereq_pairs | tsort',
    ])
    order = subprocess.check_output(['sh', '-ec', command], text=True).splitlines()
    assert order.index(Path(policy['script']).name) < order.index('udev')


def test_graphics_rule_does_not_add_global_kernel_blacklists(tmp_path):
    from deb_dev_builder.core.customizer import SystemCustomizer
    from deb_dev_builder.core.chroot_manager import ChrootManager
    config = {'architecture': 'i386', 'suite': 'bookworm'}
    customizer = SystemCustomizer(ChrootManager(tmp_path, mode='real'), config)
    customizer.configure_plymouth_theme()
    policy = customizer.runtime['customization']['plymouth']['early_graphics']
    assert (tmp_path / policy['script']).exists()
    assert not (tmp_path / policy['module_config']).exists()
    assert not (tmp_path / 'etc/default/grub').exists()
