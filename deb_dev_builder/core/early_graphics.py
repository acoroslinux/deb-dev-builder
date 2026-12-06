"""Defer a problematic virtual GPU until the real root takes over."""
import shlex

from .initrd_editor import archive_path
from .path_utils import rootfs_destination


def early_graphics_script(policy):
    """Keep the firmware framebuffer for unlock, without a real-root blacklist."""
    config = "/" + archive_path(policy["module_config"])
    lines = ["#!/bin/sh", "set -eu",
             'case "${1:-}" in prereqs) exit 0 ;; esac',
             'product=$(cat ' + shlex.quote(policy["product_file"]) + ' 2>/dev/null) || exit 0',
             '[ "$product" = ' + shlex.quote(policy["product"]) + ' ] || exit 0']
    for directory in policy["required_directories"]:
        lines.append("[ -d " + shlex.quote(directory) + " ] || exit 0")
    content = ("# Temporary initramfs-only rule; the real root loads the GPU normally.\n"
               f"blacklist {policy['module']}\ninstall {policy['module']} true\n")
    lines.extend(["mkdir -p " + shlex.quote(config.rsplit("/", 1)[0]),
                  "printf '%s' " + shlex.quote(content) + " > " + shlex.quote(config)])
    return "\n".join(lines) + "\n"


def configure_early_graphics(root, config, runtime):
    policy = runtime["customization"]["plymouth"]["early_graphics"]
    script = rootfs_destination(root, policy["script"])
    arch = config.get("dpkg_arch", config.get("architecture"))
    arch = runtime["architecture_aliases"].get(arch, arch)
    if not policy["enabled"] or arch not in policy["architectures"] or config.get("suite") not in policy["suites"]:
        script.unlink(missing_ok=True)
        return
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(early_graphics_script(policy))
    script.chmod(0o755)
