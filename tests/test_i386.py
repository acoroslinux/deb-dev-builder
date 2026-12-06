"""Standalone 32-bit media use native kernels and IA32 boot components."""
import pytest

from deb_dev_builder.core.orchestrator import BuildOrchestrator
from deb_dev_builder.core.iso_engine import ISOEngine
from deb_dev_builder.core.runtime_config import load_runtime, RuntimeConfigError


@pytest.mark.parametrize('architecture', ['i386', 'i686'])
@pytest.mark.parametrize('distro,suite', [('debian-12', 'bookworm'), ('devuan-5', 'daedalus')])
def test_native_32_bit_profiles_and_installers(architecture, distro, suite, tmp_path):
    build = BuildOrchestrator(arch=architecture, distro=distro, variant='live', desktop='xfce',
                              with_calamares=True, with_debian_installer=True)
    config = build.config
    assert build.validate()['valid']
    assert build.arch == config['architecture'] == config['dpkg_arch'] == 'i386'
    packages = set(config['software'])
    assert {'linux-image-686-pae', 'linux-headers-686-pae', 'grub-pc-bin', 'grub-efi-ia32-bin'} <= packages
    assert not any(package.startswith(('linux-image-amd64', 'grub-efi-amd64', 'shim-signed')) for package in packages)
    engine = ISOEngine(tmp_path, tmp_path / 'root', 'test', config, 'mock', None)
    assert engine.arch_policy['efi_target'] == 'i386-efi'
    assert engine.arch_policy['efi_filename'] == 'BOOTIA32.EFI'
    assert engine.arch_policy['bios']
    assert f'/dists/{suite}/main/installer-i386/current/images/cdrom/initrd.gz' in engine._installer_image_url('initrd.gz')
    groups = build.runtime['installer']['offline_package_sets']['i386']
    assert {'grub-efi-ia32', 'efibootmgr', 'os-prober'} <= set(groups[0])
    assert {'grub-pc', 'os-prober'} <= set(groups[1])


@pytest.mark.parametrize('distro', ['debian-13', 'debian-14', 'debian-testing', 'debian-sid',
                                   'devuan-6', 'devuan-testing', 'devuan-ceres'])
@pytest.mark.parametrize('installer', ['calamares', 'di', 'none'])
def test_newer_suites_reject_standalone_32_bit_bootable_media(distro, installer):
    build = BuildOrchestrator(arch='i686', distro=distro, variant='live', desktop='xfce',
                              with_calamares=installer == 'calamares', with_debian_installer=installer == 'di')
    result = build.validate()
    assert not result['valid']
    assert any('native 32-bit kernel/installer' in error for error in result['errors'])


def test_support_policy_is_overridable_for_custom_native_sources():
    build = BuildOrchestrator(arch='i686', distro='debian-13', desktop='xfce')
    build.runtime['architectures']['i386']['bootable_suites']['debian'] = ['trixie']
    assert build.validate()['valid']


def test_invalid_architecture_suite_policy_is_rejected():
    with pytest.raises(RuntimeConfigError, match='bootable_suites'):
        load_runtime({'runtime': {'architectures': {'i386': {'bootable_suites': {'debian': ['../sid']}}}}})


@pytest.mark.parametrize('distro', ['debian-12', 'devuan-5'])
@pytest.mark.parametrize('pae', [True, False])
def test_32_bit_live_iso_mock_pipeline(tmp_path, distro, pae):
    build = BuildOrchestrator(arch='i686', distro=distro, variant='live', desktop='xfce',
                              with_calamares=True, with_debian_installer=True, mode='mock', hooks_enabled=False, pae=pae)
    build.workdir = tmp_path / 'work'
    build.target_root = build.workdir / 'chroot'
    artifact = build.build(output_name=str(tmp_path / 'test-i386'))
    assert artifact.is_file()
    staging = build.workdir / 'iso_root'
    assert (staging / 'live/filesystem.squashfs').is_file()
    assert (staging / 'install/initrd.gz').is_file()
    assert (staging / 'boot/grub/grub_eltorito').is_file()
    menu = (staging / 'boot/grub/grub.cfg').read_text()
    assert 'Install live system' in menu
    assert 'linux /live/vmlinuz' in menu


@pytest.mark.parametrize('distro', ['debian-12', 'devuan-5'])
@pytest.mark.parametrize('flavor,valid', [('generic', True), ('rt', True), ('kernel-rt', True), ('cloud', False)])
def test_i386_kernel_flavors_match_available_native_metapackages(distro, flavor, valid):
    build = BuildOrchestrator(arch='i686', distro=distro, kernel=flavor)
    result = build.validate()
    assert result['valid'] is valid
    if not valid:
        assert any("Kernel flavor 'cloud' is unavailable for i386" in error for error in result['errors'])


@pytest.mark.parametrize('distro', ['debian-12', 'devuan-5'])
@pytest.mark.parametrize('pae,suffix', [(None, '686-pae'), (True, '686-pae'), (False, '686')])
def test_build_time_pae_selection_controls_kernel_headers_and_artifact_name(distro, pae, suffix):
    build = BuildOrchestrator(arch='i686', distro=distro, desktop='xfce', pae=pae, with_debian_installer=True)
    assert build.validate()['valid']
    config = build.config
    assert config['pae'] is (pae is not False)
    assert config['kernel_suffix'] == suffix
    kernels = {package for package in config['software'] if package.startswith(('linux-image-', 'linux-headers-'))}
    assert kernels == {f'linux-image-{suffix}', f'linux-headers-{suffix}'}
    tag = 'pae' if pae is not False else 'non-pae'
    assert f'-generic-{tag}-' in build._artifact_output_name()
    assert {'pae', 'kernel_suffix'} <= set(build.runtime['build']['report']['configuration_fields'])


def test_non_pae_rejects_unavailable_rt_kernel():
    build = BuildOrchestrator(arch='i686', distro='debian-12', kernel='rt', pae=False)
    assert not build.validate()['valid']


@pytest.mark.parametrize('pae', [True, False])
def test_pae_flag_is_rejected_on_64_bit_architectures(pae):
    from deb_dev_builder.core.config_loader import ConfigLoaderError
    with pytest.raises(ConfigLoaderError, match='only available for i386/i686'):
        BuildOrchestrator(arch='amd64', distro='debian-12', pae=pae)


def test_global_pae_default_and_explicit_cli_precedence(tmp_path):
    import json
    source = tmp_path / 'global.json'
    source.write_text(json.dumps({'pae': False}))
    for explicit, expected in [(None, False), (True, True), (False, False)]:
        build = BuildOrchestrator(arch='i686', distro='debian-12', config_path=str(source), pae=explicit)
        assert build.config['pae'] is expected


@pytest.mark.parametrize('arguments,expected', [([], None), (['--pae'], True), (['--no-pae'], False)])
def test_cli_passes_optional_pae_selection(monkeypatch, arguments, expected):
    import cli
    captured = {}
    class Build:
        def __init__(self, **kwargs):
            captured.update(kwargs)
        def validate(self):
            return {'valid': True}
    monkeypatch.setattr(cli, 'BuildOrchestrator', Build)
    monkeypatch.setattr('sys.argv', ['cli.py', 'i686', '--distro', 'debian-12', '--validate', *arguments])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 0
    assert captured['pae'] is expected


def test_cli_pae_options_are_mutually_exclusive(monkeypatch):
    import cli
    monkeypatch.setattr('sys.argv', ['cli.py', 'i686', '--pae', '--no-pae', '--validate'])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
