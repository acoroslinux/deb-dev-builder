"""Shared, JSON-driven installed GRUB defaults and Plymouth activation."""
import json
import shlex

from .initrd_editor import Entry
from .installer_lifecycle import target_header, rooted, target_sysfs_scope
from .runtime_config import architecture_settings


def bootloader_prepare_entries(config, runtime):
    """Remove copied EFI dependency blockers before native BIOS GRUB cleanup."""
    policy = runtime['installer']['bootloader_prepare']
    arch = config.get('dpkg_arch', config.get('architecture', runtime['cli']['architecture']))
    arch = runtime['architecture_aliases'].get(arch, arch)
    if not policy['enabled'] or arch not in policy['architectures']:
        return []
    marker = rooted(policy['marker'])
    lines = [*target_header(runtime['installer']['target_root'], 10),
             'rm -f -- ' + marker,
             'if [ ! -d ' + shlex.quote(policy['efi_directory']) + ' ] || [ -f ' + shlex.quote(policy['ignore_efi_marker']) + ' ]; then',
             "    inventory=$(chroot \"$target\" dpkg-query -W '-f=${binary:Package} ${db:Status-Status}\\n')"]
    for package in policy['bios_remove_packages']:
        program = '$2 != "not-installed" { name=$1; sub(/:.*/, "", name); if (name==wanted) print $1 }'
        lines.extend([
            r'''    candidates=$(printf '%s\n' "$inventory" | awk -v wanted=''' + shlex.quote(package) + ' ' + shlex.quote(program) + ')',
            '    for candidate in $candidates; do',
            # A maintainer script's db_purge must use target debconf, never
            # the inherited d-i frontend/protocol or its current owner.
            '        chroot "$target" /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LC_ALL=C DEBIAN_FRONTEND=noninteractive dpkg --purge "$candidate" </dev/null 3>&-',
            '    done',
        ])
    lines.extend(['fi', 'mkdir -p "$(dirname ' + marker + ')"', 'touch -- ' + marker])
    return [Entry(policy['hook'], ('\n'.join(lines) + '\n').encode(), 0o100755)]


def shell_value(value):
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return str(value)
    return json.dumps(value, ensure_ascii=False).replace('$', r'\$').replace('`', r'\`')


def grub_lines(runtime, *, console_policy=None):
    policy = runtime['customization']['grub']
    plymouth = runtime['customization']['plymouth']
    lines = ['defaults=' + rooted(policy['defaults_file']),
             'mkdir -p "$(dirname "$defaults")"',
             'touch "$defaults"',
             # This file is a native shell configuration, sourced by GRUB too.
             'parameters=$( (. "$defaults"; printf "%s" "${' + policy['kernel_parameters_key'] + '-}") )',
             'set_default() {',
             '    pending=$(mktemp "$defaults.XXXXXX")',
             '    awk -v key="$1" \'$0 !~ "^[ \\t]*" key "[ \\t]*=" { print }\' "$defaults" > "$pending"',
             r'''    printf '%s=%s\n' "$1" "$2" >> "$pending"''',
             '    chmod 0644 "$pending"',
             '    mv -f -- "$pending" "$defaults"',
             '}',
             'append_parameter() { case " $parameters " in *" $1 "*) ;; *) parameters="${parameters:+$parameters }$1" ;; esac; }']
    for value in policy['kernel_parameters']:
        lines.append('append_parameter ' + shlex.quote(value))
    if console_policy is not None:
        # Keep the installer's selected display console, without overriding
        # explicit user arguments or redirecting serial-only installations.
        lines.extend([
            'if [ -r ' + shlex.quote(console_policy['preferred_file']) + ' ] && [ "$(awk \'NR==1 {print $1}\' '
                + shlex.quote(console_policy['preferred_file']) + ')" = ' + shlex.quote(console_policy['device']) + ' ]; then',
            '    global_parameters=$( (. "$defaults"; printf "%s" "${GRUB_CMDLINE_LINUX-}") )',
            '    case " $global_parameters $parameters " in',
            '        *" console="*) ;;',
            '        *) append_parameter ' + shlex.quote(console_policy['parameter']) + ' ;;',
            '    esac',
            'fi',
        ])
    lines.extend(['if [ -x ' + rooted(plymouth['binary']) + ' ] && [ -f ' + rooted(plymouth['directory'] + '/' + plymouth['name'] + '.plymouth') + ' ]; then',
                  *['    append_parameter ' + shlex.quote(value) for value in policy['plymouth_parameters']],
                  'fi'])
    # Preserve the literal argument string when serializing it as shell syntax.
    lines.extend([r'''escaped=$(printf '%s' "$parameters" | sed "s/'/'\\\\''/g")''',
                  'set_default ' + shlex.quote(policy['kernel_parameters_key']) + ' "\'$escaped\'"'])
    for key, value in policy['settings'].items():
        # Kernel/crypto choices from the installer are not static defaults.
        if key == 'GRUB_CMDLINE_LINUX':
            lines.append('grep -Eq ' + shlex.quote(r'^[ \t]*' + key + r'[ \t]*=') + ' "$defaults" || set_default ' + shlex.join([key, shell_value(value)]))
        else:
            lines.append('set_default ' + shlex.join([key, shell_value(value)]))
    lines.extend(['if [ -f ' + rooted(policy['theme_file']) + ' ]; then',
                  '    set_default ' + shlex.join([policy['theme_key'], shell_value('/' + policy['theme_file'])]), 'fi'])
    header = '\n'.join('# ' + line for line in policy['header']) + '\n\n'
    lines.extend(['if ! grep -Fqx -- ' + shlex.quote('# ' + policy['header'][0]) + ' "$defaults"; then',
                  '    pending=$(mktemp "$defaults.XXXXXX")',
                  "    printf '%s' " + shlex.quote(header) + ' > "$pending"',
                  '    cat "$defaults" >> "$pending"', '    chmod 0644 "$pending"',
                  '    mv -f -- "$pending" "$defaults"', 'fi'])
    return lines


def grub_entries(config, runtime, *, regenerate=True):
    policy = runtime['customization']['grub']
    plymouth = runtime['customization']['plymouth']
    console = architecture_settings(config, runtime).get('installed_desktop_console') if config.get('desktop') else None
    lines = [*grub_lines(runtime, console_policy=console),
             'if [ -x ' + rooted(plymouth['binary']) + ' ] && [ -x ' + rooted(plymouth['selector']) + ' ] && [ -f ' + rooted(plymouth['directory'] + '/' + plymouth['name'] + '.plymouth') + ' ]; then',
             '    chroot "$target" ' + shlex.join([*plymouth['select_command'], plymouth['name']]), 'fi']
    if regenerate:
        lines.append('chroot "$target" ' + shlex.join(runtime['build']['installer_storage']['initramfs_update']))
    lines.append('chroot "$target" ' + shlex.join(policy['update_command']))
    script = [*target_header(runtime['installer']['target_root'], 10), *target_sysfs_scope(lines)]
    return [Entry(policy['installer_hook'], ('\n'.join(script) + '\n').encode(), 0o100755)]
