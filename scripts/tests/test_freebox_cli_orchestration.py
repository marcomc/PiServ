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


if __name__ == "__main__":
    unittest.main()
