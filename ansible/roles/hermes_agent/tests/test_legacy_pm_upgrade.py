"""Exercise the Ansible decisions for a verified legacy runtime on the same revision."""

import base64
import os
import pwd
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[1]


def run_tasks(tasks, variables, check=False, parent_env=None):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        playbook = root / "fixture.yml"
        play = {
            "hosts": "localhost", "connection": "local", "gather_facts": False,
            "vars": variables, "tasks": tasks,
        }
        if parent_env is not None:
            play["environment"] = parent_env
        playbook.write_text(yaml.safe_dump([play], sort_keys=False))
        env = os.environ.copy()
        env.update({"ANSIBLE_LOCAL_TEMP": str(root / "local"),
                    "ANSIBLE_REMOTE_TEMP": str(root / "remote"),
                    "ANSIBLE_HOME": str(root / "home")})
        command = [sys.executable, "-m", "ansible.cli.playbook", "-i", "localhost,", str(playbook)]
        if check:
            command.append("--check")
        return subprocess.run(command, env=env, text=True, capture_output=True, timeout=60, check=False)


class LegacyPMUpgradeTest(unittest.TestCase):
    def test_existing_legacy_core_requires_preparation_before_extras(self):
        tasks = yaml.safe_load((ROLE / "tasks/install-hermes.yml").read_text())
        guard = next(t for t in tasks if t["name"] == "Require a package-managed core before maintaining Python extras")
        variables = {"hermes_agent_install_dir": "/opt/hermes", "hermes_agent_runtime_venv": "/opt/hermes/venv",
                     "hermes_agent_python_extras": ["stt-whisper"], "hermes_agent_install_required": False}
        marker = {"name": "Reach runtime mutation", "ansible.builtin.debug": {"msg": "mutation reached"}}
        applied = run_tasks([guard, marker], variables)
        self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn("Prepare the core and service package store", applied.stdout)
        self.assertNotIn("TASK [Reach runtime mutation]", applied.stdout)
        preview = run_tasks([guard, marker], variables, check=True)
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertIn("TASK [Reach runtime mutation]", preview.stdout)

    def test_active_webui_preview_is_deferred_only_for_agent_refresh(self):
        playbook = yaml.safe_load((ROLE.parents[1] / "playbooks/hermes-webui.yml").read_text())
        names = {"Report WebUI validation deferred by pending Agent bootstrap",
                 "Skip WebUI refresh preview until Agent bootstrap completes"}
        selected = [task for task in playbook[0]["pre_tasks"] if task["name"] in names]
        marker = {"name": "Reach WebUI runtime validation", "ansible.builtin.debug": {"msg": "runtime probe"}}
        for refresh, pending, skipped in ((True, True, True), (True, False, False), (False, True, False)):
            with self.subTest(refresh=refresh, pending=pending):
                result = run_tasks(selected + [marker], {
                    "piserv_hermes_webui_refresh_only": refresh,
                    "hermes_agent_runtime_preview_pending": pending,
                }, check=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual("TASK [Reach WebUI runtime validation]" not in result.stdout, skipped)

    def test_preflight_runs_for_legacy_upgrade_even_without_extras(self):
        tasks = yaml.safe_load((ROLE / "tasks/install-hermes.yml").read_text())
        task = next(t for t in tasks if t["name"] == "Preflight the service package store before runtime mutation")
        del task["ansible.builtin.include_tasks"]
        task["ansible.builtin.debug"] = {"msg": "preflight ran"}
        task["register"] = "fixture_preflight"
        for install_required, skipped in ((True, False), (False, True)):
            with self.subTest(install_required=install_required):
                result = run_tasks([task, {"name": "Check preflight", "ansible.builtin.assert": {
                    "that": [f"(fixture_preflight is skipped) == {skipped}"]}}], {
                        "hermes_agent_install_required": install_required,
                        "hermes_agent_runtime_venv": "/opt/hermes/venv",
                        "hermes_agent_install_dir": "/opt/hermes",
                        "hermes_agent_python_extras": [],
                    })
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_service_bootstrap_detects_missing_or_stale_revision(self):
        block = yaml.safe_load((ROLE / "tasks/bootstrap-user-runtime.yml").read_text())[0]["block"]
        task = next(t for t in block if t["name"] == "Record whether service dependency synchronization is pending")
        cases = ((False, "same", True), (True, "old", True),
                 (True, "same", False), (True, "", True))
        for facts_exist, revision, expected in cases:
            with self.subTest(facts_exist=facts_exist, revision=revision):
                result = run_tasks([task, {"name": "Check pending state", "ansible.builtin.assert": {
                    "that": [f"(hermes_agent_pm_bootstrap_pending | bool) == {expected}"]}}], {
                        "hermes_agent_pm_restore": {"stat": {"exists": False}},
                        "hermes_agent_pm_paths": {"results": [{}, {}, {}, {"stat": {"exists": facts_exist}}]},
                        "hermes_agent_pm_revision": {"content": base64.b64encode(revision.encode()).decode()},
                        "hermes_agent_effective_repo_version": "same",
                    }, check=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bootstrap_and_plugin_ignore_inherited_pm_overrides(self):
        unsafe = ("HERMES_INSTALL_STATE_DIR", "HERMES_INSTALL_ROOT", "HERMES_RUNTIME_DIR", "PYTHONPATH", "PYTHONHOME")
        for filename in ("bootstrap-user-runtime.yml", "bootstrap-user-plugin.yml"):
            with self.subTest(filename=filename):
                original = yaml.safe_load((ROLE / "tasks" / filename).read_text())[0]
                probe = {"name": "Probe the task environment", "environment": original["environment"],
                         "ansible.builtin.command": {"argv": ["/usr/bin/env"]},
                         "register": "fixture_env", "changed_when": False}
                assertion = {"name": "Require isolated PM environment", "ansible.builtin.assert": {
                    "that": [f"'{key}=' in fixture_env.stdout_lines" for key in unsafe]}}
                result = run_tasks([probe, assertion], {
                    "hermes_agent_home": "/tmp/hermes-fixture",
                    "hermes_agent_managed_dir": "/tmp/hermes-fixture-managed",
                }, parent_env={key: "/tmp/foreign-sentinel" for key in unsafe})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_pending_runtime_defers_policy_and_tool_probes_in_check_mode(self):
        configure = yaml.safe_load((ROLE / "tasks/configure.yml").read_text())
        names = {"Record pending runtime and dependency work for the preview",
                 "Report deferred service validation while runtime installation is pending",
                 "Inspect effective policy before configuring service access"}
        selected = [task for task in configure if task["name"] in names]
        policy = selected[-1]
        del policy["ansible.builtin.include_tasks"]
        policy["ansible.builtin.debug"] = {"msg": "runtime policy probe ran"}
        policy["register"] = "fixture_policy"
        catalog = yaml.safe_load((ROLE / "tasks/validate-tool-catalog.yml").read_text())
        probe = next(task for task in catalog if task["name"] == "Validate the installed Hermes CLI tool catalog")
        del probe["block"]
        probe["ansible.builtin.debug"] = {"msg": "runtime catalog probe ran"}
        probe["register"] = "fixture_catalog"
        cases = ((True, False, False, True, False), (False, True, False, True, False),
                 (False, False, True, True, False), (False, False, False, True, False),
                 (False, False, False, False, False), (False, False, False, True, True))
        for core, path, bootstrap, user, legacy_extra in cases:
            pending = core or path or bootstrap or not user or legacy_extra
            with self.subTest(core=core, path=path, bootstrap=bootstrap, user=user, legacy_extra=legacy_extra):
                assertion = {"name": "Check probe behavior", "ansible.builtin.assert": {
                    "that": [f"(fixture_policy is skipped) == {pending}",
                             f"(fixture_catalog is skipped) == {pending}"]}}
                result = run_tasks(selected + [probe, assertion], {
                    "hermes_agent_install_required": core,
                    "hermes_agent_pm_path_transition_pending": path,
                    "hermes_agent_pm_bootstrap_pending": bootstrap,
                    "hermes_agent_runtime_user_available": user,
                    "hermes_agent_install_dir": "/opt/hermes",
                    "hermes_agent_runtime_venv": "/opt/hermes/venv" if legacy_extra else "/opt/core/venv",
                    "hermes_agent_python_extras": ["stt-whisper"] if legacy_extra else [],
                    "hermes_agent_checkout": {"stat": {"exists": True}},
                    "hermes_agent_overlay_paths": {"results": [{}, {"stat": {"exists": True}}]},
                    "hermes_agent_tool_catalog_config": {"stat": {"exists": True}},
                    "hermes_agent_installed_revision": {"stdout": "same"},
                    "hermes_agent_effective_repo_version": "same",
                }, check=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_incompatible_store_is_previewed_and_rejected_before_mutation(self):
        tasks = yaml.safe_load((ROLE / "tasks/preflight-user-pm.yml").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            (home / "tools").mkdir(parents=True)
            (home / "installs").mkdir()
            variables = {
                "hermes_agent_home": str(home),
                "hermes_agent_user_pm_state": str(home / "installs" / "selected"),
                "hermes_agent_user": "fixture-nonowner",
            }
            marker = {"name": "Reach runtime mutation", "ansible.builtin.debug": {"msg": "mutation reached"}}
            preview = run_tasks(tasks + [marker], variables, check=True)
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            self.assertIn("requires a separately verified service-owned PM transition", preview.stdout)
            preview_assertion = {"name": "Check transition state", "ansible.builtin.assert": {
                "that": ["hermes_agent_pm_path_transition_pending | bool"]}}
            preview = run_tasks(tasks + [preview_assertion], variables, check=True)
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            applied = run_tasks(tasks + [marker], variables)
            self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
            self.assertIn("before runtime mutation", applied.stdout)
            self.assertNotIn("TASK [Reach runtime mutation]", applied.stdout)

            variables["hermes_agent_user"] = pwd.getpwuid(os.getuid()).pw_name
            ready_assertion = {"name": "Check ready state", "ansible.builtin.assert": {
                "that": ["not (hermes_agent_pm_path_transition_pending | bool)"]}}
            ready = run_tasks(tasks + [ready_assertion], variables, check=True)
            self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
            accepted = run_tasks(tasks + [marker], variables)
            self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
            self.assertIn("TASK [Reach runtime mutation]", accepted.stdout)

            (home / "installs" / "selected").symlink_to(home / "tools")
            linked = run_tasks(tasks + [marker], variables)
            self.assertNotEqual(linked.returncode, 0, linked.stdout + linked.stderr)
            self.assertNotIn("TASK [Reach runtime mutation]", linked.stdout)
            (home / "installs" / "selected").unlink()
            (home / "installs" / "selected").mkdir()
            (home / "installs" / "selected" / "environments").symlink_to(home / "tools")
            linked_generation = run_tasks(tasks + [marker], variables)
            self.assertNotEqual(linked_generation.returncode, 0, linked_generation.stdout + linked_generation.stderr)
            self.assertIn("environments", linked_generation.stdout)
            self.assertNotIn("TASK [Reach runtime mutation]", linked_generation.stdout)
            (home / "installs" / "selected" / "environments").unlink()
            (home / "installs" / "selected" / "inputs").symlink_to(home / "missing")
            dangling = run_tasks(tasks + [marker], variables)
            self.assertNotEqual(dangling.returncode, 0, dangling.stdout + dangling.stderr)
            self.assertIn("inputs", dangling.stdout)
            self.assertNotIn("TASK [Reach runtime mutation]", dangling.stdout)
            (home / "installs" / "selected" / "inputs").unlink()
            (home / "installs" / "selected" / "locks").mkdir()
            for name in ("prepare.lock", "install.lock"):
                with self.subTest(lock=name):
                    link = home / "installs" / "selected" / "locks" / name
                    link.symlink_to(home / "missing")
                    linked_lock = run_tasks(tasks + [marker], variables)
                    self.assertNotEqual(linked_lock.returncode, 0, linked_lock.stdout + linked_lock.stderr)
                    self.assertIn(name, linked_lock.stdout)
                    self.assertNotIn("TASK [Reach runtime mutation]", linked_lock.stdout)
                    link.unlink()
            (home / "installs" / "selected" / "environments").mkdir()
            incomplete = run_tasks(tasks + [marker], variables)
            self.assertNotEqual(incomplete.returncode, 0, incomplete.stdout + incomplete.stderr)
            self.assertIn("no selection facts", incomplete.stdout)
            self.assertNotIn("TASK [Reach runtime mutation]", incomplete.stdout)
            incomplete_preview = run_tasks(tasks + [preview_assertion], variables, check=True)
            self.assertEqual(incomplete_preview.returncode, 0, incomplete_preview.stdout + incomplete_preview.stderr)
            self.assertIn("no selection facts", incomplete_preview.stdout)

    def test_runtime_replacement_decision(self):
        tasks = yaml.safe_load((ROLE / "tasks/install-hermes.yml").read_text())
        decision = next(t for t in tasks if t["name"] == "Decide whether to replace the installed runtime")
        cases = (
            ("/opt/hermes/venv", ["stt-whisper"], True, "same", False),
            ("/opt/hermes/venv", [], True, "same", False),
            ("/opt/core/environments/selected/venv", ["stt-whisper"], True, "same", False),
            ("/opt/core/environments/selected/venv", ["stt-whisper"], True, "old", True),
            ("/opt/hermes/venv", ["stt-whisper"], False, "same", True),
        )
        for runtime, extras, verified, revision, expected in cases:
            with self.subTest(runtime=runtime, extras=extras, verified=verified, revision=revision):
                result = run_tasks([decision, {"name": "Require expected decision", "ansible.builtin.assert": {
                    "that": [f"(hermes_agent_install_required | bool) == {expected}"]}}], {
                        "hermes_agent_runtime_venv": runtime,
                        "hermes_agent_install_dir": "/opt/hermes",
                        "hermes_agent_runtime_verified": verified,
                        "hermes_agent_python_extras": extras,
                        "hermes_agent_installed_revision": {"stdout": revision},
                        "hermes_agent_effective_repo_version": "same",
                    })
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_legacy_check_defers_extras_until_core_bootstrap(self):
        tasks = yaml.safe_load((ROLE / "tasks/configure.yml").read_text())
        names = {"Preview Python extras on an uninstalled host",
                 "Require the service-owned PM for requested Python extras",
                 "Reconcile selected Hermes Python extras"}
        selected = [task for task in tasks if task["name"] in names]
        for task in selected:
            if "ansible.builtin.include_tasks" in task:
                task["ansible.builtin.debug"] = {"msg": "would start PM"}
                del task["ansible.builtin.include_tasks"]
                task["register"] = "fixture_extra_execution"
        selected.append({"name": "Require safe deferred preview", "ansible.builtin.assert": {
            "that": ["fixture_extra_execution is skipped"]}})
        result = run_tasks(selected, {
            "hermes_agent_install_dir": "/opt/hermes",
            "hermes_agent_runtime_venv": "/opt/hermes/venv",
            "hermes_agent_python_extras": ["stt-whisper"],
            "hermes_agent_runtime_user_available": True,
            "hermes_agent_checkout": {"stat": {"exists": True}},
            "hermes_agent_install_required": True,
        }, check=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("service PM bootstrap", result.stdout)


if __name__ == "__main__":
    unittest.main()
