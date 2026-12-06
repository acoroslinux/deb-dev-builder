#!/usr/bin/env bash
# test-rpi-qemu.sh — Boot Raspberry Pi disk images in QEMU
# Imported from /iso-builder/bin/test-rpi-qemu.sh; adapted for versioned Debian boot assets.
#
# QUICK REFERENCE (TL;DR)
#   1) Boot normal (GUI):
#      ./test-rpi-qemu.sh <image.img.xz>
#
#   2) Boot faster:
#      ./test-rpi-qemu.sh --fast <image.img.xz>
#
#   3) Test installer writing to persistent extra disk:
#      ./test-rpi-qemu.sh --fast \
#        --install-disk /path/to/install-test.qcow2 \
#        --install-disk-size 32G \
#        <image.img.xz>
#
#   4) Start clean state for a new test run:
#      ./test-rpi-qemu.sh --clean-workdir --reset-sd-overlay <image.img.xz>
#
#   5) Smoke/CI style test (headless, non-interactive):
#      ./test-rpi-qemu.sh --fast --smoke --smoke-timeout 300 <image.img.xz>
#
# Usage:
#   test-rpi-qemu.sh [options] <image.img|image.img.xz|image.img.zst> [extra_qemu_args...]
#   test-rpi-qemu.sh [options] <arch> <image.img|image.img.xz|image.img.zst> [extra_qemu_args...]
#
# Supported archs: aarch64, armv7l, armv6l (also rpi-* aliases)
#
# Defaults:
#   RAM:  2G (aarch64), 1G (armv7l), 512M (armv6l)
#   vCPU: 4 (aarch64/armv7l), 1 (armv6l)
#
# Environment variables:
#   QEMU_RPI_MACHINE        Override machine (raspi4b/raspi3b/raspi1ap...)
#   QEMU_RPI_CPU            Override CPU model
#   QEMU_RPI_RAM            Override RAM (e.g. 4G)
#   QEMU_RPI_SMP            Override vCPU count
#   QEMU_RPI_ROOT_PART      Root partition index (default: 2)
#   QEMU_RPI_KEEP_RAW       Keep extracted .img from compressed input (default: 1)
#   QEMU_RPI_HEADLESS       1=headless serial, 0=GTK window (default: 0)
#   QEMU_RPI_GUI_FALLBACK   1=auto fallback GUI->headless (default: 0)
#   QEMU_RPI_GUI_FALLBACK_TIMEOUT Seconds to wait for GUI boot markers (default: 90)
#   QEMU_RPI_KERNEL         Explicit kernel path (skip autodetect)
#   QEMU_RPI_DTB            Explicit dtb path (skip autodetect)
#   QEMU_RPI_APPEND         Extra kernel cmdline appended at the end
#   QEMU_RPI_SMOKE_TIMEOUT  Smoke timeout seconds (default: 300)
#   QEMU_RPI_SMOKE_LOG      Smoke log file path (default: /tmp/test-rpi-qemu-<pid>.log)
#   QEMU_RPI_SD_DRIVE       Optional SD drive path override (raw or qcow2)
#   QEMU_RPI_SD_DRIVE_FORMAT Optional SD drive format override (raw|qcow2)
#   QEMU_RPI_FAST           1=enable performance mode, 0=off (default: 0)
#   QEMU_RPI_WORKDIR        Working dir override (default: <image_dir>/.qemu-rpi/<image>)
#   QEMU_RPI_INSTALL_DISK   Optional extra disk path for installation tests
#   QEMU_RPI_INSTALL_DISK_SIZE Size used when creating install disk (default: 32G)
#   QEMU_RPI_INSTALL_DISK_MODE hotplug|immediate (default: hotplug)
#
# Notes:
#   - This is a smoke-test for boot behavior in emulation. Hardware-only features
#     (GPU, Wi-Fi/Bluetooth firmware, specific peripherals) may differ on real Pi.
#   - QEMU RPi models enforce fixed RAM sizes:
#       raspi2b/raspi3b = 1G, raspi4b = 2G
#   - Script is rootless by design:
#       * no sudo required
#       * boot assets and overlays are extracted under local workdir
#   - Default local workdir is created near image:
#       <image_dir>/.qemu-rpi/<image>

set -euo pipefail

SCRIPT_NAME=$(basename "$0")
ARCH=""
IMAGE=""
EXTRA_ARGS=()

RAW_IMAGE=""
RAW_TMP_IMAGE=""
LOOP_DEV=""
BOOT_MNT=""
RAW_CREATED=0
SMOKE_MODE=0
SMOKE_TIMEOUT="${QEMU_RPI_SMOKE_TIMEOUT:-300}"
SMOKE_LOG="${QEMU_RPI_SMOKE_LOG:-/tmp/test-rpi-qemu-$$.log}"
HEADLESS_MODE="${QEMU_RPI_HEADLESS:-}"
GUI_FALLBACK_MODE="${QEMU_RPI_GUI_FALLBACK:-0}"
GUI_FALLBACK_TIMEOUT="${QEMU_RPI_GUI_FALLBACK_TIMEOUT:-90}"
SD_DRIVE_IMAGE=""
SD_DRIVE_FORMAT=""
FAST_MODE="${QEMU_RPI_FAST:-0}"
QEMU_PERF_ARGS=()
IMAGE_DIR=""
WORKDIR=""
BOOT_SRC_DIR=""
CLEAN_WORKDIR=0
RESET_SD_OVERLAY=0
INSTALL_DISK="${QEMU_RPI_INSTALL_DISK:-}"
INSTALL_DISK_SIZE="${QEMU_RPI_INSTALL_DISK_SIZE:-32G}"
INSTALL_DISK_MODE="${QEMU_RPI_INSTALL_DISK_MODE:-hotplug}"
INSTALL_DISK_ARGS=()
INSTALL_DISK_QMP_ARGS=()
QMP_SOCKET=""
TAIL_PID=""
QEMU_PID=""
INSTALL_DISK_HOTPLUGGED=0
INSTALL_DISK_HOTPLUG_ATTEMPTED=0

