#!/usr/bin/env bash
# Run a generic ARM64 UEFI installation with persistent disk and firmware state.
set -euo pipefail
umask 077

usage() {
    cat <<'EOF'
Usage: ./tools/qemu/run_qemu_aarch64.sh --state-dir DIRECTORY [options]

  --iso FILE       Attach an installation ISO; omit to boot the installed disk
  --image FILE     Import a preinstalled raw IMG into a new state directory
  --state-dir DIR  Writable persistent VM directory, preferably under your home
  --ram SIZE       Guest RAM (default: 4G)
  --smp COUNT      Guest CPUs (default: 4)
  --disk-size SIZE Initial qcow2 disk size (default: 32G; existing disks are kept)
  --display TYPE  QEMU display backend (default: gtk; use none for headless)
  --audio DRIVER  Audio backend: pa (default), pipewire, alsa, or none
  --no-kvm        Force software emulation, including on ARM64 hosts
  --dry-run       Print the command without creating files or launching QEMU
  --help          Show this help

Requires qemu-system-aarch64, qemu-img and a matching AAVMF firmware pair.
QEMU_AARCH64_CODE and QEMU_AARCH64_VARS can override both firmware paths.
On x86 hosts this uses TCG software emulation. Run without sudo.
EOF
}
fail() { echo "Error: $*" >&2; exit 1; }
iso= image= state= ram=4G smp=4 disk_size=32G display=gtk audio=pa dry_run=false no_kvm=false
while (($#)); do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --dry-run) dry_run=true; shift ;;
        --no-kvm) no_kvm=true; shift ;;
        --iso|--image|--state-dir|--ram|--smp|--disk-size|--display|--audio)
            (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || fail "Missing value for $1"
            case "$1" in
                --iso) iso=$2 ;; --image) image=$2 ;; --state-dir) state=$2 ;; --ram) ram=$2 ;;
                --smp) smp=$2 ;; --disk-size) disk_size=$2 ;; --display) display=$2 ;;
                --audio) audio=$2 ;;
            esac
            shift 2 ;;
        *) fail "Unknown option: $1" ;;
    esac
done
[[ -n "$state" ]] || fail "Specify --state-dir to keep disk and UEFI variables together"
[[ -z "$iso" || -z "$image" ]] || fail "Use either --iso or --image"
[[ "$smp" =~ ^[1-9][0-9]*$ ]] || fail "--smp must be a positive integer"
case "$audio" in pa|pipewire|alsa|none) ;; *) fail "Unsupported audio backend: $audio" ;; esac
state=$(realpath -m -- "$state")
[[ -z "$iso" ]] || { [[ -f "$iso" ]] || fail "ISO not found: $iso"; iso=$(realpath -- "$iso"); }
[[ -z "$image" ]] || { [[ -f "$image" ]] || fail "Raw disk image not found: $image"; image=$(realpath -- "$image"); }
command -v qemu-system-aarch64 >/dev/null || fail "Install qemu-system-arm"
command -v qemu-img >/dev/null || fail "Install qemu-utils"
code=${QEMU_AARCH64_CODE:-/usr/share/AAVMF/AAVMF_CODE.fd}
vars=${QEMU_AARCH64_VARS:-/usr/share/AAVMF/AAVMF_VARS.fd}
[[ -f "$code" && -f "$vars" ]] || fail "AAVMF firmware not found; install qemu-efi-aarch64 or set both firmware overrides"
disk="$state/disk.qcow2"
nvram="$state/AAVMF_VARS.fd"
[[ -n "$iso" || -n "$image" || -f "$disk" ]] || fail "No installed disk; supply --iso or --image for the first run"
[[ -z "$image" || ! -e "$disk" ]] || fail "State already contains a disk; omit --image to resume or choose a new --state-dir"
# QEMU's drive option parser treats commas as separators, even inside paths.
for path in "$state" "$iso" "$image" "$code" "$vars"; do
    [[ "$path" != *,* && "$path" != *$'\n'* ]] || fail "VM and firmware paths must not contain commas or newlines"
done
accel=( -accel tcg,thread=multi -cpu max )
if [[ "$no_kvm" = false && "$(uname -m)" = aarch64 && -r /dev/kvm && -w /dev/kvm ]]; then
    accel=( -accel kvm -cpu host )
fi
args=( -name deb-dev-aarch64 -machine virt "${accel[@]}" -m "$ram" -smp "$smp"
    -display "$display" -serial mon:stdio
    -drive "if=pflash,format=raw,readonly=on,file=$code"
    -drive "if=pflash,format=raw,file=$nvram"
    -device virtio-gpu-pci -device qemu-xhci -device usb-kbd -device usb-tablet
    -netdev user,id=net0 -device virtio-net-pci,netdev=net0
    -drive "if=none,id=osdisk,format=qcow2,file=$disk"
    -device virtio-blk-pci,drive=osdisk,bootindex=2 )
if [[ "$audio" != none ]]; then
    # Output-only HDA exposes a playback device without a host microphone.
    args+=( -audiodev "$audio,id=audio0" -device intel-hda
        -device hda-output,audiodev=audio0 )
fi
if [[ -n "$iso" ]]; then
    args+=( -device virtio-scsi-pci,id=scsi0
        -drive "if=none,id=cdrom,media=cdrom,readonly=on,format=raw,file=$iso"
        -device scsi-cd,bus=scsi0.0,drive=cdrom,bootindex=1 )
fi
if [[ "$dry_run" = true ]]; then
    printf '%q ' qemu-system-aarch64 "${args[@]}"
    printf '\n'
    exit 0
fi
if ! mkdir -p -- "$state"; then
    fail "Cannot create VM state directory: $state. Use --state-dir under your home directory; run QEMU without sudo."
fi
[[ -w "$state" ]] || fail "VM state directory is not writable: $state. Choose a directory owned by your user."
# Hold this lock across exec; concurrent VMs must not share writable NVRAM.
exec 9>"$state/.lock"
flock -n 9 || fail "This VM state directory is already in use"
if [[ ! -e "$disk" ]]; then
    if [[ -n "$image" ]]; then
        pending=$(mktemp -- "$state/.import-XXXXXXXX.qcow2")
        trap 'rm -f -- "$pending"' EXIT
        qemu-img convert -f raw -O qcow2 "$image" "$pending"
        mv -- "$pending" "$disk"
        trap - EXIT
    else
        qemu-img create -f qcow2 "$disk" "$disk_size"
    fi
elif [[ -n "$image" ]]; then
    fail "State already contains a disk; refusing to overwrite it"
fi
if [[ ! -e "$nvram" ]]; then
    cp -- "$vars" "$nvram"
fi
echo "VM state: $state"
echo "Close QEMU before booting the installed disk with the same --state-dir."
exec qemu-system-aarch64 "${args[@]}"
