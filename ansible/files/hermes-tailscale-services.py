"""Reconcile only the two Hermes Tailscale Services using conditional Serve writes."""

import argparse
import http.cookiejar
from http.cookies import SimpleCookie, CookieError
import copy
import fcntl
import http.client
import json
import os
import pwd
import re
import shlex
import socket
import stat
import struct
import subprocess
import sys
import time
import urllib.request
import urllib.parse
from pathlib import Path


class Conflict(Exception):
    """A safe, non-sensitive diagnostic."""


CREDENTIALS = {}


def read_credentials(path):
    if not path or not os.path.isabs(path):
        raise Conflict("An absolute protected credential file is required")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise Conflict("The credential file is not root controlled")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(65537)
        if len(data) > 65536:
            raise Conflict("The credential file exceeds the supported size")
        try:
            result = json.loads(data)
        except (ValueError, UnicodeError):
            raise Conflict("The credential file is invalid") from None
        if not isinstance(result, dict) or set(result) != {"desktop_user", "desktop_password", "webui_password"}:
            raise Conflict("The credential file is invalid")
        if not all(isinstance(value, str) for value in result.values()):
            raise Conflict("The credential file is invalid")
        return result
    finally:
        if fd >= 0:
            os.close(fd)


class LocalConnection(http.client.HTTPConnection):
    socket_path = "/var/run/tailscale/tailscaled.sock"

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


