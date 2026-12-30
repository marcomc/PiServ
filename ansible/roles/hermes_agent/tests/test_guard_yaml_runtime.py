"""Exercise the startup guard with a real Python environment lacking PyYAML."""

import shutil
import subprocess
import tempfile
import unittest
import venv
from pathlib import Path

import yaml


GUARD = Path(__file__).resolve().parents[1] / "files/managed-guard.py"

# Use real PyYAML and an isolated interpreter; only the Debian package location
# and the Hermes loader/policy are fixtures. The production path is fixed.
PROBE = r'''
import importlib.util
import os
import sys
import types
from unittest import mock

assert importlib.util.find_spec("yaml") is None
spec = importlib.util.spec_from_file_location("guard", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
package, home = sys.argv[2:4]
guard.SYSTEM_YAML = guard.Path(package)
policy = {
    "agent": {"disabled_toolsets": ["terminal"]},
    "memory": {"write_approval": True},
    "skills": {"write_approval": True, "guard_agent_created": True},
}
effective = dict(policy, platform_toolsets={"cli": ["memory"]})
config = types.ModuleType("hermes_cli.config")
config.load_config = lambda: effective
scope = types.ModuleType("hermes_cli.managed_scope")
scope.load_managed_config = lambda **kwargs: policy
scope.apply_managed_overlay = lambda *args, **kwargs: policy
plugins = types.ModuleType("hermes_cli.plugins")
plugins.discover_plugins = lambda: None
plugins.get_plugin_toolsets = lambda: []
import json
import grp
group = grp.getgrgid(os.getgid()).gr_name
def trusted(directory, gid, name="config.yaml"):
    if name == "tool-policy.json":
        return json.dumps({"allowed": ["memory"], "denied": ["terminal"],
                           "dashboard_auth_required": False}).encode()
    return json.dumps(policy).encode()
os.environ.update(HERMES_HOME=home, HERMES_MANAGED_DIR=home)
sys.argv = ["guard", home, group]
with mock.patch.object(guard, "validate_system_yaml") as validate, \
     mock.patch.object(guard, "trusted_policy", side_effect=trusted), \
     mock.patch.dict(sys.modules, {"hermes_cli": types.ModuleType("hermes_cli"),
                                   "hermes_cli.config": config,
                                   "hermes_cli.managed_scope": scope,
                                   "hermes_cli.plugins": plugins}):
    guard.main()
    validate.assert_called_once_with(guard.SYSTEM_YAML)
    assert sys.modules["yaml"].__file__.startswith(package)
print("guard passed with isolated Python")
'''


class GuardYamlRuntimeTests(unittest.TestCase):
    def test_guard_with_venv_without_yaml(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = root / "venv"
            venv.EnvBuilder(with_pip=False).create(env)
            package = root / "system" / "yaml"
            shutil.copytree(
                Path(yaml.__file__).parent, package,
                ignore=shutil.ignore_patterns("__pycache__", "*.so", "*.pyd"),
            )
            home = root / "home"
            home.mkdir()
            config = home / "config.yaml"
            config.write_text("model: {}\n")
            config.chmod(0o600)
            result = subprocess.run(
                [str(env / "bin/python"), "-I", "-B", "-c", PROBE,
                 str(GUARD), str(package), str(home)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("guard passed", result.stdout)

    def test_system_package_rejects_untrusted_paths(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("guard", GUARD)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        with tempfile.TemporaryDirectory() as temp:
            package = Path(temp) / "yaml"
            package.mkdir()
            (package / "__init__.py").write_text("")
            # The temporary directory is under a writable ancestor.
            with self.assertRaises((ValueError, FileNotFoundError)):
                guard.validate_system_yaml(package)


if __name__ == "__main__":
    unittest.main()
