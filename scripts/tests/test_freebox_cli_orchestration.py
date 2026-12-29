"""Regression tests for the PiServ Freebox CLI integration."""

import re
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined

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
            if task.get("name") == "Validate and publish the installed Freebox CLI"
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

    def test_version_probe_and_pending_pin_use_the_same_output(self) -> None:
        tasks = load_yaml(ROLE / "tasks" / "main.yml")
        validation = next(t for t in tasks if "freebox_cli_observed_version" in t.get("vars", {}))
        self.assertIn("freebox_cli_state == 'present'", validation["when"])
        self.assertIn("not freebox_cli_check_bootstrap_pending", validation["when"])
        probe, report, wrapper = validation["block"]
        self.assertIn("ansible.builtin.template", wrapper)
        env = Environment(undefined=StrictUndefined)
        env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
        version = env.from_string(validation["vars"]["freebox_cli_observed_version"])
        failed = env.compile_expression(probe["failed_when"])
        pending = env.compile_expression(" and ".join(report["when"]))
        for stdout, stderr, rc, pin, check, error, change in (
            ("fbx 0.8.1", "", 0, "latest", False, False, False),
            ("", "fbx 0.8.1", 0, "latest", False, False, False),
            ("", "fbx 0.8.1", 0, "0.8.1", True, False, False),
            ("", "fbx 0.8.1", 0, "0.8.2", True, False, True),
            ("", "fbx 0.8.1", 0, "0.8.2", False, True, False),
            ("", "fbx 0.8.1", 1, "latest", False, True, False),
            ("", "warning", 0, "latest", False, True, False),
        ):
            result = dict(stdout=stdout, stderr=stderr, rc=rc)
            inputs = dict(freebox_cli_version_probe=result, freebox_cli_package_version=pin,
                          freebox_cli_observed_version=version.render(freebox_cli_version_probe=result),
                          ansible_check_mode=check)
            with self.subTest(inputs=inputs):
                self.assertEqual(failed(**inputs), error)
                self.assertEqual(pending(**inputs), change)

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
