# Getting started

Root filesystem builds refresh the APT indexes and upgrade installed packages
from the configured repositories, including security updates and packages
restored from a cached seed or reused rootfs. This runs after system package
installation and before customization and image creation. Dependency upgrades
may install new packages; upgrades requiring package removal fail the build.
Updates published after this step can still appear on the first boot.

Restored build-tool caches and target root filesystems have `/tmp` and
`/var/tmp` recreated with mode `1777` before APT refreshes. An index refresh
failure stops package installation instead of falling back to stale indexes.
The isolated disk-image toolchain also includes `grub2-common`, which provides
`grub-install`; no host package installation is required for this repair.

## Host setup

Use Debian or Ubuntu and install the host dependencies with:

```bash
sudo ./tools/setup_host_build_env.sh
python3 -m pip install -r requirements.txt
```

Check an existing cross-architecture setup without installing packages or
restarting services:

```bash
./tools/setup_host_build_env.sh --check --target aarch64
```

This verifies that `binfmt_misc` is enabled and that the target QEMU handler is
enabled with the `F` flag for use inside chroots. A service reporting active
does not replace this check. Run it directly on the host; restricted mount
namespaces may hide the kernel registration interface. It does not execute a
foreign binary or replace the build's bootstrap checks.

On APT hosts, `sudo ./tools/setup_host_build_env.sh --target aarch64 --with-arm-vm`
also installs the ARM system emulator and AAVMF firmware used by the VM runner.
Setup applies binfmt rules through `systemd-binfmt` on systemd hosts or
`update-binfmts` otherwise, propagates failures and checks registrations before
reporting completion. Non-APT package branches remain convenience provisioning
paths and have not been verified on every host distribution.

Real builds always prepare an isolated Debian build host from a verified cache
or the official OCI image. Build and artifact commands do not fall back to
native tools when that environment is unavailable. The setup script is an
optional convenience for provisioning a host; cross-architecture builds also
require working QEMU/binfmt handlers. See [the toolchain guide](toolchain.md).

## ARM64 installation testing with QEMU

The `aarch64` build profile uses Debian's `arm64` architecture and the
`BOOTAA64.EFI` loader. Start with Debian 13, XFCE and native d-i, without
Calamares:

```bash
sudo python3 cli.py aarch64 --distro debian-13 --variant live --desktop xfce \
  --bootloader grub2-uefi --format iso --mode real --with-debian-installer \
  --recreate-seed --with-flathub --with-zram --tmpfs --clean
```

Cross-architecture builds require working QEMU/binfmt handlers as described in
[the toolchain guide](toolchain.md). Configuration validation alone does not
verify upstream installer kernel/udeb availability; the build resolves and
checks that bundle before preparing the root filesystem.