def api(method, endpoint, body=None, etag=None):
    connection = LocalConnection("local-tailscaled.sock", timeout=10)
    headers = {"Host": "local-tailscaled.sock"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if etag:
        headers["If-Match"] = etag
    try:
        connection.request(method, "/localapi/v0/" + endpoint,
                           None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        data = response.read()
        if response.status != 200:
            raise Conflict("Tailscale local API rejected the request or configuration changed")
        return json.loads(data) if data else None, response.getheader("ETag")
    finally:
        connection.close()


def command(argv):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    if result.returncode:
        raise Conflict("A required local command failed")
    return result.stdout


def desired_service(hostname, upstream):
    return {
        "TCP": {"443": {"HTTPS": True}},
        "Web": {hostname + ":443": {"Handlers": {"/": {"Proxy": upstream}}}},
    }


def specs(suffix, webui_root, webui_user="hermes-agent"):
    if (not os.path.isabs(webui_root) or os.path.normpath(webui_root) != webui_root
            or webui_root.startswith("//") or webui_root == "/" or re.search(r"\s", webui_root)):
        raise Conflict("The WebUI root must be a canonical absolute path")
    return [
        ("svc:hermes", "hermes." + suffix, "http://127.0.0.1:9119",
         "hermes-agent-dashboard.service", "dashboard", "hermes-agent"),
        ("svc:webui-hermes", "webui-hermes." + suffix, "http://127.0.0.1:8787",
         "hermes-webui.service", webui_root + "/source/server.py", webui_user),
    ]


def inspect_config(config, advertised, services):
    if not isinstance(config, dict) or not isinstance(advertised, list):
        raise Conflict("Invalid Tailscale configuration")
    entries = config.get("Services") or {}
    if not isinstance(entries, dict):
        raise Conflict("Invalid Tailscale Services configuration")
    foreground = config.get("Foreground") or {}
    if not isinstance(foreground, dict):
        raise Conflict("Invalid foreground Serve configuration")
    result = {}
    for name, hostname, upstream, _, _, _ in services:
        if (config.get("AllowFunnel") or {}).get(hostname + ":443"):
            raise Conflict("A selected Service permits public Funnel")
        if any(name in (session.get("Services") or {}) for session in foreground.values()):
            raise Conflict("A selected Service has foreground configuration")
        expected = desired_service(hostname, upstream)
        if name in entries and entries[name] != expected:
            raise Conflict("A selected Service has conflicting listener or handler configuration")
        if name not in entries and name in advertised:
            raise Conflict("A selected Service is advertised without its expected configuration")
        result[name] = (name in entries, name in advertised)
    return result


def root_owned_file(path):
    path = Path(path)
    if not path.is_absolute():
        raise Conflict("A managed service path is not absolute")
    for parent in (path.parent, *path.parent.parents):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise Conflict("A managed service path has an unsafe ancestor")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_nlink != 1:
            raise Conflict("A managed service file is not root controlled")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise Conflict("A managed service file exceeds the supported size")
        return data.decode("utf-8")
    finally:
        if fd >= 0:
            os.close(fd)


def verify_webui_entrypoint(path, uid):
    """Verify the checkout under the WebUI runtime owner's control.

    The runtime user can change the code it executes. This check excludes
    third-party writers and path aliases at inspection time. It does not
    authenticate checkout contents or protect against the runtime user.
    """
    path = Path(path)
    if (uid == 0 or not path.is_absolute() or path.name != "server.py"
            or path.parent.name != "source" or ".." in path.parts):
        raise Conflict("The WebUI entry point is not recognized")
    source = path.parent
    for parent in source.parents:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise Conflict("The WebUI installation has an unsafe ancestor")
    info = source.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
        raise Conflict("The WebUI checkout has an unsafe owner or mode")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
                or info.st_mode & 0o022 or info.st_nlink != 1):
            raise Conflict("The WebUI entry point has an unsafe owner or mode")
    finally:
        os.close(fd)


def verify_unit_and_argv(unit, marker, port, user, properties, unit_content, args, wrapper, launcher):
    fragment = "/etc/systemd/system/" + unit
    expected_marker = "# Managed by marcomc.hermes_agent" if marker == "dashboard" else "# Managed by marcomc.hermes_webui"
    if (properties.get("Id") != unit or properties.get("LoadState") != "loaded"
            or properties.get("ActiveState") != "active" or properties.get("Type") != "simple"
            or properties.get("User") != user or properties.get("FragmentPath") != fragment
            or properties.get("DropInPaths") != "" or not unit_content.startswith(expected_marker + "\n")):
        raise Conflict("A managed upstream systemd unit is not recognized")
    if marker == "dashboard":
        expected = ["/usr/local/bin/hermes", "dashboard", "--host", "127.0.0.1",
                    "--port", str(port), "--no-open", "--skip-build"]
        if shlex.split(wrapper, comments=True) != [
            "exec", "/usr/local/lib/hermes-agent/.hermes/bin/hermes", "$@"
        ]:
            raise Conflict("The dashboard launcher is not recognized")
        tokens = shlex.split(launcher, comments=True)
        if (len(tokens) != 6 or tokens[0] != "exec" or tokens[2:4] != ["-I", "-c"]
                or tokens[5] != "$@" or len(args) != 11
                or args[:4] != [tokens[1], "-I", "-c", tokens[4]]
                or args[4:] != expected[1:]):
            raise Conflict("The dashboard process does not match its managed launcher")
    else:
        # The marker is the ordinary entry point from the configured root.
        root = os.path.dirname(os.path.dirname(marker))
        ordinary = [args[0], "-B", marker] if args else []
        managed = [args[0], "-B", root + "/python/managed-overlay.py", root + "/source"] if args else []
        if not args or args not in (ordinary, managed):
            raise Conflict("The WebUI process does not match its managed launcher")
        expected = args
    expected_command = " ".join(expected)
    unit_commands = [line[10:] for line in unit_content.splitlines() if line.startswith("ExecStart=")]
    effective = properties.get("ExecStart", "")
    if (unit_commands != [expected_command]
            or not effective.startswith("{ path=" + expected[0] + " ; argv[]=" + expected_command + " ; ")):
        raise Conflict("A managed upstream systemd command does not match the running process")


def listener_identity(unit, marker, port, user):
    output = command([
        "/usr/bin/systemctl", "show", unit,
        "--property=Id,LoadState,ActiveState,Type,User,FragmentPath,DropInPaths,ExecStart,ControlGroup,MainPID",
    ])
    properties = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    pid = int(properties.get("MainPID", "0"))
    if pid <= 1:
        raise Conflict("A managed upstream service is inactive")
    process = Path("/proc") / str(pid)
    user_uid = pwd.getpwnam(user).pw_uid
    if process.stat().st_uid != user_uid:
        raise Conflict("A managed upstream process has an unexpected user")
    raw_args = (process / "cmdline").read_bytes().split(b"\0")
    if not raw_args or raw_args[-1] != b"" or any(not arg for arg in raw_args[:-1]):
        raise Conflict("A managed upstream process has invalid arguments")
    args = [os.fsdecode(arg) for arg in raw_args[:-1]]
    unit_content = root_owned_file("/etc/systemd/system/" + unit)
    wrapper = root_owned_file("/usr/local/bin/hermes") if marker == "dashboard" else ""
    launcher = root_owned_file("/usr/local/lib/hermes-agent/.hermes/bin/hermes") if marker == "dashboard" else ""
    verify_unit_and_argv(unit, marker, port, user, properties, unit_content, args, wrapper, launcher)
    if marker != "dashboard":
        root = os.path.dirname(os.path.dirname(marker))
        verify_webui_entrypoint(marker, user_uid)
        if len(args) == 4:
            root_owned_file(root + "/python/managed-overlay.py")
    executable = process / "exe"
    info = executable.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
            or not os.path.samefile(executable, args[0])):
        raise Conflict("A managed upstream executable is not recognized")
    expected_cgroup = "0::" + properties.get("ControlGroup", "")
    if not properties.get("ControlGroup") or expected_cgroup not in (process / "cgroup").read_text().splitlines():
        raise Conflict("A managed upstream process is outside its systemd unit")
    sockets = set()
    for fd in (process / "fd").iterdir():
        try:
            sockets.add(os.readlink(fd))
        except FileNotFoundError:
            pass
    matches = []
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        host, number = fields[1].split(":")
        if fields[3] == "0A" and int(number, 16) == port:
            matches.append((socket.inet_ntoa(struct.pack("=I", int(host, 16))), fields[9]))
    tcp6 = Path("/proc/net/tcp6")
    if tcp6.exists():
        for line in tcp6.read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "0A" and int(fields[1].split(":")[1], 16) == port:
                raise Conflict("An unexpected IPv6 listener occupies a managed port")
    if (len(matches) != 1 or matches[0][0] != "127.0.0.1"
            or "socket:[" + matches[0][1] + "]" not in sockets):
        raise Conflict("The expected service does not exclusively own its loopback listener")
    if int(command(["/usr/bin/systemctl", "show", unit, "--property=MainPID", "--value"]).strip()) != pid:
        raise Conflict("A managed upstream restarted during inspection")
    return pid