usage() {
    cat <<EOF
Usage:
    $SCRIPT_NAME [options] <image.img|image.img.xz|image.img.zst> [extra qemu args...]
    $SCRIPT_NAME [options] <arch> <image.img|image.img.xz|image.img.zst> [extra qemu args...]

Options:
    --smoke                   Run non-interactive boot smoke test (headless)
    --fast                    Enable performance mode (TCG multithread tuning)
    --headless                Force headless serial mode
    --machine virt            Test the ARM64 system over VirtIO instead of emulating Pi hardware
    --gui                     Force GTK graphical window mode
    --gui-fallback            Enable automatic GUI->headless fallback
    --no-gui-fallback         Disable automatic GUI->headless fallback
    --gui-fallback-timeout <s> Seconds to wait before fallback (default: 90)
    --print-cheatsheet        Print short command cheatsheet and exit
    --clean-workdir           Clean workdir before running
    --reset-sd-overlay        Recreate SD overlay from base image
    --install-disk <path>     Attach/create extra qcow2 disk for installer tests
    --install-disk-size <sz>  Size for new install disk (default: 32G)
    --install-disk-mode <m>   hotplug or immediate (default: hotplug)
    --smoke-timeout <sec>     Timeout for smoke test (default: 300)
    --smoke-log <path>        Log file path for smoke output
    -h, --help                Show this help

Architectures:
  aarch64 -> raspi4b (kernel8.img)
  armv7l  -> raspi2b (kernel7.img)
  armv6l  -> raspi1ap (kernel.img)

What the script does:
    1) Accepts .img, .img.xz or .img.zst
    2) Extracts compressed images if needed
    3) Extracts boot partition rootlessly with 7z into local workdir
    4) Auto-detects kernel + DTB from extracted boot files
    5) Builds cmdline suitable for QEMU SD boot
    6) Creates/reuses a power-of-two qcow2 SD overlay for QEMU compatibility
    7) Optionally creates/attaches a persistent install disk
    8) Starts QEMU (interactive or smoke)

Dependencies:
    qemu-system-aarch64 / qemu-system-arm, qemu-img, 7z (or 7zz or 7za), xz

QEMU model limits:
    raspi2b/raspi3b require 1G RAM
    raspi4b requires 2G RAM
    (script auto-adjusts RAM to valid values)

Common workflows:
     A) Fast GUI test:
         $SCRIPT_NAME --gui --fast <image.img.xz>

     B) Headless serial debug:
         $SCRIPT_NAME --headless --fast <image.img.xz>

     C) Installer test to extra disk (persistent):
         $SCRIPT_NAME --fast \
            --install-disk <workdir>/install-test.qcow2 \
            --install-disk-size 32G \
            <image.img.xz>

     D) Clean re-test from scratch:
         $SCRIPT_NAME --clean-workdir --reset-sd-overlay <image.img.xz>

     E) CI smoke test:
         $SCRIPT_NAME --fast --smoke --smoke-timeout 300 --smoke-log /tmp/rpi-smoke.log <image.img.xz>

Recommended smoke test:
    $SCRIPT_NAME --smoke output/example-rpi-armv7l.img.xz

Interactive GUI boot:
    $SCRIPT_NAME --gui output/example-rpi-armv7l.img.xz

Interactive serial/headless:
    $SCRIPT_NAME --headless output/example-rpi-aarch64.img.xz

Examples:
  $SCRIPT_NAME output/example-rpi-armv7l.img.xz
  $SCRIPT_NAME armv7l output/example-rpi-armv7l.img.xz -snapshot
  $SCRIPT_NAME --smoke --smoke-timeout 300 output/example-rpi-armv7l.img.xz
  $SCRIPT_NAME --headless output/example-rpi-aarch64.img.xz

Environment overrides:
    QEMU_RPI_MACHINE=<machine>
    QEMU_RPI_CPU=<cpu-model>
    QEMU_RPI_RAM=<size>
    QEMU_RPI_SMP=<count>
    QEMU_RPI_ROOT_PART=<n>
    QEMU_RPI_KEEP_RAW=0|1
    QEMU_RPI_HEADLESS=0|1
    QEMU_RPI_GUI_FALLBACK=0|1
    QEMU_RPI_GUI_FALLBACK_TIMEOUT=<seconds>
    QEMU_RPI_KERNEL=<path>
    QEMU_RPI_DTB=<path>
    QEMU_RPI_APPEND="extra kernel cmdline"
    QEMU_RPI_SMOKE_TIMEOUT=<seconds>
    QEMU_RPI_SMOKE_LOG=<path>
    QEMU_RPI_SD_DRIVE=<path>
    QEMU_RPI_SD_DRIVE_FORMAT=raw|qcow2
    QEMU_RPI_FAST=0|1
    QEMU_RPI_WORKDIR=<path>
    QEMU_RPI_INSTALL_DISK=<path>
    QEMU_RPI_INSTALL_DISK_SIZE=<size>
    QEMU_RPI_INSTALL_DISK_MODE=hotplug|immediate

Smoke-mode exit codes (for CI):
    0  PASS (boot markers detected)
    2  FAIL (timeout, no boot markers)
    3  FAIL (QEMU exited, no boot markers)
    4  FAIL (script/runtime error)
    5  INCONCLUSIVE (no serial output captured)

SD card note:
    Raspberry Pi machine models in QEMU require power-of-two SD sizes.
    The script auto-creates/reuses a qcow2 SD overlay in local workdir backed by your .img.

Performance note:
    Use --fast (or QEMU_RPI_FAST=1) to enable TCG multithread tuning.

GUI fallback note:
    In --gui mode, the script can auto-switch to headless if no boot markers are
    detected within timeout (helps when the QEMU RPi window stays black).

Installation test note:
    Use --install-disk to create a second writable disk for install tests.
    Default mode is hotplug, so the disk is attached only after boot output is
    visible. The disk is persistent across runs unless you delete it manually.

Troubleshooting:
    1) QEMU says invalid RAM size:
       Expected for RPi machine constraints. Script auto-fixes RAM by model.

    2) Very slow boot:
       Use --fast and avoid extra background apps on host.
       ARM TCG emulation on x86 can take 3-5 minutes for a full boot.

    3) Want fresh installer test:
       Use --clean-workdir --reset-sd-overlay and remove/recreate install disk.

    4) Want to keep state between runs:
       Do NOT use --clean-workdir/--reset-sd-overlay.

    5) Need exact command history:
       Run with 'set -x' in shell or save command in a small wrapper script.

    6) SD overlay locked (Failed to get "write" lock):
        Close other QEMU instances using the same image/overlay, then retry.
        If needed, use --reset-sd-overlay for a fresh writable overlay.

    7) No firmware boot menu appears:
        Expected. This script uses direct kernel boot (-kernel/-dtb), so
        Raspberry Pi firmware menu/boot splash is bypassed in QEMU.

    8) With --install-disk some QEMU builds can suppress serial output:
        This is a QEMU raspi emulation quirk when attaching usb-storage.
        For serial diagnosis, boot without --install-disk first.

    9) 7z not found:
        Install p7zip or p7zip-full. The script tries 7z, 7zz, and 7za in order.
        Debian/Ubuntu: sudo apt install p7zip-full
        Void Linux:    sudo xbps-install -S p7zip
        Arch Linux:    sudo pacman -S p7zip

   10) raspi4b not recognised by QEMU:
        Check whether 'qemu-system-aarch64 -machine help' lists raspi4b.
        Changing the emulated board is a separate compatibility test.
EOF
    exit 1
}

print_cheatsheet() {
    cat <<EOF
test-rpi-qemu.sh cheatsheet

1) GUI normal:
    $SCRIPT_NAME --gui <image.img.xz>

2) GUI mais rapido:
    $SCRIPT_NAME --gui --fast <image.img.xz>

