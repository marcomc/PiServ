"""Exercise the real migration preview gate with and without system PyYAML."""

import copy
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml


class MigrationCheckModeTest(unittest.TestCase):
    def test_preview_requires_system_pyyaml(self):
        tasks_dir = Path(__file__).resolve().parents[1] / "tasks"
        tasks = yaml.safe_load((tasks_dir / "configure-managed-overlay.yml").read_text())
        names = (
            "Probe system PyYAML for the migration preview",
            "Report deferred migration preview when system PyYAML is unavailable",
            "Preserve writable configuration and existing MCP connectors before publication",
        )
        selected = [next(task for task in tasks if task["name"] == name) for name in names]
        self.assertEqual(selected[0]["ansible.builtin.command"]["argv"][0], "/usr/bin/python3")

        for available in (False, True):
            with self.subTest(pyyaml_available=available), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                marker = root / "preview-ran"
                probe, report, preview = copy.deepcopy(selected)
                probe["ansible.builtin.command"]["argv"][0] = sys.executable
                if not available:
                    # Disable site packages to reproduce an interpreter without PyYAML.
                    probe["ansible.builtin.command"]["argv"].insert(1, "-S")
                # Keep the production guard and check_mode setting. Replace only
                # the privileged migration command with an observable fixture.
                preview["ansible.builtin.command"] = {"argv": ["/usr/bin/touch", str(marker)]}
                preview.pop("become", None)
                preview.pop("become_user", None)
                play = [{
                    "hosts": "localhost", "connection": "local", "gather_facts": False,
                    "vars": {
                        "ansible_python_interpreter": sys.executable,
                        "hermes_agent_checkout": {"stat": {"exists": True}},
                        "hermes_agent_overlay_helpers": {"results": [{"stat": {"exists": True}}]},
                    },
                    "tasks": [
                        probe, report, preview,
                        {"name": "Inspect preview fixture", "ansible.builtin.stat": {"path": str(marker)},
                         "register": "fixture_marker"},
                        {"name": "Require the expected preview behavior", "ansible.builtin.assert": {
                            "that": [
                                f"fixture_marker.stat.exists == {available}",
                                f"(hermes_agent_system_pyyaml_probe.rc == 0) == {available}",
                                f"(hermes_agent_overlay_migration is skipped) == {not available}",
                                f"(hermes_agent_migration_preview_deferred is skipped) == {available}",
                            ],
                        }},
                    ],
                }]
                playbook = root / "fixture.yml"
                playbook.write_text(yaml.safe_dump(play, sort_keys=False))
                env = os.environ.copy()
                env.update({
                    "ANSIBLE_LOCAL_TEMP": str(root / "ansible-local"),
                    "ANSIBLE_REMOTE_TEMP": str(root / "ansible-remote"),
                    "ANSIBLE_HOME": str(root / "ansible-home"),
                    "PYTHONDONTWRITEBYTECODE": "1",
                })
                result = subprocess.run(
                    [sys.executable, "-m", "ansible.cli.playbook", "-i", "localhost,",
                     str(playbook), "--check"],
                    env=env, text=True, capture_output=True, timeout=60, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