def verify_connected_peer(sock, service):
    """Authenticate the accepted server socket before HTTP sends any bytes."""
    _, _, _, unit, marker, user = service
    port = int(service[2].rsplit(":", 1)[1])
    local = sock.getsockname()
    peer = sock.getpeername()
    if local[0] != "127.0.0.1" or peer != ("127.0.0.1", port):
        raise Conflict("The connected upstream is not the expected loopback endpoint")
    pid = listener_identity(unit, marker, port, user)

    def address(value):
        host, number = value.split(":")
        return socket.inet_ntoa(struct.pack("=I", int(host, 16))), int(number, 16)

    # The kernel can expose an established socket before accept assigns its inode.
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        matches = []
        for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "01" and address(fields[1]) == peer and address(fields[2]) == local:
                matches.append(fields[9])
        if len(matches) > 1:
            break
        if matches and matches[0] != "0":
            expected = "socket:[" + matches[0] + "]"
            for fd in (Path("/proc") / str(pid) / "fd").iterdir():
                try:
                    if os.readlink(fd) == expected:
                        return
                except FileNotFoundError:
                    pass
            break
        time.sleep(0.02)
    raise Conflict("The connected upstream socket is not owned by the managed process")


class VerifiedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def http_open(self, request):
        service = self.service

        class VerifiedConnection(http.client.HTTPConnection):
            def connect(self):
                super().connect()
                try:
                    verify_connected_peer(self.sock, service)
                except BaseException:
                    self.close()
                    raise

        return self.do_open(VerifiedConnection, request)