For the VM, install the host packages `qemu-system-arm`, `qemu-utils` and
`qemu-efi-aarch64`. The ARM runner uses QEMU's generic `virt` machine, VirtIO
graphics, disk and networking, USB keyboard/tablet and AAVMF UEFI. It also
exposes an output-only HDA sound card through
PulseAudio (`--audio pa`, also usable through PipeWire's PulseAudio service).
Use `--audio pipewire` for native PipeWire, `--audio alsa` for ALSA, or
`--audio none` to omit sound. The host backend must be supported by the installed
QEMU build and its audio service available in your desktop session. Run as
your normal desktop user, replacing the ISO path with the produced artifact:

```bash
./tools/qemu/run_qemu_aarch64.sh --iso output/YOUR-ARM64-IMAGE.iso \
  --state-dir "$HOME/.local/state/deb-dev-builder/qemu-aarch64/debian-13"
```

Keep VM state in your home directory: builds run with sudo may leave `workdir`
owned by root, and VM disks should remain outside disposable build directories.
The first launch creates a sparse 32 GiB qcow2 disk and a private UEFI variables
file; later launches preserve both. `--dry-run` prints the command without
creating VM files. Defaults are 4 GiB RAM and four CPUs. An x86 host uses TCG
software emulation; KVM is used only on an ARM64 host with accessible `/dev/kvm`.
Software emulation is slower and does not represent real ARM performance.

First check live XFCE and networking. Reboot into the ISO's d-i entry, install
with an EFI System Partition, separate unencrypted `/boot` and encrypted LVM,
then shut down the VM. Omit the ISO to test the installed disk with the same
firmware state:

```bash
./tools/qemu/run_qemu_aarch64.sh \
  --state-dir "$HOME/.local/state/deb-dev-builder/qemu-aarch64/debian-13"
```

Check visible unlock, successful decryption, XFCE and networking after boot.
ARM64 graphical d-i entries use `console=tty1` and omit x86 VESA/VGA parameters.
The native `reopen-console` script in the tested Trixie initrd translates `tty0`
to `tty1` before looking up its console flags, which can lose the preferred
console indication. Embedded preseeding then runs only on the selected console;
selecting `tty1` directly avoids that alias mismatch. The graphical installer
was confirmed working with this parameter in the ARM64 QEMU test on 2026-11-14.
Text entries retain native console selection for serial installations. On older
media, edit the graphical entry in GRUB, remove `video=vesa:ywrap,mtrr` and
`vga=788`, add `console=tty1` before `---`, then boot with Ctrl+X. This temporary
change can validate console selection without rebuilding the ISO.
The installed Debian ARM64 encrypted-LVM system also reached XFCE, but initially
displayed unlock only on the serial console. A one-boot `console=tty1` edit
confirmed visible unlock in the VM window. For subsequent desktop installations,
the d-i GRUB hook preserves `tty1` only when it was the installer's preferred
console and no explicit `console=` parameter already exists in the installed
GRUB defaults. Serial installations, server profiles and other architectures
are unchanged. Rebuilt-media validation of this persistence step remains pending.
Use a separate state directory for Devuan 6; its build command uses
`--distro devuan-6`. These tests validate the generic QEMU platform; boards
requiring different firmware, device trees or boot methods need separate tests.
Use `./tools/qemu/run_qemu.sh` for x86 images.

## Validate first

```bash
python cli.py amd64 --distro debian-12 --desktop xfce --validate
python cli.py amd64 --distro devuan-5 --init-system openrc --desktop xfce --mode mock
```

Devuan defaults to `sysvinit`; Debian defaults to `systemd`. A missing or invalid
selected JSON profile is an error instead of being silently ignored.

### 32-bit x86 builds

`i686` is an alias for Debian's `i386` package architecture. Standalone bootable
32-bit builds currently use **Debian 12 Bookworm** or **Devuan 5 Daedalus**.
[Debian 13 and later](https://www.debian.org/releases/trixie/release-notes/issues.html#reduced-support-for-i386)
and [Devuan 6 and later](https://files.devuan.org/devuan_excalibur/Release_notes.txt)
provide compatibility packages without an official i386 kernel/installer.
The builder rejects those bootable combinations during validation.

Choose PAE support at build time: `--pae` selects `linux-image-686-pae` and
`linux-headers-686-pae`; `--no-pae` selects `linux-image-686` and
`linux-headers-686`. PAE is the default and requires a PAE-capable CPU.
This choice applies to the live system and the system copied by either live
installer; it does not add a question to d-i or replace d-i's native boot kernel.
The flags are mutually exclusive and apply only to i386/i686 builds. A global
JSON setting `"pae": false` can set the default; an explicit CLI flag wins.
Artifact names identify `generic-pae` or `generic-non-pae`, and build reports
record the choice and kernel suffix. Use the default clean build when switching
between these kernels.

The `generic` and `rt` flavors are available with PAE; non-PAE supports `generic`
only. `cloud` has no native i386 metapackages and is rejected. These restrictions are declared by
`image.bootable_suites` and `image.kernel_flavors` in
`configs/architectures/i386.json`, alongside `image.non_pae_kernel_suffix` and
`image.non_pae_kernel_flavors`. Custom native sources can override the runtime
architecture policy explicitly; compatibility packages alone are insufficient.

Start with XFCE and a BIOS VM. Hybrid media also include the IA32 UEFI loader
`BOOTIA32.EFI`; testing that path requires 32-bit UEFI firmware.

```bash
python3 cli.py i686 --distro debian-12 --variant live --desktop xfce \
  --with-debian-installer --validate
sudo python3 cli.py i686 --distro debian-12 --variant live --desktop xfce \
  --bootloader grub2-hybrid --format iso --mode real \
  --with-debian-installer --recreate-seed --with-zram --tmpfs --clean
```

Add `--no-pae` to build the non-PAE edition, or `--pae` to select PAE explicitly.

Replace `debian-12` with `devuan-5` for Daedalus, or add `--with-calamares` to
include Calamares alongside d-i. On 2026-11-12, the configured XFCE package sets
and offline bootloader packages were present in both official i386 archives,
and the installer manifests' `6.1.0-50-686` / `6.1.0-50-686-pae` kernels had
matching module udebs. Mock ISO pipeline checks passed. Subsequent VM results
and the pending graphics workaround are recorded below.

On 2026-11-12, Debian 12 i386 installation through d-i, UEFI boot, encrypted
LVM, XFCE, networking and audio were confirmed in VirtualBox. A subsequent BIOS
installation completed after resolving the copied EFI package conflict described
in the {ref}`installer guide <bios-installation-of-a-copied-live-system>`,
but the invisible Plymouth/unlock prompt was also reported in BIOS mode. The VMSVGA
`vmwgfx` takeover left the early unlock screen invisible; blacklisting it for
the whole boot restored Plymouth but prevented XFCE from starting.

The `customization.plymouth.early_graphics` policy now installs an initramfs
startup script on Bookworm/Daedalus i386 builds. At boot it activates only when
VirtualBox and an existing firmware framebuffer are detected, in BIOS or UEFI.
The script defers
`vmwgfx` through an initramfs-only modprobe rule, retaining the firmware framebuffer
for the password prompt. The real root has no such rule, so its normal udev/Xorg
startup can load the driver. No permanent kernel blacklist is added. Startup
ordering and rule isolation are tested; the complete graphical transition with
the rebuilt ISO still requires VM validation. Set the policy's `enabled` field
to false to disable the workaround.

Package and service profiles may be repeated or supplied comma-separated. Live
user profiles are selected separately:

```bash
python cli.py amd64 --distro debian-13 \
  --package-profile development,network-tools \
  --service-profile base,network \
  --live-profile admin --validate
```

Use the `guest` live profile for a user without administrative (`sudo`) group
membership. Device profiles other than `generic-uefi` are currently marked
experimental and print a warning before validation or build.

Live account passwords come from the `live_user.password` field of the selected
JSON configuration. The builder never prompts for a password. For
`--live-profile admin`, configure `configs/live-users/admin.json`; for
`--live-profile guest`, configure `configs/live-users/guest.json`. Without a
named profile, the `liveuser` defaults come from
`configs/live-users/liveuser.json` and can be overridden in the global build
configuration. The bundled passwords match the account names: `liveuser`,
`admin` and `guest`. See the profile format in `configs/live-users/README.md`.

A configured password is required for real desktop builds so manual LightDM
login and screen unlocking work even with autologin enabled. If it is missing,
the build fails before changing the workdirs and identifies the configuration
to edit. The password is sent to `chpasswd` on standard input and is not printed
in build logs or passed as a command-line argument. Root remains locked;
headless images without a configured live password retain a locked live account.

If an existing live session has a locked account, run `sudo passwd liveuser`
(substitute the selected account name) before locking the screen. This fixes
only that running session unless persistence is enabled; rebuild with a live
password to fix the ISO. The builder preserves the packaged display-manager
PAM rules and the system's shadow/password-helper permissions. The XFCE
light-locker uses [LightDM authentication](https://github.com/the-cavalry/light-locker)
for screen unlocking.

Guest profiles receive no passwordless sudo rule. Normal display-manager PAM
authentication is preserved; passwordless PAM configuration is confined to
autologin services. Calamares privileges are restricted to active local sudo
users and its removal module follows the selected live-user name.
The generated live-config settings preserve that username and group selection
at first boot and disable its account-creation and sudo components, since the
builder has already configured them. See the
[live-config reference](https://manpages.debian.org/trixie/live-config-doc/live-config.7.en.html).

`--with-flathub` imports the official Flathub repository descriptor and signing
key during construction, so it requires network access at that stage.

Use a VM profile to select its native disk format and guest utilities:

```bash
python cli.py amd64 --distro debian-13 --vm-profile qemu --validate
python cli.py amd64 --distro debian-13 --vm-profile hyperv --validate
```

## Real builds

```bash
sudo python cli.py amd64 --distro debian-12 --desktop xfce --mode real --format iso
sudo python cli.py amd64 --distro devuan-5 --init-system openrc --mode real --format qcow2
sudo python cli.py amd64 --distro debian-13 --di-mode netinstall --preseed server --mode real
```

Bare output prefixes go to `output/`. Absolute paths and relative paths containing
a directory are respected. `--output` supplies a prefix, with any existing artifact
suffix removed. Every build appends its distro, image type, architecture, installer,
desktop, variant, init system, kernel, bootloader, filesystem, execution mode and a
unique UTC timestamp/random build ID. The format extension and optional compression
suffix follow this name. This also applies to custom output prefixes, so repeated
builds preserve previous artifacts.

For example, an XFCE live ISO can be named
`deb-dev-debian-13-live-iso-amd64-calamares-xfce-live-systemd-generic-grub2-hybrid-ext4-real-20261031T130000Z-a1b2c3d4.iso`.
Naming templates, labels and defaults live in `configs/build/artifact-naming.json`.
Checksums and manifests use the resulting artifact name.

ISO builds write to a temporary file beside the destination and replace the
published ISO only after xorriso succeeds. Failed builds preserve the previous
ISO, and existing open readers keep the previous file contents. To test a rebuilt
ISO in VirtualBox, fully power off the VM and start it again with the new image;
resuming a saved live session can retain cached data from the previous image.
