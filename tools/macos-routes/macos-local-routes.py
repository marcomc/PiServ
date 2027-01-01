#!/usr/bin/env python3
"""Manage only verified service host routes. Leave macOS DNS policy unchanged."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys

LABEL = 'com.marcomc.home-local-routes'
DATA_DIR = Path('/var/db') / LABEL
STATE = DATA_DIR / 'routes.json'
PENDING = DATA_DIR / 'pending.json'
LOCK = DATA_DIR / 'runtime.lock'
CONFIG = Path('/Library/Preferences') / (LABEL + '.json')
TAILSCALE = '/Applications/Tailscale.app/Contents/MacOS/Tailscale'


def run(*args, environment=None):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=6,
                              check=False, env=environment)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 1, '', str(exc))


def parse_config(data):
    label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    if (not isinstance(data, dict) or set(data) != {'peer', 'service'}
            or not isinstance(data['peer'], str) or not re.fullmatch(label, data['peer'])
            or not isinstance(data['service'], str) or len(data['service']) > 253
            or not re.fullmatch(label + r'(?:\.' + label + r')+', data['service'])):
        raise ValueError('Expected a lowercase peer label and fully qualified service name')
    try:
        ipaddress.ip_address(data['service'])
    except ValueError:
        return data
    raise ValueError('Service must be a DNS name')


def load_config(path):
    return parse_config(json.loads(path.read_text()))


def private_ipv4(value):
    # RFC 1918 address classes, never deployment route selections.
    address = ipaddress.ip_address(value)
    if address.version != 4 or not any(address in ipaddress.ip_network(net) for net in
                                       ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')):
        raise ValueError('Expected an RFC 1918 IPv4 address')
    return address


def system_address(service):
    # Bound the platform resolver, including its search and supplemental DNS policy.
    code = ('import socket,sys; print("\\n".join(sorted({r[4][0] for r in '
            'socket.getaddrinfo(sys.argv[1], 443, socket.AF_INET, socket.SOCK_STREAM)})))')
    result = run(sys.executable, '-B', '-c', code, service)
    try:
        addresses = {str(private_ipv4(line)) for line in result.stdout.splitlines()}
    except ValueError:
        return None
    return next(iter(addresses)) if result.returncode == 0 and len(addresses) == 1 else None


def route_interface(address):
    result = run('/sbin/route', '-n', 'get', address)
    if result.returncode:
        return None
    interfaces = []
    malformed = False
    for line in result.stdout.splitlines():
        if not re.match(r'^[ \t]*interface:', line):
            continue
        match = re.match(r'^[ \t]*interface:[ \t]*(\S+)[ \t]*$', line)
        if not match:
            malformed = True
        else:
            interfaces.append(match.group(1))
    return interfaces[0] if len(interfaces) == 1 and not malformed else None


def https(service, address, interface=None):
    # curl requires -q first to ignore user configuration, including insecure.
    args = ['/usr/bin/curl', '-q', '--noproxy', '*', '--ipv4', '--connect-timeout', '2',
            '--max-time', '4', '--silent', '--show-error', '--output', '/dev/null',
            '--write-out', '%{http_code} %{remote_ip}']
    if interface:
        args += ['--interface', 'if!' + interface, '--resolve', f'{service}:443:{address}']
    result = run(*args, f'https://{service}/')
    fields = result.stdout.split()
    return (result.returncode == 0 and len(fields) == 2 and fields[0].isdigit()
            and 200 <= int(fields[0]) < 400 and fields[1] == address)


def lan_paths(service, address):
    paths = []
    for iface in run('/sbin/ifconfig', '-l').stdout.split():
        if not re.fullmatch(r'en\d+', iface):
            continue
        local = run('/usr/sbin/ipconfig', 'getifaddr', iface).stdout.strip()
        router = run('/usr/sbin/ipconfig', 'getoption', iface, 'router').stdout.strip()
        mask = run('/usr/sbin/ipconfig', 'getoption', iface, 'subnet_mask').stdout.strip()
        try:
            local, gateway = private_ipv4(local), private_ipv4(router)
            link = ipaddress.ip_network(f'{local}/{mask}', strict=False)
            if gateway not in link or route_interface(str(gateway)) != iface:
                continue
        except ValueError:
            continue
        if https(service, address, iface):
            paths.append({'interface': iface, 'gateway': str(gateway),
                          'direct': private_ipv4(address) in link})
    return paths


def tunnel_peer(peer, address):
    # Force the documented scripted CLI mode in launchd's minimal environment.
    environment = os.environ.copy()
    environment['TAILSCALE_BE_CLI'] = '1'
    result = run(TAILSCALE, 'status', '--json', environment=environment)
    unknown = {'interface': None, 'state': 'unknown'}
    offline = {'interface': None, 'state': 'offline'}
    if result.returncode:
        return unknown
    try:
        status = json.loads(result.stdout)
        if not isinstance(status, dict) or not isinstance(status.get('BackendState'), str):
            return unknown
        backend = status['BackendState']
        # Stopped is an explicit terminal state and may omit MagicDNSSuffix.
        if backend == 'Stopped':
            return offline
        if backend != 'Running':
            return unknown
        suffix = status.get('MagicDNSSuffix')
        peers_data = status.get('Peer')
        tailscale_ips = status.get('TailscaleIPs')
        if (not isinstance(suffix, str) or not suffix.rstrip('.')
                or not isinstance(peers_data, dict)
                or not isinstance(tailscale_ips, list)
                or not tailscale_ips
                or not all(isinstance(value, str) and value for value in tailscale_ips)):
            return unknown
        try:
            [ipaddress.ip_address(value) for value in tailscale_ips]
        except ValueError:
            return unknown
        suffix = suffix.rstrip('.').lower()
        peers = []
        for value in peers_data.values():
            if not isinstance(value, dict):
                return unknown
            hostname, dns_name = value.get('HostName'), value.get('DNSName')
            if (not isinstance(hostname, str) or not hostname
                    or not isinstance(dns_name, str) or not dns_name):
                return unknown
            if (hostname.lower() == peer
                    and dns_name.rstrip('.').lower() == f'{peer}.{suffix}'):
                peers.append(value)
        if len(peers) > 1:
            return unknown
        if not peers:
            return offline
        p = peers[0]
        if not isinstance(p.get('Online'), bool):
            return unknown
        if not p['Online']:
            return offline
        peer_ips = p.get('TailscaleIPs')
        primary_routes = p.get('PrimaryRoutes')
        if primary_routes is None:
            primary_routes = []
        if (not isinstance(peer_ips, list) or not peer_ips
                or not isinstance(primary_routes, list)
                or not all(isinstance(value, str) for value in peer_ips + primary_routes)):
            return unknown
        ips = [ipaddress.ip_address(ip) for ip in peer_ips]
        v4 = [str(ip) for ip in ips if ip.version == 4]
        prefixes = [ipaddress.ip_network(n) for n in primary_routes]
        if len(v4) != 1 or not any(n.version == 4 and n.prefixlen > 0
                                   and private_ipv4(address) in n for n in prefixes):
            return offline
        iface = route_interface(v4[0])
        if not iface or not re.fullmatch(r'utun\d+', iface):
            return unknown
        output = run('/sbin/ifconfig', iface).stdout
        if not set(re.findall(r'\binet\s+(\S+)', output)).intersection(tailscale_ips):
            return unknown
        return {'interface': iface, 'state': 'ready'}
    except (AttributeError, KeyError, TypeError, ValueError):
        return unknown


def inspect(config):
    service = config['service']
    address = system_address(service)
    if not address:
        return {'address': None, 'lan': [], 'tunnel': None, 'system_https': False,
                'tunnel_https': False, 'tunnel_state': 'unknown', 'selected': None}
    lan = lan_paths(service, address)
    tunnel = tunnel_peer(config['peer'], address)
    return {'address': address, 'lan': lan, 'tunnel': tunnel['interface'],
            'tunnel_state': tunnel['state'],
            'selected': route_interface(address), 'system_https': https(service, address),
            'tunnel_https': bool(tunnel['interface']
                                 and https(service, address, tunnel['interface']))}


def viable(view):
    return (view['system_https'] or bool(view['lan'] and view['tunnel']
            and view['selected'] == view['tunnel'] and view['tunnel_https']
            and view.get('tunnel_state', 'ready') == 'ready'))


def read_state(path=None):
    path = STATE if path is None else path
    if path.is_symlink():
        raise ValueError('Route state is a symlink')
    if path.exists():
        info = path.stat()
        if os.geteuid() == 0 and (info.st_uid != 0 or info.st_mode & 0o077):
            raise ValueError('Unsafe route state ownership or permissions')
    state = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(state, dict):
        raise ValueError('Invalid route state')
    for address, route in state.items():
        private_ipv4(address)
        if (not isinstance(route, dict) or set(route) != {'interface', 'gateway', 'direct'}
                or not re.fullmatch(r'en\d+', route['interface'])
                or type(route['direct']) is not bool):
            raise ValueError('Invalid route state')
        private_ipv4(route['gateway'])
    return state


def save_state(state, path=None):
    path = STATE if path is None else path
    if not state:
        path.unlink(missing_ok=True)
        return
    import tempfile
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def recover_pending(state):
    pending = read_state(PENDING)
    for address, route in pending.items():
        if state.get(address) == route:
            continue  # The successful add was already committed.
        existing = host_route_exists(address)
        if existing is None:
            raise RuntimeError('Could not inspect pending host route; review it manually')
        if existing:
            raise ValueError('Ambiguous pending route; review it manually before continuing')
    if pending:
        save_state({}, PENDING)


def locked(path=None):
    """Acquire the kernel-managed lock without following a substituted symlink."""
    import contextlib
    import fcntl

    path = LOCK if path is None else path

    @contextlib.contextmanager
    def acquire():
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'a') as lock:
            info = os.fstat(lock.fileno())
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError('Unsafe routing lock ownership or permissions')
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    return acquire()


def host_route_exists(address):
    result = run('/usr/sbin/netstat', '-rn', '-f', 'inet')
    if result.returncode:
        return None
    rows, malformed_target = route_table_inspection(result.stdout, address)
    if malformed_target or not rows:
        return None
    static_rows = static_host_rows(rows, address)
    if len(static_rows) > 1:
        return None
    return bool(static_rows)


def route_table_rows(output):
    return route_table_inspection(output)[0]


def route_table_inspection(output, target=None):
    rows = []
    malformed_target = False
    for line in output.splitlines():
        fields = line.split()
        if not fields or fields[0] == 'Destination':
            continue
        valid = (len(fields) >= 4
                 and (fields[0] == 'default' or fields[0].startswith('link#')
                      or re.fullmatch(r'(?:\d{1,3}\.){1,3}\d{1,3}(?:/\d+)?', fields[0]))
                # netstat uses 1, 2 and 3 for protocol-specific route flags.
                and re.fullmatch(r'[A-Za-z123]+', fields[2])
                and 'U' in fields[2])
        if valid:
            rows.append(tuple(fields[:4]))
        elif target is not None and fields[0] == target:
            # A target-looking row that cannot be parsed is not proof of absence;
            # preserve ownership state until the routing table can be inspected.
            malformed_target = True
    return rows, malformed_target


def static_host_rows(rows, address):
    """Return explicit host routes; cloned cache rows are not ownership evidence."""
    return [row for row in rows
            if row[0] == address and 'H' in row[2] and 'S' in row[2]]


def route_matches(address, route):
    result = run('/sbin/route', '-n', 'get', '-host', address)
    if result.returncode:
        return None
    fields = {}
    duplicate_field = False
    malformed_field = False
    flags = set()
    flags_seen = False
    for line in result.stdout.splitlines():
        prefix = re.match(r'^[ \t]*(destination|interface|gateway|flags):', line)
        if not prefix:
            continue
        name = prefix.group(1)
        if name == 'flags':
            match = re.match(r'^[ \t]*flags:[ \t]*<([^>]*)>[ \t]*$', line)
            if not match or flags_seen:
                malformed_field = True
            elif match.group(1):
                values = match.group(1).split(',')
                if all(re.fullmatch(r'(?:[A-Za-z]+|PROTO[123])', value) for value in values):
                    flags = set(values)
                else:
                    malformed_field = True
            flags_seen = True
            continue
        match = re.match(r'^[ \t]*(destination|interface|gateway):[ \t]*(\S+)[ \t]*$', line)
        if not match:
            malformed_field = True
            continue
        name, value = match.groups()
        if name in fields:
            duplicate_field = True
        else:
            fields[name] = value
    required = {'destination', 'interface'} | ({'gateway'} if not route['direct'] else set())
    if (duplicate_field or malformed_field or not required <= fields.keys()
            or not flags):
        return None
    path_matches = (('GATEWAY' not in flags) if route['direct'] else
                    ('GATEWAY' in flags and fields.get('gateway') == route['gateway']))
    lookup_matches = ('HOST' in flags
                      and fields.get('destination') == address
                      and fields.get('interface') == route['interface']
                      and path_matches)

    # `route -n get` reports the cloned lookup flags and omits STATIC. Confirm
    # the explicit host entry and its S (static) flag in the routing table.
    table = run('/usr/sbin/netstat', '-rn', '-f', 'inet')
    if table.returncode:
        return None
    rows, malformed_target = route_table_inspection(table.stdout, address)
    if malformed_target or not rows:
        return None
    static_rows = static_host_rows(rows, address)
    if len(static_rows) > 1:
        return None
    table_matches = False
    for destination, gateway, table_flags, interface in static_rows:
        if interface != route['interface']:
            continue
        if route['direct']:
            table_matches = 'G' not in table_flags
        else:
            table_matches = 'G' in table_flags and gateway == route['gateway']
        break
    if not lookup_matches and table_matches:
        # The two observations raced; preserve ownership until they agree.
        return None
    return table_matches


def change_route(action, address, route):
    via = ['-interface', route['interface']] if route['direct'] else [route['gateway']]
    result = run('/sbin/route', '-n', action, '-host', address, *via)
    if result.returncode:
        raise RuntimeError(f'Route {action} failed for {address}: {result.stderr}')


def check_remove():
    if read_state(PENDING):
        raise ValueError('Pending route requires recovery before removal')
    state = read_state()
    for address, route in state.items():
        matches = route_matches(address, route)
        if matches is None:
            raise RuntimeError(f'Could not inspect owned route; preserving state: {address}')
        if not matches:
            raise ValueError(f'Owned route changed externally: {address}')
    return state


def remove_owned(state, address):
    route = state[address]
    matches = route_matches(address, route)
    if matches is None:
        raise RuntimeError(f'Could not inspect owned route; preserving state: {address}')
    if not matches:
        raise ValueError(f'Owned route changed externally: {address}')
    change_route('delete', address, route)
    del state[address]
    save_state(state)


def reconcile(config):
    state = read_state()
    recover_pending(state)
    view = inspect(config)
    address = view['address']
    removed = False
    # Drop stale routes before considering the new address. Never delete a replacement.
    for old in list(state):
        matches = route_matches(old, state[old])
        if matches is None:
            raise RuntimeError(f'Could not inspect owned route; preserving state: {old}')
        if not matches:
            del state[old]
            save_state(state)
        elif (view.get('tunnel_state', 'ready') != 'unknown'
              and (old != address or state[old] not in view['lan']
                   or not view['system_https'])):
            remove_owned(state, old)
            removed = True
    iface = route_interface(address) if address else None
    # Only override an authenticated, active Tailscale route after a LAN TLS probe.
    if (address and view['tunnel'] and view['tunnel_https'] and iface == view['tunnel']
            and address not in state):
        for route in view['lan']:
            # Pending intent is never treated as ownership after an interrupted
            # or failed add. Only a successful, verified add enters STATE.
            save_state({address: route}, PENDING)
            try:
                change_route('add', address, route)
            except RuntimeError as error:
                print(error, file=sys.stderr)
                existing = host_route_exists(address)
                if existing is None:
                    raise RuntimeError('Could not inspect pending host route; review manually') from error
                if existing:
                    raise RuntimeError('Ambiguous route after failed add; review manually') from error
                save_state({}, PENDING)
                continue
            matches = route_matches(address, route)
            if matches is None:
                raise RuntimeError('Could not inspect added route; inspect routing manually')
            if not matches:
                raise RuntimeError('Added route could not be verified; inspect routing manually')
            state[address] = route
            save_state(state)
            save_state({}, PENDING)
            if https(config['service'], address):
                return
            remove_owned(state, address)
        # Recheck the actual fallback after an unsuccessful LAN installation.
        if route_interface(address) != view['tunnel'] or not https(config['service'], address):
            raise RuntimeError('Tailscale fallback could not be verified')
    elif removed and address:
        if not https(config['service'], address):
            raise RuntimeError('System HTTPS failed after releasing owned route')
    elif not address or not view['system_https']:
        if (address and view['tunnel'] and route_interface(address) == view['tunnel']
                and https(config['service'], address)):
            return
        raise RuntimeError('Service unavailable through system DNS and routing; DNS left unchanged')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--config-stdin', action='store_true')
    group = parser.add_mutually_exclusive_group()
    for flag in ('plan', 'preflight', 'remove', 'check-remove', 'validate-config'):
        group.add_argument('--' + flag, action='store_true')
    args = parser.parse_args()
    if args.check_remove or args.remove:
        if os.geteuid() != 0:
            raise PermissionError('Administrator authorization required')
        if args.check_remove:
            check_remove()
        else:
            with locked():
                state = check_remove()
                for address in list(state):
                    remove_owned(state, address)
        return
    config = parse_config(json.load(sys.stdin)) if args.config_stdin else load_config(args.config)
    if args.validate_config:
        return
    if args.plan or args.preflight:
        view = inspect(config)
        print(json.dumps(view, indent=2))
        if not viable(view):
            raise RuntimeError('No verified HTTPS path through system DNS')
        return
    if os.geteuid() != 0:
        raise PermissionError('Administrator authorization required')
    with locked():
        reconcile(config)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(1)