def probe(service, positive=True):
    _, hostname, upstream, unit, marker, user = service
    port = int(upstream.rsplit(":", 1)[1])
    listener_identity(unit, marker, port, user)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(), VerifiedHTTPHandler(service))
    paths = ["/api/health", "/api/config"] if port == 9119 else ["/health", "/api/sessions"]
    for path in paths:
        request = urllib.request.Request(upstream + path, headers={"Host": hostname})
        try:
            with opener.open(request, timeout=5) as response:
                status, body = response.status, response.read(65537)
        except urllib.error.HTTPError as error:
            status, body = error.code, b""
            error.close()
        if path in ("/api/sessions", "/api/config"):
            if status != 401:
                raise Conflict("A managed upstream must reject anonymous access")
        else:
            if status != 200 or len(body) > 65536:
                raise Conflict("A managed upstream health check failed")
            health = json.loads(body)
            if (port == 9119 and health.get("auth_required") is not True
                    or port == 8787 and health.get("status") != "ok"):
                raise Conflict("A managed upstream reported an unexpected health state")
    if positive:
        prove_authenticated(opener, hostname, upstream, port)
    listener_identity(unit, marker, port, user)


def prove_authenticated(opener, hostname, upstream, port):
    if port == 9119:
        username = CREDENTIALS.get("desktop_user", "")
        password = CREDENTIALS.get("desktop_password", "")
        if not username or not password:
            raise Conflict("Desktop authentication proof requires an operator-provided username and password")
        prove_desktop_session(opener, hostname, upstream, username, password)
        return
    password = CREDENTIALS.get("webui_password", "")
    if not password:
        raise Conflict("WebUI authentication proof requires an operator-provided password")
    jar = http.cookiejar.CookieJar()
    session = opener
    session.add_handler(urllib.request.HTTPCookieProcessor(jar))
    def webui_json(request):
        try:
            with session.open(request, timeout=5) as response:
                body = response.read(65537)
                if response.status != 200 or len(body) > 65536:
                    raise Conflict("WebUI authentication response is invalid")
        except urllib.error.HTTPError as error:
            error.close()
            raise Conflict("WebUI authentication request failed") from None
        except (OSError, urllib.error.URLError, http.client.HTTPException):
            raise Conflict("WebUI authentication transport failed") from None
        try:
            result = json.loads(body)
        except (ValueError, UnicodeError):
            raise Conflict("WebUI authentication response is invalid") from None
        if not isinstance(result, dict):
            raise Conflict("WebUI authentication response is invalid")
        return result

    def webui_request(path, data=None):
        return urllib.request.Request(upstream + path, data=data,
                                      headers={"Host": hostname, "Content-Type": "application/json"})

    try:
        result = webui_json(webui_request("/api/auth/login", json.dumps({"password": password}).encode()))
        if result.get("ok") is not True:
            raise Conflict("WebUI authenticated login failed")
        if not list(jar):
            raise Conflict("WebUI login did not return a session cookie")
        if not isinstance(webui_json(webui_request("/api/sessions")).get("sessions"), list):
            raise Conflict("WebUI authenticated session request failed")
    finally:
        if list(jar) and webui_json(webui_request("/api/auth/logout", b"{}")).get("ok") is not True:
            raise Conflict("WebUI authentication proof logout failed")


def desktop_session_cookies(headers):
    """Retain usable session cookies for cleanup even when another is invalid."""
    names = ("hermes_session_at", "hermes_session_rt", "hermes_session_provider")
    allowed = {prefix + name for prefix in ("", "__Host-", "__Secure-") for name in names}
    selected = {}
    values = headers.get_all("Set-Cookie", [])
    valid = len(values) <= 32 and sum(len(value) for value in values) <= 32768
    for value in values[:32]:
        if len(value) > 4096:
            valid = False
            continue
        cookie = SimpleCookie()
        try:
            cookie.load(value)
        except CookieError:
            valid = False
            continue
        declared = value.split("=", 1)[0].strip()
        if declared in allowed and declared not in cookie:
            valid = False
        for name, morsel in cookie.items():
            if name in allowed:
                if name in selected or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", morsel.value):
                    valid = False
                    continue
                selected[name] = morsel.value
    access = any(name in selected for name in ("hermes_session_at", "__Host-hermes_session_at",
                                               "__Secure-hermes_session_at"))
    return "; ".join(name + "=" + value for name, value in selected.items()), valid and access


