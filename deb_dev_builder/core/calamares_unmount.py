"""Bounded target-only unmount job, deployable as a standalone Calamares module."""
import os
from pathlib import Path
import re
import subprocess


def target_mounts(target, mountinfo='/proc/self/mountinfo'):
    """Read this process's mount namespace and retain only the target subtree."""
    selected = []
    for line in Path(mountinfo).read_text().splitlines():
        fields = line.split()
        if len(fields) < 7 or '-' not in fields:
            raise ValueError('Invalid mountinfo record')
        path = re.sub(r'\\(040|011|012|134)', lambda match: chr(int(match[1], 8)), fields[4])
        if path == target or path.startswith(target + '/'):
            selected.append((path.count('/'), int(fields[0]), path))
    return [path for _, _, path in sorted(selected, reverse=True)]


def unmount_target(target, timeout=300, *, mountinfo='/proc/self/mountinfo', runner=subprocess.run):
    """Wait for real unmount completion; busy mounts and timeouts remain errors."""
    if not isinstance(target, str) or not os.path.isabs(target) or '\0' in target:
        raise ValueError('Missing or invalid installed target root')
    if target != os.path.realpath(target) or target == '/' or not os.path.isdir(target):
        raise ValueError('Installed target must be an existing canonical non-root directory')
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError('Unmount timeout must be between 1 and 3600 seconds')
    mounts = target_mounts(target, mountinfo)
    if not mounts:
        print('Target is already unmounted: ' + target, flush=True)
        return
    # Flush this filesystem before removing descendants; avoid a host-wide sync.
    runner(['sync', '-f', target], check=True, timeout=timeout, cwd='/')
    for path in mounts:
        if path not in target_mounts(target, mountinfo):
            continue
        print('Unmounting installed target mount: ' + path, flush=True)
        runner(['umount', '--', path], check=True, timeout=timeout, cwd='/')
    remaining = target_mounts(target, mountinfo)
    if remaining:
        raise RuntimeError('Installed target mounts remain: ' + ', '.join(remaining))


def run():
    """Calamares Python job entry point; never turn an unmount failure into success."""
    import libcalamares
    try:
        target = libcalamares.globalstorage.value('rootMountPoint')
        timeout = libcalamares.job.configuration.get('timeout', 300)
        unmount_target(target, timeout)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        return ('Could not unmount the installed target system.', str(error))
    # Match the native job's best-effort pool export after target unmount.
    # Pool names come only from this installation's global storage.
    pools = libcalamares.globalstorage.value('zfsPoolInfo') or []
    for pool in pools:
        name = pool.get('poolName') if isinstance(pool, dict) else None
        if not isinstance(name, str) or not name:
            continue
        try:
            subprocess.run(['zpool', 'export', name], check=True, timeout=30, cwd='/')
        except (OSError, subprocess.SubprocessError) as error:
            print('Could not export installed ZFS pool: ' + str(error), flush=True)
    return None
