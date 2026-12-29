"""Focused tests for the LAN retirement guard and optional entry points."""

import importlib.util
import json
import os
import shutil
import tempfile
import types
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "lan_guard", ROOT / "ansible/files/check-webui-lan-unpublished.py"
)
GUARD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARD)


def service_state(active="active", alternate="inactive", alternate_enabled="disabled"):
    return (
        "Id=caddy.service\nLoadState=loaded\nActiveState=" + active + "\n"
        "UnitFileState=enabled\nFragmentPath=/usr/lib/systemd/system/caddy.service\n"
        "DropInPaths=\nExecStartPre=\nExecStartPost=\nMainPID=123\nControlGroup=/system.slice/caddy.service\n"
        "ExecStart={ path=/usr/bin/caddy ; argv[]=/usr/bin/caddy run --environ "
        "--config /etc/caddy/Caddyfile ; ignore_errors=no ; }\n\n"
        "Id=caddy-api.service\nLoadState=loaded\nActiveState=" + alternate + "\n"
        "UnitFileState=" + alternate_enabled + "\n"
    )


class LanGuardTests(unittest.TestCase):
    def test_nested_upstream_is_rejected(self):
        self.assertTrue(GUARD.routes_to_webui(
            {"apps": {"http": {"servers": [{"routes": [
                {"handle": [{"handler": "reverse_proxy", "upstreams": [{"dial": "127.0.0.1:8787"}]}]}
            ]}]}}}
        ))
        self.assertFalse(GUARD.routes_to_webui({"upstreams": [{"dial": "127.0.0.1:9120"}]}))
        for ambiguous in ({"dial": "{env.UPSTREAM}"}, {"dial": "localhost"},
                          {"handler": "reverse_proxy", "dynamic_upstreams": {"source": "srv"}},
                          {"handler": "reverse_proxy", "upstreams": [{}]}):
            with self.subTest(ambiguous=ambiguous), self.assertRaises(ValueError):
                GUARD.routes_to_webui(ambiguous)

    def test_active_and_persisted_routes_block_retirement(self):
        states = service_state()
        route = {"upstreams": [{"dial": "127.0.0.1:8787"}]}
        for persisted, active in ((route, {}), ({}, route), ({}, {})):
            with self.subTest(persisted=persisted, active=active):
                results = [
                    subprocess.CompletedProcess([], 0, states),
                    subprocess.CompletedProcess([], 0, json.dumps(persisted)),
                ]
                response = MagicMock()
                response.__enter__.return_value.read.return_value = json.dumps(active).encode()
                with patch.object(GUARD.subprocess, "run", side_effect=results), patch.object(
                    GUARD.Path, "is_file", return_value=True
                ), patch.object(GUARD.Path, "exists", return_value=True
                ), patch.object(GUARD, "check_caddy_listeners"), patch.object(
                    GUARD, "current_main_pid", return_value="123"
                ), patch.object(GUARD.urllib.request, "build_opener") as opener:
                    opener.return_value.open.return_value = response
                    if persisted or active:
                        with self.assertRaises(ValueError):
                            GUARD.require_unpublished()
                    else:
                        GUARD.require_unpublished()

    def test_inactive_caddy_still_checks_persisted_configuration(self):
        states = service_state(active="inactive")
        for adapted, expected_error in (({"upstreams": [{"dial": "127.0.0.1:8787"}]}, True), ({}, False)):
            results = [
                subprocess.CompletedProcess([], 0, states),
                subprocess.CompletedProcess([], 0, json.dumps(adapted)),
            ]
            with patch.object(GUARD.subprocess, "run", side_effect=results), patch.object(
                GUARD.Path, "is_file", return_value=True
                ), patch.object(GUARD.Path, "exists", return_value=True
            ), patch.object(GUARD, "check_caddy_listeners"):
                if expected_error:
                    with self.assertRaises(ValueError):
                        GUARD.require_unpublished()
                else:
                    GUARD.require_unpublished()

    def test_unknown_or_alternate_service_fails_closed(self):
        candidates = [
            service_state(alternate="active"),
            service_state(alternate="inactive", alternate_enabled="enabled"),
            service_state(alternate="inactive", alternate_enabled="static"),
            service_state().replace("--config /etc/caddy/Caddyfile", "--config /etc/caddy/other.json"),
            service_state().replace("DropInPaths=", "DropInPaths=/etc/systemd/system/caddy.service.d/override.conf"),
            service_state().replace("ExecStartPre=", "ExecStartPre={ path=/tmp/prepare }"),
            service_state().replace("FragmentPath=/usr/lib/systemd/system/caddy.service",
                                    "FragmentPath=/etc/systemd/system/caddy.service"),
        ]
        for output in candidates:
            with self.subTest(output=output), patch.object(
                GUARD.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)
            ):
                with self.assertRaises(ValueError):
                    GUARD.require_unpublished()

    def test_absent_primary_service_is_safe(self):
        output = ("Id=caddy.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n\n"
                  "Id=caddy-api.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n")
        with patch.object(GUARD.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)), \
                patch.object(GUARD, "check_caddy_listeners"):
            GUARD.require_unpublished()


class ListenerInventoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.proc = Path(self.directory.name)
        (self.proc / "net").mkdir()
        self.listeners = []
        self.write_listeners()
        self.primary = {"ActiveState": "active", "MainPID": "123", "ControlGroup": "/system.slice/caddy.service"}

    def write_listeners(self):
        rows = ["header"]
        rows.extend(f"0: {host}:{port:04X} 00000000:0000 0A 0 0 0 0 0 {inode}"
                    for host, port, inode in self.listeners)
        (self.proc / "net/tcp").write_text("\n".join(rows) + "\n")
        (self.proc / "net/tcp6").write_text("header\n")
        (self.proc / "net/udp").write_text("header\n")
        (self.proc / "net/udp6").write_text("header\n")

    def process(self, pid, name, inode, cgroup="/system.slice/caddy.service"):
        proc = self.proc / str(pid)
        (proc / "fd").mkdir(parents=True)
        (proc / "comm").write_text(name + "\n")
        (proc / "exe").symlink_to("/usr/bin/" + name)
        (proc / "net").symlink_to(self.proc / "net", target_is_directory=True)
        (proc / "cgroup").write_text("0::" + cgroup + "\n")
        (proc / "fd/4").symlink_to(f"socket:[{inode}]")

    def inspect(self, primary=None):
        with patch.object(GUARD.os.path, "samefile", return_value=True):
            GUARD.check_caddy_listeners(primary or self.primary, self.proc)

    def test_foreign_caddy_listener_blocks_absent_or_inactive_service(self):
        self.listeners = [("00000000", 443, 44)]
        self.write_listeners()
        self.process(456, "caddy", 44)
        for load_state in ("not-found", "loaded"):
            with self.subTest(load_state=load_state), self.assertRaisesRegex(ValueError, "unrelated Caddy"):
                self.inspect({"ActiveState": "inactive", "LoadState": load_state})

    def test_active_admin_listener_must_belong_to_main_process(self):
        self.listeners = [("0100007F", 2019, 20)]
        self.write_listeners()
        self.process(123, "caddy", 20)
        self.inspect()
        (self.proc / "123/fd/4").unlink()
        with self.assertRaisesRegex(ValueError, "admin listener"):
            self.inspect()
        self.process(456, "other", 20)
        with self.assertRaisesRegex(ValueError, "admin listener"):
            self.inspect()

    def test_complete_guard_checks_active_process_before_trusting_admin(self):
        self.listeners = [("0100007F", 2019, 20)]
        self.write_listeners()
        self.process(123, "caddy", 20)
        results = [subprocess.CompletedProcess([], 0, service_state()),
                   subprocess.CompletedProcess([], 0, "{}")]
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        real_check = GUARD.check_caddy_listeners
        with patch.object(GUARD.subprocess, "run", side_effect=results), patch.object(
            GUARD.Path, "is_file", return_value=True
        ), patch.object(GUARD.Path, "exists", return_value=True), patch.object(
            GUARD.os.path, "samefile", return_value=True
        ), patch.object(GUARD, "check_caddy_listeners", side_effect=lambda primary: real_check(primary, self.proc)), \
            patch.object(GUARD, "current_main_pid", return_value="123"), patch.object(
                GUARD.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = response
            GUARD.require_unpublished()
            self.assertEqual(opener.return_value.open.call_count, 1)

    def test_complete_guard_rejects_foreign_listener_when_service_absent(self):
        self.listeners = [("00000000", 443, 44)]
        self.write_listeners()
        self.process(456, "caddy", 44)
        output = ("Id=caddy.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n\n"
                  "Id=caddy-api.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n")
        real_check = GUARD.check_caddy_listeners
        with patch.object(GUARD.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)), \
                patch.object(GUARD, "check_caddy_listeners", side_effect=lambda primary: real_check(primary, self.proc)):
            with self.assertRaisesRegex(ValueError, "unrelated Caddy"):
                GUARD.require_unpublished()

    def test_foreign_caddy_and_wrong_cgroup_block_active_service(self):
        self.listeners = [("0100007F", 2019, 20), ("00000000", 443, 44)]
        self.write_listeners()
        self.process(123, "caddy", 20)
        self.process(456, "caddy", 44)
        with self.assertRaisesRegex(ValueError, "unrelated Caddy"):
            self.inspect()
        (self.proc / "456/fd/4").unlink()
        (self.proc / "123/cgroup").write_text("0::/other.service\n")
        with self.assertRaisesRegex(ValueError, "outside its service"):
            self.inspect()

    def test_foreign_ipv6_listener_is_detected(self):
        (self.proc / "net/tcp6").write_text(
            "header\n0: 00000000000000000000000000000000:01BB "
            "00000000000000000000000000000000:0000 0A 0 0 0 0 0 44\n"
        )
        self.process(456, "caddy", 44)
        with self.assertRaisesRegex(ValueError, "unrelated Caddy"):
            self.inspect({"ActiveState": "inactive"})

    def test_foreign_https_owner_blocks_absent_and_inactive_caddy(self):
        for host in ("00000000", "0101A8C0"):
            self.listeners = [(host, 443, 44)]
            self.write_listeners()
            self.process(456, "nginx", 44)
            for load_state in ("not-found", "loaded"):
                with self.subTest(host=host, load_state=load_state), patch.object(
                    GUARD, "tailscale_listener_sockets", return_value=set()
                ), self.assertRaisesRegex(ValueError, "LAN HTTPS listener"):
                    self.inspect({"ActiveState": "inactive", "LoadState": load_state})
            (self.proc / "456/fd/4").unlink()
            (self.proc / "456/fd").rmdir()
            (self.proc / "456/comm").unlink()
            (self.proc / "456/exe").unlink()
            (self.proc / "456/cgroup").unlink()
            (self.proc / "456/net").unlink()
            (self.proc / "456").rmdir()

    def test_complete_retirement_guard_rejects_unknown_lan_https(self):
        self.listeners = [("00000000", 443, 44)]
        self.write_listeners()
        self.process(456, "nginx", 44)
        absent = ("Id=caddy.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n\n"
                  "Id=caddy-api.service\nLoadState=not-found\nActiveState=inactive\nUnitFileState=\n")
        real_check = GUARD.check_caddy_listeners
        for state in (absent, service_state(active="inactive")):
            with self.subTest(state=state):
                results = [subprocess.CompletedProcess([], 0, state), subprocess.CompletedProcess([], 0, "{}")]
                with patch.object(GUARD.subprocess, "run", side_effect=results), patch.object(
                    GUARD.Path, "is_file", return_value=True
                ), patch.object(GUARD.Path, "exists", return_value=True), patch.object(
                    GUARD, "tailscale_listener_sockets", return_value=set()
                ), patch.object(GUARD, "check_caddy_listeners", side_effect=lambda primary: real_check(primary, self.proc)):
                    with self.assertRaisesRegex(ValueError, "LAN HTTPS listener"):
                        GUARD.require_unpublished()

    def test_tailnet_exception_is_limited_to_verified_non_wildcard_socket(self):
        self.listeners = [("02004064", 443, 44)]
        self.write_listeners()
        self.process(456, "tailscaled", 44)
        with patch.object(GUARD, "tailscale_listener_sockets", return_value={"socket:[44]"}):
            self.inspect({"ActiveState": "inactive"})
        with patch.object(GUARD, "tailscale_listener_sockets", return_value=set()):
            with self.assertRaisesRegex(ValueError, "LAN HTTPS listener"):
                self.inspect({"ActiveState": "inactive"})

    def test_tailscale_exemption_authenticates_process_and_interface(self):
        self.listeners = [("02004064", 443, 44)]
        self.write_listeners()
        self.process(456, "tailscaled", 44, "/system.slice/tailscaled.service")
        original_exists = Path.exists
        original_stat = Path.stat
        exe_path = self.proc / "456/exe"
        ip_result = [{"ifname": "tailscale0", "flags": ["UP"],
                      "addr_info": [{"local": "100.64.0.2"}]}]
        unit = "ActiveState=active\nMainPID=456\nControlGroup=/system.slice/tailscaled.service\n"

        def run_check(devices, safe_executable=True):
            outputs = [subprocess.CompletedProcess([], 0, unit),
                       subprocess.CompletedProcess([], 0, json.dumps(devices))]
            def fake_exists(path):
                return True if str(path) == "/usr/sbin/tailscaled" else original_exists(path)
            def fake_stat(path, *args, **kwargs):
                if path == exe_path:
                    return types.SimpleNamespace(st_uid=0 if safe_executable else 1000, st_mode=0o100755)
                return original_stat(path, *args, **kwargs)
            with patch.object(GUARD.subprocess, "run", side_effect=outputs), patch.object(
                GUARD.Path, "exists", fake_exists
            ), patch.object(GUARD.Path, "stat", fake_stat), patch.object(
                GUARD.os.path, "samefile", return_value=True
            ):
                return GUARD.tailscale_listener_sockets(self.proc)

        self.assertEqual(run_check(ip_result), {"socket:[44]"})
        self.assertEqual(run_check(ip_result, safe_executable=False), set())
        self.assertEqual(run_check([{"ifname": "tailscale0", "flags": [],
                                     "addr_info": [{"local": "100.64.0.2"}]}]), set())
        self.assertEqual(run_check([{"ifname": "tailscale0", "flags": ["UP"],
                                     "addr_info": [{"local": "100.64.0.3"}]}]), set())
        self.listeners = [("00000000", 443, 44)]
        self.write_listeners()
        self.assertEqual(run_check(ip_result), set())

    def test_unknown_ipv6_and_udp_https_sockets_are_rejected(self):
        for name, line in (("tcp6", "0: 00000000000000000000000000000000:01BB "
                            "00000000000000000000000000000000:0000 0A 0 0 0 0 0 44"),
                           ("udp", "0: 00000000:01BB 00000000:0000 07 0 0 0 0 0 44")):
            with self.subTest(name=name):
                self.write_listeners()
                (self.proc / "net" / name).write_text("header\n" + line + "\n")
                with patch.object(GUARD, "tailscale_listener_sockets", return_value=set()), \
                        self.assertRaisesRegex(ValueError, "LAN HTTPS listener"):
                    self.inspect({"ActiveState": "inactive"})

    def test_loopback_https_and_other_ports_are_not_lan_https(self):
        self.listeners = [("0100007F", 443, 45), ("00000000", 8443, 46)]
        self.write_listeners()
        self.inspect({"ActiveState": "inactive"})

    def test_foreign_caddy_udp_socket_is_detected(self):
        (self.proc / "net/udp").write_text(
            "header\n0: 00000000:01BB 00000000:0000 07 0 0 0 0 0 44\n"
        )
        self.process(456, "caddy", 44)
        with self.assertRaisesRegex(ValueError, "unrelated Caddy"):
            self.inspect({"ActiveState": "inactive"})

    def test_changed_main_pid_is_rejected_after_admin_read(self):
        self.listeners = [("0100007F", 2019, 20)]
        self.write_listeners()
        self.process(123, "caddy", 20)
        results = [subprocess.CompletedProcess([], 0, service_state()),
                   subprocess.CompletedProcess([], 0, "{}")]
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"{}"
        real_check = GUARD.check_caddy_listeners
        with patch.object(GUARD.subprocess, "run", side_effect=results), patch.object(
            GUARD.Path, "is_file", return_value=True
        ), patch.object(GUARD.Path, "exists", return_value=True), patch.object(
            GUARD.os.path, "samefile", return_value=True
        ), patch.object(GUARD, "check_caddy_listeners", side_effect=lambda primary: real_check(primary, self.proc)), \
            patch.object(GUARD, "current_main_pid", return_value="456"), patch.object(
                GUARD.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = response
            with self.assertRaisesRegex(ValueError, "changed during retirement"):
                GUARD.require_unpublished()

    def test_unrelated_listeners_are_not_blocked(self):
        self.listeners = [("00000000", 80, 55)]
        self.write_listeners()
        self.process(456, "nginx", 55)
        self.inspect({"ActiveState": "inactive"})


@unittest.skipUnless(Path("/proc/net/tcp").exists(), "Linux procfs is required")
class LinuxListenerTests(unittest.TestCase):
    def test_real_foreign_caddy_listener_blocks_retirement(self):
        child = subprocess.Popen(
            [sys.executable, str(ROOT / "ansible/tests/fixtures/caddy-listener.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            self.assertTrue(child.stdout.readline().strip())
            with self.assertRaisesRegex(ValueError, "unrelated Caddy"):
                GUARD.check_caddy_listeners({"ActiveState": "inactive"})
        finally:
            child.terminate()
            child.communicate(timeout=10)

    @unittest.skipUnless(
        Path("/.dockerenv").exists() and os.environ.get("PISERV_LAN_443_FIXTURE") == "1",
        "Run only in an explicitly opted-in disposable container",
    )
    def test_real_non_caddy_https_listener_blocks_retirement(self):
        child = subprocess.Popen(
            [sys.executable, str(ROOT / "ansible/tests/fixtures/lan-https-listener.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            for load_state in ("not-found", "loaded"):
                with self.subTest(load_state=load_state), self.assertRaisesRegex(ValueError, "LAN HTTPS listener"):
                    GUARD.check_caddy_listeners({"ActiveState": "inactive", "LoadState": load_state})
        finally:
            child.terminate()
            child.communicate(timeout=10)


@unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible is required")
class OptionalEntrypointTests(unittest.TestCase):
    def test_optional_entrypoints_leave_routes_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory = Path(directory) / "inventory.ini"
            inventory.write_text("[piserv]\nfixture ansible_connection=local\n")
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=directory, ANSIBLE_REMOTE_TEMP=directory)
            cases = (
                ("ansible/tests/fixtures/hermes-tailnet-optional.yml", "Leave Tailnet routes unchanged"),
                ("ansible/playbooks/hermes-desktop-https.yml", "Leave LAN HTTPS unchanged"),
                ("ansible/playbooks/hermes-desktop-tailnet.yml", "Preserve the existing legacy route"),
            )
            for playbook, expected in cases:
                with self.subTest(playbook=playbook):
                    result = subprocess.run(
                        ["ansible-playbook", "-i", str(inventory), playbook, "--check",
                         "-e", "piserv_hermes_desktop_hostname="],
                        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(expected, result.stdout)

    def test_legacy_mutations_require_exclusive_administration(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=directory, ANSIBLE_REMOTE_TEMP=directory)
            for owned, publish, exclusive, check, expected in (
                (False, True, False, False, False),
                (True, False, False, False, False),
                (False, True, True, False, True),
                (True, False, True, False, True),
                (True, True, False, False, True),
                (False, True, False, True, True),
            ):
                with self.subTest(owned=owned, publish=publish, exclusive=exclusive, check=check):
                    variables = {"piserv_hermes_route_owned": owned, "piserv_hermes_publish": publish,
                                 "piserv_hermes_tailscale_exclusive_administration": exclusive}
                    args = ["ansible-playbook", "-i", "localhost,", "-c", "local",
                            "ansible/tests/fixtures/hermes-legacy-mutation-guard.yml", "-e", json.dumps(variables)]
                    if check:
                        args.append("--check")
                    result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)
                    if not expected:
                        self.assertIn("Require exclusive Tailscale administration", result.stdout)


if __name__ == "__main__":
    unittest.main()
