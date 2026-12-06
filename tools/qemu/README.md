# ARM image test launchers

These launchers were adapted from the local `/iso-builder/bin` tools. They are
self-contained shell scripts; the old descriptive YAML files are not needed.
Run without sudo. They do not build images or access the builder's active chroot.

## Generic ARM64 UEFI

From the repository root:

```bash
tools/qemu/test-arm-qemu.sh --state-dir /tmp/deb-dev-arm64-test output/example.img
```

The first run converts the raw image to an independent QCOW2 disk and copies
AAVMF variables into the state directory. The source image is preserved. Later
runs with the same state resume the imported disk; use a new directory for a new
image. `/tmp` state may be removed when the host restarts. For durable tests use a
directory under your home. `--dry-run` creates no files. `--headless` uses the
serial terminal; Ctrl-A X exits QEMU.

Requires `qemu-system-aarch64`, `qemu-img`, `flock`, and the AAVMF firmware pair
normally supplied by `qemu-efi-aarch64`. The ARM64 runner is
[`run_qemu_aarch64.sh`](run_qemu_aarch64.sh). ISO inputs are also supported; boot the installed disk
later using that runner with the same `--state-dir` and without `--iso`.

## x86

Run `tools/qemu/run_qemu.sh` from the repository root. It selects the newest
supported artifact in the repository’s `output/` directory when given no image
path. Run it with `--help` for the supported options.

## Raspberry Pi

```bash
tools/qemu/test-rpi-qemu.sh --headless aarch64 output/example-rpi4.img
QEMU_RPI_MACHINE=raspi3b QEMU_RPI_CPU=cortex-a53 \
  tools/qemu/test-rpi-qemu.sh --headless aarch64 output/example-rpi3.img
```

Requires the corresponding QEMU board model, `qemu-img`, and `7z`, `7zz`, or
`7za`. Compressed images additionally need the matching decompressor. Boot assets
are extracted locally, and guest writes normally go into a QCOW2 overlay. Do not
use the optional `QEMU_RPI_SD_DRIVE` override with a source image you want to
preserve: an explicitly supplied drive is writable.

For builder-generated boot configuration, the launcher selects the specified
kernel, initramfs, and versioned DTB. A mismatched board DTB is rejected. It does
not interpret firmware sections or user configuration includes. Pi 400, Zero 2 W
and other physical boards are not interchangeable with QEMU's Pi 4B/3B models.

This launches the kernel directly, bypassing Raspberry Pi firmware. Builder
images retain their root UUID for this test. A successful userspace smoke test does
not validate the original firmware boot chain, peripherals, or physical hardware.
Use `--help` for additional options, overlay reset, and smoke-test log controls.

To check whether a builder-generated ARM64 image reaches userspace when Pi
hardware emulation fails, use the generic QEMU machine and its serial console:

```bash
tools/qemu/test-rpi-qemu.sh --machine virt aarch64 output/example-rpi4.img
```

This uses a separate QCOW2 overlay, a QEMU-generated device tree, and VirtIO
storage. It checks the kernel, initramfs and root filesystem independently of
the Pi firmware and SD controller. Press Ctrl-C to stop the test.

For an image built with a desktop, add `--gui` to open a GTK window with
VirtIO graphics and USB keyboard and tablet devices:

```bash
tools/qemu/test-rpi-qemu.sh --machine virt --gui aarch64 output/example-rpi4-xfce.img
```