def prove_desktop_session(session, hostname, upstream, username, password):
    # Connect only to the inspected loopback listener. Secure cookies represent the
    # external HTTPS origin and are explicitly scoped to these local probe requests.
    headers = {"Host": hostname, "Origin": "https://" + hostname, "Content-Type": "application/json"}

    def request(path, data=None, cookie=None):
        request_headers = dict(headers)
        if cookie:
            request_headers["Cookie"] = cookie
        req = urllib.request.Request(upstream + path, data=data, headers=request_headers)
        try:
            return session.open(req, timeout=5)
        except urllib.error.HTTPError as error:
            # Do not expose response bodies, redirect locations or credentials.
            return error
        except (OSError, urllib.error.URLError, http.client.HTTPException):
            raise Conflict("Desktop authentication transport failed") from None

    def bounded(response):
        body = response.read(65537)
        if len(body) > 65536:
            raise Conflict("Desktop authentication response exceeds the supported size")
        return body

    cookie = None
    try:
        payload = json.dumps({"provider": "basic", "username": username, "password": password}).encode()
        with request("/auth/password-login", payload) as response:
            cookie, valid = desktop_session_cookies(response.headers)
            if response.status != 200 or not valid:
                raise Conflict("Desktop authenticated login failed")
            try:
                result = json.loads(bounded(response))
            except (ValueError, UnicodeError):
                raise Conflict("Desktop login returned an invalid response") from None
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise Conflict("Desktop authenticated login failed")
        for path in ("/api/auth/me", "/api/config"):
            with request(path, cookie=cookie) as response:
                if response.status != 200:
                    raise Conflict("Desktop authenticated request failed")
                try:
                    result = json.loads(bounded(response))
                except (ValueError, UnicodeError):
                    raise Conflict("Desktop authenticated response is invalid") from None
                if not isinstance(result, dict):
                    raise Conflict("Desktop authenticated response is invalid")
                if path == "/api/auth/me" and (result.get("provider") != "basic"
                                                or result.get("user_id") != username):
                    raise Conflict("Desktop authenticated identity does not match")
    finally:
        if cookie:
            with request("/auth/logout", b"{}", cookie) as response:
                bounded(response)
                # Hermes returns a 302 to /login. Never follow it.
                if response.status != 302 or response.headers.get("Location") != "/login":
                    raise Conflict("Desktop authentication proof logout failed")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def read_state(services):
    config, etag = api("GET", "serve-config")
    config = {} if config is None else config
    prefs, _ = api("GET", "prefs")
    if not isinstance(prefs, dict):
        raise Conflict("Invalid Tailscale preferences")
    advertised = prefs.get("AdvertiseServices") or []
    state = inspect_config(config, advertised, services)
    return config, etag, advertised, state


def legacy_entries(config, node, services):
    """Accept only the exact old node routes, with no other handler on either port."""
    result = []
    for port, service in zip(("8443", "443"), services):
        key = node + ":" + port
        tcp = config.get("TCP") or {}
        web = config.get("Web") or {}
        funnel = config.get("AllowFunnel") or {}
        matching = [host for host in web if host.endswith(":" + port)]
        public = any(value for host, value in funnel.items() if host.endswith(":" + port))
        if public:
            raise Conflict("A legacy listener permits public Funnel")
        if port not in tcp and not matching:
            continue
        if (tcp.get(port) != {"HTTPS": True} or matching != [key]
                or web.get(key) != {"Handlers": {"/": {"Proxy": service[2]}}}):
            raise Conflict("A legacy node listener differs from the expected route")
        if config.get("Foreground"):
            raise Conflict("Foreground Serve configuration prevents legacy migration")
        result.append((port, key))
    return result


def write_config(config, etag, *, exclusive):
    if not exclusive:
        raise Conflict("Route changes require an exclusive Tailscale administration window")
    if not etag:
        raise Conflict("Tailscale does not provide a Serve configuration ETag")
    api("POST", "serve-config", config, etag)


