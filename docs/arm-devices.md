# ARM device image readiness

Audit date: 2026-11-14. This describes the current builder, rather than a list
of boards certified to boot. No physical ARM board has been tested in this
session. ARM64 ISO installation on QEMU `virt` has reached XFCE using UEFI,
encrypted LVM and the native graphical Debian Installer. A directly assembled
disk image is a separate path and still needs its own boot test.

## Outputs available now

`aarch64` maps to Debian `arm64`; `armhf` selects the `armmp` kernel family.
Both can produce rootfs tarballs. The generic disk engine assembles GPT, a FAT boot
partition and a Linux root filesystem, with IMG/RAW output and optional
conversion to QCOW2 or other configured VM formats. Rootfs creation alone
does not supply a board's first-stage loader or prove peripheral support.

The new `generic-arm64-uefi` device profile selects ARM64, GRUB UEFI and IMG
output. It supplies no motherboard or SPI firmware. It is the closest direct
disk-image test to the generic UEFI platform already exercised with the ISO:

```bash
python3 cli.py --device generic-arm64-uefi --distro debian-13 \
  --variant live --desktop xfce --validate

sudo python3 cli.py --device generic-arm64-uefi --distro debian-13 \
  --variant live --desktop xfce --mode real --format img --clean
```

This creates a preinstalled filesystem, not an installer ISO. The
disk-image package policy omits live-boot/live-config and live installer
packages even if the selected variant is named `live`. A reused rootfs still
containing that infrastructure is rejected with a request for a clean build.
It uses the configured build account; D-I's user/password and encryption questions are not
run. Review the selected live-user profile before using the image outside a
test environment. DiskEngine does not currently create encrypted root or LVM
layouts; the encrypted test performed so far was an ISO installation by D-I.
To test the IMG, convert a copy to QCOW2 and use an independent ARM VM state
directory. Do not replace an existing installed VM's disk or NVRAM.

## Existing device profiles

| Device/profile | Current implementation | What remains before claiming a bootable board image |
|---|---|---|
| Generic ARM64 UEFI | GRUB `arm64-efi`, removable `BOOTAA64.EFI`, FAT and rootfs assembly | Direct-image QEMU boot, update tests, then physical UEFI hardware tests |
| RockPro64 | Extlinux boot files; two raw U-Boot artifacts at 32 KiB and 8192 KiB, with 16 MiB reserved | Install/source native U-Boot artifacts, select matching kernel DTB, verify boot and storage updates |
| Pinebook Pro | Same RK3399 assembly mechanism with a separate device profile | Its own U-Boot binaries and DTB; keyboard, display, Wi-Fi and suspend validation |
| Raspberry Pi 4 | Native firmware, ARM64 DTB selection, MBR/FAT32/ext4, boot update and first-boot integration | Image construction and physical boot/update/peripheral validation are pending; U-Boot is no longer required by this profile |
| ODROID-N2 | Extlinux payload for an already working U-Boot installation | Confirm firmware in SPI/eMMC, kernel DTB and board-specific boot requirements |
| Apple Silicon / Asahi | Experimental placeholder requiring `m1n1/boot.bin` | Dedicated Asahi integration; the current generic extlinux staging is not a complete Asahi boot chain |

`visionfive2` is RISC-V, not ARM; it is outside this ARM audit.
`generic-uefi` is the existing x86 profile; use `generic-arm64-uefi` for ARM64.
An experimental profile passing `--validate` checks configuration composition,
not the existence of target-root firmware files or successful hardware boot.

## Concrete gaps in the current disk engine

1. Outside the new native Raspberry Pi profiles, board firmware is not acquired automatically. The Rockchip profiles expect
   `/boot/u-boot/idbloader.img` and `/boot/u-boot/u-boot.itb`, but do not install
   or copy them from a native package. Missing required files stop a real disk
   build. Raw artifact bounds/overlaps are checked before injection.
2. DTB staging only copies `/boot/dtbs` when present and writes neither `FDT`
   nor `FDTDIR` in extlinux.conf. Debian kernel packages can supply their DTBs
   under `/usr/lib/linux-image-<release>/`; those are not collected here.
   Falling back to U-Boot's own DT is not a substitute for selecting and testing
   the kernel's board DTB.
3. U-Boot images currently share the generic GPT/FAT layout and ESP flag. The
   exact board's ROM/U-Boot partition discovery and reserved sectors must be
   checked; the legacy boot attribute is not set for the U-Boot branch.
4. Outside native Raspberry Pi profiles, kernel and initramfs files are copied into the FAT staging area at build
   time. There is no board-specific package-update hook that refreshes those
   copies, DTBs and extlinux configuration after a kernel upgrade.