3) Headless serial:
    $SCRIPT_NAME --headless --fast <image.img.xz>

4) Instalar para disco persistente:
    $SCRIPT_NAME --fast \
      --install-disk <workdir>/install-test.qcow2 \
      --install-disk-size 32G \
      <image.img.xz>

5) Recomecar limpo:
    $SCRIPT_NAME --clean-workdir --reset-sd-overlay <image.img.xz>
EOF
    exit 0
}

die() { echo "ERROR: $*" >&2; exit 4; }

cleanup() {
    local ec=$?
    set +e
    local umount_bin losetup_bin
    umount_bin=$(resolve_cmd umount 2>/dev/null || true)
    losetup_bin=$(resolve_cmd losetup 2>/dev/null || true)

    if [[ -n "$TAIL_PID" ]]; then
        kill "$TAIL_PID" >/dev/null 2>&1 || true
    fi
    if [[ -n "$QEMU_PID" ]]; then
        kill "$QEMU_PID" >/dev/null 2>&1 || true
    fi

    if [[ -n "$BOOT_MNT" ]] && mountpoint -q "$BOOT_MNT"; then
        if [[ -n "$umount_bin" ]]; then
            sudo "$umount_bin" "$BOOT_MNT" >/dev/null 2>&1 || true
        fi
    fi
    if [[ -n "$BOOT_MNT" ]] && [[ -d "$BOOT_MNT" ]]; then
        rmdir "$BOOT_MNT" >/dev/null 2>&1 || true
    fi
    if [[ -n "$LOOP_DEV" ]]; then
        if [[ -n "$losetup_bin" ]]; then
            sudo "$losetup_bin" -d "$LOOP_DEV" >/dev/null 2>&1 || true
        fi
    fi
    if [[ "$RAW_CREATED" -eq 1 ]] && [[ "${QEMU_RPI_KEEP_RAW:-1}" != "1" ]] && [[ -n "$RAW_IMAGE" ]] && [[ -f "$RAW_IMAGE" ]]; then
        rm -f "$RAW_IMAGE"
    fi
    if [[ -n "$RAW_TMP_IMAGE" ]] && [[ -f "$RAW_TMP_IMAGE" ]]; then
        rm -f "$RAW_TMP_IMAGE"
    fi
    if [[ -n "$QMP_SOCKET" ]] && [[ -S "$QMP_SOCKET" ]]; then
        rm -f "$QMP_SOCKET"
    fi
    exit $ec
}
trap cleanup EXIT

infer_arch_from_name() {
    local name
    name=$(basename "$1" | tr '[:upper:]' '[:lower:]')
    case "$name" in
        *aarch64*) echo "aarch64" ;;
        *armv7l*)  echo "armv7l" ;;
        *armv6l*)  echo "armv6l" ;;
        *)         return 1 ;;
    esac
}

# Try 7z, then 7zz (p7zip-full on newer systems), then 7za
find_7z() {
    local bin
    for bin in 7z 7zz 7za; do
        if command -v "$bin" &>/dev/null; then
            echo "$bin"
            return 0
        fi
    done
    return 1
}

need_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

resolve_cmd() {
    local cmd="$1"
    local resolved
    resolved=$(command -v "$cmd" 2>/dev/null || true)
    if [[ -n "$resolved" ]]; then
        echo "$resolved"
        return 0
    fi
    local fallback
    for fallback in "/usr/sbin/$cmd" "/sbin/$cmd" "/usr/bin/$cmd" "/bin/$cmd"; do
        if [[ -x "$fallback" ]]; then
            echo "$fallback"
            return 0
        fi
    done
    return 1
}

prepare_raw_image() {
    local src="$1"
    if [[ "$src" == *.img ]]; then
        RAW_IMAGE=$(realpath -- "$src")
        return
    fi

    if [[ "$src" != *.img.xz && "$src" != *.img.zst ]]; then
        die "Unsupported image format: $src (expected .img, .img.xz or .img.zst)"
    fi

    local compressor raw_suffix
    if [[ "$src" == *.img.zst ]]; then
        need_cmd zstd
        compressor=zstd
        raw_suffix=.zst
    else
        need_cmd xz
        compressor=xz
        raw_suffix=.xz
    fi
    RAW_IMAGE="${src%$raw_suffix}"

    # A compressed image may have been regenerated while an older raw
    # extraction remains beside it.  Prefer the compressed source when it is
    # newer so tests never boot stale partitions or kernels.
    local refresh_raw=0
    if [[ -f "$RAW_IMAGE" && "$src" -nt "$RAW_IMAGE" ]]; then
        refresh_raw=1
    fi
    if [[ -f "$RAW_IMAGE" && "$refresh_raw" == "0" ]]; then
        echo "Using existing extracted image: $RAW_IMAGE"
    else
        if [[ -f "$RAW_IMAGE" ]]; then
            echo "Refreshing extracted image (compressed source is newer): $RAW_IMAGE"
        else
            echo "Extracting image: $src -> $RAW_IMAGE"
        fi
        RAW_TMP_IMAGE="${RAW_IMAGE}.tmp.$$"
        rm -f "$RAW_TMP_IMAGE"
        if [[ "$compressor" == zstd ]]; then
            zstd -dc -- "$src" > "$RAW_TMP_IMAGE"
        else
            xz -dc -- "$src" > "$RAW_TMP_IMAGE"
        fi
        mv -f "$RAW_TMP_IMAGE" "$RAW_IMAGE"
        RAW_TMP_IMAGE=""
        RAW_CREATED=1
    fi

    # Normalize to absolute path so qcow2 backing file works from any workdir.
    RAW_IMAGE=$(cd "$(dirname "$RAW_IMAGE")" && pwd)/$(basename "$RAW_IMAGE")
}

