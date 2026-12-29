"""Exercise the role's read-only Hermes environment selection."""

import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = (
    pathlib.Path(__file__).resolve().parents[1]
    / "roles/hermes_agent/files/resolve-runtime-python.py"
)


class RuntimeSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name).resolve() / "checkout"
        self.home = pathlib.Path(self.temp.name).resolve() / "home"
        self.root.mkdir()
        self.home.mkdir()
        key = hashlib.sha256(str(self.root.resolve()).encode()).hexdigest()[:16]
        self.state = self.home / "installs" / key

    def select(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.root), str(self.home)],
            capture_output=True,
            text=True,
            check=False,
        )

    def write_selection(self, environment):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "facts.json").write_text(
            json.dumps({"packages": {"venv": {"environment": str(environment)}}})
        )

    def test_legacy_environment(self):
        result = self.select()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), str((self.root / "venv").resolve()))

    def test_missing_selection_cannot_activate_a_stale_legacy_venv(self):
        (self.root / "venv").mkdir()
        (self.state / "environments").mkdir(parents=True)
        result = self.select()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing its selection", result.stderr)

    def test_selected_generation(self):
        environment = self.state / "environments" / ("a" * 32) / "venv"
        environment.mkdir(parents=True)
        (environment / "pyvenv.cfg").touch()
        self.write_selection(environment)
        result = self.select()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), str(environment.resolve()))

    def test_rejects_external_and_missing_generations(self):
        for environment in (self.root, self.state / "environments" / "missing"):
            with self.subTest(environment=environment):
                self.write_selection(environment)
                self.assertNotEqual(self.select().returncode, 0)

    def test_rejects_wrong_generation_depth(self):
        for environment in (
            self.state / "environments",
            self.state / "environments" / "venv",
            self.state / "environments" / ("a" * 32) / "extra" / "venv",
        ):
            with self.subTest(environment=environment):
                environment.mkdir(parents=True, exist_ok=True)
                (environment / "pyvenv.cfg").touch()
                self.write_selection(environment)
                self.assertNotEqual(self.select().returncode, 0)

    def test_rejects_symlinked_state_and_environment(self):
        environment = self.state / "environments" / ("a" * 32) / "venv"
        environment.mkdir(parents=True)
        (environment / "pyvenv.cfg").touch()
        alias = self.state / "environments" / ("b" * 32)
        alias.symlink_to(environment.parent, target_is_directory=True)
        self.write_selection(alias / "venv")
        self.assertNotEqual(self.select().returncode, 0)
        self.write_selection(environment)
        facts = self.state / "facts.json"
        facts.rename(self.state / "real-facts.json")
        facts.symlink_to(self.state / "real-facts.json")
        self.assertNotEqual(self.select().returncode, 0)


if __name__ == "__main__":
    unittest.main()
