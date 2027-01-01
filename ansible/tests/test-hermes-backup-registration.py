"""Exercise the project playbook's external-backup role inputs in isolation."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]


class BackupRegistrationTest(unittest.TestCase):
    def run_role(self, files=None, artifacts=None, webui_state="absent", expected_files=None, defer=False):
        project = yaml.safe_load((ROOT / "ansible/playbooks/hermes-agent.yml").read_text())
        role = next(entry for entry in project[0]["roles"] if entry["role"] == "hermes_agent")
        values = {
            "piserv_hermes_agent_dashboard_host": "127.0.0.1",
            "piserv_hermes_agent_dashboard_manage_basic_auth": False,
            "piserv_hermes_agent_dashboard_basic_auth_username": "",
            "piserv_hermes_agent_manage_home_assistant_mcp": False,
            "piserv_hermes_agent_home_assistant_mcp_name": "home-assistant-assist",
            "piserv_hermes_agent_home_assistant_mcp_url": "",
            "piserv_hermes_agent_enabled_toolsets": [],
            "piserv_hermes_webui_state": webui_state,
            "piserv_hermes_agent_defer_backup": defer,
            "piserv_hermes_webui_repo_root": "/opt/example-web",
            "expected_files": expected_files if expected_files is not None else (files or []),
            "expected_artifacts": artifacts or [],
        }
        if files is not None:
            values["piserv_hermes_agent_backup_external_files"] = files
        if artifacts is not None:
            values["piserv_hermes_agent_backup_external_artifact_files"] = artifacts
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            tasks = directory / "roles/hermes_agent/tasks"
            tasks.mkdir(parents=True)
            tasks.joinpath("main.yml").write_text(yaml.safe_dump([{
                "name": "Verify forwarded external backup lists",
                "ansible.builtin.assert": {"that": [
                    "hermes_agent_backup_external_files == expected_files",
                    "hermes_agent_backup_external_artifact_files == expected_artifacts",
                ]},
            }], sort_keys=False))
            playbook = directory / "playbook.yml"
            playbook.write_text(yaml.safe_dump([{
                "name": "Exercise project role input",
                "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": values, "vars_files": [str(ROOT / "ansible/vars/hermes-backup-policy.yml")],
                "roles": [role],
            }], sort_keys=False))
            environment = os.environ.copy()
            environment["ANSIBLE_ROLES_PATH"] = str(directory / "roles")
            environment["ANSIBLE_LOCAL_TEMP"] = str(directory / "ansible-local")
            environment["ANSIBLE_REMOTE_TEMP"] = str(directory / "ansible-remote")
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", str(playbook)],
                                    env=environment, text=True, capture_output=True,
                                    timeout=30, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_defaults_are_empty(self):
        self.run_role()

    def test_explicit_lists_are_forwarded(self):
        self.run_role(["/etc/example-service/private-file"], ["/opt/example-service/artifact-file"])

    def test_four_explicit_private_files_are_forwarded_in_order(self):
        self.run_role([
            "/etc/example-connector/private-key",
            "/etc/example-connector/private-password",
            "/usr/local/lib/example-web/private-password",
            "/usr/local/lib/example-web/private-environment",
        ])

    def test_webui_pair_and_custom_connectors_are_combined(self):
        custom = ["/etc/example-connector/private-key", "/etc/example-connector/password"]
        self.run_role(custom, webui_state="present", expected_files=[
            "/opt/example-web/.hermes-webui-password", "/opt/example-web/.env", *custom,
        ])

    def test_deferred_install_validates_only_independent_credentials(self):
        custom = ["/etc/example-connector/private-key", "/etc/example-connector/password"]
        self.run_role([
            "/opt/example-web/.hermes-webui-password", *custom, "/opt/example-web/.env",
        ], ["/opt/example-connector/artifact"], webui_state="present",
            expected_files=custom, defer=True)

    def test_existing_webui_registration_is_not_duplicated(self):
        pair = ["/opt/example-web/.hermes-webui-password", "/opt/example-web/.env"]
        self.run_role(pair, webui_state="present", expected_files=pair)

    def test_full_install_defers_backup_until_after_webui(self):
        plays = yaml.safe_load((ROOT / "ansible/playbooks/piserv-install.yml").read_text())
        imports = {play.get("import_playbook"): play for play in plays}
        order = [play.get("import_playbook") for play in plays]
        self.assertLess(order.index("hermes-agent.yml"), order.index("hermes-webui.yml"))
        self.assertLess(order.index("hermes-webui.yml"), order.index("hermes-agent-backup.yml"))
        self.assertTrue(imports["hermes-agent.yml"]["vars"]["piserv_hermes_agent_defer_backup"])

    def test_standalone_agent_and_finalizer_share_inventory(self):
        agent = yaml.safe_load((ROOT / "ansible/playbooks/hermes-agent.yml").read_text())[0]
        final = yaml.safe_load((ROOT / "ansible/playbooks/hermes-agent-backup.yml").read_text())[0]
        self.assertIn("../vars/hermes-backup-policy.yml", agent["vars_files"])
        self.assertIn("../vars/hermes-backup-policy.yml", final["vars_files"])
        role = next(entry for entry in agent["roles"] if entry["role"] == "hermes_agent")
        self.assertIn("piserv_hermes_backup_credentials", role["vars"]["hermes_agent_backup_external_files"])
        self.assertEqual("{{ piserv_hermes_backup_credentials }}",
                         final["tasks"][0]["vars"]["hermes_agent_backup_external_files"])

    def test_tracked_example_has_no_registered_paths(self):
        example = yaml.safe_load((ROOT / "ansible/vars/hermes-agent.yml.example").read_text())
        self.assertEqual(example["piserv_hermes_agent_backup_external_files"], [])
        self.assertEqual(example["piserv_hermes_agent_backup_external_artifact_files"], [])


if __name__ == "__main__":
    unittest.main()
