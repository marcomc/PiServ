#!/usr/bin/env python3
"""Install and remove the routing service with an authenticated ownership receipt."""

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import stat
import subprocess
import sys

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
LEGACY_STATE = Path('/var/run') / (LABEL + '.json')
LIFECYCLE_LOCK = RECEIPT.with_name('lifecycle.lock')
SOURCE = ROOT / 'macos-local-routes.py'
SOURCE_PLIST = ROOT / (LABEL + '.plist')
SPEC = importlib.util.spec_from_file_location('routes', SOURCE)
routes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routes)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(path):
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError(f'Expected an absolute normalized path: {path}')
    # macOS exposes /var as a root-owned link to /private/var.
    if path.parts[1:2] == ('var',):
        alias = Path('/var')
        if alias.lstat().st_uid != 0 or os.readlink(alias) not in ('private/var', '/private/var'):
            raise ValueError('Unexpected /var mapping')
        return Path('/private/var', *path.parts[2:])
    return path


def check_directory(fd, path):
    info = os.fstat(fd)
    allowed_owners = {0} if os.geteuid() == 0 else {0, os.geteuid()}
    if path == canonical(RECEIPT.parent) and info.st_mode & 0o077:
        raise ValueError(f'Lifecycle directory must be private: {path}')
    # /private/var/run is used only to inspect legacy state.
    system_run = path == Path('/private/var/run') and info.st_uid == 0
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in allowed_owners
            or info.st_mode & 0o002 or (info.st_mode & 0o020 and not system_run)):
        raise ValueError(f'Unsafe destination directory: {path}')
    if system_run and info.st_mode & 0o020:
        import grp
        if info.st_gid != grp.getgrnam('daemon').gr_gid:
            raise ValueError('Unexpected ownership of the system runtime directory')


@contextlib.contextmanager
def parent_fd(path, create=False):
    """Walk authenticated directories without following links and pin the parent."""
    parent = canonical(path).parent
    receipt_parent = canonical(RECEIPT.parent)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    current = Path('/')
    try:
        check_directory(fd, current)
        for part in parent.parts[1:]:
            current /= part
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if current != receipt_parent:
                    raise ValueError(f'Missing system destination directory: {current}')
                if not create:
                    yield None
                    return
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            check_directory(fd, current)
        yield fd
    finally:
        os.close(fd)


def same_parent(path, fd):
    with parent_fd(path) as current:
        if current is None or not os.path.samestat(os.fstat(fd), os.fstat(current)):
            raise ValueError(f'Destination directory changed: {path.parent}')


def regular(path):
    with parent_fd(path) as directory:
        if directory is None:
            return None
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or
                    (os.geteuid() == 0 and (info.st_uid != 0 or info.st_mode & 0o022))):
                raise ValueError(f'Unsafe installed file ownership or permissions: {path}')
            return stream.read()


