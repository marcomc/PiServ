"""Exercise the LAN preflight's actual WebUI inspector arguments."""

import importlib.util
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from jinja2 import Environment

ANSIBLE = Path(__file__).resolve().parents[1]
PREFLIGHT = ANSIBLE / "tasks/hermes-desktop-preflight.yml"
INSPECTOR = ANSIBLE / "roles/hermes_webui/files/inspect-service.py"


class WebuiPreflightTests(unittest.TestCase):
    def test_listener_assertion_accepts_only_current_script_output(self):
        tasks = yaml.safe_load(PREFLIGHT.read_text(encoding="utf-8"))
        block = next(task["block"] for task in tasks if task["name"] ==
                     "Validate the LAN WebUI endpoint before publication")
        probe = next(task for task in block if task["name"] ==
                     "Verify the WebUI service owns the listener and current policy mounts")
        assertion = next(task for task in block if task["name"] ==
                         "Require the managed WebUI listener before publishing on LAN")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "probe.py"
            playbook = root / "play.yml"
            fixture_probe = {
                **probe,
                "ansible.builtin.script": {"cmd": str(script), "executable": sys.executable},
            }
            playbook.write_text(yaml.safe_dump([{
                "hosts": "localhost", "gather_facts": False,
                "tasks": [fixture_probe, assertion],
            }]), encoding="utf-8")
            for output, accepted in (
                (b"current\n", True), (b"current\r\n", True),
                (b"stale\r\n", False), (b"inactive\r\n", False),
            ):
                with self.subTest(output=output):
                    script.write_text(
                        f"import sys\nsys.stdout.buffer.write({output!r})\n", encoding="utf-8"
                    )
                    result = subprocess.run(
                        ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook)],
                        text=True, capture_output=True, check=False, timeout=60,
                    )
                    self.assertEqual(result.returncode == 0, accepted,
                                     result.stdout + result.stderr)
                    if not accepted:
                        self.assertIn("Require the managed WebUI listener before publishing on LAN",
                                      result.stdout)

    def test_lan_listener_uses_managed_directory(self):
        tasks = yaml.safe_load(PREFLIGHT.read_text(encoding="utf-8"))
        block = next(task["block"] for task in tasks if task["name"] ==
                     "Validate the LAN WebUI endpoint before publication")
        task = next(item for item in block if item["name"] ==
                    "Verify the WebUI service owns the listener and current policy mounts")
        spec = importlib.util.spec_from_file_location("webui_inspector", INSPECTOR)
        inspector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inspector)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            agent = root / "agent"
            home = root / "home"
            webui = root / "webui"
            managed = agent / ".hermes-managed"
            managed.mkdir(parents=True)
            (managed / "config.yaml").write_text("policy: current\n", encoding="utf-8")
            webui.mkdir()
            (webui / ".env").write_bytes(b"KEY=value\n")
            policy = root / "policy"
            policy.write_bytes(b"workspace policy")
            workspace = home / "workspace"
            workspace.mkdir(parents=True)
            os.link(policy, workspace / "AGENTS.md")

            env = Environment()
            env.filters["quote"] = shlex.quote
            command = env.from_string(task["ansible.builtin.script"]["cmd"]).render(
                playbook_dir=str(ANSIBLE / "playbooks"),
                piserv_hermes_webui_runtime_user="runtime",
                piserv_hermes_webui_hermes_home=str(home),
                piserv_hermes_webui_hermes_agent_dir=str(agent),
            )
            args = shlex.split(command)
            self.assertEqual(Path(args[0]).resolve(), INSPECTOR)
            self.assertEqual(args[7], str(managed))
            # Substitute only fixture-specific service, root and policy paths.
            proc = root / "proc"
            process = proc / "123"
            process.mkdir(parents=True)
            (process / "environ").write_bytes(b"KEY=value\0")
            (process / "mountinfo").write_text(
                f"1 0 0:1 / {workspace}/AGENTS.md ro - none none rw\n",
                encoding="utf-8",
            )
            for source in (managed / "config.yaml", workspace / "AGENTS.md"):
                target = process / "root" / str(source).lstrip("/")
                target.parent.mkdir(parents=True, exist_ok=True)
                os.link(source, target)

            def inspect(managed_arg):
                return inspector.inspect(
                    args[1], webui, int(args[3]), process.owner(), True,
                    home, managed_arg, str(policy),
                )

            with (
                patch.object(inspector, "Path", side_effect=lambda value: proc if value == "/proc" else Path(value)),
                patch.object(inspector, "main_pid", return_value=0) as pid,
                patch.object(inspector, "owns_listener", return_value=True),
            ):
                self.assertEqual(inspect(args[7]), "inactive")  # fresh service
                pid.return_value = 123
                self.assertEqual(inspect(args[7]), "current")
                # The former file argument makes the real consumer append to a file.
                legacy = agent / ".hermes-config.yaml"
                legacy.write_text("legacy", encoding="utf-8")
                with self.assertRaises(NotADirectoryError):
                    inspect(str(legacy))
                # A replaced policy inode is stale until the service is refreshed.
                replacement = managed / "replacement"
                replacement.write_text("policy: updated\n", encoding="utf-8")
                replacement.replace(managed / "config.yaml")
                self.assertEqual(inspect(args[7]), "stale")
                target = process / "root" / str(managed / "config.yaml").lstrip("/")
                target.unlink()
                os.link(managed / "config.yaml", target)
                self.assertEqual(inspect(args[7]), "current")


if __name__ == "__main__":
    unittest.main()
