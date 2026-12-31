#!/usr/bin/env python3
"""Install and remove the routing service with an authenticated ownership receipt."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile

import importlib.util

LABEL = 'com.marcomc.home-local-routes'
ROOT = Path(__file__).resolve().parent
HELPER = Path('/Library/PrivilegedHelperTools') / (LABEL + '.py')
PLIST = Path('/Library/LaunchDaemons') / (LABEL + '.plist')
CONFIG = Path('/Library/Preferences') / (LABEL + '.json')
RECEIPT = Path('/var/db') / LABEL / 'install.json'
RESOLVER_STATE = RECEIPT.with_name('resolver.json')
OLD_HASH = RECEIPT.with_name('config.sha256')
REMOTE_STATE = Path('/var/run/com.marcomc.piserv-routes.json')
LIFECYCLE_LOCK = Path('/var/run') / (LABEL + '.lifecycle.lock')
SOURCE = ROOT / 'macos-local-routes.py'
SOURCE_PLIST = ROOT / (LABEL + '.plist')
SPEC = importlib.util.spec_from_file_location('routes', SOURCE)
routes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routes)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def regular(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f'Unexpected file type: {path}')
    if path.exists():
        info = path.stat()
        if os.geteuid() == 0 and (info.st_uid != 0 or info.st_mode & 0o022):
            raise ValueError(f'Unsafe installed file ownership or permissions: {path}')
        return path.read_bytes()
    return None


def write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '.')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def launch(*args):
    return subprocess.run(['/bin/launchctl', *args], capture_output=True, text=True, check=False)


def loaded():
    result = launch('print', 'system/' + LABEL)
    if result.returncode:
        return False
    if not re.search(r'^\s*path = ' + re.escape(str(PLIST)) + r'\s*$', result.stdout, re.MULTILINE):
        raise ValueError('Loaded daemon identity does not match the managed plist')
    return True


def command(*args):
    result = launch(*args)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout or 'launchctl failed')


def identities():
    receipt = regular(RECEIPT)
    files = {str(path): regular(path) for path in (HELPER, PLIST, CONFIG)}
    active = loaded()
    if regular(RESOLVER_STATE) is not None or regular(OLD_HASH) is not None:
        raise ValueError('Previous resolver/config ownership requires a separate transition')
    if REMOTE_STATE.exists() or REMOTE_STATE.is_symlink():
        raise ValueError('Previous remote route state requires a separate transition')
    if receipt is None:
        if active or any(value is not None for value in files.values()) or routes.STATE.exists() or routes.STATE.is_symlink():
            raise ValueError('Unowned installation or route state; preserve and review it')
        return False, active
    record = json.loads(receipt)
    if not isinstance(record, dict) or set(record) != set(files):
        raise ValueError('Invalid installation receipt')
    for path, data in files.items():
        if data is None or digest(data) != record[path]:
            raise ValueError(f'Installed file differs from its receipt: {path}')
    routes.check_remove()
    return True, active


def validate_source(config):
    routes.load_config(config)
    contents = plistlib.loads(SOURCE_PLIST.read_bytes())
    if (contents.get('Label') != LABEL or contents.get('ProgramArguments') !=
            ['/usr/bin/python3', str(HELPER)] or 'Program' in contents):
        raise ValueError('Source plist does not identify the managed helper')
    compile(SOURCE.read_bytes(), str(SOURCE), 'exec')


def check_install(config):
    validate_source(config)
    installed, active = identities()
    result = subprocess.run([sys.executable, '-B', str(SOURCE), '--config', str(config),
                             '--preflight'], check=False)
    if result.returncode:
        raise ValueError('Routing preflight failed')
    return installed, active


def install(config):
    installed, active = check_install(config)
    data = {str(HELPER): SOURCE.read_bytes(), str(PLIST): SOURCE_PLIST.read_bytes(),
            str(CONFIG): config.read_bytes()}
    if active:
        command('bootout', 'system/' + LABEL)
    # A partial publication fails receipt validation on the next invocation.
    # Preserve the files for operator recovery instead of adopting them.
    for path, content in data.items():
        write(Path(path), content, 0o755 if path == str(HELPER) else 0o644)
    write(RECEIPT, json.dumps({p: digest(d) for p, d in data.items()}).encode(), 0o600)
    command('bootstrap', 'system', str(PLIST))


def remove():
    installed, active = identities()
    if not installed:
        return
    if active:
        command('bootout', 'system/' + LABEL)
    # Recheck after stopping the daemon and before touching its routes.
    identities()
    result = subprocess.run([sys.executable, '-B', str(HELPER), '--remove'], check=False)
    if result.returncode:
        raise RuntimeError('Route removal failed; installed files retained')
    # The daemon is stopped. Hold the same kernel lock while removing its inode.
    with routes.locked():
        if loaded():
            raise ValueError('Daemon restarted during removal')
        routes.LOCK.unlink()
    for path in (HELPER, PLIST, CONFIG, RECEIPT):
        path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check-install', 'check-remove', 'install', 'remove', 'status'))
    parser.add_argument('--config', type=Path, default=CONFIG)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise PermissionError('Administrator authorization required')
    if args.action == 'check-install':
        check_install(args.config)
    elif args.action == 'check-remove':
        identities()
    elif args.action == 'install':
        check_install(args.config)
        with routes.locked(LIFECYCLE_LOCK):
            install(args.config)
    elif args.action == 'remove':
        installed, _ = identities()
        if installed:
            with routes.locked(LIFECYCLE_LOCK):
                remove()
    else:
        installed, active = identities()
        print(f'Routing installed={installed}, loaded={active}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(1)
