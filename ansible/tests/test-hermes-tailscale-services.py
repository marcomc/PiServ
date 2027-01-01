"""Offline regression tests for Hermes Tailscale Service reconciliation."""

import copy
import importlib.util
import io
import json
import multiprocessing
import os
import socketserver
import shlex
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[1] / "files/hermes-tailscale-services.py"
SPEC = importlib.util.spec_from_file_location("hermes_tailscale_services", SOURCE)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class UnixHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("ETag", "actual-revision")
        self.end_headers()
        self.wfile.write(b'{"Services": {}}')

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200 if self.headers.get("If-Match") == "actual-revision" else 412)
        self.end_headers()
        self.wfile.write(b'{}')


def unix_daemon(path, ready):
    with socketserver.UnixStreamServer(path, UnixHandler) as server:
        ready.set()
        server.serve_forever()


class FakeDaemon:
    def __init__(self):
        self.config = {"TCP": {"22": {"TCPForward": "localhost:22"}}, "Other": "keep"}
        self.advertised = ["svc:other"]
        self.revision = 1
        self.writes = []
        self.race = False

    def api(self, method, endpoint, body=None, etag=None):
        if method == "GET":
            if endpoint == "serve-config":
                return copy.deepcopy(self.config), str(self.revision)
            if endpoint == "prefs":
                return {"AdvertiseServices": self.advertised[:]}, None
        if method == "POST" and endpoint == "serve-config":
            if self.race or etag != str(self.revision):
                raise MODULE.Conflict("precondition failed")
            self.config = copy.deepcopy(body)
            self.revision += 1
            self.writes.append("config")
            return None, None
        raise AssertionError("Unexpected API call")

    def command(self, argv):
        if argv[:3] != ["/usr/bin/tailscale", "serve", "advertise"]:
            raise AssertionError("Unexpected command")
        self.advertised.append(argv[3])
        self.writes.append("advertise")
        return ""


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.services = MODULE.specs("example.ts.net", "/opt/webui")
        self.daemon = FakeDaemon()
        self.api = patch.object(MODULE, "api", self.daemon.api)
        self.command = patch.object(MODULE, "command", self.daemon.command)
        self.probe = patch.object(MODULE, "probe")
        for item in (self.api, self.command, self.probe):
            item.start()
            self.addCleanup(item.stop)

    def test_create_and_converge_without_touching_other_state(self):
        self.assertEqual(MODULE.reconcile(self.services, "node.example.ts.net", False, False), (True, []))
        self.assertEqual(self.daemon.writes, [])
        self.assertEqual(MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True), (True, [service[0] for service in self.services]))
        self.assertEqual(self.daemon.config["TCP"], {"22": {"TCPForward": "localhost:22"}})
        self.assertEqual(self.daemon.config["Other"], "keep")
        self.assertEqual(self.daemon.advertised, ["svc:other"])
        self.assertEqual(self.daemon.writes, ["config", "config"])
        self.daemon.writes.clear()
        expected = [service[0] for service in self.services]
        self.assertEqual(MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True), (False, expected))
        self.assertEqual(self.daemon.writes, [])

    def test_second_service_conflict_prevents_first_write(self):
        name, hostname, upstream, _, _, _ = self.services[1]
        wrong = MODULE.desired_service(hostname, upstream)
        wrong["TCP"]["443"] = {"HTTP": True}
        self.daemon.config["Services"] = {name: wrong}
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_extra_path_and_unadvertised_drift_are_rejected(self):
        name, hostname, upstream, _, _, _ = self.services[0]
        for change in ("path", "http", "extra", "tun"):
            with self.subTest(change=change):
                wrong = MODULE.desired_service(hostname, upstream)
                if change == "path":
                    wrong["Web"][hostname + ":443"]["Handlers"]["/extra"] = {"Proxy": upstream}
                elif change == "http":
                    wrong["TCP"]["443"] = {"HTTP": True}
                elif change == "extra":
                    wrong["TCP"]["8443"] = {"HTTPS": True}
                else:
                    wrong["Tun"] = True
                self.daemon.config["Services"] = {name: wrong}
                with self.assertRaises(MODULE.Conflict):
                    MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
                self.assertEqual(self.daemon.writes, [])

    def test_advertised_without_configuration_and_foreground_rejected(self):
        self.daemon.advertised.append(self.services[0][0])
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.daemon.advertised.pop()
        self.daemon.config["Foreground"] = {"session": {"Services": {self.services[0][0]: {}}}}
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_upstream_failure_and_conditional_write_conflict(self):
        with patch.object(MODULE, "probe", side_effect=[None, MODULE.Conflict("wrong listener")]):
            with self.assertRaises(MODULE.Conflict):
                MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_exclusive_window_required_before_writing(self):
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", False, True)
        self.assertEqual(self.daemon.writes, [])

    def test_removed_unadvertised_route_never_recreated_without_exclusive_window(self):
        self.daemon.config["Services"] = {
            name: MODULE.desired_service(hostname, upstream)
            for name, hostname, upstream, _, _, _ in self.services
        }
        original_api = self.daemon.api
        config_reads = 0

        def remove_during_reconciliation(method, endpoint, body=None, etag=None):
            nonlocal config_reads
            if method == "GET" and endpoint == "serve-config":
                config_reads += 1
                if config_reads == 4:
                    del self.daemon.config["Services"][self.services[1][0]]
                    self.daemon.revision += 1
            return original_api(method, endpoint, body, etag)

        with patch.object(MODULE, "api", side_effect=remove_during_reconciliation):
            with self.assertRaisesRegex(MODULE.Conflict, "exclusive Tailscale administration"):
                MODULE.reconcile(self.services, "node.example.ts.net", False, True)
        self.assertEqual(self.daemon.writes, [])
        self.assertNotIn(self.services[1][0], self.daemon.config["Services"])
        self.assertEqual(self.daemon.advertised, ["svc:other"])

    def test_new_legacy_route_never_removed_without_exclusive_window(self):
        node = "node.example.ts.net"
        self.daemon.config["Services"] = {
            name: MODULE.desired_service(hostname, upstream)
            for name, hostname, upstream, _, _, _ in self.services
        }
        self.daemon.advertised.extend(service[0] for service in self.services)
        original_api = self.daemon.api
        config_reads = 0

        def add_during_reconciliation(method, endpoint, body=None, etag=None):
            nonlocal config_reads
            if method == "GET" and endpoint == "serve-config":
                config_reads += 1
                if config_reads == 6:
                    self.daemon.config["TCP"]["8443"] = {"HTTPS": True}
                    self.daemon.config["Web"] = {
                        node + ":8443": {"Handlers": {"/": {"Proxy": self.services[0][2]}}}
                    }
                    self.daemon.revision += 1
            return original_api(method, endpoint, body, etag)

        with patch.object(MODULE, "api", side_effect=add_during_reconciliation):
            with self.assertRaisesRegex(MODULE.Conflict, "exclusive Tailscale administration"):
                MODULE.reconcile(self.services, node, True, True)
        self.assertEqual(self.daemon.writes, [])
        self.assertIn("8443", self.daemon.config["TCP"])

    def test_advertisement_race_stops_before_route_write(self):
        original_api = self.daemon.api
        preference_reads = 0

        def racing_api(method, endpoint, body=None, etag=None):
            nonlocal preference_reads
            if method == "GET" and endpoint == "prefs":
                preference_reads += 1
                if preference_reads == 3:
                    self.daemon.advertised.append("svc:unrelated-new")
            return original_api(method, endpoint, body, etag)

        with patch.object(MODULE, "api", side_effect=racing_api):
            with self.assertRaises(MODULE.Conflict):
                MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])
        self.assertIn("svc:unrelated-new", self.daemon.advertised)
        self.daemon.race = True
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_legacy_migration_is_explicit_and_preserves_other_routes(self):
        node = "node.example.ts.net"
        self.daemon.config["TCP"].update({"8443": {"HTTPS": True}, "443": {"HTTPS": True}})
        self.daemon.config["Web"] = {
            node + ":8443": {"Handlers": {"/": {"Proxy": self.services[0][2]}}},
            node + ":443": {"Handlers": {"/": {"Proxy": self.services[1][2]}}},
            "other.example.ts.net:22": {"Handlers": {"/": {"Text": "keep"}}},
        }
        MODULE.reconcile(self.services, node, False, True, exclusive=True)
        self.assertIn("443", self.daemon.config["TCP"])
        self.daemon.advertised.extend(service[0] for service in self.services)
        MODULE.reconcile(self.services, node, True, True, exclusive=True)
        self.assertNotIn("443", self.daemon.config["TCP"])
        self.assertNotIn("8443", self.daemon.config["TCP"])
        self.assertIn("other.example.ts.net:22", self.daemon.config["Web"])
        self.assertEqual(MODULE.reconcile(self.services, node, True, True, exclusive=True), (False, []))

    def test_legacy_conflict_rejected_before_publication(self):
        self.daemon.config["TCP"]["443"] = {"HTTPS": True}
        self.daemon.config["Web"] = {"node.example.ts.net:443": {"Handlers": {"/": {"Proxy": "http://other"}}}}
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", True, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_migration_requires_previously_published_services(self):
        node = "node.example.ts.net"
        self.daemon.config["TCP"]["443"] = {"HTTPS": True}
        self.daemon.config["Web"] = {
            node + ":443": {"Handlers": {"/": {"Proxy": self.services[1][2]}}}
        }
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, node, True, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_no_unconditional_write_without_etag(self):
        with self.assertRaises(MODULE.Conflict):
            MODULE.write_config({}, None, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_write_requires_exclusive_window_at_mutation_boundary(self):
        with self.assertRaisesRegex(MODULE.Conflict, "exclusive Tailscale administration"):
            MODULE.write_config({}, "1", exclusive=False)
        self.assertEqual(self.daemon.writes, [])

    def test_retirement_requires_withdrawal_of_only_webui_routes(self):
        MODULE.require_webui_unpublished(self.services)
        name, hostname, upstream, _, _, _ = self.services[1]
        self.daemon.config["Services"] = {name: MODULE.desired_service(hostname, upstream)}
        with self.assertRaises(MODULE.Conflict):
            MODULE.require_webui_unpublished(self.services)
        del self.daemon.config["Services"]
        self.daemon.config["Foreground"] = {
            "session": {"Web": {"node.example.ts.net:443": {
                "Handlers": {"/extra": {"Proxy": upstream + "/extra"}}
            }}}
        }
        with self.assertRaises(MODULE.Conflict):
            MODULE.require_webui_unpublished(self.services)
        self.assertEqual(self.daemon.writes, [])

    def test_retirement_scans_all_services_and_upstream_aliases(self):
        targets = ["http://localhost:8787", "http://127.0.0.2:8787/x",
                   "http://[::1]:8787", "https+insecure://example:8787/path",
                   "http://{dynamic}:1234", "http://example:bad", "unix:/tmp/sock"]
        for target in targets:
            for foreground in (False, True):
                with self.subTest(target=target, foreground=foreground):
                    route = {"Services": {"svc:other": {"Web": {"other:443": {
                        "Handlers": {"/": {"Proxy": target}}
                    }}}}}
                    self.daemon.config = {"Foreground": {"session": route}} if foreground else route
                    with self.assertRaises(MODULE.Conflict):
                        MODULE.require_webui_unpublished(self.services)
        self.daemon.config = {"Services": {"svc:other": {"TCP": {"443": {
            "TCPForward": "localhost:8787"
        }}}}}
        with self.assertRaises(MODULE.Conflict):
            MODULE.require_webui_unpublished(self.services)
        self.daemon.config = {"Services": {"svc:other": {"Web": {"other:443": {
            "Handlers": {"/": {"Proxy": "http://localhost:9120"}}
        }}}}}
        MODULE.require_webui_unpublished(self.services)
        self.assertEqual(self.daemon.writes, [])

    def test_retirement_checks_are_independent_of_active_state(self):
        playbook = (SOURCE.parents[1] / "playbooks/hermes-webui.yml").read_text()
        start = playbook.index("    - name: Inspect Tailscale before retiring")
        end = playbook.index("    - name: Configure the loopback WebUI", start)
        retirement = playbook[start:end]
        self.assertIn("--require-webui-unpublished", retirement)
        self.assertNotIn("ActiveState", retirement)
        self.assertNotIn("piserv_hermes_webui_activity", retirement)
        self.assertNotIn("inactive", retirement)
        self.assertNotIn("failed", retirement)
        for _service_state in ("inactive", "failed"):
            self.daemon.config["Services"] = {
                self.services[1][0]: MODULE.desired_service(self.services[1][1], self.services[1][2])
            }
            with self.assertRaises(MODULE.Conflict):
                MODULE.require_webui_unpublished(self.services)

    def test_public_funnel_is_rejected(self):
        self.daemon.config["AllowFunnel"] = {self.services[1][1] + ":443": True}
        with self.assertRaises(MODULE.Conflict):
            MODULE.reconcile(self.services, "node.example.ts.net", False, True, exclusive=True)
        self.assertEqual(self.daemon.writes, [])

    def test_preview_defers_inactive_units_without_writes(self):
        with patch.object(MODULE, "probe") as probe, patch.object(MODULE.subprocess, "run") as run:
            run.return_value.stdout = "inactive\n"
            run.return_value.returncode = 3
            changed, deferred = MODULE.reconcile(
                self.services, "node.example.ts.net", False, False, preview=True
            )
        self.assertTrue(changed)
        self.assertEqual(deferred, [service[0] for service in self.services])
        self.assertEqual(self.daemon.writes, [])
        probe.assert_not_called()


class ProcessIdentityTests(unittest.TestCase):
    def setUp(self):
        self.bootstrap = "private bootstrap fixture 'does not appear in diagnostics'"
        self.python = "/var/lib/hermes-agent/tools/python-fixture/bin/python3"
        self.wrapper = '#!/bin/sh\nexec /usr/local/lib/hermes-agent/.hermes/bin/hermes "$@"\n'
        self.launcher = "exec " + shlex.quote(self.python) + " -I -c " + shlex.quote(self.bootstrap) + ' "$@"\n'
        self.dashboard = [self.python, "-I", "-c", self.bootstrap, "dashboard", "--host",
                          "127.0.0.1", "--port", "9119", "--no-open", "--skip-build"]
        self.webui = [self.python, "-B", "/usr/local/lib/hermes-webui/source/server.py"]

    def fixture(self, dashboard=True, managed=False):
        unit = "hermes-agent-dashboard.service" if dashboard else "hermes-webui.service"
        marker = "dashboard" if dashboard else self.webui[2]
        command = (["/usr/local/bin/hermes"] + self.dashboard[4:]) if dashboard else self.webui
        if managed:
            command = [self.python, "-B", "/usr/local/lib/hermes-webui/python/managed-overlay.py",
                       "/usr/local/lib/hermes-webui/source"]
        prefix = "# Managed by marcomc.hermes_agent" if dashboard else "# Managed by marcomc.hermes_webui"
        line = " ".join(command)
        properties = {
            "Id": unit, "LoadState": "loaded", "ActiveState": "active", "Type": "simple",
            "User": "hermes-agent", "FragmentPath": "/etc/systemd/system/" + unit,
            "DropInPaths": "", "ExecStart": "{ path=" + command[0] + " ; argv[]=" + line + " ; rest }",
        }
        return [unit, marker, 9119 if dashboard else 8787, "hermes-agent", properties,
                prefix + "\nExecStart=" + line + "\n",
                list(command if managed else self.dashboard if dashboard else self.webui), self.wrapper, self.launcher]

    def test_supported_dashboard_bootstrap_and_webui_command(self):
        for dashboard in (True, False):
            with self.subTest(dashboard=dashboard):
                MODULE.verify_unit_and_argv(*self.fixture(dashboard))

    def test_managed_overlay_and_custom_root(self):
        root = "/opt/custom-webui"
        marker = MODULE.specs("example.ts.net", root)[1][4]
        fixture = self.fixture(False)
        command = [self.python, "-B", root + "/python/managed-overlay.py", root + "/source"]
        fixture[1] = marker
        fixture[6] = command
        line = " ".join(command)
        fixture[5] = "# Managed by marcomc.hermes_webui\nExecStart=" + line + "\n"
        fixture[4]["ExecStart"] = "{ path=" + self.python + " ; argv[]=" + line + " ; rest }"
        MODULE.verify_unit_and_argv(*fixture)
        for index, value in ((2, "/tmp/managed-overlay.py"), (3, "/tmp/source")):
            spoofed = list(command)
            spoofed[index] = value
            fixture[6] = spoofed
            with self.assertRaises(MODULE.Conflict):
                MODULE.verify_unit_and_argv(*fixture)
        for invalid in ("relative", "/opt/../tmp/webui", "/opt/web ui", "/"):
            with self.assertRaises(MODULE.Conflict):
                MODULE.specs("example.ts.net", invalid)

    def test_root_control_rejects_untrusted_file_and_parent(self):
        directory = types.SimpleNamespace(st_mode=0o40755, st_uid=0)
        regular = types.SimpleNamespace(st_mode=0o100644, st_uid=1001, st_nlink=1)
        for unsafe in (regular, types.SimpleNamespace(st_mode=0o100666, st_uid=0, st_nlink=1),
                       types.SimpleNamespace(st_mode=0o100644, st_uid=0, st_nlink=2)):
            with patch.object(Path, "lstat", return_value=directory), patch.object(
                MODULE.os, "open", return_value=123
            ), patch.object(MODULE.os, "fstat", return_value=unsafe), patch.object(MODULE.os, "close"):
                with self.assertRaises(MODULE.Conflict):
                    MODULE.root_owned_file("/opt/webui/source/server.py")
        with patch.object(Path, "lstat", return_value=types.SimpleNamespace(st_mode=0o40775, st_uid=0)), patch.object(
            MODULE.os, "open"
        ) as opened:
            with self.assertRaises(MODULE.Conflict):
                MODULE.root_owned_file("/opt/webui/python/managed-overlay.py")
            opened.assert_not_called()

    def test_webui_checkout_ownership_contract(self):
        # Model the role's root-owned installation and service-owned checkout.
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.mkdir()
            entry = source / "server.py"
            entry.write_text("pass\n")
            state = {"source_uid": 1001, "source_mode": 0o750, "file_uid": 1001, "file_mode": 0o644,
                     "ancestor_mode": 0o755}
            real_fstat = os.fstat

            def directory_info(path):
                if path == source:
                    return types.SimpleNamespace(st_mode=0o40000 | state["source_mode"], st_uid=state["source_uid"])
                return types.SimpleNamespace(st_mode=0o40000 | state["ancestor_mode"], st_uid=0)

            def file_info(fd):
                info = real_fstat(fd)
                return types.SimpleNamespace(st_mode=0o100000 | state["file_mode"], st_uid=state["file_uid"],
                                             st_nlink=info.st_nlink)

            with patch.object(Path, "lstat", autospec=True, side_effect=directory_info), patch.object(
                MODULE.os, "fstat", side_effect=file_info
            ):
                MODULE.verify_webui_entrypoint(entry, 1001)
                for key, invalid in (("source_uid", 1002), ("file_uid", 1002), ("source_mode", 0o770),
                                     ("file_mode", 0o664), ("ancestor_mode", 0o775)):
                    previous = state[key]
                    state[key] = invalid
                    with self.assertRaises(MODULE.Conflict):
                        MODULE.verify_webui_entrypoint(entry, 1001)
                    state[key] = previous
                link = source / "other"
                os.link(entry, link)
                with self.assertRaises(MODULE.Conflict):
                    MODULE.verify_webui_entrypoint(entry, 1001)
                link.unlink()
                entry.unlink()
                entry.symlink_to("other")
                with self.assertRaises(OSError):
                    MODULE.verify_webui_entrypoint(entry, 1001)

    def test_reject_spoofed_process_or_unit_without_leaking_bootstrap(self):
        changes = (
            lambda f: f[6].__setitem__(3, self.bootstrap + " modified"),
            lambda f: f[6].__setitem__(0, "/tmp/python3"),
            lambda f: f[6].__setitem__(8, "9000"),
            lambda f: f[4].__setitem__("DropInPaths", "/tmp/override"),
            lambda f: f[4].__setitem__("ExecStart", "different"),
            lambda f: f.__setitem__(5, f[5].replace("marcomc.hermes_agent", "foreign")),
            lambda f: f.__setitem__(8, f[8].replace(" -I -c ", " -I -m ")),
            lambda f: f.__setitem__(7, 'exec /tmp/foreign "$@"'),
        )
        for change in changes:
            fixture = self.fixture()
            change(fixture)
            with self.assertRaises((MODULE.Conflict, ValueError)) as caught:
                MODULE.verify_unit_and_argv(*fixture)
            self.assertNotIn(self.bootstrap, str(caught.exception))

    def test_reject_spoofed_webui_commands_and_units(self):
        changes = (
            lambda f: f[6].__setitem__(2, "/tmp/server.py"),
            lambda f: f[6].append("--extra"),
            lambda f: f[4].__setitem__("User", "other"),
            lambda f: f[4].__setitem__("Type", "notify"),
            lambda f: f[4].__setitem__("FragmentPath", "/tmp/foreign.service"),
            lambda f: f[5].replace("ExecStart=", "ExecStart=/tmp/fake "),
        )
        for change in changes:
            fixture = self.fixture(False)
            result = change(fixture)
            if isinstance(result, str):
                fixture[5] = result
            with self.assertRaises(MODULE.Conflict):
                MODULE.verify_unit_and_argv(*fixture)

    def test_listener_checks_owner_executable_cgroup_and_socket(self):
        for dashboard, managed in ((True, False), (False, False), (False, True)):
            fixture = self.fixture(dashboard, managed)
            unit, marker, port, user, properties, unit_content, args, wrapper, launcher = fixture
            properties.update({"MainPID": "123", "ControlGroup": "/system.slice/" + unit})
            state = {"uid": 1001, "exe_uid": 0, "samefile": True,
                     "cgroup": "0::/system.slice/" + unit, "socket": "socket:[42]"}

            class FakePath:
                def __init__(self, path):
                    self.path = str(path)

                def __truediv__(self, part):
                    return FakePath(self.path + "/" + str(part))

                def stat(self):
                    if self.path.endswith("/exe"):
                        return types.SimpleNamespace(st_uid=state["exe_uid"], st_mode=0o100755)
                    return types.SimpleNamespace(st_uid=state["uid"])

                def read_bytes(self):
                    return b"\0".join(arg.encode() for arg in args) + b"\0"

                def read_text(self):
                    if self.path.endswith("/cgroup"):
                        return state["cgroup"] + "\n"
                    if self.path.endswith("/tcp"):
                        return "header\n0: 0100007F:%04X 00000000:0000 0A 0 0 0 0 0 42\n" % port
                    return "header\n"

                def iterdir(self):
                    return [FakePath(self.path + "/4")]

                def exists(self):
                    return True

            def managed_file(name):
                if name.endswith(unit):
                    return unit_content
                return wrapper if name == "/usr/local/bin/hermes" else launcher

            output = "\n".join(key + "=" + str(value) for key, value in properties.items())
            with self.subTest(dashboard=dashboard), patch.object(MODULE, "Path", FakePath), patch.object(
                MODULE, "root_owned_file", side_effect=managed_file
            ) as root_file, patch.object(MODULE, "verify_webui_entrypoint") as entrypoint, patch.object(
                MODULE, "command", side_effect=[output, "123"] * 5
            ), patch.object(
                MODULE.pwd, "getpwnam", return_value=types.SimpleNamespace(pw_uid=1001)
            ), patch.object(MODULE.os, "readlink", side_effect=lambda _: state["socket"]), patch.object(
                MODULE.os.path, "samefile", side_effect=lambda *_: state["samefile"]
            ):
                MODULE.listener_identity(unit, marker, port, user)
                if not dashboard:
                    entrypoint.assert_any_call(marker, 1001)
                if managed:
                    root_file.assert_any_call("/usr/local/lib/hermes-webui/python/managed-overlay.py")
                for key, invalid in (("uid", 1002), ("exe_uid", 1002), ("samefile", False),
                                     ("cgroup", "0::/other.service"), ("socket", "socket:[99]")):
                    old = state[key]
                    state[key] = invalid
                    with self.assertRaises(MODULE.Conflict):
                        MODULE.listener_identity(unit, marker, port, user)
                    state[key] = old


class ProbeTests(unittest.TestCase):
    def test_real_authenticated_http_requests_and_bad_password(self):
        class AuthHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                ok = self.headers.get("Cookie") == "session=valid"
                payload = b'{"sessions": []}'
                self.send_response(200 if ok else 401)
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("/login"):
                    ok = body.get("password") == "pass"
                    self.send_response(200 if ok else 401)
                    if ok:
                        self.send_header("Set-Cookie", "session=valid; Path=/")
                    self.end_headers()
                    self.wfile.write(b'{"ok": true}')
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"ok":true}')

        with HTTPServer(("127.0.0.1", 0), AuthHandler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                url = "http://127.0.0.1:" + str(server.server_port)
                opener = MODULE.urllib.request.build_opener(MODULE.urllib.request.ProxyHandler({}))
                credentials = {"desktop_user": "user", "desktop_password": "pass", "webui_password": "pass"}
                with patch.dict(MODULE.CREDENTIALS, credentials):
                    MODULE.prove_authenticated(opener, "fixture.example", url, 8787)
                with patch.dict(MODULE.CREDENTIALS, {**credentials, "webui_password": "wrong"}):
                    with self.assertRaises(MODULE.Conflict):
                        MODULE.prove_authenticated(opener, "fixture.example", url, 8787)
            finally:
                server.shutdown()
                worker.join()

    def test_webui_cleanup_on_login_and_api_failures(self):
        state = {"case": "", "active": False, "events": []}

        class WebUIHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body, cookie=False):
                self.send_response(status)
                if cookie:
                    self.send_header("Set-Cookie", "session=valid; Path=/; HttpOnly")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                state["events"].append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path == "/api/auth/login":
                    state["active"] = True
                    if state["case"] == "error_cookie":
                        self.reply(401, b"private error", cookie=True)
                    else:
                        body = {"large_login": b"x" * 65537, "bad_login_body": b'{"ok":false}'}.get(
                            state["case"], b'{"ok":true}')
                        self.reply(200, body, cookie=True)
                elif self.path == "/api/auth/logout" and self.headers.get("Cookie") == "session=valid":
                    state["active"] = False
                    self.reply(200, b'{"ok":false}' if state["case"] == "bad_logout" else b'{"ok":true}')
                else:
                    self.reply(401, b"{}")

            def do_GET(self):
                state["events"].append(self.path)
                if self.headers.get("Cookie") != "session=valid":
                    self.reply(401, b"{}")
                elif state["case"] == "large_api":
                    self.reply(200, b"x" * 65537)
                else:
                    self.reply(200, b'{"sessions":[]}')

        with HTTPServer(("127.0.0.1", 0), WebUIHandler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                url = "http://127.0.0.1:" + str(server.server_port)
                for case in ("error_cookie", "large_login", "bad_login_body", "large_api", "bad_logout"):
                    state.update(case=case, active=False, events=[])
                    with self.subTest(case=case), patch.dict(MODULE.CREDENTIALS, {"webui_password": "secret"}):
                        opener = MODULE.urllib.request.build_opener(MODULE.urllib.request.ProxyHandler({}), MODULE.NoRedirect())
                        with self.assertRaises(MODULE.Conflict) as failure:
                            MODULE.prove_authenticated(opener, "fixture", url, 8787)
                        self.assertEqual(state["events"][-1], "/api/auth/logout")
                        self.assertFalse(state["active"])
                        self.assertNotIn("secret", str(failure.exception))
            finally:
                server.shutdown()
                worker.join()

    def test_desktop_password_session_protocol(self):
        state = {"events": [], "active": False, "case": "valid"}

        class DashboardHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body=b"{}", headers=()):
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def valid_request(self):
                return (self.headers.get("Host") == "hermes.fixture.example"
                        and self.headers.get("Origin") == "https://hermes.fixture.example"
                        and self.headers.get("Authorization") is None)

            def authenticated(self):
                return (state["active"] and self.headers.get("Cookie") ==
                        "__Host-hermes_session_at=access.token; __Host-hermes_session_rt=refresh.token; "
                        "__Host-hermes_session_provider=basic")

            def do_POST(self):
                state["events"].append(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if not self.valid_request():
                    self.reply(403)
                elif self.path == "/auth/password-login":
                    if json.loads(body) != {"provider": "basic", "username": "user", "password": "pass"}:
                        self.reply(401)
                        return
                    state["active"] = True
                    cookies = [
                        ("Set-Cookie", "__Host-hermes_session_at=access.token; Secure; HttpOnly; Path=/"),
                        ("Set-Cookie", "__Host-hermes_session_rt=refresh.token; Secure; HttpOnly; Path=/"),
                        ("Set-Cookie", "__Host-hermes_session_provider=basic; Secure; Path=/"),
                        ("Set-Cookie", "unrelated=ignored; Path=/"),
                    ]
                    if state["case"] == "partial_cookie":
                        cookies.append(("Set-Cookie", "__Host-hermes_session_rt=invalid:token; Path=/"))
                    if state["case"] == "error_cookie":
                        self.reply(401, headers=cookies)
                    else:
                        self.reply(200, b"x" * 65537 if state["case"] == "large_login" else b'{"ok":true}', cookies)
                elif self.path == "/auth/logout" and self.authenticated():
                    state["active"] = False
                    location = "https://other.example/login" if state["case"] == "bad_logout" else "/login"
                    self.reply(302, headers=[("Location", location)])
                else:
                    self.reply(401)

            def do_GET(self):
                state["events"].append(self.path)
                if not self.valid_request() or not self.authenticated():
                    self.reply(401)
                elif self.path == "/api/auth/me":
                    user = "other" if state["case"] == "wrong_identity" else "user"
                    self.reply(200, json.dumps({"provider": "basic", "user_id": user}).encode())
                elif self.path == "/api/config":
                    if state["case"] == "redirect":
                        self.reply(302, headers=[("Location", "/login")])
                    else:
                        self.reply(200, b"x" * 65537 if state["case"] == "large_config" else b'{"model":"test"}')
                else:
                    self.reply(404)

        with HTTPServer(("127.0.0.1", 0), DashboardHandler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                url = "http://127.0.0.1:" + str(server.server_port)
                opener = MODULE.urllib.request.build_opener(MODULE.urllib.request.ProxyHandler({}), MODULE.NoRedirect())
                credentials = {"desktop_user": "user", "desktop_password": "pass"}
                with patch.dict(MODULE.CREDENTIALS, credentials):
                    MODULE.prove_authenticated(opener, "hermes.fixture.example", url, 9119)
                self.assertEqual(state["events"], ["/auth/password-login", "/api/auth/me",
                                                   "/api/config", "/auth/logout"])
                self.assertFalse(state["active"])
                request = MODULE.urllib.request.Request(url + "/api/config", headers={
                    "Host": "hermes.fixture.example", "Origin": "https://hermes.fixture.example"})
                with self.assertRaises(urllib.error.HTTPError) as anonymous:
                    opener.open(request, timeout=5)
                self.assertEqual(anonymous.exception.code, 401)
                anonymous.exception.close()
                with patch.dict(MODULE.CREDENTIALS, {**credentials, "desktop_password": "wrong"}):
                    with self.assertRaises(MODULE.Conflict):
                        MODULE.prove_authenticated(opener, "hermes.fixture.example", url, 9119)
                self.assertFalse(state["active"])
                for case in ("large_login", "large_config", "wrong_identity", "redirect", "bad_logout",
                             "partial_cookie", "error_cookie"):
                    with self.subTest(case=case), patch.dict(MODULE.CREDENTIALS, credentials):
                        state.update(case=case, events=[])
                        with self.assertRaises(MODULE.Conflict) as failure:
                            MODULE.prove_authenticated(opener, "hermes.fixture.example", url, 9119)
                        self.assertEqual(state["events"][-1], "/auth/logout")
                        self.assertFalse(state["active"])
                        self.assertNotIn("access.token", str(failure.exception))
                        self.assertNotIn("pass", str(failure.exception))
            finally:
                server.shutdown()
                worker.join()

    def test_read_only_reconciliation_accepts_protected_credentials(self):
        status = {"BackendState": "Running", "Self": {"Tags": ["tag:piserv"],
                  "DNSName": "node.example.ts.net."},
                  "CurrentTailnet": {"MagicDNSSuffix": "example.ts.net"}}
        credentials = {"desktop_user": "user", "desktop_password": "pass", "webui_password": "pw"}
        with patch.object(sys, "argv", ["probe", "--credentials-file", "/secure/credentials"]), \
             patch.object(MODULE, "read_credentials", return_value=credentials), \
             patch.object(MODULE, "command", return_value=json.dumps(status)), \
             patch.object(MODULE, "reconcile", return_value=(False, [])) as reconcile, \
             patch("sys.stdout", new_callable=io.StringIO):
            MODULE.main()
        self.assertEqual(MODULE.CREDENTIALS, credentials)
        self.assertFalse(reconcile.call_args.args[3])

    def test_credential_file_requires_private_regular_root_owned_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "credentials"
            path.write_text(json.dumps({"desktop_user": "user", "desktop_password": "secret", "webui_password": "pw"}))
            path.chmod(0o600)
            real_fstat = MODULE.os.fstat

            def metadata(fd, **overrides):
                actual = real_fstat(fd)
                return types.SimpleNamespace(**{
                    "st_mode": actual.st_mode, "st_uid": 0, "st_nlink": actual.st_nlink, **overrides
                })

            with patch.object(MODULE.os, "fstat", side_effect=metadata):
                self.assertEqual(MODULE.read_credentials(str(path))["desktop_user"], "user")
            for overrides in ({"st_uid": 123}, {"st_mode": 0o100644}, {"st_nlink": 2},
                              {"st_mode": 0o010600}):
                with self.subTest(overrides=overrides), patch.object(
                    MODULE.os, "fstat", side_effect=lambda fd: metadata(fd, **overrides)
                ), self.assertRaises(MODULE.Conflict):
                    MODULE.read_credentials(str(path))
            link = Path(directory) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                MODULE.read_credentials(str(link))
            path.write_bytes(b"x" * 65537)
            with patch.object(MODULE.os, "fstat", side_effect=metadata), self.assertRaises(MODULE.Conflict):
                MODULE.read_credentials(str(path))

    def test_connected_peer_requires_accepted_socket_owned_by_verified_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "net").mkdir()
            (root / "123" / "fd").mkdir(parents=True)
            (root / "123" / "fd" / "7").symlink_to("socket:[42]")
            tcp = root / "net" / "tcp"
            tcp.write_text("header\n0: 0100007F:23A7 0100007F:ABCD 01 0 0 0 0 0 42\n")
            real_path = Path

            def proc_path(value):
                if str(value) == "/proc":
                    return root
                return root / str(value).removeprefix("/proc/") if str(value).startswith("/proc/") else real_path(value)

            sock = unittest.mock.Mock()
            sock.getsockname.return_value = ("127.0.0.1", 0xABCD)
            sock.getpeername.return_value = ("127.0.0.1", 0x23A7)
            service = ("svc", "fixture", "http://127.0.0.1:9127", "unit", "dashboard", "user")
            with patch.object(MODULE, "Path", side_effect=proc_path), patch.object(
                MODULE, "listener_identity", return_value=123
            ):
                MODULE.verify_connected_peer(sock, service)
                (root / "123" / "fd" / "7").unlink()
                (root / "123" / "fd" / "7").symlink_to("socket:[99]")
                with self.assertRaises(MODULE.Conflict):
                    MODULE.verify_connected_peer(sock, service)
                sock.getpeername.return_value = ("127.0.0.2", 0x23A7)
                with self.assertRaises(MODULE.Conflict):
                    MODULE.verify_connected_peer(sock, service)

    def test_connected_peer_rejected_before_password_or_cookie_is_sent(self):
        received = []

        class ForeignHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                received.append(self.path)
                self.send_response(200)
                self.end_headers()

        with HTTPServer(("127.0.0.1", 0), ForeignHandler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                url = "http://127.0.0.1:" + str(server.server_port)
                service = ("svc", "fixture", url, "unit", "dashboard", "user")
                opener = MODULE.urllib.request.build_opener(
                    MODULE.urllib.request.ProxyHandler({}), MODULE.NoRedirect(), MODULE.VerifiedHTTPHandler(service)
                )
                with patch.object(MODULE, "verify_connected_peer", side_effect=MODULE.Conflict("foreign peer")):
                    for port in (9119, 8787):
                        with self.subTest(port=port), patch.dict(MODULE.CREDENTIALS, {
                            "desktop_user": "user", "desktop_password": "pass", "webui_password": "pass"
                        }), self.assertRaises((MODULE.Conflict, urllib.error.URLError)):
                            MODULE.prove_authenticated(opener, "fixture", url, port)
                self.assertEqual(received, [])
            finally:
                server.shutdown()
                worker.join()

    def test_user_managed_auth_requires_health_and_anonymous_rejection(self):
        service = MODULE.specs("example.ts.net", "/opt/webui", "custom-user")[1]
        self.assertEqual(service[5], "custom-user")
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = json.dumps({"status": "ok"}).encode()
        rejected = urllib.error.HTTPError(service[2], 401, "Unauthorized", {}, io.BytesIO())
        with patch.object(MODULE, "listener_identity") as identity, patch.object(
            MODULE, "prove_authenticated"
        ) as proof, patch.object(MODULE.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = [response, rejected]
            MODULE.probe(service)
            self.assertEqual(identity.call_count, 2)
            proof.assert_called_once()
            self.assertEqual(identity.call_args.args[-1], "custom-user")
            opener.return_value.open.side_effect = [response, response]
            with self.assertRaises(MODULE.Conflict):
                MODULE.probe(service)

    def test_dashboard_health_and_auth_must_both_match(self):
        service = MODULE.specs("example.ts.net", "/opt/webui")[0]
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b'{"auth_required": false}'
        with patch.object(MODULE, "listener_identity"), patch.object(
            MODULE.urllib.request, "build_opener"
        ) as opener:
            opener.return_value.open.return_value = response
            with self.assertRaises(MODULE.Conflict):
                MODULE.probe(service)


class LocalAPITests(unittest.TestCase):
    def test_real_unix_socket_process_and_etag_conflict(self):
        with tempfile.TemporaryDirectory(prefix="piserv-ts-") as directory:
            path = str(Path(directory) / "daemon.sock")
            ready = multiprocessing.Event()
            daemon = multiprocessing.Process(target=unix_daemon, args=(path, ready))
            daemon.start()
            try:
                self.assertTrue(ready.wait(5))
                with patch.object(MODULE.LocalConnection, "socket_path", path):
                    config, etag = MODULE.api("GET", "serve-config")
                    self.assertEqual(config, {"Services": {}})
                    self.assertEqual(etag, "actual-revision")
                    with self.assertRaises(MODULE.Conflict):
                        MODULE.write_config(config, "stale", exclusive=True)
                    MODULE.write_config(config, etag, exclusive=True)
            finally:
                daemon.terminate()
                daemon.join(5)

    def test_conditional_write_and_conflict_do_not_expose_response(self):
        with patch.object(MODULE, "LocalConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 412
            response.read.return_value = b"private daemon response"
            with self.assertRaises(MODULE.Conflict) as failure:
                MODULE.api("POST", "serve-config", {"Services": {}}, "revision")
            request = connection.return_value.request.call_args
            self.assertEqual(request.args[0:2], ("POST", "/localapi/v0/serve-config"))
            self.assertEqual(request.args[3]["If-Match"], "revision")
            self.assertNotIn("private daemon response", str(failure.exception))
            connection.return_value.close.assert_called_once()

    def test_read_retains_etag(self):
        with patch.object(MODULE, "LocalConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"Services": {}}'
            response.getheader.return_value = "revision"
            config, etag = MODULE.api("GET", "serve-config")
            self.assertEqual(config, {"Services": {}})
            self.assertEqual(etag, "revision")


if __name__ == "__main__":
    unittest.main()
