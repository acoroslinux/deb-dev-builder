#!/usr/bin/env bash
# Deb-Dev-Builder: host setup and cross-architecture binfmt checks.
set -euo pipefail

usage() {
    cat <<'HELP'
Usage: ./tools/setup_host_build_env.sh [--check] [--target ARCH] [--with-arm-vm]

  --check        Read-only binfmt verification; no sudo or package installation
  --target ARCH  Verify a specific target (e.g. aarch64/arm64, riscv64, armhf)
  --with-arm-vm  Also install the ARM64 VM emulator and UEFI firmware (APT hosts)
  --help         Show this help

Without --check, run with sudo to install host packages and configure binfmt.
The builder installs its build toolchain inside an isolated root filesystem.
An active service alone does not prove a foreign-architecture handler works.
HELP
}

target_handler() {
    case "$1" in
        aarch64|arm64) echo aarch64 ;;
        amd64|x86_64) echo x86_64 ;;
        i386|i686) echo i386 ;;
        armhf|armv7l) echo arm ;;
        ppc64el|ppc64le) echo ppc64le ;;
        riscv64|s390x) echo "$1" ;;
        *) echo "Unsupported target architecture: $1" >&2; return 1 ;;
    esac
}

check_binfmt() {
    local root=$1 target=${2:-} handler path found=0 valid=0
    local -a paths
    if [[ -n "$target" ]]; then
        handler=$(target_handler "$target") || return 1
        if [[ "$handler" = "$(target_handler "$(uname -m)" 2>/dev/null || true)" ]]; then
            echo "Target $target is native; QEMU/binfmt is not required."
            return 0
        fi
    else
        handler='*'
    fi
    if [[ ! -r "$root/status" ]] || ! grep -qx enabled "$root/status"; then
        echo "binfmt_misc is unavailable or disabled in this mount namespace: $root" >&2
        echo "Run this check on the build host, outside restricted containers/sandboxes." >&2
        return 1
    fi
    # Packages may register qemu-aarch64 or qemu-aarch64-static.
    if [[ -n "$target" ]]; then
        paths=("$root/qemu-$handler" "$root/qemu-$handler-static")
    else
        paths=("$root"/qemu-*)
    fi
    for path in "${paths[@]}"; do
        [[ -f "$path" ]] || continue
        found=1
        if grep -qx enabled "$path" && grep -q '^flags:.*F' "$path"; then
            echo "Ready for chroot execution: ${path##*/} (enabled, flag F)"
            valid=1
        else
            echo "Handler ${path##*/} is disabled or lacks flag F for chroot execution." >&2
        fi
    done
    if [[ "$found" = 0 ]]; then
        echo "No registered QEMU handler found for ${target:-any architecture}." >&2
    fi
    [[ "$valid" = 1 ]]
}

install_packages() {
    local arm_vm=$1
    if [[ "$arm_vm" = true ]] && ! command -v apt-get >/dev/null 2>&1; then
        echo "--with-arm-vm currently supports APT hosts; install ARM VM firmware using your distribution's packages." >&2
        return 1
    fi
    if command -v apt-get >/dev/null 2>&1; then
        local packages=(python3 ca-certificates mmdebstrap debootstrap qemu-user-static binfmt-support
            xorriso squashfs-tools syslinux-common mtools dosfstools grub-common
            qemu-utils parted zstd xz-utils gzip lz4 e2fsprogs btrfs-progs xfsprogs f2fs-tools)
        # ARM hosts use the isolated toolchain for cross-architecture GRUB tools.
        case "$(uname -m)" in
            x86_64|i?86) packages+=(grub-efi-amd64-bin grub-efi-ia32-bin grub-pc-bin) ;;
        esac
        [[ "$arm_vm" = false ]] || packages+=(qemu-system-arm qemu-efi-aarch64)
        apt-get update
        apt-get install -y "${packages[@]}"
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y debootstrap qemu-user-static xorriso squashfs-tools syslinux mtools dosfstools grub2-tools grub2-efi-x64-modules grub2-efi-ia32-modules grub2-pc-modules
    elif command -v pacman >/dev/null 2>&1; then
        # Avoid refreshing databases alone and creating a partial upgrade.
        pacman -S --needed --noconfirm debootstrap qemu-user-static-binfmt xorriso squashfs-tools syslinux mtools dosfstools grub
    elif command -v emerge >/dev/null 2>&1; then
        GRUB_PLATFORMS="efi-64 efi-32 pc" emerge -uN dev-util/debootstrap app-emulation/qemu sys-fs/squashfs-tools dev-libs/libisoburn sys-boot/syslinux sys-boot/grub
    elif command -v xbps-install >/dev/null 2>&1; then
        xbps-install -Sy debootstrap qemu-user-static binfmt-support xorriso squashfs-tools syslinux mtools dosfstools grub-x86_64-efi grub-i386-efi
    else
        echo "Unsupported package manager. Install QEMU user emulation and binfmt registration support manually." >&2
        return 1
    fi
}

configure_binfmt() {
    local systemd_runtime=${1:-/run/systemd/system}
    # A restart applies newly installed rules even if this static unit was active.
    if command -v systemctl >/dev/null 2>&1 && [[ -d "$systemd_runtime" ]]; then
        if systemctl restart systemd-binfmt.service; then
            return 0
        fi
        echo "systemd-binfmt failed; trying binfmt-support registration." >&2
    fi
    if command -v update-binfmts >/dev/null 2>&1; then
        update-binfmts --enable
    else
        echo "No usable binfmt registration service found. Configure your distribution's binfmt service and rerun --check." >&2
        return 1
    fi
}

main() {
    local check=false target= arm_vm=false
    while (($#)); do
        case "$1" in
            --check) check=true; shift ;;
            --with-arm-vm) arm_vm=true; shift ;;
            --target)
                if (($# < 2)) || [[ -z "$2" || "$2" = --* ]]; then
                    echo "Missing value for --target" >&2; return 1
                fi
                target=$2
                target_handler "$target" >/dev/null || return 1
                shift 2 ;;
            --help|-h) usage; return 0 ;;
            *) echo "Unknown option: $1" >&2; return 1 ;;
        esac
    done
    if [[ "$check" = true ]]; then
        [[ "$arm_vm" = false ]] || { echo "--check cannot be combined with --with-arm-vm" >&2; return 1; }
        check_binfmt /proc/sys/fs/binfmt_misc "$target"
        return
    fi
    [[ "$EUID" = 0 ]] || { echo "Please run setup with sudo, or use --check without sudo." >&2; return 1; }
    install_packages "$arm_vm"
    configure_binfmt
    check_binfmt /proc/sys/fs/binfmt_misc "$target"
    echo "Host build environment setup complete; registered QEMU handlers verified."
}

if [[ "${BASH_SOURCE[0]}" = "$0" ]]; then
    main "$@"
fi
