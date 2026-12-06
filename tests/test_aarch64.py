"""ARM desktop media retain Xorg without requesting the x86 VMware driver."""
import pytest

from deb_dev_builder.core.orchestrator import BuildOrchestrator
from deb_dev_builder.core.iso_engine import ISOEngine


@pytest.mark.parametrize('architecture', ['aarch64', 'arm64', 'armhf', 'riscv64'])
@pytest.mark.parametrize('desktop', ['xfce', 'kde'])
@pytest.mark.parametrize('distro', ['debian-13', 'devuan-6'])
def test_non_x86_desktops_exclude_vmware_driver(architecture, desktop, distro):
    build = BuildOrchestrator(arch=architecture, distro=distro, variant='live', desktop=desktop,
                              bootloader='grub2-uefi', with_debian_installer=True)
    packages = build.config['software']
    assert 'xserver-xorg-video-vmware' not in packages
    assert 'xserver-xorg-video-all' in packages
    assert 'xserver-xorg' in packages
    if architecture in {'aarch64', 'arm64'}:
        assert build.validate()['valid']
        assert 'linux-image-arm64' in packages
        assert 'grub-efi-arm64-bin' in packages
        assert 'grub-pc-bin' not in packages


@pytest.mark.parametrize('architecture', ['amd64', 'i686'])
def test_x86_profiles_keep_the_native_vmware_driver(architecture):
    build = BuildOrchestrator(arch=architecture, distro='debian-12', variant='live', desktop='xfce')
    assert 'xserver-xorg-video-vmware' in build.config['software']


@pytest.mark.parametrize('distro,suite', [('debian', 'trixie'), ('devuan', 'excalibur')])
def test_arm64_graphical_installer_selects_display_console_without_x86_vesa(tmp_path, distro, suite):
    config = {'architecture': 'aarch64', 'dpkg_arch': 'arm64', 'base_distro': distro,
              'suite': suite, 'with_debian_installer': True, 'di_mode': 'live',
              'bootloader_type': 'grub2-uefi'}
    engine = ISOEngine(tmp_path, tmp_path / 'root', 'arm-test', config, 'mock', None)
    engine.build_iso()
    menu = (engine.iso_staging / 'boot/grub/grub.cfg').read_text()
    assert 'linux /install/gtk/vmlinuz console=tty1 --- quiet' in menu
    installer_lines = [line for line in menu.splitlines() if 'linux /install/' in line]
    assert installer_lines
    assert all('vga=' not in line and 'video=vesa' not in line for line in installer_lines)
    assert all('console=tty1' in parameters for entry, _, _, parameters
               in engine._installer_extra_boot_entries() if entry['frontend'] == 'gtk')