def write(path, data, mode):
    with parent_fd(path, create=True) as directory:
        regular(path)  # Reject links and unsafe existing destinations.
        name = '.' + path.name + '.' + secrets.token_hex(16)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     mode, dir_fd=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(stream.fileno(), mode)
                os.fsync(stream.fileno())
            same_parent(path, directory)
            os.replace(name, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass


def unlink(path):
    with parent_fd(path) as directory:
        if directory is None or regular(path) is None:
            raise ValueError(f'Missing managed file: {path}')
        same_parent(path, directory)
        os.unlink(path.name, dir_fd=directory)


def validate_parents():
    for path in (HELPER, PLIST, CONFIG, RECEIPT, RESOLVER_STATE, OLD_HASH,
                 REMOTE_STATE, LEGACY_STATE, routes.STATE, routes.PENDING, routes.LOCK, LIFECYCLE_LOCK):
        with parent_fd(path):
            pass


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


def identities(check_routes=True):
    validate_parents()
    receipt = regular(RECEIPT)
    files = {str(path): regular(path) for path in (HELPER, PLIST, CONFIG)}
    active = loaded()
    if regular(RESOLVER_STATE) is not None or regular(OLD_HASH) is not None:
        raise ValueError('Previous resolver/config ownership requires a separate transition')
    if any(path.exists() or path.is_symlink() for path in (REMOTE_STATE, LEGACY_STATE)):
        raise ValueError('Previous route state requires a separate transition')
    if receipt is None:
        if active or any(value is not None for value in files.values()) or routes.STATE.exists() or routes.STATE.is_symlink() or routes.PENDING.exists() or routes.PENDING.is_symlink():
            raise ValueError('Unowned installation or route state; preserve and review it')
        return False, active
    record = json.loads(receipt)
    if not isinstance(record, dict) or set(record) != set(files):
        raise ValueError('Invalid installation receipt')
    for path, data in files.items():
        if data is None or digest(data) != record[path]:
            raise ValueError(f'Installed file differs from its receipt: {path}')
    if check_routes:
        routes.check_remove()
    return True, active


def validate_source(config):
    # Preflight and publication must use the same immutable bytes.
    helper = SOURCE.read_bytes()
    plist = SOURCE_PLIST.read_bytes()
    configuration = config.read_bytes()
    routes.parse_config(json.loads(configuration))
    contents = plistlib.loads(plist)
    if (contents.get('Label') != LABEL or contents.get('ProgramArguments') !=
            ['/usr/bin/python3', str(HELPER)] or 'Program' in contents):
        raise ValueError('Source plist does not identify the managed helper')
    compile(helper, str(SOURCE), 'exec')
    return helper, plist, configuration


def check_install(config):
    snapshot = validate_source(config)
    installed, active = identities()
    helper, _, configuration = snapshot
    result = subprocess.run([sys.executable, '-B', '-c', helper.decode(),
                             '--config-stdin', '--preflight'], input=configuration, check=False)
    if result.returncode:
        raise ValueError('Routing preflight failed')
    return installed, active, snapshot


def install(config):
    installed, active, snapshot = check_install(config)
    helper, plist, configuration = snapshot
    data = {HELPER: helper, PLIST: plist, CONFIG: configuration}
    data[RECEIPT] = json.dumps({str(p): digest(d) for p, d in data.items()}).encode()
    previous = {path: regular(path) for path in data}
    try:
        if active:
            command('bootout', 'system/' + LABEL)
        for path, content in data.items():
            write(path, content, 0o755 if path == HELPER else 0o600 if path == RECEIPT else 0o644)
        command('bootstrap', 'system', str(PLIST))
    except (OSError, ValueError, RuntimeError) as error:
        # Restore only files that still match either the prior or our new
        # contents. Never overwrite an unexpected external change.
        try:
            if loaded() and (not active or any(regular(p) != previous[p] for p in data)):
                command('bootout', 'system/' + LABEL)
            for path, content in data.items():
                current = regular(path)
                if current == previous[path]:
                    continue
                if current != content:
                    raise ValueError(f'Unexpected file during rollback: {path}')
                if previous[path] is None:
                    unlink(path)
                else:
                    write(path, previous[path], 0o755 if path == HELPER else
                          0o600 if path == RECEIPT else 0o644)
            if active and not loaded():
                command('bootstrap', 'system', str(PLIST))
        except (OSError, ValueError, RuntimeError) as rollback_error:
            raise RuntimeError(f'Install failed: {error}; rollback failed: {rollback_error}') from error
        raise RuntimeError(f'Install failed and prior installation restored: {error}') from error


def remove():
    installed, active = identities()
    if not installed:
        return
    previous = {path: regular(path) for path in (HELPER, PLIST, CONFIG, RECEIPT)}
    try:
        if active:
            command('bootout', 'system/' + LABEL)
        identities()
        result = subprocess.run([sys.executable, '-B', str(HELPER), '--remove'], check=False)
        if result.returncode:
            raise RuntimeError('Route removal failed')
        with routes.locked():
            if loaded():
                raise ValueError('Daemon restarted during removal')
            unlink(routes.LOCK)
        for path in previous:
            unlink(path)
    except (OSError, ValueError, RuntimeError) as error:
        try:
            if loaded() and any(regular(p) != data for p, data in previous.items()):
                command('bootout', 'system/' + LABEL)
            for path, data in previous.items():
                current = regular(path)
                if current is None:
                    write(path, data, 0o755 if path == HELPER else
                          0o600 if path == RECEIPT else 0o644)
                elif current != data:
                    raise ValueError(f'Unexpected file during rollback: {path}')
            # The interrupted removal may have deleted a route before saving
            # state. Verify installed files before restarting the reconciler,
            # which can safely discard state for a route that no longer exists.
            identities(check_routes=False)
            if active and not loaded():
                command('bootstrap', 'system', str(PLIST))
        except (OSError, ValueError, RuntimeError) as rollback_error:
            raise RuntimeError(f'Removal failed: {error}; rollback failed: {rollback_error}') from error
        raise RuntimeError(f'Removal failed and prior installation restored: {error}') from error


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
        # Create only the authenticated private state directory after preflight.
        with parent_fd(RECEIPT, create=True):
            pass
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
