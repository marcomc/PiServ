"""Run from the repository root in a disposable Debian container as root.

Boot systemd for installer isolation as described in docs/runbooks/hermes-webui.md.
Install Ansible, python3-yaml, python3-venv, Git, ACL and sudo. The fixture emulates systemd
and Tailscale, uses a local Git repository, and never contacts a real host.
"""

import json
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

ROOT = Path.cwd()
PYTHON = Path("/usr/bin/python3")
AGENT = Path("/usr/local/lib/hermes-agent")
HOME = Path("/var/lib/hermes-agent")
CORE = HOME.with_name(HOME.name + "-core")
WEB = Path("/usr/local/lib/hermes-webui")
PASSWORD = WEB / ".hermes-webui-password"
CONFIG = HOME / "config.yaml"
WORKSPACE = HOME / "workspace/AGENTS.md"
POLICY = Path("/etc/hermes-agent/policies/smart-home-AGENTS.md")
MANAGED_DIR = AGENT / ".hermes-managed"
MANAGED = MANAGED_DIR / "config.yaml"
RECORD = AGENT / ".hermes-venv-managed.yml"
ROUTE = Path("/tmp/hermes-fixture-route.json")
HTTPS = "fixture.example.ts.net:443"
PROXY = {"Proxy": "http://127.0.0.1:8787"}
FIXTURE_YAML = {
    "model": {"default": "fixture-model", "provider": "fixture-provider"},
    "agent": {"disabled_toolsets": ["browser"]},
    "platform_toolsets": {"cli": ["memory", "cronjob"]},
}


STREAMING_FIXTURE = (
    "_sig_blob = _json.dumps([])\n"
    + "_AIAgent(**_agent_kwargs)\n" * 4
)


WEB_SERVER = """
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import yaml

sys.path.insert(0, os.environ["HERMES_WEBUI_AGENT_DIR"])
from run_agent import AIAgent

authenticated = Path(os.environ["HOME"]) / "require-auth"
logouts = Path(os.environ["HOME"]) / "test-logouts"


class WebUI(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def respond(self, status, payload, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {"status": "ok", "generation": "initial"})
        elif self.path == "/api/sessions":
            if not authenticated.exists() or (self.headers.get("Cookie") and self.headers.get("Cookie") == "fixture_session=authenticated"):
                self.respond(200, {"sessions": [{"source_label": "Desktop"}]})
            else:
                self.respond(401, {"error": "Login required"})
        else:
            self.respond(404, {})

    def do_POST(self):
        posted = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/auth/login" and posted["password"] == os.environ["HERMES_WEBUI_PASSWORD"]:
            self.respond(200, {"ok": True}, "fixture_session=authenticated; Path=/")
        elif self.path == "/api/auth/logout" and self.headers.get("Cookie") == "fixture_session=authenticated":
            with logouts.open("a") as out:
                print("logout", file=out)
            self.respond(200, {"ok": True})
        else:
            self.respond(401, {"ok": False})


ThreadingHTTPServer(("127.0.0.1", int(os.environ["HERMES_WEBUI_PORT"])), WebUI).serve_forever()
"""


