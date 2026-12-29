"""Isolated container regression tests for the operator-only Desktop playbook."""

import hashlib
import http.client
import http.server
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import yaml

PLAYBOOK = Path(__file__).resolve().parents[1] / "playbooks/hermes-desktop-https.yml"
CADDY = Path("/etc/caddy")
TLS = CADDY / "hermes-desktop"
HOSTNAME = "desktop.example.test"
SYSTEMCTL = Path("/usr/local/bin/systemctl")
UNIT_STATE = Path("/tmp/desktop-fixture-unit-state")


class HealthHandler(http.server.BaseHTTPRequestHandler):
    status = 200
    auth = True

    def do_GET(self):  # pylint: disable=invalid-name
        self.send_response(self.status if self.headers.get("Host") == HOSTNAME else 400)
        if self.status == 302:
            self.send_header("Location", "/api/health")
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"auth_required": self.auth}).encode())

    def log_message(self, *_args):
        pass


@unittest.skipUnless(
    os.environ.get("PISERV_DESKTOP_TEST_CONTAINER") == "1"
    and Path("/.dockerenv").exists(),
    "Run only in a disposable Docker container with the explicit test flag",
)
class DesktopHttpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if CADDY.exists():
            raise RuntimeError("The test requires a clean disposable container")
        if SYSTEMCTL.exists() or UNIT_STATE.exists():
            raise RuntimeError("The test requires no existing systemctl fixture")
        SYSTEMCTL.write_text(
            "#!/usr/bin/python3\n"
            "import sys, pathlib\n"
            f"state = pathlib.Path({str(UNIT_STATE)!r})\n"
            "if '--property=MainPID' in sys.argv:\n"
            "    print(0); sys.exit(0)\n"
            "name = sys.argv[2]\n"
            "active = state.exists() and name == state.read_text()\n"
            "installed = name == 'caddy.service' and pathlib.Path('/etc/caddy/Caddyfile').exists()\n"
            "print('LoadState=' + ('loaded' if active or installed else 'not-found'))\n"
            "print('ActiveState=' + ('active' if active else 'inactive'))\n"
            "print('DropInPaths=')\n"
            "print('User=caddy')\n"
            "print('FragmentPath=/usr/lib/systemd/system/' + name)\n",
            encoding="utf-8",
        )
        SYSTEMCTL.chmod(0o755)
        cls.addClassCleanup(SYSTEMCTL.unlink, missing_ok=True)
        cls.addClassCleanup(UNIT_STATE.unlink, missing_ok=True)
        cls.address = socket.gethostbyname(socket.gethostname())
        if not cls.address.startswith(("10.", "172.", "192.168.")):
            raise RuntimeError("The container needs a private IPv4 address")
        with Path("/etc/hosts").open("a", encoding="utf-8") as hosts:
            hosts.write(f"\n{cls.address} {HOSTNAME}\n")
        cls.server = http.server.HTTPServer(("127.0.0.1", 9120), HealthHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        if CADDY.exists():
            shutil.rmtree(CADDY)

    def setUp(self):
        UNIT_STATE.unlink(missing_ok=True)
        if CADDY.exists():
            shutil.rmtree(CADDY)
        HealthHandler.status = 200
        HealthHandler.auth = True

    def preview(self, hostname=HOSTNAME, *, env=None):
        args = [
            "ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local",
            "--check", "-e", "ansible_become=false",
        ]
        if hostname is not None:
            args += ["-e", json.dumps({"piserv_hermes_desktop_hostname": hostname})]
        return subprocess.run(args, env=env, text=True, capture_output=True, check=False)

    def assert_rejected(self, result, task):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(task, result.stdout + result.stderr)

    def create_tls(self, hostname=HOSTNAME):
        TLS.mkdir(parents=True, mode=0o750)
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc",
                "-days", "365", "-subj", f"/CN={hostname}",
                "-addext", f"subjectAltName=DNS:{hostname}",
                "-addext", "extendedKeyUsage=serverAuth",
                "-keyout", str(TLS / "key.pem"), "-out", str(TLS / "cert.pem"),
            ],
            check=True, capture_output=True,
        )

    def create_config(self, port=9120):
        (CADDY / "Caddyfile").write_text(
            "{\n  auto_https disable_redirects\n}\n"
            f"https://{HOSTNAME} {{\n  bind {self.address}\n"
            f"  tls {TLS}/cert.pem {TLS}/key.pem\n"
            f"  reverse_proxy 127.0.0.1:{port}\n}}\n",
            encoding="utf-8",
        )

    def test_fresh_preview_and_explicit_hostname(self):
        result = self.preview()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(CADDY.exists())
        for hostname in (None, "bad;name", "127.0.0.1", "UPPER.example.test", HOSTNAME + "\n"):
            with self.subTest(hostname=hostname):
                self.assert_rejected(self.preview(hostname), "Require an explicit safe")
        self.assertFalse(CADDY.exists())

    def test_webui_hostname_labels_and_length(self):
        tasks = yaml.safe_load(
            (PLAYBOOK.parents[1] / "tasks/hermes-desktop-preflight.yml").read_text()
        )
        task = next(item for item in tasks if item["name"] == "Validate the supplied LAN WebUI hostname")
        play = [{"name": "Validate WebUI DNS name", "hosts": "localhost", "gather_facts": False,
                 "vars": {"piserv_hermes_desktop_hostname": HOSTNAME}, "tasks": [task]}]
        longest = ".".join(["a" * 63, "b" * 63, "c" * 63, "d" * 51, "home", "arpa"])
        cases = [
            ("webui.example.home.arpa", True),
            ("a.1-x.home.arpa", True),
            ("a" * 63 + ".home.arpa", True),
            (longest, True),
            ("webui..example.home.arpa", False),
            ("webui-.example.home.arpa", False),
            ("-webui.example.home.arpa", False),
            ("a" * 64 + ".home.arpa", False),
            ("x" + longest, False),
            ("webui.example.home.arpa\n", False),
            ("webui.example.home.arpa.evil", False),
            ("webui.example.test", False),
            ("WEBUI.example.home.arpa", False),
            (HOSTNAME, False),
        ]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "hostname.yml"
            fixture.write_text(yaml.safe_dump(play), encoding="utf-8")
            for name, valid in cases:
                with self.subTest(name=name):
                    result = subprocess.run(
                        ["ansible-playbook", str(fixture), "-i", "localhost,", "-c", "local",
                         "-e", json.dumps({"piserv_hermes_webui_lan_hostname": name})],
                        text=True, capture_output=True, check=False,
                    )
                    self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)

    def test_webui_lan_rejects_an_unrelated_401_listener(self):
        name = "webui.fixture.home.arpa"
        with Path("/etc/hosts").open("a", encoding="utf-8") as hosts:
            hosts.write(f"\n{self.address} {name}\n")

        class WebHandler(http.server.BaseHTTPRequestHandler):
            status = 200

            def do_GET(self):  # pylint: disable=invalid-name
                self.send_response(self.status)
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 8787), WebHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            args = ["ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local", "--check",
                    "-e", json.dumps({"ansible_become": False,
                                      "piserv_hermes_desktop_hostname": HOSTNAME,
                                      "piserv_hermes_webui_lan_hostname": name})]
            result = subprocess.run(args, text=True, capture_output=True, check=False)
            self.assert_rejected(result, "Require the managed WebUI listener")
            self.assertFalse(CADDY.exists())
            WebHandler.status = 401
            connection = http.client.HTTPConnection("127.0.0.1", 8787)
            try:
                connection.request("GET", "/api/sessions")
                self.assertEqual(connection.getresponse().status, 401)
            finally:
                connection.close()
            result = subprocess.run(args, text=True, capture_output=True, check=False)
            self.assert_rejected(result, "Require the managed WebUI listener")
            self.assertFalse(CADDY.exists())
        finally:
            server.shutdown()
            server.server_close()
            worker.join()

    def test_webui_dns_requires_exact_ipv4_set(self):
        tasks = yaml.safe_load(
            (PLAYBOOK.parents[1] / "tasks/hermes-desktop-preflight.yml").read_text()
        )
        block = next(item["block"] for item in tasks
                     if item["name"] == "Validate the LAN WebUI endpoint before publication")
        play = [{"name": "Validate WebUI DNS addresses", "hosts": "localhost", "gather_facts": False,
                 "vars": {"piserv_hermes_desktop_bind": self.address}, "tasks": block[:2]}]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "dns.yml"
            fixture.write_text(yaml.safe_dump(play), encoding="utf-8")
            for name, addresses, valid in (
                ("single.fixture.home.arpa", [self.address], True),
                ("duplicate.fixture.home.arpa", [self.address, self.address], True),
                ("multiple.fixture.home.arpa", [self.address, "192.0.2.89"], False),
                ("wrong.fixture.home.arpa", ["192.0.2.89"], False),
                ("missing.fixture.home.arpa", [], False),
            ):
                with self.subTest(name=name):
                    with Path("/etc/hosts").open("a", encoding="utf-8") as hosts:
                        for address in addresses:
                            hosts.write(f"\n{address} {name}\n")
                    result = subprocess.run(
                        ["ansible-playbook", str(fixture), "-i", "localhost,", "-c", "local",
                         "-e", json.dumps({"piserv_hermes_webui_lan_hostname": name})],
                        text=True, capture_output=True, check=False,
                    )
                    self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)

    def test_health_requires_boolean_and_no_redirects(self):
        for status, auth in ((200, "true"), (200, 1), (200, False), (302, True)):
            with self.subTest(status=status, auth=auth):
                HealthHandler.status, HealthHandler.auth = status, auth
                result = self.preview()
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(CADDY.exists())

    def test_inactive_preview_predicts_start_without_changing_material(self):
        self.create_tls()
        self.create_config()
        files = [TLS / "cert.pem", TLS / "key.pem", CADDY / "Caddyfile"]
        before = [hashlib.sha256(path.read_bytes()).digest() for path in files]
        result = self.preview()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("changed=1", result.stdout)
        self.assertEqual(before, [hashlib.sha256(path.read_bytes()).digest() for path in files])

    def test_interrupted_package_install_requires_an_inactive_pristine_default(self):
        default = b":80 { respond default }\n"
        CADDY.mkdir()
        config = CADDY / "Caddyfile"
        config.write_bytes(default)
        digest = hashlib.md5(default, usedforsecurity=False).hexdigest()
        with tempfile.TemporaryDirectory() as registry:
            env = dict(os.environ, DPKG_ADMINDIR=registry)
            status = Path(registry) / "status"
            status.write_text(
                "Package: caddy\nStatus: install ok installed\nArchitecture: all\n"
                "Version: 1.0\nMaintainer: fixture\nDescription: fixture\nConffiles:\n"
                f" /etc/caddy/Caddyfile {digest}\n"
            )
            result = self.preview(env=env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("changed=1", result.stdout)
            self.assertFalse(TLS.exists())
            self.assertEqual(config.read_bytes(), default)
            UNIT_STATE.write_text("caddy.service")
            self.assert_rejected(self.preview(env=env), "Refusing an active Caddy")
            UNIT_STATE.unlink()
            config.write_bytes(default + b"# local edit\n")
            self.assert_rejected(self.preview(env=env), "Refuse to replace an unrelated")
            config.write_bytes(default)
            status.write_text(status.read_text().replace("install ok installed", "deinstall ok config-files"))
            self.assert_rejected(self.preview(env=env), "Refuse to replace an unrelated")
            self.assertFalse(TLS.exists())
            self.assertEqual(config.read_bytes(), default)

    def test_active_service_without_disk_ownership_is_rejected_before_install(self):
        for name in ("caddy.service", "caddy-api.service"):
            with self.subTest(unit=name):
                UNIT_STATE.write_text(name)
                for mode in (["--check"], []):
                    result = subprocess.run(
                        ["ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local",
                         *mode, "-e", json.dumps({"ansible_become": False,
                             "piserv_hermes_desktop_hostname": HOSTNAME})],
                        text=True, capture_output=True, check=False,
                    )
                    self.assert_rejected(result, "Refusing an active Caddy")
                    self.assertNotIn("Install Caddy without starting", result.stdout)
                    self.assertFalse(CADDY.exists())

    def test_runtime_reconciliation_reloads_only_for_stale_state(self):
        self.create_tls()
        self.create_config()
        with tempfile.TemporaryDirectory() as temporary:
            fixture = Path(temporary)
            desired = {"apps": {"http": {"servers": {"desktop": {}}}}}
            previous = {"apps": {"http": {"servers": {"desktop": {"upstream": "9119"}}}}}
            combined = {"apps": {"http": {"servers": {"desktop": {}, "webui": {}}}}}
            (fixture / "desired.json").write_text(json.dumps(desired), encoding="utf-8")
            (fixture / "state.json").write_text(
                json.dumps({"config": desired, "served": "current"}), encoding="utf-8"
            )
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc",
                 "-days", "365", "-subj", f"/CN={HOSTNAME}",
                 "-keyout", str(fixture / "old-key.pem"), "-out", str(fixture / "old-cert.pem")],
                check=True, capture_output=True,
            )
            current = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            current.load_cert_chain(TLS / "cert.pem", TLS / "key.pem")
            old = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            old.load_cert_chain(fixture / "old-cert.pem", fixture / "old-key.pem")

            def state():
                return json.loads((fixture / "state.json").read_text(encoding="utf-8"))

            webui_name = "webui.fixture.home.arpa"
            webui_tls = CADDY / "hermes-webui"
            webui_tls.mkdir(mode=0o750)
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc",
                 "-days", "365", "-subj", f"/CN={webui_name}",
                 "-addext", f"subjectAltName=DNS:{webui_name}",
                 "-keyout", str(webui_tls / "key.pem"), "-out", str(webui_tls / "cert.pem")],
                check=True, capture_output=True,
            )
            webui_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            webui_context.load_cert_chain(webui_tls / "cert.pem", webui_tls / "key.pem")
            with Path("/etc/hosts").open("a", encoding="utf-8") as hosts:
                hosts.write(f"\n{self.address} {webui_name}\n")

            def select_certificate(connection, name, _context):
                if name == webui_name:
                    connection.context = webui_context if state().get("webui_served", "current") == "current" else old
                else:
                    connection.context = current if state()["served"] == "current" else old

            current.set_servername_callback(select_certificate)

            class AdminHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):  # pylint: disable=invalid-name
                    self.send_response(200 if self.path == "/config/" else 404)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps(state()["config"]).encode())

                def log_message(self, *_args):
                    pass

            class QuietHandler(http.server.BaseHTTPRequestHandler):
                def handle(self):
                    self.connection.settimeout(3)
                    try:
                        super().handle()
                    except (TimeoutError, ConnectionError):
                        pass

                def do_GET(self):  # pylint: disable=invalid-name
                    self.send_response(401)
                    self.end_headers()

                def log_message(self, *_args):
                    pass

            admin = http.server.ThreadingHTTPServer(("127.0.0.1", 2019), AdminHandler)
            listener = http.server.ThreadingHTTPServer((self.address, 443), QuietHandler)
            listener.socket = current.wrap_socket(listener.socket, server_side=True)
            servers = (admin, listener)
            threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers]
            for thread in threads:
                thread.start()

            caddy = Path("/usr/bin/caddy")
            if caddy.exists():
                raise RuntimeError("The test requires an isolated container without Caddy")
            caddy.write_text(
                "#!/usr/bin/python3\n"
                "import json, os, pathlib, sys\n"
                "p = pathlib.Path(os.environ['DESKTOP_FIXTURE'])\n"
                "desired = json.loads((p / 'desired.json').read_text())\n"
                "if sys.argv[1] == 'adapt':\n"
                "    source = sys.stdin.read()\n"
                "    combined = {'apps': {'http': {'servers': {'desktop': {}, 'webui': {}}}}}\n"
                "    previous = {'apps': {'http': {'servers': {'desktop': {'upstream': '9119'}}}}}\n"
                "    print(json.dumps(combined if 'webui.fixture.home.arpa' in source else previous if '9119' in source else desired))\n"
                "elif sys.argv[1] == 'reload' and '--force' in sys.argv:\n"
                "    (p / 'state.json').write_text(json.dumps({'config': desired, 'served': 'current'}))\n"
                "    (p / 'reloaded').write_text('yes')\n"
                "else:\n"
                "    sys.exit(1)\n",
                encoding="utf-8",
            )
            caddy.chmod(0o755)
            env = dict(os.environ, DESKTOP_FIXTURE=str(fixture))
            try:
                foreign = {"apps": {"http": {"servers": {"desktop": {}, "other": {}}}}}
                # Run the real ownership task file with WebUI enabled. The
                # active admin response must also match a recognized route.
                source_play = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]
                ownership_play = [{
                    "name": "Check active Caddy ownership for WebUI migration",
                    "hosts": "localhost", "gather_facts": False,
                    "vars": source_play["vars"] | {
                        "piserv_hermes_desktop_hostname": HOSTNAME,
                        "piserv_hermes_desktop_bind": self.address,
                        "piserv_hermes_webui_lan_hostname": webui_name,
                    },
                    "tasks": [
                        {"name": "Run the actual Caddy ownership preflight",
                         "ansible.builtin.import_tasks": str(
                             PLAYBOOK.parents[1] / "tasks/hermes-desktop-ownership.yml")},
                        {"name": "Require an owned configuration pending migration",
                         "ansible.builtin.assert": {"that": [
                             "piserv_hermes_desktop_managed",
                             "not piserv_hermes_desktop_current",
                         ]}},
                    ],
                }]
                ownership_file = fixture / "ownership.yml"
                ownership_file.write_text(yaml.safe_dump(ownership_play), encoding="utf-8")
                UNIT_STATE.write_text("caddy.service")
                for port, loaded, foreign_disk, valid in (
                    (9120, desired, False, True),
                    (9119, previous, False, True),
                    (9120, foreign, False, False),
                    (9120, desired, True, False),
                ):
                    with self.subTest(migration_port=port, loaded=loaded, foreign_disk=foreign_disk):
                        self.create_config(port)
                        if foreign_disk:
                            with (CADDY / "Caddyfile").open("a", encoding="utf-8") as config_file:
                                config_file.write("# unrelated configuration\n")
                        before = (CADDY / "Caddyfile").read_bytes()
                        (fixture / "state.json").write_text(
                            json.dumps({"config": loaded, "served": "current"}), encoding="utf-8"
                        )
                        result = subprocess.run(
                            ["ansible-playbook", str(ownership_file), "-i", "localhost,", "-c", "local",
                             "--check", "-e", "ansible_become=false"],
                            env=env, text=True, capture_output=True, check=False,
                        )
                        self.assertEqual(result.returncode == 0, valid, result.stdout + result.stderr)
                        if not valid:
                            expected = ("The active Caddy configuration differs" if not foreign_disk
                                        else "Refusing an active Caddy")
                            self.assertIn(expected, result.stdout)
                        self.assertEqual((CADDY / "Caddyfile").read_bytes(), before)
                UNIT_STATE.unlink()
                self.create_config()
                for active in (False, True):
                    if active:
                        UNIT_STATE.write_text("caddy.service")
                    for config in (desired, foreign):
                        (fixture / "state.json").write_text(
                            json.dumps({"config": config, "served": "current"}), encoding="utf-8"
                        )
                        result = subprocess.run(
                            ["ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local", "--check",
                             "-e", json.dumps({"ansible_become": False,
                                 "piserv_hermes_desktop_hostname": HOSTNAME})],
                            env=env, text=True, capture_output=True, check=False,
                        )
                        if not active:
                            self.assert_rejected(result, "A listener is active outside the managed Caddy service")
                        elif config == desired:
                            self.assertEqual(result.returncode, 0, result.stdout)
                            self.assertIn("changed=0", result.stdout)
                        else:
                            self.assert_rejected(result, "The active Caddy configuration differs")
                        self.assertEqual(state()["config"], config)
                        self.assertFalse((fixture / "reloaded").exists())
                # Both the original disk state and an interrupted copy must be
                # recognized without altering the certificate during check mode.
                for port in (9119, 9120):
                    with self.subTest(disk_port=port):
                        self.create_config(port)
                        (fixture / "state.json").write_text(
                            json.dumps({"config": previous, "served": "current"}), encoding="utf-8"
                        )
                        before = [path.read_bytes() for path in (TLS / "cert.pem", TLS / "key.pem")]
                        result = self.preview(env=env)
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertIn("changed=1", result.stdout)
                        self.assertEqual(before, [path.read_bytes() for path in (TLS / "cert.pem", TLS / "key.pem")])
                        self.assertIn(f"127.0.0.1:{port}", (CADDY / "Caddyfile").read_text())
                with (CADDY / "Caddyfile").open("a", encoding="utf-8") as config_file:
                    config_file.write("# unrelated route\n")
                self.assert_rejected(self.preview(env=env), "Refusing an active Caddy")
                UNIT_STATE.unlink()
                self.assert_rejected(self.preview(env=env), "Refuse to replace an unrelated")
                UNIT_STATE.write_text("caddy.service")
                self.create_config()
                for config, served, should_reload in (
                    (desired, "current", False),
                    (previous, "current", True),
                    (combined, "current", True),
                    (foreign, "current", None),
                    (desired, "old", True),
                    (foreign, "old", None),
                ):
                    with self.subTest(config=config, served=served):
                        (fixture / "state.json").write_text(
                            json.dumps({"config": config, "served": served}), encoding="utf-8"
                        )
                        marker = fixture / "reloaded"
                        marker.unlink(missing_ok=True)
                        result = subprocess.run(
                            ["ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local",
                             "--start-at-task", "Read the desired Caddy JSON as the service user",
                             "-e", json.dumps({"ansible_become": False,
                                 "piserv_hermes_desktop_hostname": HOSTNAME,
                                 "piserv_hermes_desktop_bind": self.address,
                                 "piserv_hermes_webui_lan_hostname": "webui.fixture.home.arpa",
                                 "piserv_hermes_webui_lan_enabled": False,
                                 "piserv_hermes_desktop_previous_caddy_config": "reverse_proxy 127.0.0.1:9119"})],
                            env=env, text=True, capture_output=True, check=False,
                        )
                        if should_reload is None:
                            self.assertNotEqual(result.returncode, 0, result.stdout)
                            self.assertIn("The active Caddy configuration differs", result.stdout)
                            self.assertFalse(marker.exists())
                            self.assertEqual(state(), {"config": config, "served": served})
                            continue
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        self.assertEqual(marker.exists(), should_reload, result.stdout)
                        self.assertIn(f"changed={int(should_reload)}", result.stdout)

                # The Desktop certificate is current while the WebUI certificate
                # is stale. Reload once, then prove a second run converges.
                (fixture / "desired.json").write_text(json.dumps(combined), encoding="utf-8")
                (fixture / "state.json").write_text(
                    json.dumps({"config": combined, "served": "current", "webui_served": "old"}),
                    encoding="utf-8",
                )
                marker = fixture / "reloaded"
                marker.unlink(missing_ok=True)
                for should_reload in (True, False):
                    result = subprocess.run(
                        ["ansible-playbook", str(PLAYBOOK), "-i", "piserv,", "-c", "local",
                         "--start-at-task", "Read the desired Caddy JSON as the service user",
                         "-e", json.dumps({"ansible_become": False,
                             "piserv_hermes_desktop_hostname": HOSTNAME,
                             "piserv_hermes_desktop_bind": self.address,
                             "piserv_hermes_webui_lan_hostname": webui_name,
                             "piserv_hermes_desktop_previous_caddy_config": "reverse_proxy 127.0.0.1:9119"})],
                        env=env, text=True, capture_output=True, check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual(marker.exists(), should_reload, result.stdout)
                    self.assertIn(f"changed={int(should_reload)}", result.stdout)
                    marker.unlink(missing_ok=True)
            finally:
                caddy.unlink(missing_ok=True)
                for server in servers:
                    server.shutdown()
                    server.server_close()
                for thread in threads:
                    thread.join()

    def test_partial_and_linked_material_rejected(self):
        self.create_tls()
        (TLS / "key.pem").unlink()
        self.assert_rejected(self.preview(), "Reject incomplete Desktop TLS")
        (TLS / "key.pem").symlink_to(TLS / "cert.pem")
        self.assert_rejected(self.preview(), "Require exclusive root-owned Desktop TLS")
        (TLS / "key.pem").unlink()
        os.link(TLS / "cert.pem", TLS / "key.pem")
        self.assert_rejected(self.preview(), "Require exclusive root-owned Desktop TLS")

    def test_wrong_hostname_and_mismatched_key_rejected(self):
        self.create_tls("other.example.test")
        self.assert_rejected(self.preview(), "Verify the Desktop certificate hostname")
        shutil.rmtree(CADDY)
        self.create_tls()
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
             "-out", str(TLS / "key.pem")], check=True, capture_output=True,
        )
        self.assert_rejected(self.preview(), "Require the Desktop certificate and key to match")

    def test_existing_config_without_tls_is_rejected(self):
        CADDY.mkdir()
        self.create_config()
        self.assert_rejected(self.preview(), "Require TLS material for an existing Desktop configuration")
        self.assertFalse(TLS.exists())

    def test_expired_certificate_rejected(self):
        self.create_tls()
        subprocess.run(
            ["openssl", "x509", "-in", str(TLS / "cert.pem"), "-signkey",
             str(TLS / "key.pem"), "-days", "0", "-out", str(TLS / "expired.pem")],
            check=True, capture_output=True,
        )
        (TLS / "expired.pem").replace(TLS / "cert.pem")
        result = self.preview()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(
            "Verify the Desktop certificate hostname" in result.stdout
            or "Require at least one day of Desktop certificate validity" in result.stdout
        )

    def test_linked_directory_rejected(self):
        CADDY.mkdir()
        other = CADDY / "other"
        other.mkdir()
        TLS.symlink_to(other, target_is_directory=True)
        self.assert_rejected(self.preview(), "Require existing Caddy directories")

    def test_foreign_and_linked_caddyfile_rejected(self):
        CADDY.mkdir()
        config = CADDY / "Caddyfile"
        config.write_text(":80 { respond \"foreign\" }\n", encoding="utf-8")
        self.assert_rejected(self.preview(), "Refuse to replace an unrelated")
        config.unlink()
        (CADDY / "other").write_text("foreign", encoding="utf-8")
        config.symlink_to(CADDY / "other")
        self.assert_rejected(self.preview(), "Require a root-owned exclusive")
        config.unlink()
        os.link(CADDY / "other", config)
        self.assert_rejected(self.preview(), "Require a root-owned exclusive")


if __name__ == "__main__":
    unittest.main(verbosity=2)