def require_webui_unpublished(services):
    config, _, _, state = read_state(services)
    if any(state["svc:webui-hermes"]):
        raise Conflict("Withdraw the WebUI Service before stopping its listener")
    pending = [config]
    while pending:
        current = pending.pop()
        if not isinstance(current, dict):
            raise Conflict("Unrecognized Serve configuration")
        for collection in ("Foreground", "Services"):
            entries = current.get(collection) or {}
            if not isinstance(entries, dict):
                raise Conflict("Unrecognized Serve configuration")
            pending.extend(entries.values())
        web = current.get("Web") or {}
        tcp = current.get("TCP") or {}
        if not isinstance(web, dict) or not isinstance(tcp, dict):
            raise Conflict("Unrecognized Serve configuration")
        for server in web.values():
            if not isinstance(server, dict) or not isinstance(server.get("Handlers"), dict):
                raise Conflict("Unrecognized Serve handler configuration")
            for handler in server["Handlers"].values():
                if not isinstance(handler, dict):
                    raise Conflict("Unrecognized Serve handler")
                if "Proxy" in handler:
                    require_safe_target(handler["Proxy"], is_url=True)
                elif not set(handler).issubset({"Path", "Text"}):
                    raise Conflict("Unrecognized Serve handler")
        for listener in tcp.values():
            if not isinstance(listener, dict):
                raise Conflict("Unrecognized Serve TCP listener")
            if "TCPForward" in listener:
                require_safe_target(listener["TCPForward"], is_url=False)
            if not set(listener).issubset({"HTTP", "HTTPS", "TCPForward", "TerminateTLS"}):
                raise Conflict("Unrecognized Serve TCP listener")


def require_safe_target(target, *, is_url):
    """Reject the WebUI port and ambiguous proxy or TCP target syntax."""
    if not isinstance(target, str) or not target or any(c.isspace() for c in target):
        raise Conflict("Unrecognized Serve upstream")
    try:
        parsed = urllib.parse.urlsplit(target if is_url else "tcp://" + target)
        if (parsed.scheme not in ({"http", "https", "https+insecure"} if is_url else {"tcp"})
                or not parsed.hostname or parsed.username is not None or parsed.password is not None
                or any(c in target for c in "{}%") or parsed.query or parsed.fragment
                or not is_url and parsed.path):
            raise ValueError
        port = parsed.port
        if port is None:
            if not is_url:
                raise ValueError
            port = 80 if parsed.scheme == "http" else 443
    except ValueError as exc:
        raise Conflict("Unrecognized Serve upstream") from exc
    if port == 8787:
        raise Conflict("Withdraw all WebUI routes before stopping its listener")