setup_workdir() {
    IMAGE_DIR=$(cd "$(dirname "$IMAGE")" && pwd)
    local image_key
    image_key=$(basename "$RAW_IMAGE" .img)
    WORKDIR="${QEMU_RPI_WORKDIR:-$IMAGE_DIR/.qemu-rpi/$image_key}"

    if [[ "$CLEAN_WORKDIR" == "1" ]]; then
        local clean_root
        clean_root="$IMAGE_DIR/.qemu-rpi"
        WORKDIR=$(realpath -m -- "$WORKDIR")
        clean_root=$(realpath -m -- "$clean_root")
        case "$WORKDIR" in
            "$clean_root"/*) ;;
            *) die "Refusing to clean workdir outside $clean_root: $WORKDIR" ;;
        esac
        [[ "$WORKDIR" != "$clean_root" ]] || die "Refusing to clean the QEMU workdir root: $WORKDIR"
        echo "Cleaning workdir: $WORKDIR"
        rm -rf -- "$WORKDIR"
    fi

    mkdir -p -- "$WORKDIR"
}

prepare_install_disk() {
    INSTALL_DISK_ARGS=()
    INSTALL_DISK_QMP_ARGS=()

    if [[ -z "$INSTALL_DISK" ]]; then
        return
    fi

    need_cmd qemu-img

    if [[ ! -f "$INSTALL_DISK" ]]; then
        echo "Creating install disk: $INSTALL_DISK ($INSTALL_DISK_SIZE)"
        qemu-img create -f qcow2 "$INSTALL_DISK" "$INSTALL_DISK_SIZE" >/dev/null
    else
        echo "Using existing install disk: $INSTALL_DISK"
    fi

    if [[ "$INSTALL_DISK_MODE" == "immediate" ]]; then
        INSTALL_DISK_ARGS=(
            -drive "if=none,file=$INSTALL_DISK,format=qcow2,id=installdisk"
            -device "usb-storage,drive=installdisk"
        )
        return
    fi

    INSTALL_DISK_QMP_ARGS=(
        -drive "if=none,file=$INSTALL_DISK,format=qcow2,id=installdisk"
    )
}

prepare_boot_assets_rootless() {
    local sevenz
    sevenz=$(find_7z) || die "7z (or 7zz/7za) not found. Install p7zip-full.
  Debian/Ubuntu: sudo apt install p7zip-full
  Void Linux:    sudo xbps-install -S p7zip
  Arch Linux:    sudo pacman -S p7zip"

    local fat_img
    fat_img="$WORKDIR/boot-partition.fat"
    BOOT_SRC_DIR="$WORKDIR/boot"
    mkdir -p "$BOOT_SRC_DIR"

    if [[ ! -f "$fat_img" || "$RAW_IMAGE" -nt "$fat_img" ]]; then
        echo "Extracting boot partition (0.fat) to local workdir..."
        "$sevenz" e -y "$RAW_IMAGE" "0.fat" -o"$WORKDIR" >/dev/null
        mv -f "$WORKDIR/0.fat" "$fat_img"
    fi

    # Preserve paths: Debian images keep DTBs in a kernel-version directory.
    "$sevenz" x -y "$fat_img" -o"$BOOT_SRC_DIR" >/dev/null
}

# Read only our generated, unconditional boot configuration. This is not a
# Raspberry Pi firmware config.txt interpreter (sections/includes are ignored).
generated_boot_asset() {
    local mnt="$1" key="$2" asset resolved first_line
    [[ -f "$mnt/config.txt" ]] || return 0
    IFS= read -r first_line < "$mnt/config.txt"
    [[ "$first_line" == '# Generated by deb-dev-builder;'* ]] || return 0
    if [[ "$key" == initramfs ]]; then
        asset=$(awk '$1 == "initramfs" {print $2; exit}' "$mnt/config.txt")
    else
        asset=$(sed -n "s/^${key}=//p" "$mnt/config.txt" | head -n 1)
    fi
    [[ -n "$asset" ]] || die "Missing $key in generated boot configuration"
    resolved=$(realpath -m -- "$mnt/$asset")
    [[ "$resolved" == "$mnt/"* && -f "$resolved" ]] || die "Invalid $key boot asset: $asset"
    echo "$resolved"
}

pick_kernel() {
    local arch="$1"
    local mnt="$2"

    if [[ -n "${QEMU_RPI_KERNEL:-}" ]]; then
        [[ -f "$QEMU_RPI_KERNEL" ]] || die "QEMU_RPI_KERNEL does not exist: $QEMU_RPI_KERNEL"
        echo "$QEMU_RPI_KERNEL"
        return
    fi

    local configured
    configured=$(generated_boot_asset "$mnt" kernel)
    if [[ -n "$configured" ]]; then echo "$configured"; return; fi

    local candidates=()
    case "$arch" in
        aarch64) candidates=(kernel8.img Image vmlinux vmlinuz) ;;
        armv7l)  candidates=(kernel7l.img kernel7.img zImage vmlinux vmlinuz) ;;
        armv6l)  candidates=(kernel.img zImage vmlinux vmlinuz) ;;
        *) die "Unsupported arch for kernel detection: $arch" ;;
    esac

    local k
    for k in "${candidates[@]}"; do
        if [[ -f "$mnt/$k" ]]; then
            echo "$mnt/$k"
            return
        fi
    done

    k=$(find "$mnt" -maxdepth 2 -type f \( -name 'kernel*.img' -o -name 'Image' -o -name 'zImage' -o -name 'vmlinuz*' -o -name 'vmlinux*' \) | head -n1 || true)
    [[ -n "$k" ]] && { echo "$k"; return; }

    die "Could not detect kernel in boot partition: $mnt"
}

pick_dtb() {
    local arch="$1"
    local machine="$2"
    local mnt="$3"

    if [[ -n "${QEMU_RPI_DTB:-}" ]]; then
        [[ -f "$QEMU_RPI_DTB" ]] || die "QEMU_RPI_DTB does not exist: $QEMU_RPI_DTB"
        echo "$QEMU_RPI_DTB"
        return
    fi

    local configured
    configured=$(generated_boot_asset "$mnt" device_tree)
    if [[ -n "$configured" ]]; then
        case "$machine:$(basename "$configured")" in
            raspi4b:bcm2711-rpi-4-b.dtb|raspi3b:bcm2837-rpi-3-b.dtb) ;;
            *) die "Generated image DTB does not match QEMU machine $machine" ;;
        esac
        echo "$configured"
        return
    fi

    local preferred=""
    case "$machine" in
        raspi4b)  preferred="bcm2711-rpi-4-b.dtb" ;;
        raspi3b)  preferred="bcm2837-rpi-3-b.dtb" ;;
        raspi3ap) preferred="bcm2837-rpi-3-a-plus.dtb" ;;
        raspi2b)  preferred="bcm2709-rpi-2-b.dtb" ;;
        raspi1ap) preferred="bcm2708-rpi-a-plus.dtb" ;;
    esac

    if [[ -n "$preferred" ]] && [[ -f "$mnt/$preferred" ]]; then
        echo "$mnt/$preferred"
        return
    fi

    local machine_candidates=()
    case "${MACHINE:-}" in
        raspi3b|raspi3ap)
            machine_candidates=(
                bcm2837-rpi-3-b.dtb
                bcm2710-rpi-3-b.dtb
                bcm2837-rpi-3-b-plus.dtb
                bcm2710-rpi-3-b-plus.dtb
            )
            ;;
        raspi4b)
            machine_candidates=(
                bcm2711-rpi-4-b.dtb
            )
            ;;
        raspi2b)
            machine_candidates=(
                bcm2836-rpi-2-b.dtb
                bcm2709-rpi-2-b.dtb
            )
            ;;
    esac

    for cand in "${machine_candidates[@]}"; do
        if [[ -f "$mnt/$cand" ]]; then
            echo "$mnt/$cand"
            return
        fi
    done

    local arch_candidates=()
    case "$arch" in
        armv6l)
            arch_candidates=(
                bcm2708-rpi-a-plus.dtb
                bcm2708-rpi-b.dtb
                bcm2708-rpi-b-plus.dtb
                bcm2835-rpi-a-plus.dtb
                bcm2835-rpi-b.dtb
                bcm2835-rpi-b-plus.dtb
                bcm2835-rpi-zero.dtb
                bcm2835-rpi-zero-w.dtb
            )
            ;;
        armv7l)
            arch_candidates=(
                bcm2709-rpi-2-b.dtb
                bcm2710-rpi-3-b.dtb
                bcm2710-rpi-3-b-plus.dtb
                bcm2836-rpi-2-b.dtb
                bcm2837-rpi-3-b.dtb
                bcm2837-rpi-3-b-plus.dtb
                bcm2837-rpi-cm3-io3.dtb
            )
            ;;
        aarch64)
            arch_candidates=(
                bcm2711-rpi-4-b.dtb
                bcm2712-rpi-5-b.dtb
                bcm2710-rpi-3-b.dtb
                bcm2710-rpi-3-b-plus.dtb
                bcm2837-rpi-3-b.dtb
                bcm2837-rpi-3-b-plus.dtb
            )
            ;;
    esac

    local cand
    for cand in "${arch_candidates[@]}"; do
        if [[ -f "$mnt/$cand" ]]; then
            echo "$mnt/$cand"
            return
        fi
    done

    local dtb
    dtb=$(find "$mnt" -maxdepth 1 -type f -name 'bcm*.dtb' | head -n1 || true)
    [[ -n "$dtb" ]] && { echo "$dtb"; return; }

    dtb=$(find "$mnt" -maxdepth 3 -type f -name '*.dtb' | head -n1 || true)
    [[ -n "$dtb" ]] && { echo "$dtb"; return; }

    die "Could not detect DTB in boot partition: $mnt"
}

build_cmdline() {
    local mnt="$1"
    local root_part_index="${QEMU_RPI_ROOT_PART:-2}"
    local root_token=""

    local base="rw rootwait fsck.repair=yes"
    if [[ -f "$mnt/cmdline.txt" ]]; then
        local raw_cmdline
        raw_cmdline=$(tr '\n' ' ' < "$mnt/cmdline.txt" | sed -E 's/[[:space:]]+/ /g' | sed -E 's/^ //; s/ $//')
        if [[ "$raw_cmdline" =~ (root=[^[:space:]]+) ]]; then
            root_token="${BASH_REMATCH[1]}"
        fi
        base="$raw_cmdline"
    fi

    if [[ "$MACHINE" == virt ]]; then
        [[ "$root_token" == root=UUID=* || "$root_token" == root=PARTUUID=* || "$root_token" == root=LABEL=* ]] ||
            die "The virt test requires a filesystem label or UUID in cmdline.txt"
        base=$(sed -E 's/(^| )console=[^ ]+//g' <<< "$base")
        local console="console=ttyAMA0,115200"
        if [[ "$HEADLESS_MODE" == 0 ]]; then
            console="console=tty1 $console"
        fi
        echo "$base $console ${QEMU_RPI_APPEND:-}"
        return
    fi

    local sd_device="mmcblk1"
    case "$MACHINE" in
        raspi0|raspi1ap|raspi2b) sd_device="mmcblk0" ;;
    esac
    if [[ -z "$root_token" ]]; then
        root_token="root=/dev/${sd_device}p${root_part_index}"
    elif [[ "$root_token" == root=LABEL=* || "$root_token" == root=UUID=* ]] &&
         [[ -z "${INITRD_PATH:-}" ]]; then
        # Older images without a builder-specified initramfs may need a
        # device path. Builder images resolve their configured UUID in initramfs.
        root_token="root=/dev/${sd_device}p${root_part_index}"
    fi

    base=$(echo "$base" | sed -E 's/(^| )root=[^ ]+//g; s/(^| )rootfstype=[^ ]+//g; s/(^| )console=[^ ]+//g; s/[[:space:]]+/ /g; s/^ //; s/ $//')

    local extra="${QEMU_RPI_APPEND:-}"
    # Keep tty1 available, but place serial as the last console so it becomes
    # the primary sink for smoke/headless boot markers.
    local early_console="earlycon=pl011,0x3f201000,115200"
    local serial_consoles="console=ttyS0,115200 console=ttyAMA0,115200"
    case "${MACHINE:-}" in
        raspi0|raspi1ap) early_console="earlycon=pl011,mmio32,0x20201000,115200" ;;
        raspi4b)
            early_console="earlycon=pl011,mmio32,0xfe201000,115200"
            serial_consoles="console=ttyAMA0,115200"
            ;;
    esac
    echo "$root_token rootfstype=ext4 $early_console $base console=tty1 $serial_consoles $extra" | sed -E 's/[[:space:]]+/ /g; s/^ //; s/ $//'
}

choose_qemu_binary() {
    case "$MACHINE" in
        raspi3b|raspi3ap|raspi4b) echo "qemu-system-aarch64" ;;
        raspi0|raspi1ap|raspi2b)  echo "qemu-system-arm" ;;
        *)
            case "$ARCH" in
                aarch64)       echo "qemu-system-aarch64" ;;
                armv7l|armv6l) echo "qemu-system-arm" ;;
                *) die "Unsupported arch: $ARCH" ;;
            esac
            ;;
    esac
}

set_defaults_for_arch() {
    case "$ARCH" in
        aarch64)
            MACHINE_DEFAULT="raspi4b"
            CPU_DEFAULT="cortex-a72"
            RAM_DEFAULT="2G"
            SMP_DEFAULT="4"
            ;;
        armv7l)
            MACHINE_DEFAULT="raspi2b"
            CPU_DEFAULT="cortex-a7"
            RAM_DEFAULT="1G"
            SMP_DEFAULT="4"
            ;;
        armv6l)
            MACHINE_DEFAULT="raspi1ap"
            CPU_DEFAULT="arm1176"
            RAM_DEFAULT="512M"
            SMP_DEFAULT="1"
            ;;
    esac

    MACHINE="${QEMU_RPI_MACHINE:-$MACHINE_DEFAULT}"
    CPU="${QEMU_RPI_CPU:-$CPU_DEFAULT}"
    RAM="${QEMU_RPI_RAM:-$RAM_DEFAULT}"
    SMP="${QEMU_RPI_SMP:-$SMP_DEFAULT}"

    case "$MACHINE" in
        raspi2b|raspi3b)
            if [[ "$RAM" != "1G" ]]; then
                echo "WARNING: $MACHINE requires 1G RAM in QEMU. Overriding RAM '$RAM' -> '1G'." >&2
                RAM="1G"
            fi
            ;;
        raspi4b)
            if [[ "$RAM" != "2G" ]]; then
                echo "WARNING: raspi4b requires 2G RAM in QEMU. Overriding RAM '$RAM' -> '2G'." >&2
                RAM="2G"
            fi
            ;;
    esac
}

auto_tune_machine_from_boot() {
    if [[ -n "${QEMU_RPI_MACHINE:-}" ]]; then
        return
    fi

    if [[ "$ARCH" == "armv7l" ]]; then
        if [[ -f "$BOOT_SRC_DIR/kernel7l.img" ]] && [[ -f "$BOOT_SRC_DIR/bcm2711-rpi-4-b.dtb" ]]; then
            MACHINE="raspi4b"
            CPU="cortex-a72"
            RAM="2G"
            SMP="4"
            echo "INFO: Detected kernel7l + bcm2711 DTB, using raspi4b profile (2G RAM)." >&2
        fi
    fi

    case "$MACHINE" in
        raspi2b|raspi3b) RAM="1G" ;;
        raspi4b)         RAM="2G" ;;
    esac

    if [[ "$MACHINE" == "raspi3b" ]] && [[ "$RAM" != "1G" ]]; then
        echo "WARNING: raspi3b requires 1G RAM in QEMU. Overriding RAM '$RAM' -> '1G'." >&2
        RAM="1G"
    fi
}

build_qemu_args() {
    QEMU_ARGS=(
        -M "$MACHINE"
        -cpu "$CPU"
        -m "$RAM"
        -smp "$SMP"
        -kernel "$KERNEL_PATH"
        -append "$APPEND_LINE"
    )
    if [[ "$MACHINE" == virt ]]; then
        QEMU_ARGS+=(-drive "file=$SD_DRIVE_IMAGE,format=$SD_DRIVE_FORMAT,if=virtio")
        if [[ "$HEADLESS_MODE" == 0 ]]; then
            QEMU_ARGS+=(-device virtio-gpu-pci -device qemu-xhci -device usb-kbd -device usb-tablet)
        fi
    else
        QEMU_ARGS+=(-dtb "$DTB_PATH" -drive "file=$SD_DRIVE_IMAGE,format=$SD_DRIVE_FORMAT,if=sd")
    fi
    if [[ -n "${INITRD_PATH:-}" ]]; then QEMU_ARGS+=(-initrd "$INITRD_PATH"); fi
}

build_perf_args() {
    QEMU_PERF_ARGS=(
        -accel tcg,thread=single
    )
}

prepare_sd_drive() {
    if [[ -n "${QEMU_RPI_SD_DRIVE:-}" ]]; then
        SD_DRIVE_IMAGE="$QEMU_RPI_SD_DRIVE"
        SD_DRIVE_FORMAT="${QEMU_RPI_SD_DRIVE_FORMAT:-raw}"
        [[ -f "$SD_DRIVE_IMAGE" ]] || die "QEMU_RPI_SD_DRIVE not found: $SD_DRIVE_IMAGE"
        return
    fi

    need_cmd qemu-img
    local bytes gib_ceil target_gib
    bytes=$(stat -c '%s' "$RAW_IMAGE")
    gib_ceil=$(( (bytes + 1073741824 - 1) / 1073741824 ))
    target_gib=1
    while (( target_gib < gib_ceil )); do
        target_gib=$(( target_gib * 2 ))
    done

    local raw_base overlay
    raw_base=$(basename "$RAW_IMAGE")
    overlay="$WORKDIR/${raw_base}.sd-overlay-${target_gib}G.qcow2"
    if [[ "$MACHINE" == virt ]]; then
        overlay="$WORKDIR/${raw_base}.virt-overlay-${target_gib}G.qcow2"
    fi

    if [[ "$RESET_SD_OVERLAY" == "1" ]] && [[ -f "$overlay" ]]; then
        echo "Resetting SD overlay: $overlay"
        rm -f "$overlay"
    fi

    if [[ ! -f "$overlay" ]]; then
        echo "Creating SD overlay: $overlay (virtual size ${target_gib}G)"
        qemu-img create -f qcow2 -F raw -b "$RAW_IMAGE" "$overlay" "${target_gib}G" >/dev/null
    else
        echo "Using existing SD overlay: $overlay"
    fi

    SD_DRIVE_IMAGE="$overlay"
    SD_DRIVE_FORMAT="qcow2"
}

# Require userspace progress; an early kernel message alone is insufficient.
BOOT_MARKERS="(login:|Reached target .*Multi-User|getty\\[|runit.*stage 2|Starting .*Login Service)"

run_smoke_test() {
    need_cmd timeout

    echo "Running smoke test (timeout: ${SMOKE_TIMEOUT}s)"
    echo "Smoke log: $SMOKE_LOG"

    set +e
    timeout "${SMOKE_TIMEOUT}s" "$QEMU_BIN" \
        "${QEMU_ARGS[@]}" \
        "${INSTALL_DISK_ARGS[@]}" \
        "${QEMU_PERF_ARGS[@]}" \
        -serial stdio \
        -monitor none \
        -display none \
        -no-reboot \
        "${EXTRA_ARGS[@]}" \
        2>&1 | tee "$SMOKE_LOG"
    local qemu_rc=${PIPESTATUS[0]}
    set -e

    if grep -Eiq "$BOOT_MARKERS" "$SMOKE_LOG"; then
        echo "SMOKE RESULT: PASS (boot markers detected)"
        return 0
    fi

    if [[ "$qemu_rc" -eq 124 ]]; then
        echo "SMOKE RESULT: FAIL (timeout after ${SMOKE_TIMEOUT}s; no known boot markers found)" >&2
        return 2
    fi

    if [[ ! -s "$SMOKE_LOG" ]]; then
        echo "SMOKE RESULT: INCONCLUSIVE (QEMU exited without serial output; this profile may be silent)" >&2
        return 5
    fi

    echo "SMOKE RESULT: FAIL (QEMU exited with code $qemu_rc; no known boot markers found)" >&2
    return 3
}

print_drive_lock_hint() {
    local log_file="$1"
    if grep -q 'Failed to get "write" lock' "$log_file" 2>/dev/null; then
        echo "ERROR: SD overlay is locked by another process." >&2
        echo "Hint: close other QEMU processes using this overlay and retry." >&2
        echo "Hint: if lock persists, run with --reset-sd-overlay to recreate overlay." >&2
    fi
}

qmp_send() {
    local sock_path="$1"
    local qmp_cmd="$2"

    python3 - "$sock_path" "$qmp_cmd" <<'PY'
import json
import socket
import sys
import time

sock_path = sys.argv[1]
qmp_cmd = sys.argv[2]

s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
deadline = time.time() + 10.0
while True:
    try:
        s.connect(sock_path)
        break
    except (FileNotFoundError, ConnectionRefusedError, OSError):
        if time.time() >= deadline:
            raise SystemExit(1)
        time.sleep(0.1)

f = s.makefile('rwb', buffering=0)
greeting = f.readline()
if not greeting:
    raise SystemExit(1)

f.write(b'{"execute":"qmp_capabilities"}\r\n')
f.readline()
f.write((qmp_cmd + "\r\n").encode('utf-8'))
time.sleep(0.2)
try:
    while True:
        line = f.readline()
        if not line:
            break
except Exception:
    pass
PY
}

hotplug_install_disk() {
    [[ -n "$QMP_SOCKET" ]] || return 1
    [[ -f "$QMP_SOCKET" ]] || return 1
    [[ "$INSTALL_DISK_HOTPLUGGED" -eq 0 ]] || return 0

    echo "Hotplugging install disk after boot..."
    INSTALL_DISK_HOTPLUGGED=1
    if ! qmp_send "$QMP_SOCKET" '{"execute":"device_add","arguments":{"driver":"sd-card","drive":"installdisk","id":"installdisk-sd"}}'; then
        echo "WARNING: could not hotplug install disk via QMP." >&2
        echo "WARNING: use --install-disk-mode immediate if you need the disk from power-on." >&2
        return 1
    fi
}

run_headless_monitored() {
    local serial_log="$WORKDIR/headless-serial.log"
    local qmp_log="$WORKDIR/headless-qmp.log"
    local deadline
    local hotplug_at
    local qemu_rc=0

    : > "$serial_log"
    : > "$qmp_log"
    QMP_SOCKET="$WORKDIR/qmp.sock"
    rm -f "$QMP_SOCKET"

    echo "Launching headless QEMU (serial on stdio)..."
    "$QEMU_BIN" \
        "${QEMU_ARGS[@]}" \
        "${INSTALL_DISK_QMP_ARGS[@]}" \
        "${QEMU_PERF_ARGS[@]}" \
        -qmp "unix:$QMP_SOCKET,server=on,wait=off" \
        -serial "file:$serial_log" \
        -display none \
        "${EXTRA_ARGS[@]}" \
        >"$qmp_log" 2>&1 &
    QEMU_PID=$!

    tail -n0 -F "$serial_log" &
    TAIL_PID=$!
    deadline=$((SECONDS + 180))
    hotplug_at=$((SECONDS + 12))

    while kill -0 "$QEMU_PID" >/dev/null 2>&1; do
        if [[ -n "$INSTALL_DISK" ]] && [[ "$INSTALL_DISK_MODE" == "hotplug" ]] && [[ "$INSTALL_DISK_HOTPLUGGED" -eq 0 ]]; then
            if grep -Eiq "$BOOT_MARKERS" "$serial_log"; then
                INSTALL_DISK_HOTPLUG_ATTEMPTED=1
                hotplug_install_disk || true
            elif (( SECONDS >= hotplug_at )) && [[ "$INSTALL_DISK_HOTPLUG_ATTEMPTED" -eq 0 ]]; then
                INSTALL_DISK_HOTPLUG_ATTEMPTED=1
                echo "Hotplug delay reached; attaching install disk now." >&2
                hotplug_install_disk || true
            fi
        fi

        if [[ -n "$INSTALL_DISK" ]] && [[ "$INSTALL_DISK_MODE" == "hotplug" ]] && (( SECONDS >= deadline )); then
            deadline=$((SECONDS + 180))
        fi

        sleep 1
    done

    wait "$QEMU_PID" || qemu_rc=$?
    if [[ -n "$TAIL_PID" ]]; then
        kill "$TAIL_PID" >/dev/null 2>&1 || true
        wait "$TAIL_PID" >/dev/null 2>&1 || true
    fi

    if [[ "$qemu_rc" -ne 0 ]]; then
        print_drive_lock_hint "$qmp_log"
    fi

    return "$qemu_rc"
}

run_headless() {
    if [[ -n "$INSTALL_DISK" ]] && [[ "$INSTALL_DISK_MODE" == "hotplug" ]]; then
        run_headless_monitored
        return $?
    fi

    local stderr_log="$WORKDIR/headless-stderr.log"

    : > "$stderr_log"
    echo "Launching headless QEMU (serial on stdio)..."
    set +e
    "$QEMU_BIN" \
        "${QEMU_ARGS[@]}" \
        "${INSTALL_DISK_ARGS[@]}" \
        "${QEMU_PERF_ARGS[@]}" \
        -serial stdio \
        -monitor none \
        -display none \
        "${EXTRA_ARGS[@]}" \
        2> >(tee "$stderr_log" >&2)
    local rc=$?
    set -e

    if [[ "$rc" -ne 0 ]]; then
        print_drive_lock_hint "$stderr_log"
    fi

    return "$rc"
}

run_gui_with_optional_fallback() {
    if [[ "$MACHINE" != virt ]]; then
        echo "INFO: Pi emulation can show a black screen if the guest cannot initialize the framebuffer." >&2
    fi

    if [[ "$GUI_FALLBACK_MODE" != "1" ]]; then
        echo "Launching QEMU with graphical window..."
        "$QEMU_BIN" \
            "${QEMU_ARGS[@]}" \
            "${INSTALL_DISK_ARGS[@]}" \
            "${QEMU_PERF_ARGS[@]}" \
            -serial stdio \
            -display gtk,show-cursor=on \
            "${EXTRA_ARGS[@]}"
        return
    fi

    local serial_log="$WORKDIR/gui-serial.log"
    local stderr_log="$WORKDIR/gui-stderr.log"
    local deadline
    local qemu_pid
    local gui_rc=0

    : > "$serial_log"
    : > "$stderr_log"

    echo "Launching QEMU with graphical window (auto-fallback timeout: ${GUI_FALLBACK_TIMEOUT}s)..."
    "$QEMU_BIN" \
        "${QEMU_ARGS[@]}" \
        "${INSTALL_DISK_ARGS[@]}" \
        "${QEMU_PERF_ARGS[@]}" \
        -serial "file:$serial_log" \
        -display gtk,show-cursor=on \
        "${EXTRA_ARGS[@]}" \
        2>"$stderr_log" &
    qemu_pid=$!
    deadline=$((SECONDS + GUI_FALLBACK_TIMEOUT))

    while kill -0 "$qemu_pid" >/dev/null 2>&1; do
        if grep -Eiq "$BOOT_MARKERS" "$serial_log"; then
            echo "GUI boot markers detected; keeping GUI session running."
            wait "$qemu_pid"
            return $?
        fi

        if (( SECONDS >= deadline )); then
            echo "No boot markers detected in GUI mode after ${GUI_FALLBACK_TIMEOUT}s. Falling back to headless..." >&2
            kill "$qemu_pid" >/dev/null 2>&1 || true
            wait "$qemu_pid" >/dev/null 2>&1 || true
            run_headless
            return $?
        fi

        sleep 1
    done

    wait "$qemu_pid" || gui_rc=$?
    if [[ "$gui_rc" -ne 0 ]]; then
        echo "GUI session exited with code $gui_rc before boot markers; retrying in headless mode..." >&2
        if [[ -s "$stderr_log" ]]; then
            sed -n '1,40p' "$stderr_log" >&2
            print_drive_lock_hint "$stderr_log"
        fi
        run_headless
        return $?
    fi

    return 0
}

# ── Argument parsing ──────────────────────────────────────────────────────────
while [[ "$#" -gt 0 ]]; do
    case "$1" in
        -h|--help)
            usage
            ;;
        --print-cheatsheet)
            print_cheatsheet
            ;;
        --smoke)
            SMOKE_MODE=1
            shift
            ;;
        --fast)
            FAST_MODE=1
            shift
            ;;
        --smp)
            [[ "$#" -ge 2 ]] || die "Missing value for --smp"
            QEMU_RPI_SMP="$2"
            shift 2
            ;;
        --ram)
            [[ "$#" -ge 2 ]] || die "Missing value for --ram"
            QEMU_RPI_RAM="$2"
            shift 2
            ;;
        --machine)
            [[ "$#" -ge 2 ]] || die "Missing value for --machine"
            QEMU_RPI_MACHINE="$2"
            shift 2
            ;;
        --cpu)
            [[ "$#" -ge 2 ]] || die "Missing value for --cpu"
            QEMU_RPI_CPU="$2"
            shift 2
            ;;
        --headless)
            HEADLESS_MODE=1
            shift
            ;;
        --gui)
            HEADLESS_MODE=0
            GUI_FALLBACK_MODE=0
            shift
            ;;
        --gui-fallback)
            GUI_FALLBACK_MODE=1
            shift
            ;;
        --no-gui-fallback)
            GUI_FALLBACK_MODE=0
            shift
            ;;
        --gui-fallback-timeout)
            [[ "$#" -ge 2 ]] || die "Missing value for --gui-fallback-timeout"
            GUI_FALLBACK_TIMEOUT="$2"
            [[ "$GUI_FALLBACK_TIMEOUT" =~ ^[0-9]+$ ]] || die "--gui-fallback-timeout must be an integer (seconds)"
            shift 2
            ;;
        --clean-workdir)
            CLEAN_WORKDIR=1
            shift
            ;;
        --reset-sd-overlay)
            RESET_SD_OVERLAY=1
            shift
            ;;
        --install-disk)
            [[ "$#" -ge 2 ]] || die "Missing value for --install-disk"
            INSTALL_DISK="$2"
            shift 2
            ;;
        --install-disk-size)
            [[ "$#" -ge 2 ]] || die "Missing value for --install-disk-size"
            INSTALL_DISK_SIZE="$2"
            shift 2
            ;;
        --install-disk-mode)
            [[ "$#" -ge 2 ]] || die "Missing value for --install-disk-mode"
            INSTALL_DISK_MODE="$2"
            case "$INSTALL_DISK_MODE" in
                hotplug|immediate) ;;
                *) die "--install-disk-mode must be 'hotplug' or 'immediate'" ;;
            esac
            shift 2
            ;;
        --smoke-timeout)
            [[ "$#" -ge 2 ]] || die "Missing value for --smoke-timeout"
            SMOKE_TIMEOUT="$2"
            shift 2
            ;;
        --smoke-log)
            [[ "$#" -ge 2 ]] || die "Missing value for --smoke-log"
            SMOKE_LOG="$2"
            shift 2
            ;;
        --)
            shift
            break
            ;;
        -*)
            die "Unknown option: $1"
            ;;
        *)
            break
            ;;
    esac
done

if [[ "$#" -lt 1 ]]; then
    usage
fi

if [[ "$#" -ge 2 ]] && [[ "$1" =~ ^(aarch64|armv7l|armv6l|rpi-aarch64|rpi-armv7l|rpi-armv6l)$ ]]; then
    ARCH="$1"
    IMAGE="$2"
    shift 2
else
    IMAGE="$1"
    ARCH=$(infer_arch_from_name "$IMAGE") || die "Could not infer arch from image name. Provide explicit arch."
    shift 1
fi

case "$ARCH" in
    rpi-aarch64) ARCH=aarch64 ;;
    rpi-armv7l)  ARCH=armv7l ;;
    rpi-armv6l)  ARCH=armv6l ;;
esac

[[ -f "$IMAGE" ]] || die "Image not found: $IMAGE"
EXTRA_ARGS=("$@")

set_defaults_for_arch

prepare_raw_image "$IMAGE"
setup_workdir
prepare_boot_assets_rootless
auto_tune_machine_from_boot

QEMU_BIN=$(choose_qemu_binary)
need_cmd "$QEMU_BIN"

KERNEL_PATH=$(pick_kernel "$ARCH" "$BOOT_SRC_DIR")
INITRD_PATH=$(generated_boot_asset "$BOOT_SRC_DIR" initramfs)
if [[ "$MACHINE" == virt ]]; then
    [[ "$ARCH" == aarch64 && -n "$INITRD_PATH" ]] ||
        die "The virt test requires a builder-generated ARM64 image with initramfs"
    [[ -z "$INSTALL_DISK" ]] || die "The virt test does not support an extra install disk"
    HEADLESS_MODE="${HEADLESS_MODE:-1}"
    DTB_PATH=
else
    HEADLESS_MODE="${HEADLESS_MODE:-0}"
    DTB_PATH=$(pick_dtb "$ARCH" "$MACHINE" "$BOOT_SRC_DIR")
fi
# ARM64 Debian vmlinuz may be gzip compressed; QEMU needs an Image payload.
if [[ "$ARCH" == aarch64 && "$(od -An -tx1 -N2 "$KERNEL_PATH" | tr -d ' \n')" == 1f8b ]]; then
    gzip -dc -- "$KERNEL_PATH" > "$WORKDIR/kernel.Image"
    KERNEL_PATH="$WORKDIR/kernel.Image"
fi
APPEND_LINE=$(build_cmdline "$BOOT_SRC_DIR")
prepare_sd_drive
prepare_install_disk
build_perf_args

echo "Image:    $RAW_IMAGE"
echo "Arch:     $ARCH"
echo "Machine:  $MACHINE"
echo "CPU:      $CPU"
echo "RAM/SMP:  $RAM / $SMP"
echo "Kernel:   $KERNEL_PATH"
echo "DTB:      ${DTB_PATH:-generated by QEMU}"
echo "Initramfs: ${INITRD_PATH:-none}"
echo "Direct kernel boot: Raspberry Pi firmware is bypassed."
echo "Cmdline:  $APPEND_LINE"
echo "SD drive: $SD_DRIVE_IMAGE ($SD_DRIVE_FORMAT)"
if [[ -n "$INSTALL_DISK" ]]; then
    echo "Install disk: $INSTALL_DISK ($INSTALL_DISK_SIZE)"
    echo "Install disk mode: $INSTALL_DISK_MODE"
fi
echo "Fast mode: $FAST_MODE"
echo "Headless:  $HEADLESS_MODE"
echo "GUI fallback: $GUI_FALLBACK_MODE (${GUI_FALLBACK_TIMEOUT}s)"
echo "Workdir:  $WORKDIR"

build_qemu_args

echo
if [[ "$SMOKE_MODE" -eq 1 ]]; then
    run_smoke_test
    exit $?
elif [[ "$HEADLESS_MODE" == "1" ]]; then
    run_headless
else
    run_gui_with_optional_fallback
fi
