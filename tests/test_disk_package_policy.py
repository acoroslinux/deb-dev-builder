"""Check package selection without starting a build or creating an image."""
import pytest

from deb_dev_builder.core.package_policy import packages_for_image
from deb_dev_builder.core.runtime_config import load_runtime


@pytest.mark.parametrize('output_format', ['img', 'raw', 'qcow2', 'vmdk', 'vdi', 'vhd', 'vhdx'])
def test_disk_images_drop_live_infrastructure_and_preserve_system_packages(output_format):
    runtime = load_runtime()
    packages = ['linux-image-arm64', 'initramfs-tools', 'xfce4',
                'live-boot=1:20250815', 'live-config:arm64', 'live-tools',
                'calamares', 'debian-installer-launcher']
    selected = packages_for_image({'software': packages, 'output_format': output_format}, runtime)
    assert selected == ['linux-image-arm64', 'initramfs-tools', 'xfce4']
    assert 'live-tools' in packages


def test_live_iso_keeps_installer_and_live_boot_packages():
    packages = ['live-boot', 'live-config', 'calamares', 'xfce4']
    assert packages_for_image({'software': packages, 'output_format': 'iso'}, load_runtime()) == packages
