"""Exercise scoped UniFi publication with real systemd in an empty test container."""

import json
import os
import shutil
import subprocess
import unittest
from hashlib import sha256
from pathlib import Path

import yaml

UNITS = Path("/etc/systemd/system")
WEBUI = UNITS / "hermes-webui.service"
HOME = Path("/var/lib/hermes-agent")
CONFIG = Path("/usr/local/lib/hermes-agent/.hermes-config.yaml")
POLICY = Path("/etc/hermes-agent/policies/smart-home-AGENTS.md")
SOURCES = ((CONFIG, HOME / "config.yaml"), (POLICY, HOME / "workspace/AGENTS.md"))


@unittest.skipUnless(
    Path("/.dockerenv").exists() and os.getenv("HERMES_UNIFI_FIXTURE") == "1",
    "requires a dedicated empty Docker systemd fixture",
)
class Activation(unittest.TestCase):
    def systemctl(self, *args):
        return subprocess.check_output(["systemctl", *args], text=True).strip()

    def pid(self):
        return self.systemctl("show", WEBUI.name, "--property=MainPID", "--value")

    def verify_mounts(self):
        root = Path("/proc") / self.pid() / "root"
        for source, target in SOURCES:
            self.assertTrue(source.samefile(root / target.relative_to("/")))

    def play(self, *, error=None, check=False, restore=False):
        result = subprocess.run(
            [
                "ansible-playbook",
                "-i",
                "localhost,",
                "-c",
                "local",
                str(self.playbook),
                "-e",
                json.dumps(
                    {
                        "restore": restore,
                        "ansible_python_interpreter": "/usr/bin/python3",
                    }
                ),
                *(["--check"] if check else []),
            ],
            capture_output=True,
            text=True,
            timeout=160,
            check=False,
        )
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stdout.rsplit("TASK [", 1)[-1])
        else:
            self.assertEqual(
                result.returncode, 0, result.stdout[-3000:] + result.stderr[-500:]
            )
        return result.stdout

    def setup_fixture(self):
        HOME.mkdir()
        (HOME / "workspace").mkdir()
        CONFIG.parent.mkdir()
        POLICY.parent.mkdir(parents=True)
        for source, target in SOURCES:
            source.write_text(
                "platform_toolsets: {cli: [memory]}\nagent: {disabled_toolsets: [browser]}\n"
            )
            target.write_bytes(source.read_bytes())
        subprocess.run(
            ["useradd", "--system", "--user-group", "hermes-agent"], check=True
        )
        subprocess.run(["chown", "-R", "hermes-agent:hermes-agent", HOME], check=True)
        shutil.chown(CONFIG, group="hermes-agent")
        CONFIG.chmod(0o640)
        (HOME / "config.yaml").chmod(0o600)
        for unit in ("hermes-agent-dashboard.service", "hermes-gateway.service"):
            path = UNITS / unit
            path.write_text(
                "# Managed by marcomc.hermes_agent\n[Service]\nUser=hermes-agent\nExecStart=/bin/sleep infinity\n"
            )
            self.systemctl("daemon-reload")
            self.systemctl("start", unit)
        marker = UNITS / ".hermes-agent-dashboard-managed.yml"
        marker.write_text(
            yaml.safe_dump(
                {
                    "name": "hermes-agent-dashboard.service",
                    "sha256": sha256(
                        (UNITS / "hermes-agent-dashboard.service").read_bytes()
                    ).hexdigest(),
                }
            )
        )
        marker.chmod(0o600)

        network = Path("/usr/local/lib/unifi-network-mcp/venv/bin")
        network.mkdir(parents=True)
        (network / "python").symlink_to("/usr/bin/python3")
        Path("/usr/local/bin/unifi-network-mcp").touch()
        key = Path("/etc/unifi-network-mcp/api-key")
        key.parent.mkdir()
        key.write_text("fixture")
        (Path("/usr/local/lib/hermes-webui")).mkdir()
        env = Path("/usr/local/lib/hermes-webui/.env")
        env.write_text("HERMES_TEST=fixture\n")
        env.chmod(0o600)

        enabled = yaml.safe_load(Path("ansible/group_vars/piserv.yml").read_text())[
            "piserv_hermes_agent_enabled_toolsets"
        ]
        disabled = yaml.safe_load(
            Path("ansible/roles/hermes_agent/defaults/main.yml").read_text()
        )["hermes_agent_catalog_disabled_candidates"]
        catalog = [f"yes enabled  {tool}  Fixture" for tool in enabled]
        catalog.extend(
            f"no disabled  {tool}  Fixture" for tool in disabled if tool not in enabled
        )
        cli = Path("/usr/local/bin/hermes")
        cli.write_text(
            """#!/usr/bin/python3
import json,sys
from pathlib import Path
if sys.argv[1] == "mcp":
    names = [] if Path("/run/fail-probe").exists() else ["unifi_read","unifi_change","unifi_disrupt"]
    print(json.dumps({{"probe":{{"ok":True,"tools":[{{"name":n}} for n in names]}}}}))
else:
    print({!r})
""".format("\n".join(catalog))
        )
        cli.chmod(0o755)
        self.playbook = Path("ansible/playbooks/fixture-activation.yml")
        self.playbook.write_text("""---
- name: Exercise the installed Hermes activation transaction
  hosts: localhost
  gather_facts: false
  vars_files:
    - ../group_vars/piserv.yml
  tasks:
    - name: Authenticate Agent services
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-units-preflight.yml
    - name: Identify active consumers
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-services.yml
    - name: Read configuration
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-config-preflight.yml
    - name: Activate
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-config.yml
      when: not restore
    - name: Restore dedicated credentials
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-credential-restore.yml
      when: restore
      vars:
        piserv_unifi_credential_paths:
          results: [{stat: {exists: true}}]
        piserv_unifi_credential_backup:
          results:
            - content: "{{ 'restored' | b64encode }}"
              item: {stat: {exists: true}, item: /etc/unifi-network-mcp/api-key}
""")

    def test_scoped_transaction(self):
        self.setup_fixture()
        gateway = UNITS / "hermes-gateway.service"
        self.systemctl("stop", gateway.name)
        gateway.rename(gateway.with_suffix(".saved"))
        self.systemctl("daemon-reload")
        transaction = self.playbook.read_text()
        self.playbook.write_text("""---
- name: Refresh a new Agent before optional services are installed
  hosts: localhost
  gather_facts: false
  vars:
    hermes_unifi_restart_required: true
  tasks:
    - name: Identify active services
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-services.yml
    - name: Refresh installed services
      ansible.builtin.import_tasks: ../tasks/hermes-unifi-agent-refresh.yml
""")
        self.play()
        self.assertFalse(gateway.exists())
        gateway.with_suffix(".saved").rename(gateway)
        self.systemctl("daemon-reload")
        self.play()
        self.assertEqual(
            self.systemctl("show", gateway.name, "--property=MainPID", "--value"), "0"
        )
        self.systemctl("start", gateway.name)
        self.playbook.write_text(transaction)
        self.play(check=True)
        self.play()
        self.assertFalse(WEBUI.exists())
        WEBUI.write_text("[Service]\nExecStart=/bin/false\n")
        self.systemctl("daemon-reload")
        self.play(error="unmanaged WebUI service")
        WEBUI.write_text(
            """# Managed by marcomc.hermes_webui
[Service]
User=hermes-agent
EnvironmentFile=/usr/local/lib/hermes-webui/.env
ExecStart=/usr/bin/python3 -m http.server 8787 --bind 127.0.0.1
"""
            + "".join(f"BindReadOnlyPaths={s}:{t}\n" for s, t in SOURCES)
        )
        self.systemctl("daemon-reload")
        POLICY.write_text("stopped\n")
        self.play()
        self.assertEqual(self.pid(), "0")
        self.systemctl("start", WEBUI.name)
        POLICY.write_text("before activation\n")
        before = self.pid()
        self.play(check=True)
        self.assertEqual(before, self.pid())
        self.play()
        self.assertNotEqual(before, self.pid())
        self.verify_mounts()
        before = self.pid()
        self.assertIn("changed=0", self.play())
        self.assertEqual(before, self.pid())

        # Emulate interruption after atomic publication but before restart.
        shutil.copy2(POLICY, POLICY.with_suffix(".new"))
        POLICY.with_suffix(".new").replace(POLICY)
        self.play()
        self.assertNotEqual(before, self.pid())
        self.verify_mounts()
        POLICY.write_text("original\n")
        before = self.pid()
        Path("/run/fail-probe").touch()
        self.play(error="Hermes configuration was restored")
        self.assertEqual(POLICY.read_text(), "original\n")
        self.assertNotEqual(before, self.pid())
        self.verify_mounts()
        before = self.pid()
        self.play(restore=True)
        self.assertNotEqual(before, self.pid())
        self.verify_mounts()
        self.assertEqual(Path("/etc/unifi-network-mcp/api-key").read_text(), "restored")


if __name__ == "__main__":
    unittest.main()
