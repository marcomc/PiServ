"""Exercise the Ansible-facing probe's ready, missing and error outcomes."""

import getpass
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1]
PROBE = ROLE / "files" / "probe-python-extras.py"
FIXTURE = ROLE / "tests" / "fixtures" / "python-extras"


class ProbePythonExtrasTests(unittest.TestCase):
    def run_probe(self, *extras, ready=False, fail=False):
        env = os.environ.copy()
        env.pop("PM_FIXTURE_READY", None)
        env.pop("PM_FIXTURE_FAIL", None)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if ready:
            env["PM_FIXTURE_READY"] = "1"
        if fail:
            env["PM_FIXTURE_FAIL"] = "1"
        return subprocess.run(
            [sys.executable, str(PROBE), str(FIXTURE), *extras],
            env=env, capture_output=True, text=True, check=False,
        )

    def test_ready_and_missing_extras_are_distinct(self):
        self.assertEqual(self.run_probe("stt-whisper", ready=True).returncode, 0)
        self.assertEqual(self.run_probe("stt-whisper").returncode, 1)

    def test_invalid_pm_state_is_not_reported_as_missing(self):
        result = self.run_probe("stt-whisper", fail=True)
        self.assertNotIn(result.returncode, (0, 1))
        self.assertIn("PM state is invalid", result.stderr)

    def test_missing_arguments_are_rejected(self):
        self.assertNotEqual(self.run_probe().returncode, 0)

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Ansible is not installed")
    def test_ansible_convergence_preserves_user_state(self):
        with tempfile.TemporaryDirectory(prefix="hermes-extras-test-") as temporary:
            root = Path(temporary).resolve()
            project = root / "checkout"
            shutil.copytree(FIXTURE / "pm", project / "pm")
            pm_dir = root / "installs" / hashlib.sha256(str(project).encode()).hexdigest()[:16]
            selected = pm_dir / "environments" / ("a" * 32) / "venv"
            selected.parent.mkdir(parents=True)
            venv.EnvBuilder(with_pip=False).create(selected)
            module_file = selected / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages" / "faster_whisper.py"
            state = root / "state.json"
            state.write_text(json.dumps({
                "extras": [], "installs": 0, "repairs": 0,
                "plugins": ["user-plugin"], "provider": "openai",
            }), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "USER": getpass.getuser(),
                "PM_FIXTURE_HOME": str(root),
                "PM_FIXTURE_PROJECT": str(project),
                "PM_FIXTURE_STATE": str(state),
                "PM_FIXTURE_PM_DIR": str(pm_dir),
                "PM_FIXTURE_SELECTED": str(selected),
                "PM_FIXTURE_MODULE_FILE": str(module_file),
                "PM_FIXTURE_EXPECT": "1",
                "PM_FIXTURE_ENFORCE_ENV": "1",
                "HERMES_INSTALL_STATE_DIR": str(root / "foreign-state"),
                "HERMES_INSTALL_ROOT": str(root / "foreign-root"),
                "HERMES_RUNTIME_DIR": str(root / "foreign-tools"),
                "ANSIBLE_LOCAL_TEMP": str(root / "ansible-local"),
            })
            pm_marker = root / "pm-called"
            env["PM_FIXTURE_RAN_MARKER"] = str(pm_marker)
            env["PM_FIXTURE_FAIL"] = "1"
            preview = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", "--check",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "preview.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            self.assertIn("Hermes Python extras will be synchronized", preview.stdout)
            self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["installs"], 0)
            self.assertFalse(pm_marker.exists(), "check mode must not start PM")
            facts = pm_dir / "facts.json"
            facts.write_text('{"packages": {}}', encoding="utf-8")
            env["PM_FIXTURE_EXPECT"] = "0"
            partial = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", "--check",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "preview.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(partial.returncode, 0, partial.stdout + partial.stderr)
            self.assertIn("Hermes Python extras will be synchronized", partial.stdout)
            self.assertFalse(pm_marker.exists(), "partial preview must not start PM")
            facts.unlink()
            env["PM_FIXTURE_EXPECT"] = "1"
            env.pop("PM_FIXTURE_RAN_MARKER")
            env.pop("PM_FIXTURE_FAIL")
            env["PM_FIXTURE_SKIP_INSTALL"] = "1"
            incomplete = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "converge.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(incomplete.returncode, 0)
            self.assertIn("Verify the selected environment includes the requested extras", incomplete.stdout)
            self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["installs"], 0)
            env.pop("PM_FIXTURE_SKIP_INSTALL")
            env["PM_FIXTURE_SKIP_REPAIR"] = "1"
            unrepaired = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "converge.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(unrepaired.returncode, 0)
            self.assertIn("Require each requested module to be importable", unrepaired.stdout)
            env.pop("PM_FIXTURE_SKIP_REPAIR")
            state.write_text(json.dumps({
                "extras": [], "installs": 0, "repairs": 0,
                "plugins": ["user-plugin"], "provider": "openai",
            }), encoding="utf-8")
            facts.unlink(missing_ok=True)
            module_file.unlink(missing_ok=True)
            result = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "converge.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["repairs"], 1)
            env["PM_FIXTURE_EXPECT"] = "0"
            env["PM_FIXTURE_RAN_MARKER"] = str(pm_marker)
            env["PM_FIXTURE_FAIL"] = "1"
            preview = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", "--check",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "preview.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
            self.assertFalse(pm_marker.exists(), "converged check mode must not start PM")
            self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["installs"], 2)
            facts.write_text('{"packages": {"venv": {"extras": "invalid"}}}', encoding="utf-8")
            invalid = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", "--check",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "preview.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("Require a valid recorded extras list", invalid.stdout)
            self.assertFalse(pm_marker.exists(), "invalid preview must not start PM")
            facts.write_text(json.dumps({"packages": {"venv": {
                "stamp": "fixture", "environment": str(selected),
            }}}), encoding="utf-8")
            missing = subprocess.run(
                ["ansible-playbook", "-i", "localhost,", "-c", "local", "--check",
                 "-e", f"role_path={ROLE}", str(FIXTURE / "preview.yml")],
                env=env, capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("Require a valid recorded extras list", missing.stdout)
            self.assertFalse(pm_marker.exists(), "incomplete preview must not start PM")


if __name__ == "__main__":
    unittest.main()