5. The Asahi branch currently follows the same extlinux path as U-Boot profiles.
   Supplying one m1n1 file cannot provision the machine-specific first stage,
   Apple firmware, matching device trees, ARM64 EFI loader and supported kernel.
6. First-boot storage expansion, per-device account provisioning and hardware
   setup are not implemented as a general board-image workflow. The selected
   build user/profile is applied directly. These need deliberate policies for
   images distributed to other machines.

## Native upstream inputs and practical priorities

RockPro64 and Pinebook Pro are good first board-specific candidates. Debian's
[`u-boot-rockchip`](https://packages.debian.org/trixie/u-boot-rockchip) includes
both platforms. Its [ARM64 file list](https://packages.debian.org/trixie/arm64/u-boot-rockchip/filelist)
places their binaries in `/usr/lib/u-boot/rockpro64-rk3399/` and
`/usr/lib/u-boot/pinebook-pro-rk3399/`, rather than the paths expected by the
current profiles. Add explicit package/copy rules with provenance and integrity
checks; retain per-board raw-loader placement verified against
[U-Boot's Rockchip documentation](https://docs.u-boot-project.org/en/stable/board/rockchip/rockchip.html).

For device trees, use the selected kernel package's tree; Debian's
[ARM64 kernel file list](https://packages.debian.org/trixie/arm64/linux-image-6.12.73%2Bdeb13-arm64/filelist)
illustrates the release-qualified directory. Resolve the actual build's kernel
version, not the example version in that URL. Generate `FDT`/`FDTDIR` according
to [U-Boot's distro boot specification](https://docs.u-boot.org/en/latest/develop/distro.html),
then validate the board DTB and update behavior on hardware.

Raspberry Pi 4 now has the separate integration described below. Debian provides
[`raspi-firmware`](https://packages.debian.org/trixie/raspi-firmware) in
non-free-firmware and an [`u-boot-rpi`](https://packages.debian.org/trixie/u-boot-rpi)
package. Installing them still needs a tested configuration, correct placement,
kernel/DTB selection and firmware-update handling. Follow the
[Raspberry Pi boot configuration documentation](https://www.raspberrypi.com/documentation/computers/config_txt.html).
Do not extend Pi 4 assumptions to Pi 5 or other Pi models without a new audit.

For ODROID-N2, keep the existing preinstalled-firmware requirement until a
separate provisioning strategy is implemented. Upstream documents a board
U-Boot/FIP chain with vendor firmware requirements in its
[ODROID-N2 guide](https://docs.u-boot.org/en/latest/board/amlogic/odroid-n2.html).

Apple Silicon needs its own workstream. The official
[Asahi boot process](https://asahilinux.org/docs/alt/boot-process-guide/)
uses Apple boot policy, m1n1 stages, device trees, U-Boot UEFI services, an EFI
loader and Linux. A generic IMG must not be described as a complete macOS-side
installation solution.

The Raspberry Pi workstream below now takes priority over the earlier proposed
RK3399-first order. Add other boards only with a native kernel/DTB and a
documented boot chain. TV boxes and unsupported SoCs cannot be covered by an
architecture name alone.

## Raspberry Pi family assessment

Assessment date: 2026-11-29. The assessment below records the prerequisites;
the implementation section identifies the changes subsequently integrated.
This is not a hardware
support declaration. No Raspberry Pi image was built or physically tested for
this assessment. Existing QEMU `virt` ISO results do not validate these boards.

### Model and architecture matrix

| Models | Proposed userspace | Implementation assessment |
|---|---|---|
| Pi 1 A/A+/B/B+, original Zero/Zero W/WH, CM1 | Separate legacy `armel`, or a deliberately separate Raspberry Pi OS ARMv6 backend | Not compatible with Debian `armhf`. The builder has no `armel` architecture profile. Requires architecture, bootstrap, emulation and kernel support before board integration; keep outside the first release. |
| Pi 2 B with BCM2836 | `armhf` | ARMv7-only board. Check the selected suite's actual kernel configuration, BCM2836 DTB and boot support before accepting the existing `armmp` kernel. Do not imply that the current architecture profile already supplies board support. |
| Pi 2 B rev 1.2 with BCM2837 | `armhf`, or separately validated `arm64` | Distinguish board revision explicitly; firmware documents 64-bit mode for rev 1.2. Do not create a single unconditional ARM64 Pi 2 profile. |
| Pi 3 B/B+/A+, Zero 2 W, CM3/CM3+ | Prefer `aarch64` / Debian `arm64` | Reuse the ARM64 rootfs pipeline, with model-specific DTBs and early firmware. Zero 2 W has limited memory: start with a minimal image and make desktop use a separate resource-tested option. |
| Pi 4 B, Pi 400, CM4/CM4S | Prefer `aarch64` | BCM2711 family with distinct board DTBs and carrier-specific settings. Pi 4 B and 400 now have the experimental integration below; Compute Modules remain deferred. |
| Pi 5, Pi 500/500+, CM5 | `aarch64` | Separate BCM2712 boot family. Audit the exact kernel, RP1/peripheral drivers, DTBs, overlays and EEPROM requirements. Do not copy the Pi 4 firmware requirements or promise stock Debian kernel feature coverage. |
| Pico/Pico W/Pico 2 family | Not a Linux disk-image target | Microcontroller workflow; outside this Debian/Devuan image builder. |

The official [processor descriptions](https://www.raspberrypi.com/documentation/computers/processors.html)
and [64-bit boot configuration](https://www.raspberrypi.com/documentation/computers/config_txt.html#arm_64bit)
distinguish CPU families and Pi 2 revisions. Debian's
[ARM installation guide](https://www.debian.org/releases/trixie/armhf/ch02s01.en.html)
requires ARMv7/VFPv3 for `armhf`; Raspberry Pi OS's ARMv6-compatible `armhf`
must not be treated as ABI-equivalent to Debian's baseline for hardware support.
Debian 13's [release notes](https://www.debian.org/releases/trixie/release-notes/issues.en.html)
describe `armel` as a legacy upgrade-only architecture and its final release.
That makes new ARMv6 image support a separate lifecycle decision, rather than
an architecture alias or a promise of Testing/Sid support.

### Boot strategy

For Pi 3/4, compare two explicit strategies during implementation:

* Native firmware loading the kernel and initramfs. Generate `config.txt` and
  `cmdline.txt`, stage the matched kernel DTB/overlays, and integrate the native
  `raspi-firmware` update hooks. This avoids requiring U-Boot solely because the
  placeholder currently names it.
* Firmware loading U-Boot, then extlinux. Stage the exact packaged U-Boot binary,
  explicitly select the kernel DTB, and regenerate extlinux entries on updates.
  Keep this an independently tested boot chain; native firmware hooks must not
  silently replace `kernel=u-boot.bin` with a Linux kernel setting.

The [Debian firmware file list](https://packages.debian.org/trixie/all/raspi-firmware/filelist)
places firmware under `/usr/lib/raspi-firmware`, and supplies kernel and
initramfs update hooks. The [U-Boot package](https://packages.debian.org/trixie/arm64/u-boot-rpi/filelist)
places binaries under `/usr/lib/u-boot/rpi_3`, `rpi_4` and `rpi_arm64`.
Neither path matches the current profile's expected populated `/boot/firmware`.
Inspect the actual package versions from each selected suite before generating
copy rules; package availability is not proof of a working boot chain.

For Pi 5-family boards, firmware does not use `start*.elf`; requiring
`start4.elf`/`fixup4.dat` would therefore be incorrect. The official
[configuration guide](https://www.raspberrypi.com/documentation/computers/configuration.html)
describes that distinction. The [kernel build guide](https://www.raspberrypi.com/documentation/computers/linux_kernel.html)
distinguishes the downstream `kernel8` (4 KiB pages) and `kernel_2712` (16 KiB)
variants and their DTBs. Their existence does not establish support in an
arbitrary Debian kernel. That guide also drops downstream 32-bit BCM2711 kernel
builds from 6.18; this is not a statement that all ARMv7 userspace is unusable.
Keep Pi 4 images ARM64 first and Pi 5 support conditional on a tested provider.

Prefer native Debian packages where the exact board works. If a Raspberry Pi
vendor kernel is needed, add an opt-in provider with a signed repository or
pinned, verified sources; install its modules, matching DTBs and update hooks
together. Do not mix Raspberry Pi OS repositories globally into Debian/Devuan,
or replace only the kernel file while retaining another kernel's modules.
The unofficial Debian Pi [FAQ](https://raspi.debian.net/faq/index.html) still
describes Pi 5 upstream support as incomplete, but its page is dated 2024:
use it as historical context, not a current kernel capability verdict.

### Required builder changes, in dependency order

1. **Hardware policy and package selection.** Extend validated device settings
   for board family/revision, boot method, DTB, firmware provider and supported
   suite/architecture combinations. `ConfigLoader` already merges hardware
   `packages`, but kernel choice currently comes from architecture-wide suffixes.
   Add an explicit hardware kernel provider/override before resolving packages;
   reject missing board capabilities rather than generating a generic image.
2. **Disk layout.** `DiskEngine.build_disk_image()` currently always creates GPT
   and an ESP. Add a selectable partition-table/boot-partition policy. Use an
   aligned MBR/FAT32 + ext4 baseline for broad legacy Pi compatibility; retain
   GPT only for explicitly validated firmware/model combinations. Make boot
   size, label and mount point configurable. The current 300 MiB boot default
   must be checked against retained kernels, initramfs sizes and free-space
   requirements rather than assumed sufficient.
3. **Boot filesystem integration.** `_configure_fstab()` hardcodes
   `LABEL=EFI /boot/efi`; Pi profiles need the chosen boot partition mounted at
   `/boot/firmware`. Use unique filesystem/partition identifiers consistently
   in fstab and the kernel command line, including `rootwait`, so multiple
   attached images do not collide through `LABEL=ROOTFS`. Do not copy host root
   devices or UUIDs discovered inside the build chroot into `cmdline.txt`.
4. **Firmware and DTB assembly.** Add a board preparation component before
   `_validate_platform_files()`. Populate the firmware tree from verified target
   packages, write configuration and collect DTBs from the selected kernel's
   `/usr/lib/linux-image-<release>` or provider-specific directory. Current
   `_stage_boot_files()` only copies optional `/boot/dtbs` and writes extlinux
   without `FDT`/`FDTDIR`. Validate the full selected boot chain, not only the
   original four placeholder files in `rpi4.json`.
5. **Update handling.** Reuse native hooks after auditing their chroot/root-device
   detection and configuration behavior. Add only the missing integration.
   Synchronize kernel, initramfs, modules, DTBs, overlays and boot entries on
   install/update/removal; preserve user configuration and a bootable fallback.
   Fail package configuration if required boot-file updates cannot complete.
6. **Board peripherals.** Select Wi-Fi firmware/NVRAM by actual hardware:
   `firmware-brcm80211` is not in the generic firmware profile. Audit Bluetooth
   firmware and UART initialization, graphics KMS/Mesa, audio and serial-console
   settings. Camera, DSI, HAT, GPIO and PCIe/NVMe support need independent tests;
   avoid enabling arbitrary overlays or assuming every model has Ethernet,
   wireless, an RTC or the same UART device.
7. **First boot.** Add shared provisioning with systemd and SysV/OpenRC/runit
   adapters as applicable: create the intended account, initialize machine/SSH
   identity, configure hostname/network/time and expand the root partition and
   filesystem once. Handle headless setup without publishing a shared password
   or unconditional live-session sudo/autologin settings. The current live-user
   customizer and sanitizer are not a complete preinstalled-device workflow.
8. **Artifacts and checks.** Record model/revision, suite, init, kernel provider
   and versions/checksums in the build report and artifact name. Validate the
   partition offsets, FAT contents, kernel/DTB pairing and root references
   without writing physical devices. Add focused image-layout and update-hook
   tests, then separate physical boot and peripheral test records per model.

For Compute Modules, also identify the carrier and Lite/SD versus eMMC variant.
The official [Compute Module guide](https://www.raspberrypi.com/documentation/computers/compute-module.html)
documents USB provisioning via `rpiboot` and carrier-specific setup. Image
generation and flashing/recovery are separate tasks. Do not make a normal
build rewrite EEPROM or eMMC; document the firmware prerequisites and prepare
the image independently.

### Debian, Devuan and implementation milestones

Start with Debian 13 + Pi 4 B + ARM64 + ext4 + minimal userspace, then add XFCE
after boot and updates work. Add Pi 400 and Pi 3/Zero 2 W using their own DTBs
and test records; test CM4 separately with its carrier. Extend to Debian 12 and
Devuan 5/6 only after checking their actual package/DTB availability. Initramfs
and package-update hooks are generally reusable shell integration, but first
boot and peripheral services must follow the selected init system.

Devuan hosts [community ARM images](https://arm-files.devuan.org/RaspberryPi%20Latest%20Builds/),
including Daedalus/Excalibur Pi images. They are explicitly unofficial and are
useful implementation references, not certification of our images. Audit their
kernel/firmware provenance rather than blindly importing the images.

Pi 5/500/500+/CM5 form a second milestone once kernel and RP1 coverage is
established. ARMv7 Pi 2 and legacy ARMv6 form separate later milestones. Do not
add nominally supported profiles for every model before these prerequisites
exist. The first delivery should be a reproducible bootable Pi 4 image plus a
successful kernel-update/reboot test, not a long untested model list.

## Native Raspberry Pi integration implemented on 2026-11-29

The code is integrated but no image build was run: an ARM64 build was already
active and the user explicitly prohibited another image construction. Tests
used temporary fixture roots, mocked first-boot commands and configuration
validation only. No mounts, physical-device writes, EEPROM updates or QEMU boots
were performed for this integration.

Selectable experimental profiles are `rpi4` (4 B), `rpi400`, `rpi3` (3 B),
`rpi3bplus` (3 B+) and `rpizero2w`. They select native firmware, ARM64, a
board-specific DTB and packages from the selected distribution. The initial
distribution allowlist is Debian 12/13 and Devuan 5/6; construction still fails
if a suite's kernel lacks the required DTB or firmware. Testing/Sid/Ceres, Pi 5,
ARMv6 models, ARMv7 Pi 2 and Compute Modules have no new enabled profiles.

For use **after the existing build has finished**, the first intended build is:

```bash
sudo python3 cli.py --device rpi4 --distro debian-13 \
  --format img --fs-type ext4 --mode real --clean
```

This uses a base system without a selected desktop. Add `--desktop xfce` later
for the desktop variant. Devuan selects SysV init by default. The initial
integration permits systemd or SysV init and IMG/RAW + ext4 only. It does not
support encrypted root, Calamares/D-I in the image, or a vendor Pi 5 kernel.
The existing `minimal` variant excludes `sudo`, so it currently fails this
device integration's administrative-account check; omit that variant for the
first small/base image, or provide a profile that retains `sudo`.

Implementation details:

* `raspberry_pi.py` prepares explicit root/boot identifiers before package
  installation. Native `raspi-firmware` hooks receive the image UUID and ARM64
  console settings rather than probing the host root or model.
* The disk engine creates an aligned MBR layout with a 512 MiB FAT32 boot
  partition and ext4 root. Their actual filesystem identifiers are used in
  fstab; firmware is mounted at `/boot/firmware`. The kernel command line uses
  the matching root UUID and `rootwait`, without live boot parameters.
* Boot staging requires a matching kernel/initramfs/modules set, the exact
  kernel's board DTB and the profile's early firmware files. It fails before
  replacing configuration if those prerequisites are missing. Assets are
  prepared before atomically replacing the generated configuration. DTBs use
  version-qualified paths. This is not a power-loss-safe A/B update system.
* Native package hooks remain in use. Additional final kernel/initramfs hooks
  validate the set and refresh boot configuration. They require the expected
  FAT volume to be mounted; they do not write into an unmounted boot directory.
  A build-only marker defers those checks during rootfs assembly and is removed
  before packaging. User settings belong in `boot/firmware/usercfg.txt`, which
  is preserved. Kernel removal/update and firmware-only updates still require
  physical regression testing with the native hooks of each suite.
* First boot expands the actual UUID-matched ext4 root partition, initializes
  host identity and generates SSH host keys if OpenSSH is installed. Expansion
  is restricted to root partition 2 on a direct block device; failures do not
  produce a completion marker. There are systemd and SysV service adapters.
* Device images do not inherit the builder's live autologin or passwordless
  sudo rule. The selected account profile supplies initial credentials and
  password change is required on first login. The default profile remains
  `liveuser` / `liveuser`; select a personal account profile for distribution.
  For the first test, use a keyboard/console and complete that password change.
  Full headless provisioning, SSH public-key import and Raspberry Pi Imager
  customization are not implemented. OpenSSH server is not enabled by this
  hardware profile.
* NetworkManager, Chrony and Broadcom Wi-Fi firmware are included. This does
  not claim tested Wi-Fi, Bluetooth, GPU acceleration, audio, camera or GPIO
  support. Generic native DTBs are selected; vendor overlays and peripheral
  service configuration need hardware-specific follow-up.
* Artifact names identify the hardware profile. The build report records the
  profile and the staged kernel, DTB and boot-file SHA256 evidence; boot and
  installation validation flags remain false until independently tested.

Next: construct one Pi 4 image when the running build is finished, inspect its
partition table/FAT/root identifiers, boot on hardware, then upgrade the kernel
and reboot. Keep all device profiles experimental until those tests pass.

## Validation needed for each device

Verify the partition table, loader ranges, boot files and DTB before writing
removable media. Then test boot, console, root mount, Ethernet/Wi-Fi, USB,
storage, display and sound as applicable. Reboot after an actual kernel update
to verify firmware-partition synchronization. QEMU `virt` is useful for generic
UEFI and userspace tests, but is not evidence for a different board's ROM,
DDR initialization, DTB or peripheral support.

No SPI/eMMC flashing, firmware downloads or physical-device writes were
performed during this audit.