def reconcile(services, node, migrate, apply, preview=False, exclusive=False):
    config, _, _, state = read_state(services)
    deferred = []
    for service in services:
        if preview:
            active = subprocess.run(
                ["/usr/bin/systemctl", "is-active", service[3]],
                capture_output=True, text=True, timeout=10, check=False,
            )
            if active.stdout.strip() in ("inactive", "failed", "unknown"):
                deferred.append(service[0])
                continue
            if active.returncode:
                raise Conflict("Unable to inspect a managed upstream service")
        probe(service, positive=not preview)
    legacy_pending = bool(legacy_entries(config, node, services)) if migrate else False
    pending = any(not all(value) for value in state.values())
    if migrate and legacy_pending and pending:
        raise Conflict("Publish and verify both Services before migrating legacy routes")
    if not apply:
        return pending or legacy_pending or bool(deferred), deferred
    needs_write = any(not value[0] for value in state.values()) or legacy_pending
    if needs_write and not exclusive:
        raise Conflict("Route changes require an exclusive Tailscale administration window")
    changed = False
    # Advertisement is deliberately operator-managed because preferences have no CAS.
    for service in services:
        name, hostname, upstream, _, _, _ = service
        for candidate in services:
            probe(candidate)
        config, etag, prefs_before, state = read_state(services)
        present, advertised = state[name]
        if not present:
            updated = copy.deepcopy(config)
            if updated.get("Services") is None:
                updated["Services"] = {}
            updated["Services"][name] = desired_service(hostname, upstream)
            _, current_etag, prefs_current, current_state = read_state(services)
            if current_etag != etag or current_state != state or prefs_current != prefs_before:
                raise Conflict("Service state changed before configuration publication")
            write_config(updated, etag, exclusive=exclusive)
            changed = True
        _, _, prefs_after, current = read_state(services)
        if not current[name][0] or current[name][1] != advertised or prefs_after != prefs_before:
            raise Conflict("Service configuration or advertisement changed during reconciliation")
    config, etag, _, state = read_state(services)
    if not all(value[0] for value in state.values()):
        raise Conflict("Service configuration did not converge")
    if migrate:
        for port, key in legacy_entries(config, node, services):
            for candidate in services:
                probe(candidate)
            config, etag, prefs_before, state = read_state(services)
            if not all(all(value) for value in state.values()):
                raise Conflict("Service publication changed before legacy migration")
            entries = legacy_entries(config, node, services)
            if (port, key) not in entries:
                continue
            updated = copy.deepcopy(config)
            del updated["TCP"][port]
            del updated["Web"][key]
            _, current_etag, prefs_current, current_state = read_state(services)
            if current_etag != etag or current_state != state or prefs_current != prefs_before:
                raise Conflict("Service state changed before legacy migration")
            write_config(updated, etag, exclusive=exclusive)
            changed = True
            _, _, prefs_after, _ = read_state(services)
            if prefs_after != prefs_before:
                raise Conflict("Advertisement changed during legacy migration")
        config, _, _, _ = read_state(services)
        if legacy_entries(config, node, services):
            raise Conflict("Legacy route migration did not converge")
    deferred.extend(name for name, value in state.items() if not value[1])
    return changed, deferred


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials-file", default="")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--exclusive-administration", action="store_true")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--require-webui-unpublished", action="store_true")
    parser.add_argument("--migrate-legacy", action="store_true")
    parser.add_argument("--suffix", default="")
    parser.add_argument("--webui-root", default="/usr/local/lib/hermes-webui")
    parser.add_argument("--webui-user", default="hermes-agent")
    args = parser.parse_args()
    global CREDENTIALS
    if args.credentials_file:
        CREDENTIALS = read_credentials(args.credentials_file)
    elif args.apply:
        raise Conflict("An absolute protected credential file is required")
    status = json.loads(command(["/usr/bin/tailscale", "status", "--json"]))
    if args.preview and status.get("BackendState") != "Running":
        print(json.dumps({"changed": True, "deferred": ["Tailscale login"]}))
        return
    if status.get("BackendState") != "Running" or "tag:piserv" not in (status["Self"].get("Tags") or []):
        raise Conflict("The connected node must carry tag:piserv")
    suffix = status["CurrentTailnet"]["MagicDNSSuffix"]
    if not re.fullmatch(r"[a-z0-9.-]+\.ts\.net", suffix) or args.suffix and args.suffix != suffix:
        raise Conflict("The configured Tailnet suffix does not match the connected node")
    node = status["Self"]["DNSName"].rstrip(".")
    if not node.endswith("." + suffix):
        raise Conflict("The node DNS name does not match the Tailnet suffix")
    services = specs(suffix, args.webui_root, args.webui_user)
    if args.require_webui_unpublished:
        require_webui_unpublished(services)
        print(json.dumps({"changed": False, "deferred": []}))
        return
    if args.apply and args.preview:
        raise Conflict("Apply and preview cannot be combined")
    if not args.apply:
        changed, deferred = reconcile(services, node, args.migrate_legacy, False, args.preview)
    else:
        fd = os.open("/run/lock/piserv-hermes-tailscale-services.lock",
                     os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            metadata = os.fstat(fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
                    or metadata.st_nlink != 1 or metadata.st_mode & 0o077):
                raise Conflict("Unsafe Service reconciliation lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            changed, deferred = reconcile(services, node, args.migrate_legacy, True, exclusive=args.exclusive_administration)
        finally:
            os.close(fd)
    print(json.dumps({"changed": bool(changed), "deferred": deferred}))


if __name__ == "__main__":
    try:
        main()
    except Conflict as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("Unable to validate the local Tailscale or upstream state", file=sys.stderr)
        sys.exit(1)
