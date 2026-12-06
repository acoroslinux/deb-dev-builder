#!/usr/bin/env bash
# Adapted from /iso-builder/bin/test-arm-qemu.sh for persistent isolated VM state.
set -euo pipefail

runner="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/run_qemu_aarch64.sh"
image= state=
options=()
while (($#)); do
    case "$1" in
        --help|-h)
            cat <<'EOF'
Usage: tools/qemu/test-arm-qemu.sh [options] IMAGE.img|IMAGE.raw|IMAGE.iso

  --state-dir DIR   Persistent private VM disk and firmware directory
  --headless        Serial terminal without a graphical window
  --gui             Graphical QEMU window (default)
  --ram SIZE        Guest RAM (default 4G)
  --smp COUNT       Guest CPUs (default 4)
  --audio DRIVER    pa, pipewire, alsa or none
  --no-kvm          Force software emulation
  --dry-run         Print the command without importing a disk or starting QEMU

Raw images are imported once as a separate QCOW2 disk. The source is preserved.
An existing state directory resumes its VM disk; choose a new directory to
test a different image. For an ISO, the VM disk is created by the main runner.
EOF
            exit 0 ;;
        --state-dir|--ram|--smp|--audio)
            (($# >= 2)) && [[ -n "$2" && "$2" != --* ]] || { echo "Missing value for $1" >&2; exit 1; }
            if [[ "$1" == --state-dir ]]; then state=$2; else options+=("$1" "$2"); fi
            shift 2 ;;
        --headless) options+=(--display none); shift ;;
        --gui) options+=(--display gtk); shift ;;
        --no-kvm|--dry-run) options+=("$1"); shift ;;
        -*) echo "Unsupported option: $1" >&2; exit 1 ;;
        *) [[ -z "$image" ]] || { echo "Specify one image" >&2; exit 1; }; image=$1; shift ;;
    esac
done
[[ -n "$image" && -f "$image" ]] || { echo "Specify an existing disk image or ISO" >&2; exit 1; }
if [[ -z "$state" ]]; then
    name=$(basename -- "$image")
    name=${name//[^a-zA-Z0-9_.-]/_}
    state="${XDG_STATE_HOME:-$HOME/.local/state}/deb-dev-builder/arm64-images/$name"
fi
case "$image" in
    *.iso) options+=(--iso "$image") ;;
    *.img|*.raw)
        if [[ -e "$state/disk.qcow2" ]]; then
            echo "Resuming the imported VM disk in $state" >&2
        else
            options+=(--image "$image")
        fi ;;
    *) echo "Expected an uncompressed .img, .raw or .iso" >&2; exit 1 ;;
esac
exec bash "$runner" --state-dir "$state" "${options[@]}"
