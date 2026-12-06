"""Release auxiliary firmware probe mounts without detaching installer media."""
import shlex

from .initrd_editor import Entry


def partition_media_script(policy):
    values = {'media': policy['mount'], 'mounts': policy['mounts_file'],
              'devices': policy['device_directory'], 'sysfs': policy['sysfs']}
    lines = ['#!/bin/sh', 'set -eu',
             *[key + '=' + shlex.quote(value) for key, value in values.items()],
             'test -f ' + shlex.quote(policy['installer_marker']) + ' || exit 0',
             r'''record=$(awk -v path="$media" '$2==path { print $1 " " $3 }' "$mounts")''',
             '[ -n "$record" ] || exit 0',
             # Stacked mounts and unexpected source encodings are left alone.
             'case "$record" in *"\n"*) exit 0 ;; esac',
             r'''case "$record" in *\\*) exit 0 ;; esac''',
             'source=${record% *}',
             'source=$(readlink -f -- "$source") || exit 0',
             'case "$source" in "$devices"/*) ;; *) exit 0 ;; esac',
             r'''if awk -v path="$media/" 'index($2,path)==1 { found=1 } END { exit !found }' "$mounts"; then exit 0; fi''']
    # Keep the backing filesystem of optical/USB/loopback installation sources.
    lines.extend([
            'for protected in ' + shlex.join(policy['installation_mounts']) + '; do',
            r'''protected_source=$(awk -v path="$protected" '$2==path {print $1}' "$mounts")''',
            'if [ -n "$protected_source" ]; then',
            '    protected_source=$(readlink -f -- "$protected_source") || exit 0',
            '    [ "$source" != "$protected_source" ] || exit 0',
            '    block=${protected_source##*/}',
            '    case "$block" in loop*) test -r "$sysfs/class/block/$block/loop/backing_file" || exit 0 ;; esac',
            '    if [ -f "$sysfs/class/block/$block/loop/backing_file" ]; then',
            '        backing=$(cat "$sysfs/class/block/$block/loop/backing_file") || exit 0',
            '        case "$backing" in "$media"|"$media"/*) exit 0 ;; esac',
            '    fi',
            'fi',
            'done',
    ])
    lines.extend([
        r'''current=$(awk -v path="$media" '$2==path { print $1 " " $3 }' "$mounts")''',
        '[ "$current" = "$record" ] || exit 1',
        # No recursive, lazy or forced unmount: busy media must remain intact.
        'umount "$media"',
        'if command -v logger >/dev/null 2>&1; then',
        '    logger -t deb-dev-partition-media "Released auxiliary $source from $media" || true',
        'fi',
    ])
    return '\n'.join(lines) + '\n'


def partition_media_entries(policy):
    if not policy['enabled']:
        return []
    helper = '/' + policy['helper']
    wrapper = '#!/bin/sh\nexec /bin/sh ' + shlex.quote(helper) + '\n'
    return [Entry(policy['helper'], partition_media_script(policy).encode(), 0o100755),
            *[Entry(path, wrapper.encode(), 0o100755) for path in policy['hooks']]]
