"""Regression tests for the PiServ Freebox CLI integration."""

import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAYBOOKS = REPO_ROOT / "ansible" / "playbooks"
ROLE = REPO_ROOT / "ansible" / "roles" / "freebox_cli"


def load_yaml(path: Path):
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


class FreeboxCliOrchestrationTests(unittest.TestCase):
    """Verify the installation and operator-owned authorization contract."""

    def test_full_install_imports_freebox_cli_once(self) -> None:
        entries = load_yaml(PLAYBOOKS / "piserv-install.yml")
        imports = [entry.get("import_playbook") for entry in entries]
        self.assertEqual(imports.count("freebox-cli.yml"), 1)

    def test_standalone_playbook_binds_the_project_default(self) -> None:
        (play,) = load_yaml(PLAYBOOKS / "freebox-cli.yml")
        (role,) = play["roles"]
        self.assertEqual(role["role"], "freebox_cli")
        self.assertEqual(role["vars"]["freebox_cli_runtime_user"], "admin")
        self.assertEqual(
            role["vars"]["freebox_cli_package_version"],
            "{{ piserv_freebox_cli_package_version }}",
        )

    def test_default_and_project_policy_track_latest(self) -> None:
        defaults = load_yaml(ROLE / "defaults" / "main.yml")
        project_vars = load_yaml(REPO_ROOT / "ansible" / "group_vars" / "piserv.yml")
        self.assertEqual(defaults["freebox_cli_package_version"], "latest")
        self.assertEqual(project_vars["piserv_freebox_cli_package_version"], "latest")

    def test_role_precreates_private_profile_and_uses_pip_module(self) -> None:
        tasks = load_yaml(ROLE / "tasks" / "main.yml")
        names = [task.get("name") for task in tasks]
        self.assertIn("Create the private Freebox CLI configuration directory", names)
        pip_tasks = [task for task in tasks if "ansible.builtin.pip" in task]
        self.assertEqual(len(pip_tasks), 1)
        self.assertEqual(pip_tasks[0]["ansible.builtin.pip"]["state"], "{{ 'latest' if freebox_cli_package_version == 'latest' else 'present' }}")

    def test_check_mode_reports_pending_bootstrap_and_gates_wrapper(self) -> None:
        tasks = load_yaml(ROLE / "tasks" / "main.yml")
        pending = next(
            task for task in tasks
            if task.get("name") == "Determine whether Freebox CLI check mode has pending bootstrap"
        )
        report = next(
            task for task in tasks
            if task.get("name") == "Report pending Freebox CLI check-mode bootstrap"
        )
        wrapper = next(
            task for task in tasks
            if task.get("name") == "Install the root-controlled Freebox CLI wrapper"
        )
        self.assertIn("ansible_check_mode", pending["ansible.builtin.set_fact"]["freebox_cli_check_bootstrap_pending"])
        self.assertIn("freebox_cli_check_bootstrap_pending", report["when"])
        self.assertIn("not freebox_cli_check_bootstrap_pending", wrapper["when"])

    def test_partial_installations_are_rejected_before_check_mode_defer(self) -> None:
        tasks = load_yaml(ROLE / "tasks" / "main.yml")
        guard = next(
            task for task in tasks
            if task.get("name") == "Refuse to defer an inconsistent partial Freebox CLI installation"
        )
        expression = guard["ansible.builtin.assert"]["that"][0]
        self.assertIn("not ansible_check_mode", expression)
        self.assertIn("freebox_cli_state != 'present'", expression)
        self.assertIn("not freebox_cli_artifact_stats.results[0].stat.exists", expression)
        self.assertIn("freebox_cli_artifact_stats.results[5].stat.isreg", expression)

    def test_check_mode_reports_a_pending_pinned_version_transition(self) -> None:
        tasks = load_yaml(ROLE / "tasks" / "main.yml")
        report = next(
            task for task in tasks
            if task.get("name") == "Report a pending Freebox CLI version transition in check mode"
        )
        probe = next(
            task for task in tasks
            if task.get("name") == "Validate installed Freebox CLI binary"
        )
        self.assertIn("ansible_check_mode", report["when"])
        self.assertIn("freebox_cli_state == 'present'", report["when"])
        self.assertIn("not freebox_cli_check_bootstrap_pending", report["when"])
        self.assertIn("freebox_cli_version_probe.stdout is defined", report["when"])
        self.assertIn("freebox_cli_package_version != 'latest'", report["when"])
        self.assertIn("not ansible_check_mode", probe["failed_when"][0])

    def test_profile_creation_applies_configured_group(self) -> None:
        tasks = load_yaml(ROLE / "tasks" / "main.yml")
        profile_tasks = [
            task for task in tasks
            if task.get("name") in {
                "Create the private Freebox CLI parent configuration directory",
                "Create the private Freebox CLI configuration directory",
            }
        ]
        self.assertEqual(len(profile_tasks), 2)
        for task in profile_tasks:
            module = task["ansible.builtin.file"]
            self.assertEqual(module["group"], "{{ freebox_cli_runtime_group }}")


if __name__ == "__main__":
    unittest.main()