class Fixture(unittest.TestCase):
    def command(self, *args, **kwargs):
        return subprocess.run(args, text=True, check=True, **kwargs)

    def play(self, name, *settings, check=False, error=None):
        cmd = [
            "ansible-playbook",
            "-i",
            "piserv,",
            "-c",
            "local",
            name if isinstance(name, Path) else f"ansible/playbooks/{name}.yml",
            "-e",
            "ansible_python_interpreter=/usr/bin/python3",
        ]
        if check:
            cmd.append("--check")
        for value in settings:
            cmd += ["-e", json.dumps(value)]
        print(
            f"Testing {name} {'preview' if check else 'apply'} {error or ''}",
            flush=True,
        )
        result = subprocess.run(
            cmd,
            text=True,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=145,
        )
        log = Path('/tmp/hermes-fixture-service.log')
        diagnostic = result.stdout + ("\nFixture service stderr:\n" + log.read_text()[-4000:] if log.exists() else "")
        if error is not None:
            self.assertNotEqual(result.returncode, 0, diagnostic)
            self.assertIn(error, result.stdout.rsplit("TASK [", 1)[-1], diagnostic)
            self.assertIn("failed=1", result.stdout)
        else:
            self.assertEqual(result.returncode, 0, diagnostic)
        return result.stdout

    def executable(self, path, source):
        path.write_text("#!/usr/bin/python3\n" + source)
        path.chmod(0o755)

    def set_route(self, *, handler=PROXY, tcp=None, funnel=False):
        ROUTE.write_text(
            json.dumps(
                {
                    "TCP": {"443": {"HTTPS": True} if tcp is None else tcp},
                    "Web": {HTTPS: {"Handlers": {"/": handler}}},
                    "AllowFunnel": {HTTPS: funnel},
                }
            )
        )

    def test_native_lifecycle(self):
        self.play("hermes-webui", check=True)
        self.assertIn("pending Hermes Agent", self.play("hermes-gateway", check=True))
        self.play("hermes-gateway", error="Install Hermes Agent")

        self.command(
            "useradd",
            "--system",
            "--user-group",
            "--home-dir",
            str(HOME),
            "--create-home",
            "hermes-agent",
        )
        HOME.chmod(0o700)
        (HOME / "workspace").mkdir(mode=0o700)
        (HOME / "state.db").write_text("shared-history")
        (AGENT / "venv/bin").mkdir(parents=True)
        (AGENT / "venv/bin/python").symlink_to(PYTHON)
        MANAGED_DIR.mkdir(mode=0o750)
        MANAGED.write_text(yaml.safe_dump({
            "agent": {"disabled_toolsets": ["browser"]},
            "memory": {"write_approval": True},
            "skills": {"write_approval": True, "guard_agent_created": True},
        }))
        MANAGED.chmod(0o640)
        (MANAGED_DIR / "tool-policy.json").write_text(json.dumps({
            "allowed": ["memory", "cronjob"], "denied": ["browser"],
            "dashboard_auth_required": False,
        }))
        (MANAGED_DIR / "tool-policy.json").chmod(0o640)
        CONFIG.write_text(yaml.safe_dump({
            "model": FIXTURE_YAML["model"],
            "platform_toolsets": FIXTURE_YAML["platform_toolsets"],
            "mcp_servers": {"custom": {"url": "https://example.invalid/mcp"}},
        }))
        CONFIG.chmod(0o600)
        (AGENT / ".hermes-managed-guard.py").write_text("# fixture guard\n")
        (AGENT / ".hermes-managed-guard.py").chmod(0o644)
        shutil.copy2(ROOT / "ansible/roles/hermes_agent/files/inspect-policy-mounts.py",
                     AGENT / ".hermes-inspect-policy-mounts.py")
        self.command("chown", "-R", "hermes-agent:hermes-agent", str(HOME))
        self.command("chgrp", "hermes-agent", str(MANAGED_DIR), str(MANAGED),
                     str(MANAGED_DIR / "tool-policy.json"))
        (AGENT / "run_agent.py").write_text("""
import os
import sys
if sys.argv[0].endswith("verify-runtime.py"):
    assert os.environ.get("HERMES_INSTALL_STATE_DIR") == "/run/hermes-webui/install-state"
    assert os.environ.get("HERMES_MANAGED_DIR") == "/usr/local/lib/hermes-agent/.hermes-managed"
class AIAgent: pass
""")
        policy = Path("/etc/hermes-agent/policies")
        policy.mkdir(parents=True)
        (policy / "smart-home-AGENTS.md").touch()
        cli = AGENT / "hermes_cli"
        cli.mkdir()
        (cli / "__init__.py").touch()
        (cli / "profile_env.py").write_text("def load_env_file(path): return {}\n")
        (cli / "managed_scope.py").write_text("""
import os
from pathlib import Path
import yaml
def load_managed_config(strict=False):
    return yaml.safe_load((Path(os.environ["HERMES_MANAGED_DIR"]) / "config.yaml").read_text())
""")
        shutil.copy2(ROOT / "ansible/roles/hermes_agent/files/resolve-cli-tools.py",
                     AGENT / ".hermes-resolve-cli-tools.py")
        (cli / "config.py").write_text("""
import os
from pathlib import Path
import yaml
from hermes_cli.managed_scope import load_managed_config
def load_config():
    home = Path(os.environ["HERMES_HOME"])
    return yaml.safe_load((home / "config.yaml").read_text()) | load_managed_config()
""")
        (AGENT / "tools").mkdir()
        (AGENT / "tools/toolsets.py").write_text("""
def get_all_toolsets():
    return ["cronjob", "browser", "memory"]
def _get_platform_tools(config, platform, include_default_mcp_servers):
    return set(config["platform_toolsets"][platform]) - set(config["agent"]["disabled_toolsets"])
""")
        (cli / "main.py").write_text("""
import os
import sys
if sys.argv[1:] == ['cron', 'status'] and not os.environ.get('HERMES_INSTALL_STATE_DIR'):
    print('Gateway is running - cron jobs will fire automatically')
elif sys.argv[1:] == ['gateway', 'run']:
    import signal
    signal.pause()
else:
    sys.exit(1)
""")
        self.executable(
            Path("/usr/local/bin/systemctl"),
            """
from pathlib import Path
import os
import signal
import subprocess
import sys
def stop():
    if pid_file.exists():
        os.kill(int(pid_file.read_text()), signal.SIGTERM)
        pid_file.unlink()
args = sys.argv[1:]
service_name = next((arg for arg in args[1:] if arg.endswith('.service')), '')
pid_file = Path('/tmp/gateway.pid' if service_name == 'hermes-gateway.service' else '/tmp/webui.pid')
unit = Path('/etc/systemd/system') / service_name
if args[0] == 'show':
    if '--property=MainPID' in args:
        print(pid_file.read_text() if pid_file.exists() else '0')
        sys.exit()
    if '--property=ActiveState' in args:
        print('active' if Path('/tmp', service_name).exists() else 'inactive')
        sys.exit()
    print('DropInPaths=')
    print('FragmentPath=' + (str(unit) if unit.exists() else ''))
    print('LoadState=' + ('loaded' if unit.exists() else 'not-found'))
    state = ('failed' if Path('/tmp/fixture-webui-failed').exists() and service_name == 'hermes-webui.service'
             else 'active' if Path('/tmp', service_name).exists() else 'inactive')
    print('ActiveState=' + state)
    print('UnitFileState=' + ('enabled' if Path('/tmp', service_name + '.enabled').exists() else 'disabled'))
elif args[0] == 'is-enabled':
    enabled = Path('/tmp', service_name + '.enabled').exists()
    print('enabled' if enabled else 'disabled')
    sys.exit(0 if enabled else 1)
elif args[0] == 'is-active':
    sys.exit(0 if Path('/tmp', service_name).exists() else 3)
elif args[0] == 'list-units':
    for service in Path('/tmp').glob('*.service'):
        print(service.name, 'loaded active running fixture')
elif args[0] == 'list-unit-files':
    if len(args) > 1 and not args[1].startswith('-'):
        print(args[1], 'enabled')
    else:
        for service in Path('/etc/systemd/system').glob('*.service'):
            print(service.name, 'enabled')
elif args[0] in ('start', 'restart'):
    Path('/tmp', args[-1]).touch()
    if service_name in ('hermes-webui.service', 'hermes-gateway.service'):
        stop()
        env = {}
        # Reproduce systemd's service-specific mount namespace without touching the parent.
        os.unshare(os.CLONE_NEWNS)
        subprocess.run(['mount', '--make-rprivate', '/'], check=True)
        for line in unit.read_text().splitlines():
            key, _, value = line.partition('=')
            if key == 'BindReadOnlyPaths':
                source, target = value.split(':')
                subprocess.run(['mount', '--bind', source, target], check=True)
                subprocess.run(['mount', '-o', 'remount,bind,ro', target], check=True)
            elif key == 'InaccessiblePaths':
                target = value.removeprefix('-')
                if Path(target).is_dir():
                    subprocess.run(['mount', '-t', 'tmpfs', '-o', 'mode=000', 'tmpfs', target], check=True)
            elif key == 'EnvironmentFile':
                env.update(line.split('=', 1) for line in Path(value).read_text().splitlines())
            elif key == 'Environment':
                name, assignment = value.split('=', 1)
                env[name] = assignment
            elif key == 'ExecStart':
                argv = value.split()
        child = subprocess.Popen(argv, cwd='/usr/local/lib/hermes-agent',
                                 user='hermes-agent', group='hermes-agent', extra_groups=[],
                                 env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=open('/tmp/hermes-fixture-service.log', 'ab'), start_new_session=True)
        pid_file.write_text(str(child.pid))
elif args[0] == 'stop':
    if service_name in ('hermes-webui.service', 'hermes-gateway.service'):
        stop()
    Path('/tmp', args[-1]).unlink(missing_ok=True)
elif args[0] in ('enable', 'disable'):
    marker = Path('/tmp', args[-1] + '.enabled')
    marker.touch() if args[0] == 'enable' else marker.unlink(missing_ok=True)
""",
        )
        self.executable(
            Path("/usr/bin/tailscale"),
            """
import json
import sys
from pathlib import Path
route = Path('/tmp/hermes-fixture-route.json')
if sys.argv[1:] == ['status', '--json']:
    print('{"BackendState":"Running","Self":{"DNSName":"fixture.example.ts.net.","Tags":["tag:piserv"]},"CurrentTailnet":{"MagicDNSSuffix":"example.ts.net"}}')
elif sys.argv[1:] == ['serve', 'status', '--json']:
    print(route.read_text() if route.exists() else '{}')
elif sys.argv[1:3] == ['serve', '--bg']:
    config = json.loads(route.read_text()) if route.exists() else {"TCP": {}, "Web": {}}
    port = '443' if sys.argv[3] == '8787' else sys.argv[3].split('=')[1]
    endpoint = 'fixture.example.ts.net:' + port
    if sys.argv[4:] == ['--set-path=/', 'off']:
        config["TCP"].pop(port)
        config["Web"].pop(endpoint)
    elif sys.argv[3:] in (['8787'], ['--https=8443', 'http://127.0.0.1:9119']):
        proxy = 'http://127.0.0.1:8787' if port == '443' else sys.argv[4]
        config["TCP"][port] = {"HTTPS": True}
        config["Web"][endpoint] = {"Handlers": {"/": {"Proxy":proxy}}}
    else:
        sys.exit(2)
    if config["Web"]:
        route.write_text(json.dumps(config))
    else:
        route.unlink()
else:
    sys.exit(2)
""",
        )
        import socketserver

        class LocalAPI(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/localapi/v0/serve-config":
                    payload = json.loads(ROUTE.read_text()) if ROUTE.exists() else {}
                elif self.path == "/localapi/v0/prefs":
                    payload = {"AdvertiseServices": []}
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

        api_path = Path("/var/run/tailscale/tailscaled.sock")
        api_path.parent.mkdir(parents=True, exist_ok=True)
        api = socketserver.ThreadingUnixStreamServer(str(api_path), LocalAPI)
        api_thread = threading.Thread(target=api.serve_forever)
        api_thread.start()

        def close_api():
            api.shutdown()
            api_thread.join()
            api.server_close()
            api_path.unlink(missing_ok=True)

        self.addCleanup(close_api)
        with tempfile.TemporaryDirectory(
            prefix="hermes-source-", dir="/usr/local/lib"
        ) as fixture:
            repo = Path(fixture)
            repo.chmod(0o755)
            self.command("git", "init", "-q", "-b", "fixture", fixture)
            (repo / "server.py").write_text(WEB_SERVER)
            (repo / "api").mkdir()
            for name in ("config", "routes", "profiles", "streaming"):
                content = STREAMING_FIXTURE if name == "streaming" else "# synthetic fixture\n"
                (repo / "api" / (name + ".py")).write_text(content)
            self.command("chown", "-R", "hermes-agent:hermes-agent", fixture)
            self.command(
                "runuser",
                "-u",
                "hermes-agent",
                "--",
                "git",
                "-C",
                fixture,
                "add",
                "server.py",
                "api",
            )
            self.command(
                "runuser",
                "-u",
                "hermes-agent",
                "--",
                "git",
                "-C",
                fixture,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                "Fixture",
            )
            self.check_webui(repo)

    def init_agent(self):
        defaults = ROOT / "ansible/roles/hermes_agent/defaults/main.yml"
        origin = yaml.safe_load(defaults.read_text())[
            "hermes_agent_expected_repo_origin"
        ]
        self.command("git", "-C", str(AGENT), "init", "-q")
        self.command("git", "-C", str(AGENT), "remote", "add", "origin", origin)
        self.command(
            "git", "-C", str(AGENT), "add", "run_agent.py", "hermes_cli/main.py"
        )
        return origin

    def commit_agent(self):
        self.command(
            "git",
            "-C",
            str(AGENT),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "Fixture Agent",
            "--allow-empty",
        )
        return self.command(
            "git", "-C", str(AGENT), "rev-parse", "HEAD", capture_output=True
        ).stdout.strip()

    def certify_runtime(self, venv):
        revision = self.commit_agent()
        digest = self.command(
            str(PYTHON),
            "ansible/roles/hermes_agent/files/fingerprint-venv.py",
            str(venv),
            capture_output=True,
        ).stdout.strip()
        RECORD.write_text(f"schema=1;revision={revision};venv_sha256={digest}")
        RECORD.chmod(0o600)
        return revision

    def check_installer_interruption(self, settings):
        """A failed in-place installation must not advertise its previous success."""
        origin = self.init_agent()
        revision = self.commit_agent()
        with tempfile.TemporaryDirectory(dir="/usr/local/lib") as workdir:
            installer = Path(workdir) / "installer"
            play = Path(workdir) / "install.yml"
            play.write_text("""
- name: Exercise the real Agent installer with a local release
  hosts: piserv
  gather_facts: false
  tasks:
    - name: Install and verify the selected revision
      ansible.builtin.include_role:
        name: hermes_agent
        tasks_from: install-hermes.yml
""")
            self.executable(
                installer,
                """
from pathlib import Path
import sys
install = Path(sys.argv[sys.argv.index('--dir') + 1])
if (install / '.hermes-venv-managed.yml').exists():
    raise SystemExit('Installer inherited a stale record')
if (install / 'venv/rebuild').exists():
    (install / 'venv/rebuild').unlink()
    raise SystemExit('Interrupted during installation')
""",
            )
            variables = {
                "hermes_agent_repo_version": revision,
                "hermes_agent_installer_url": installer.as_uri(),
                "hermes_agent_installer_checksum": "sha256:"
                + sha256(installer.read_bytes()).hexdigest(),
                "hermes_agent_runtime_user_available": False,
                "hermes_agent_manage_dashboard": False,
            }
            RECORD.mkdir()
            sentinel = RECORD / "keep"
            sentinel.touch()
            self.play(play, variables, error="Reconcile the runtime record")
            self.assertTrue(sentinel.exists())
            sentinel.unlink()
            RECORD.rmdir()
            self.play(play, variables)
            valid = RECORD.read_bytes()
            self.assertTrue(valid.startswith(f"schema=1;revision={revision};".encode()))
            rebuild = AGENT / "venv/rebuild"
            rebuild.touch()
            self.play(play, variables, check=True)
            self.assertTrue(rebuild.exists())
            self.assertEqual(RECORD.read_bytes(), valid)
            for service in ("hermes-webui", "hermes-gateway"):
                self.play(service, settings, error="Reconcile the runtime record")
            self.play(play, variables, error="Interrupted during installation")
            self.assertFalse(rebuild.exists())
            self.assertFalse(RECORD.exists())
            for service in ("hermes-webui", "hermes-gateway"):
                self.play(service, settings, error="Reconcile the runtime record")
            self.play(play, variables)
            self.assertEqual(RECORD.read_bytes(), valid)
            self.assertIn("changed=0", self.play(play, variables))
            self.check_checkout(settings, origin)
            self.check_package_runtime(play, variables)
            RECORD.write_bytes(valid)
            RECORD.chmod(0o600)
            self.commit_agent()
            for service in ("hermes-webui", "hermes-gateway"):
                self.play(
                    service, settings, check=True, error="Reconcile the runtime record"
                )
            self.certify_runtime(AGENT / "venv")

    def check_checkout(self, settings, origin):
        """Keep HEAD and the virtual environment fixed while changing source."""
        git = ("git", "-C", str(AGENT))
        source = AGENT / "run_agent.py"
        clean = source.read_bytes()
        verified = RECORD.read_bytes()

        def reject(reason="Existing Hermes checkout tracked content"):
            self.play("hermes-gateway", check=True, error=reason)
            self.play("hermes-webui", settings, error=reason)
            self.assertEqual(RECORD.read_bytes(), verified)
            self.assertFalse(PASSWORD.exists())

        config = AGENT / ".git/config"
        original = config.read_bytes()
        shutil.chown(config, user="hermes-agent")
        reject("Restore the root-owned Hermes Git metadata")
        shutil.chown(config, user="root")
        config.write_bytes(original + b"[include]\n    path = /dev/null\n")
        reject("Restore the root-owned Hermes Git metadata")
        config.write_bytes(original)

        source.write_bytes(clean + b"# changed\n")
        reject()
        self.command(*git, "add", source)
        reject()
        source.write_bytes(clean)
        self.command(*git, "add", source)
        source.chmod(0o600)
        reject()
        source.chmod(0o644)
        shutil.chown(source, user="hermes-agent")
        reject()
        shutil.chown(source, user="root")
        self.command(*git, "update-index", "--assume-unchanged", source)
        source.write_bytes(clean + b"# hidden edit\n")
        reject()
        source.write_bytes(clean)
        self.command(*git, "update-index", "--no-assume-unchanged", source)
        self.command(
            *git, "remote", "set-url", "origin", "https://example.invalid/fixture"
        )
        reject("must have the exact configured upstream")
        self.command(*git, "remote", "set-url", "origin", origin)
        self.assertEqual(source.read_bytes(), clean)

    def check_package_runtime(self, play, variables):
        """Neither an unverified selection nor a no-op installer can certify PM."""
        key = sha256(str(AGENT).encode()).hexdigest()[:16]
        state = CORE / "installs" / key
        venv = state / "environments" / ("b" * 32) / "venv"
        venv.mkdir(parents=True)
        (venv / "pyvenv.cfg").touch()
        (venv / "bin").mkdir()
        (venv / "bin/python").symlink_to(PYTHON)
        facts = state / "facts.json"
        facts.write_text(json.dumps({"packages": {"venv": {"environment": str(venv)}}}))
        revision = self.certify_runtime(venv)
        verified = RECORD.read_bytes()
        installed = {**variables, "hermes_agent_repo_version": revision}
        drift = venv / "unmanaged.pth"
        drift.touch()
        for check in (True, False):
            self.play(play, installed, check=check, error="Restore a verified checkout")
            self.assertEqual(RECORD.read_bytes(), verified)
            self.assertTrue(drift.exists())
        drift.unlink()
        self.play(
            play,
            variables,
            error="Require the requested checkout before refreshing the environment",
        )
        self.assertFalse(RECORD.exists())
        self.play(play, variables, error="Restore a verified checkout")
        self.assertFalse(RECORD.exists())
        shutil.rmtree(state)

    def check_webui(self, repo):
        revision = self.command(
            "runuser",
            "-u",
            "hermes-agent",
            "--",
            "git",
            "-C",
            str(repo),
            "rev-parse",
            "HEAD",
            capture_output=True,
        ).stdout.strip()
        settings = {
            "hermes_webui_repo_url": repo.as_uri(),
            "hermes_webui_repo_version": revision,
            "hermes_webui_apt_packages": [],
            "hermes_webui_systemd_restart_sec": 12,
            "hermes_webui_service_started": False,
        }
        self.play(
            "hermes-webui", settings, check=True, error="Reconcile the runtime record"
        )
        RECORD.write_text("x" * 135)
        RECORD.chmod(0o600)
        self.play("hermes-gateway", error="Reconcile the runtime record")
        RECORD.write_text(f"schema=1;revision={'a' * 40};venv_sha256={'d' * 64}")
        RECORD.chmod(0o644)
        self.play("hermes-gateway", check=True, error="Reconcile the runtime record")
        RECORD.unlink()
        self.check_installer_interruption(settings)
        self.play("hermes-webui", settings, check=True)
        self.assertFalse(WORKSPACE.exists())
        self.assertFalse(PASSWORD.exists())
        # WebUI convergence leaves unrelated node-level routes untouched.
        self.set_route(handler={"Proxy": "http://127.0.0.1:9000"})
        original_route = ROUTE.read_text()
        self.play("hermes-webui", settings, check=True)
        self.assertEqual(ROUTE.read_text(), original_route)
        self.assertFalse(PASSWORD.exists())
        ROUTE.unlink()
        self.play("hermes-webui", settings)
        self.assertEqual(WORKSPACE.owner(), "hermes-agent")
        self.assertEqual(WORKSPACE.stat().st_mode & 0o777, 0o600)
        WORKSPACE.write_text("Preserve local workspace contents")
        WORKSPACE.chmod(0o644)
        original = PASSWORD.read_text()
        self.assertGreaterEqual(len(original.strip()), 32)
        self.assertEqual(PASSWORD.stat().st_uid, 0)
        self.assertEqual(PASSWORD.stat().st_mode & 0o777, 0o600)
        self.assertFalse(ROUTE.exists())
        unit = Path("/etc/systemd/system/hermes-webui.service").read_text()
        self.assertIn(
            f"ExecStart={AGENT}/venv/bin/python -B {WEB}/python/managed-overlay.py {WEB}/source", unit
        )
        self.assertIn("HERMES_WEBUI_HOST=127.0.0.1", (WEB / ".env").read_text())
        self.assertIn(f"BindReadOnlyPaths={POLICY}:{WORKSPACE}", unit)
        self.assertNotIn(f":{CONFIG}", unit)
        self.assertIn(f"HERMES_MANAGED_DIR={MANAGED_DIR}", (WEB / ".env").read_text())
        self.assertNotIn(original.strip(), unit)
        self.assertIn("RestartSec=12", unit)
        for override in (
            {"hermes_webui_systemd_timeout_stop": 0},
            {"hermes_webui_systemd_timeout_start": 601},
            {"hermes_webui_systemd_restart_sec": 2.5},
            {"hermes_webui_systemd_restart_sec": True},
        ):
            result = self.play("hermes-webui", settings, override, error="hermes_webui")
            self.assertRegex(
                result.rsplit("TASK [", 1)[-1],
                r"Validating arguments|Require valid WebUI service inputs",
            )
        self.assertEqual(PASSWORD.read_text(), original)
        self.assertIn(
            f"HERMES_WEBUI_PYTHON={AGENT}/venv/bin/python", (WEB / ".env").read_text()
        )
        self.assertIn("changed=0", self.play("hermes-webui", settings, check=True))
        self.assertIn(
            "changed=0",
            self.play(
                "hermes-webui",
                settings,
                {
                    "piserv_hermes_webui_password": "ignored-operator-value",
                },
            ),
        )
        self.assertEqual(PASSWORD.read_text(), original)
        saved = HOME / "saved-password"
        PASSWORD.rename(saved)
        self.play(
            "hermes-webui", settings, error="Unsafe or unrecognized Hermes WebUI path"
        )
        self.assertFalse(PASSWORD.exists())
        PASSWORD.symlink_to(saved)
        self.play(
            "hermes-webui",
            settings,
            {"piserv_hermes_webui_password_regenerate": True},
            error="Unsafe or unrecognized Hermes WebUI path",
        )
        self.assertEqual(saved.read_text(), original)
        PASSWORD.unlink()
        saved.rename(PASSWORD)
        PASSWORD.write_text("\n")
        self.play(
            "hermes-webui",
            settings,
            error="Publish WebUI credentials and environment together",
        )
        self.assertEqual(PASSWORD.read_text(), "\n")
        self.play(
            "hermes-webui",
            settings,
            {
                "piserv_hermes_webui_password_regenerate": True,
                "piserv_hermes_webui_password": "replacement-fixture-secret",
            },
        )
        self.assertEqual(PASSWORD.read_text(), "replacement-fixture-secret\n")
        self.assertIn(
            "HERMES_WEBUI_PASSWORD=replacement-fixture-secret",
            (WEB / ".env").read_text(),
        )

        class Desktop(BaseHTTPRequestHandler):
            auth = False

            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                self.send_response(200 if self.path == "/api/health" else 404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"auth_required": self.auth}).encode())

        live = {**settings, "hermes_webui_service_started": True}
        legacy = {"piserv_hermes_desktop_tailnet_enabled": True,
                  "piserv_hermes_tailscale_exclusive_administration": True}
        endpoint = "fixture.example.ts.net:8443"
        with ThreadingHTTPServer(("127.0.0.1", 9119), Desktop) as desktop:
            worker = threading.Thread(target=desktop.serve_forever)
            worker.start()
            try:
                self.play(
                    "hermes-webui",
                    live,
                    error="Require anonymous sessions to be rejected",
                )
                self.assertFalse(ROUTE.exists())
                self.play("hermes-desktop-tailnet", legacy, error="auth_required true")
                Desktop.auth = "true"
                self.play("hermes-desktop-tailnet", legacy, error="auth_required true")
                Desktop.auth = True
                (HOME / "require-auth").touch()
                self.play("hermes-desktop-tailnet", legacy)
                desktop_config = json.loads(ROUTE.read_text())
                self.assertEqual(
                    desktop_config["Web"][endpoint]["Handlers"]["/"]["Proxy"],
                    "http://127.0.0.1:9119",
                )
                self.play("hermes-webui", live)
                self.assertEqual(json.loads(ROUTE.read_text()), desktop_config)
                self.assertEqual(
                    (HOME / "test-logouts").read_text().splitlines(), ["logout"]
                )
                self.assertIn("changed=0", self.play("hermes-webui", live))
                self.assertIn("changed=0", self.play("hermes-desktop-tailnet", legacy))
                self.assertEqual(
                    (HOME / "test-logouts").read_text().splitlines(),
                    ["logout", "logout"],
                )
                self.check_interrupted_mount("hermes-webui", live, POLICY, WORKSPACE)
                self.check_interrupted_runtime("hermes-webui", live, WEB / ".env")
                revision = self.check_interrupted_update(repo, live)
                for inputs in (live, settings):
                    inputs["hermes_webui_repo_version"] = revision
                # Model an interrupted rotation after both files are committed but before restart.
                previous_pid = Path("/tmp/webui.pid").read_text()
                PASSWORD.write_text("next-fixture-value\n")
                env = WEB / ".env"
                env.write_text(
                    env.read_text().replace(
                        "replacement-fixture-secret", "next-fixture-value"
                    )
                )
                resumed = self.play("hermes-webui", live)
                self.assertIn(
                    "RUNNING HANDLER [hermes_webui : Restart hermes-webui]", resumed
                )
                self.assertNotEqual(Path("/tmp/webui.pid").read_text(), previous_pid)
                self.assertIn("changed=0", self.play("hermes-webui", live))
                # Agent-only reconciliation must carry a changed PM generation
                # into an already running WebUI without rotating its password.
                refresh = {
                    "piserv_hermes_webui_refresh_only": True,
                    "piserv_hermes_webui_password_regenerate": True,
                    "hermes_agent_runtime_generation": "f" * 64,
                }
                password_before = PASSWORD.read_bytes()
                old_pid = Path("/tmp/webui.pid").read_text()
                self.play("hermes-webui", live, refresh)
                self.assertNotEqual(Path("/tmp/webui.pid").read_text(), old_pid)
                self.assertEqual(PASSWORD.read_bytes(), password_before)
                self.assertIn("HERMES_AGENT_RUNTIME_GENERATION=" + "f" * 64, env.read_text())
                current_pid = Path("/tmp/webui.pid").read_text()
                self.assertIn("changed=0", self.play("hermes-webui", live, refresh))
                self.assertEqual(Path("/tmp/webui.pid").read_text(), current_pid)
                self.command("systemctl", "disable", "hermes-webui.service")
                refresh["hermes_agent_runtime_generation"] = "e" * 64
                self.play("hermes-webui", live, refresh)
                self.assertFalse(Path("/tmp/hermes-webui.service.enabled").exists())
                self.assertEqual(PASSWORD.read_bytes(), password_before)
                PASSWORD.unlink()
                self.play(
                    "hermes-webui", live, refresh,
                    error="Restore the existing WebUI credentials",
                )
                self.assertFalse(PASSWORD.exists())
                PASSWORD.write_bytes(password_before)
                PASSWORD.chmod(0o600)
                self.play("hermes-webui", settings)
                self.assertEqual(json.loads(ROUTE.read_text()), desktop_config)
                self.assertFalse(Path("/tmp/hermes-webui.service").exists())
                before = env.read_bytes()
                self.play("hermes-webui", live, refresh)
                self.assertFalse(Path("/tmp/hermes-webui.service").exists())
                self.assertEqual(env.read_bytes(), before)
                failed_marker = Path("/tmp/fixture-webui-failed")
                failed_marker.touch()
                try:
                    self.play("hermes-webui", live, refresh, error="Inspect and recover")
                    self.play("hermes-webui", live, refresh, {"piserv_hermes_webui_state": "absent"})
                finally:
                    failed_marker.unlink()
                self.play(
                    "hermes-desktop-tailnet",
                    {"piserv_hermes_desktop_tailnet_enabled": False,
                     "piserv_hermes_tailscale_exclusive_administration": True},
                )
                self.assertFalse(ROUTE.exists())
            finally:
                desktop.shutdown()
                worker.join()

        # A stopped listener still cannot be retired while its route exists.
        self.set_route()
        self.play(
            "hermes-webui", settings,
            {"piserv_hermes_webui_state": "absent"},
            error="censored",
        )
        self.assertTrue(ROUTE.exists())
        ROUTE.unlink()
        self.check_gateway()
        self.play("hermes-webui", settings)
        self.assertIn(
            f"ExecStart={self.environment}/bin/python -B",
            Path("/etc/systemd/system/hermes-webui.service").read_text(),
        )
        self.assertIn("changed=0", self.play("hermes-webui", settings))
        self.play("hermes-webui", live)
        self.assertIn("changed=0", self.play("hermes-webui", live))
        self.assertEqual(PASSWORD.read_text(), "next-fixture-value\n")
        service = Path("/etc/systemd/system/hermes-webui.service")
        managed = service.read_bytes()
        service.write_text("[Unit]\nDescription=foreign\n")
        self.play(
            "hermes-webui",
            settings,
            {"piserv_hermes_webui_state": "absent"},
            error="unmanaged WebUI service",
        )
        self.assertIn("foreign", service.read_text())
        self.assertFalse(ROUTE.exists())
        service.write_bytes(managed)
        self.play("hermes-webui", settings, {"piserv_hermes_webui_state": "absent"})
        self.assertFalse(ROUTE.exists())
        self.assertFalse(Path("/etc/systemd/system/hermes-webui.service").exists())
        self.assertEqual((HOME / "state.db").read_text(), "shared-history")
        self.assertTrue(PASSWORD.exists())

    def check_interrupted_update(self, repo, settings):
        def git(repository, *args):
            return self.command(
                "runuser",
                "-u",
                "hermes-agent",
                "--",
                "git",
                "-C",
                str(repository),
                *args,
                capture_output=True,
            ).stdout.strip()

        def running_generation():
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open("http://127.0.0.1:8787/health", timeout=5) as response:
                return json.load(response)["generation"]

        previous = settings["hermes_webui_repo_version"]
        (repo / "server.py").write_text(WEB_SERVER.replace('"initial"', '"updated"'))
        git(
            repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qam",
            "Updated fixture",
        )
        revision = git(repo, "rev-parse", "HEAD")
        checkout = WEB / "source"
        git(checkout, "fetch", "origin")
        git(checkout, "checkout", "--detach", revision)
        self.assertEqual(git(checkout, "rev-parse", "HEAD"), revision)
        env = WEB / ".env"
        self.assertIn(f"HERMES_WEBUI_SOURCE_REVISION={previous}", env.read_text())
        env.write_text(env.read_text().replace(previous, revision))
        self.assertEqual(running_generation(), "initial")
        target = {
            **settings,
            "hermes_webui_repo_version": revision,
            "hermes_webui_repo_update": True,
        }
        result = self.play("hermes-webui", target)
        self.assertIn("RUNNING HANDLER [hermes_webui : Restart hermes-webui]", result)
        self.assertEqual(running_generation(), "updated")
        self.assertIn("changed=0", self.play("hermes-webui", target))
        return revision

    def check_interrupted_runtime(self, service, settings, published):
        def generation():
            digest = sha256(f"{AGENT}/venv:{RECORD.read_text()}".encode()).hexdigest()
            return f"HERMES_AGENT_RUNTIME_GENERATION={digest}"

        pid = Path("/tmp") / (service.removeprefix("hermes-") + ".pid")
        old_pid = pid.read_text()
        previous = generation()
        self.assertIn(previous, published.read_text())
        # Publish a new revision in place. Keep the interpreter and mount inodes.
        self.certify_runtime(AGENT / "venv")
        current = generation()
        self.assertNotEqual(previous, current)
        updated = published.read_text().replace(previous, current)
        published.write_text(updated)
        self.assertIn(
            previous.encode(),
            Path(f"/proc/{old_pid}/environ").read_bytes().split(b"\0"),
        )
        result = self.play(service, settings)
        self.assertIn("RUNNING HANDLER", result)
        self.assertEqual(published.read_text(), updated)
        self.assertNotEqual(pid.read_text(), old_pid)
        active = Path(f"/proc/{pid.read_text()}/environ").read_bytes().split(b"\0")
        self.assertIn(current.encode(), active)
        self.assertIn("changed=0", self.play(service, settings))

    def check_interrupted_mount(self, service, settings, source, target):
        pid = Path("/tmp") / (service.removeprefix("hermes-") + ".pid")
        unit = Path("/etc/systemd/system") / (service + ".service")
        old_pid = pid.read_text()
        mounted = Path("/proc") / old_pid / "root" / target.relative_to("/")
        self.assertTrue(source.samefile(mounted))
        # Publish both the new source and matching unit, but skip the pending restart.
        previous = sha256(source.read_bytes()).hexdigest()
        staged = source.with_suffix(".new")
        shutil.copy2(source, staged)
        shutil.chown(staged, group=source.group())
        staged.write_text(source.read_text() + "# refreshed policy\n")
        staged.replace(source)
        # The writable user config is independent of the bound workspace policy.
        self.assertFalse(source.samefile(mounted))
        self.assertIn(previous, unit.read_text())
        updated = unit.read_text().replace(
            previous, sha256(source.read_bytes()).hexdigest()
        )
        unit.write_text(updated)
        result = self.play(service, settings)
        self.assertIn("RUNNING HANDLER", result)
        self.assertEqual(unit.read_text(), updated)
        self.assertNotEqual(pid.read_text(), old_pid)
        self.assertTrue(
            source.samefile(
                Path("/proc") / pid.read_text() / "root" / target.relative_to("/")
            )
        )
        self.assertIn("changed=0", self.play(service, settings))

    def check_gateway(self):
        self.assertEqual(WORKSPACE.read_text(), "Preserve local workspace contents")
        self.assertEqual(WORKSPACE.stat().st_mode & 0o777, 0o644)
        WORKSPACE.chmod(0o666)
        self.play("hermes-gateway", error="Unsafe workspace policy mount target")
        self.assertEqual(WORKSPACE.read_text(), "Preserve local workspace contents")
        WORKSPACE.unlink()
        WORKSPACE.symlink_to(CONFIG)
        self.play("hermes-gateway", error="Unsafe workspace policy mount target")
        WORKSPACE.unlink()
        WORKSPACE.hardlink_to(CONFIG)
        self.play("hermes-gateway", error="Require independent regular service targets")
        WORKSPACE.unlink()
        before = MANAGED.read_bytes()
        user_before = CONFIG.read_bytes()
        CONFIG.rename(CONFIG.with_suffix(".backup"))
        CONFIG.symlink_to(MANAGED)
        self.play("hermes-gateway", error="Require independent regular service targets")
        self.assertEqual(MANAGED.read_bytes(), before)
        CONFIG.unlink()
        CONFIG.with_suffix(".backup").rename(CONFIG)
        CONFIG.chmod(0o644)
        self.play("hermes-gateway", error="Require independent regular service targets")
        CONFIG.chmod(0o600)
        # Cron is selected in the user layer and denied in the managed layer.
        policy = yaml.safe_load(before)
        policy["agent"]["disabled_toolsets"] = ["cronjob"]
        MANAGED.write_text(yaml.safe_dump(policy))
        disabled = self.play("hermes-gateway")
        scheduler = disabled.split("TASK [hermes_agent : Wait for the Hermes scheduler when enabled]", 1)[1]
        self.assertIn("skipping: [piserv]", scheduler.split("TASK [", 1)[0])
        MANAGED.write_bytes(before)
        self.assertEqual(CONFIG.read_bytes(), user_before)
        WORKSPACE.unlink()
        unit = Path("/etc/systemd/system/hermes-gateway.service")
        unit.write_text("not managed\n")
        self.play("hermes-gateway", error="unmanaged Gateway service")
        self.assertEqual(unit.read_text(), "not managed\n")
        unit.unlink()
        self.play("hermes-gateway", check=True)
        self.assertFalse(unit.exists())
        self.assertFalse(WORKSPACE.exists())
        self.play("hermes-gateway")
        self.assertEqual(WORKSPACE.owner(), "hermes-agent")
        self.assertEqual(WORKSPACE.stat().st_mode & 0o777, 0o600)
        self.assertFalse(Path("/tmp/hermes-agent-dashboard.service").exists())
        self.assertEqual(MANAGED.read_bytes(), before)
        self.assertEqual(CONFIG.read_bytes(), user_before)
        self.assertTrue(Path("/tmp/hermes-gateway.service.enabled").exists())
        self.assertIn("changed=0", self.play("hermes-gateway"))
        self.assertIn("changed=0", self.play("hermes-gateway", check=True))
        previous = unit.read_text()
        updated = yaml.safe_load(before)
        updated["memory"]["user_profile_enabled"] = True
        MANAGED.write_text(yaml.safe_dump(updated))
        result = self.play("hermes-gateway")
        self.assertIn("RUNNING HANDLER [hermes_agent : Restart Hermes Gateway]", result)
        self.assertNotEqual(unit.read_text(), previous)
        self.assertIn(sha256(MANAGED.read_bytes()).hexdigest(), unit.read_text())
        self.assertEqual(yaml.safe_load(MANAGED.read_text()), updated)
        self.assertEqual(CONFIG.read_bytes(), user_before)
        self.check_interrupted_mount("hermes-gateway", {}, POLICY, WORKSPACE)
        self.check_interrupted_runtime("hermes-gateway", {}, unit)

        install_key = sha256(str(AGENT.resolve()).encode()).hexdigest()[:16]
        state = CORE / "installs" / install_key
        environment = state / "environments" / ("a" * 32) / "venv"
        self.environment = environment
        self.command(
            str(PYTHON), "-m", "venv", "--without-pip", "--system-site-packages", str(environment)
        )
        (state / "facts.json").write_text(
            json.dumps(
                {
                    "packages": {"venv": {"environment": str(environment)}},
                }
            )
        )
        (AGENT / "venv/bin/python").unlink()
        (environment / "bin/python").rename(environment / "bin/python.bak")
        self.play("hermes-gateway", check=True, error="repair the incomplete runtime")
        self.play("hermes-webui", check=True, error="repair the incomplete runtime")
        (environment / "bin/python.bak").rename(environment / "bin/python")
        self.certify_runtime(environment)
        self.play("hermes-gateway", check=True, error="Initialize the user package environment")
        service_state = HOME / "installs" / install_key
        service_venv = service_state / "environments" / ("c" * 32) / "venv"
        service_venv.mkdir(parents=True)
        (service_venv / "pyvenv.cfg").touch()
        (service_state / "facts.json").write_text(json.dumps({
            "packages": {"venv": {"environment": str(service_venv)}},
        }))
        lease = service_state / "leases/environments" / service_venv.parent.name / "fixture"
        lease.parent.mkdir(parents=True)
        lease.touch()
        self.command("chown", "-R", "hermes-agent:hermes-agent", HOME / "installs")
        self.executable(
            Path("/usr/local/bin/hermes"),
            f"""
import os
import sys
lease = open({str(lease)!r}, 'rb')
os.set_inheritable(lease.fileno(), True)
os.execv({str(PYTHON)!r}, ['python3', '-B', '-m', 'hermes_cli.main', *sys.argv[1:]])
""",
        )
        self.play("hermes-gateway")
        self.assertIn("ExecStart=/usr/local/bin/hermes gateway run", unit.read_text())
        self.assertIn("changed=0", self.play("hermes-gateway"))


if __name__ == "__main__":
    if not Path("/.dockerenv").exists() or Path("/usr/bin/tailscale").exists():
        raise SystemExit("Use a fresh disposable Docker container.")
    if not (
        ROOT / "ansible/playbooks/hermes-gateway.yml"
    ).is_file() or not shutil.which("git"):
        raise SystemExit("Run from the repository root with Git installed.")
    # The fixture has a synthetic WebUI checkout. Keep the real adapter logic,
    # but pin its four source hashes to the synthetic files in a private copy.
    # This never edits the repository under test.
    with tempfile.TemporaryDirectory(prefix="hermes-fixture-project-") as directory:
        fixture_root = Path(directory)
        shutil.copytree(ROOT / "ansible", fixture_root / "ansible", symlinks=True)
        shutil.copy2(ROOT / "ansible.cfg", fixture_root / "ansible.cfg")
        adapter = fixture_root / "ansible/roles/hermes_webui/files/managed-overlay.py"
        source = adapter.read_text()
        digest = sha256(b"# synthetic fixture\n").hexdigest()
        for name in ("CONFIG", "ROUTES", "PROFILES", "STREAMING"):
            if name == "STREAMING":
                digest = sha256(STREAMING_FIXTURE.encode()).hexdigest()
            source, count = re.subn(
                rf'{name}_SHA256 = "[a-f0-9]{{64}}"',
                f'{name}_SHA256 = "{digest}"', source,
            )
            if count != 1:
                raise RuntimeError("Unexpected adapter hash declaration")
        adapter.write_text(source)
        ROOT = fixture_root
        import os
        os.chdir(ROOT)
        os.environ["ANSIBLE_ROLES_PATH"] = str(ROOT / "ansible/roles")
        unittest.main()
