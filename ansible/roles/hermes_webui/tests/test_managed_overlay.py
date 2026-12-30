"""Exercise projection and, when supplied, the pinned WebUI config and routes."""

import copy
import ast
import importlib.util
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import yaml

HELPER = Path(__file__).resolve().parents[1] / "files/managed-overlay.py"
SPEC = importlib.util.spec_from_file_location("webui_overlay", HELPER)
OVERLAY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OVERLAY)


def merge(base, policy):
    result = copy.deepcopy(base)
    for key, value in policy.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class ProjectionTests(unittest.TestCase):
    def test_denials_cannot_be_removed_by_session_override(self):
        class Scope:
            @staticmethod
            def load_managed_config(*, strict):
                return {"agent": {"disabled_toolsets": ["terminal"]}}

        result = OVERLAY.secured_agent_kwargs({"enabled_toolsets": ["terminal"],
                                              "disabled_toolsets": ["browser"]}, Scope)
        self.assertEqual(result["enabled_toolsets"], ["terminal"])
        self.assertEqual(result["disabled_toolsets"], ["browser", "terminal"])

    def test_integration_environment_is_loaded_as_user_and_rejects_control_keys(self):
        parser = types.ModuleType("hermes_cli.profile_env")
        parser.load_env_file = lambda _path: {"EXAMPLE_TOKEN": "test-value"}
        with tempfile.TemporaryDirectory() as directory:
            directory = str(Path(directory).resolve())
            path = Path(directory) / "integration.env"
            path.write_text("EXAMPLE_TOKEN=test-value\n", encoding="utf-8")
            with patch.dict(sys.modules, {"hermes_cli.profile_env": parser}), patch.dict(
                os.environ, {"HERMES_HOME": directory, "HERMES_WEBUI_AGENT_ENV_FILES": str(path)}
            ):
                OVERLAY.load_integration_environment()
                self.assertEqual(os.environ["EXAMPLE_TOKEN"], "test-value")
                parser.load_env_file = lambda _path: {"HERMES_MANAGED_DIR": "elsewhere"}
                with self.assertRaises(RuntimeError):
                    OVERLAY.load_integration_environment()
                link = Path(directory) / "link.env"
                link.symlink_to(path)
                os.environ["HERMES_WEBUI_AGENT_ENV_FILES"] = str(link)
                with self.assertRaises(RuntimeError):
                    OVERLAY.load_integration_environment()

    def test_missing_optional_environment_and_unsafe_paths(self):
        parser = types.ModuleType("hermes_cli.profile_env")
        parser.load_env_file = lambda _path: self.fail("Unsafe or absent file was loaded")
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            missing = home / "home-assistant-mcp.env"
            with patch.dict(sys.modules, {"hermes_cli.profile_env": parser}), patch.dict(
                os.environ, {"HERMES_HOME": str(home), "HERMES_WEBUI_AGENT_ENV_FILES": str(missing)}
            ):
                OVERLAY.load_integration_environment()
                missing.symlink_to(home / "absent")
                with self.assertRaises(RuntimeError):
                    OVERLAY.load_integration_environment()
                missing.unlink()
                missing.mkdir()
                with self.assertRaises(RuntimeError):
                    OVERLAY.load_integration_environment()

    def test_preserves_user_siblings_and_never_copies_managed_auth(self):
        raw = {"dashboard": {"theme": "dark"}, "mcp_servers": {"one": {"url": "${URL}"}}}
        policy = {"dashboard": {"basic_auth": {"secret": "managed-secret"}}}
        effective = merge(raw, policy)
        submitted = copy.deepcopy(effective)
        submitted["mcp_servers"]["two"] = {"command": "example"}
        result = OVERLAY.project_user_config(raw, effective, submitted, policy)
        self.assertEqual(result["dashboard"], {"theme": "dark"})
        self.assertEqual(result["mcp_servers"]["one"]["url"], "${URL}")
        self.assertIn("two", result["mcp_servers"])
        submitted["dashboard"]["basic_auth"]["secret"] = "replacement"
        with self.assertRaises(PermissionError):
            OVERLAY.project_user_config(raw, effective, submitted, policy)

    def test_deleted_bootstrap_and_arbitrary_user_sections_stay_deleted(self):
        raw = {
            "model": {"default": "user-model", "provider": "custom"},
            "providers": {"custom": {"base_url": "https://example.invalid"}},
            "fallback_providers": [{"model": "backup"}],
            "plugins": {"enabled": ["example"]}, "skills": {"disabled": ["example"]},
            "cron": {"enabled": True}, "mcp_servers": {"ha": {"url": "ha"}, "other": {}},
            "unknown_future_key": {"nested": [1, False, None]},
        }
        policy = {"dashboard": {"basic_auth": {"password_hash": "managed-hash"}}}
        effective = merge(raw, policy)
        submitted = copy.deepcopy(effective)
        del submitted["mcp_servers"]["ha"]
        submitted["model"]["default"] = "new-model"
        saved = OVERLAY.project_user_config(raw, effective, submitted, policy)
        self.assertNotIn("ha", saved["mcp_servers"])
        self.assertEqual(saved["mcp_servers"], {"other": {}})
        self.assertEqual(saved["model"]["default"], "new-model")
        for key in ("providers", "fallback_providers", "plugins", "skills", "cron", "unknown_future_key"):
            self.assertEqual(saved[key], raw[key])
        self.assertNotIn("dashboard", saved)

    def test_managed_parent_cannot_be_replaced(self):
        with self.assertRaises(PermissionError):
            OVERLAY.project_user_config({}, {"dashboard": {}}, {"dashboard": "x"},
                                        {"dashboard": {"basic_auth": {"secret": "x"}}})


@unittest.skipUnless(os.environ.get("HERMES_NATIVE_INTEGRATION"), "requires an isolated Agent Python environment")
class NativeIntegrationTests(unittest.TestCase):
    def test_native_agent_and_webui_share_user_changes(self):
        script = """
import importlib.util, os, sys
from contextlib import nullcontext
from pathlib import Path
import yaml
home = Path(os.environ['HERMES_HOME'])
managed = Path(os.environ['HERMES_MANAGED_DIR'])
os.environ['SYNTHETIC_TOKEN'] = 'synthetic-token'
managed.mkdir()
(managed / 'config.yaml').write_text('dashboard:\\n  basic_auth:\\n    secret: managed-test-secret\\nagent:\\n  disabled_toolsets: [terminal]\\nskills:\\n  write_approval: true\\n  guard_agent_created: true\\n')
(home / 'config.yaml').write_text(yaml.safe_dump({
    'model': {'default': 'test-model', 'provider': 'custom'},
    'mcp_servers': {'home_assistant': {'url': 'https://example.invalid/ha'},
                    'other': {'url': 'https://example.invalid/${SYNTHETIC_TOKEN}'}}}))
spec = importlib.util.spec_from_file_location('overlay', sys.argv[1])
overlay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(overlay)
sys.path.insert(0, sys.argv[2])
from hermes_cli import managed_scope, config as agent_config
from approval.write_approval import write_approval_enabled
from tools.skill_manager_tool import _guard_agent_created_enabled
from api import config as webui_config
overlay.install_adapter(webui_config, managed_scope)
assert write_approval_enabled('skills') and _guard_agent_created_enabled()
view = webui_config.get_config()
assert view['dashboard']['basic_auth']['secret'] == 'managed-test-secret'
del view['mcp_servers']['home_assistant']
webui_config._save_yaml_config_file(home / 'config.yaml', view)
webui_config.reload_config()
native = agent_config.load_config()
assert native['dashboard']['basic_auth']['secret'] == 'managed-test-secret'
assert 'home_assistant' not in native['mcp_servers']
assert native['mcp_servers']['other']['url'] == 'https://example.invalid/synthetic-token'
assert webui_config.get_config()['mcp_servers'] == native['mcp_servers']
raw = yaml.safe_load((home / 'config.yaml').read_text())
assert raw['mcp_servers']['other']['url'] == 'https://example.invalid/${SYNTHETIC_TOKEN}'
assert 'dashboard' not in raw
stale = webui_config.get_config()
(home / 'config.yaml').write_text(yaml.safe_dump({**raw, 'concurrent': True}))
try:
    webui_config._save_yaml_config_file(home / 'config.yaml', stale)
    raise AssertionError('stale write was accepted')
except RuntimeError:
    assert yaml.safe_load((home / 'config.yaml').read_text())['concurrent']
(home / 'config.yaml').write_text('model: [broken\\n')
webui_config._yaml_file_cache.clear()
try:
    webui_config.set_reasoning_display(True)
    raise AssertionError('malformed write was accepted')
except (ValueError, RuntimeError, yaml.YAMLError):
    assert (home / 'config.yaml').read_text() == 'model: [broken\\n'
from tools.toolsets import _get_platform_tools, _select_tool_names, resolve_toolset
secured = overlay.secured_agent_kwargs({'enabled_toolsets': ['terminal']}, managed_scope)
assert set(resolve_toolset('terminal'))
assert not set(resolve_toolset('terminal')) & _select_tool_names(
    secured['enabled_toolsets'], secured['disabled_toolsets'], True)
selection = {'mcp_servers': {'one': {'command': 'example'}, 'two': {'command': 'example'}},
             'platform_toolsets': {'cli': ['hermes-cli', 'one']}}
assert 'one' in _get_platform_tools(selection, 'cli')
assert 'two' not in _get_platform_tools(selection, 'cli')
selection['platform_toolsets']['cli'] = ['hermes-cli']
assert {'one', 'two'} <= _get_platform_tools(selection, 'cli')
"""
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, HOME=directory, HERMES_HOME=directory,
                       HERMES_MANAGED_DIR=str(Path(directory) / 'managed'),
                       HERMES_WEBUI_STATE_DIR=str(Path(directory) / 'webui'),
                       XDG_CACHE_HOME=str(Path(directory) / 'cache'))
            env.pop('HERMES_CONFIG_PATH', None)
            subprocess.run([sys.executable, '-B', '-c', script, str(HELPER),
                            os.environ['HERMES_WEBUI_SOURCE']], env=env, check=True,
                           capture_output=True, text=True)


@unittest.skipUnless(os.environ.get("HERMES_WEBUI_SOURCE"), "set HERMES_WEBUI_SOURCE to the pinned checkout")
class PinnedWebUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(os.environ["HERMES_WEBUI_SOURCE"]).resolve()
        import hashlib

        for relative, expected in (("api/config.py", OVERLAY.CONFIG_SHA256),
                                   ("api/routes.py", OVERLAY.ROUTES_SHA256),
                                   ("api/profiles.py", OVERLAY.PROFILES_SHA256),
                                   ("api/streaming.py", OVERLAY.STREAMING_SHA256)):
            if hashlib.sha256((source / relative).read_bytes()).hexdigest() != expected:
                raise RuntimeError("Unexpected WebUI source")
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        home = Path(cls.temp.name)
        cls.env = patch.dict(os.environ, {"HOME": str(home), "HERMES_HOME": str(home),
                                          "HERMES_WEBUI_STATE_DIR": str(home / "webui"),
                                          "TEST_API_KEY": "synthetic-token",
                                          "HERMES_WEBUI_SKIP_ONBOARDING": "1"})
        cls.env.start()
        cls.addClassCleanup(cls.env.stop)
        os.environ.pop("HERMES_CONFIG_PATH", None)
        sys.path.insert(0, str(source))
        cls.addClassCleanup(sys.path.remove, str(source))
        from api import config

        class Scope:
            policy = {"dashboard": {"basic_auth": {"secret": "managed-secret", "password_hash": "hash"}}}

            @classmethod
            def load_managed_config(cls, *, strict):
                return copy.deepcopy(cls.policy)

            @classmethod
            def apply_managed_overlay(cls, value, *, strict):
                return merge(value, cls.policy)

        OVERLAY.install_adapter(config, Scope, lambda _path: nullcontext())
        from api import routes
        from api import profiles

        OVERLAY.install_route_adapter(routes, Scope)
        OVERLAY.install_profile_adapter(profiles)
        cls.profiles = profiles
        cls.config, cls.routes, cls.home = config, routes, home

    def setUp(self):
        self.path = self.home / "config.yaml"
        self.initial = {
            "model": {"default": "test-model", "provider": "custom"},
            "providers": {"custom": {"api_key": "${TEST_API_KEY}"}},
            "fallback_providers": [{"model": "backup"}], "plugins": {"enabled": ["sample"]},
            "skills": {"disabled": ["sample"]}, "cron": {"enabled": True},
            "mcp_servers": {"home_assistant": {"url": "https://example.invalid/ha"},
                            "other": {"command": "example"}},
            "platform_toolsets": {"cli": ["hermes-cli"]}, "unknown": {"keep": [1, 2]},
        }
        self.path.write_text(yaml.safe_dump(self.initial), encoding="utf-8")
        self.config.reload_config()

    def raw(self):
        return yaml.safe_load(self.path.read_text(encoding="utf-8"))

    def test_native_mcp_routes_and_shared_effective_config(self):
        with patch.object(self.routes, "j", side_effect=lambda _handler, payload: payload):
            result = self.routes._handle_mcp_server_delete(None, "home_assistant")
            self.assertTrue(result["ok"])
            result = self.routes._handle_mcp_server_update(None, "new", {"url": "https://example.invalid/mcp"})
            self.assertTrue(result["ok"])
            self.routes._handle_mcp_server_toggle(None, "other", {"enabled": False})
        raw = self.raw()
        self.assertNotIn("home_assistant", raw["mcp_servers"])
        self.assertEqual(raw["mcp_servers"]["other"]["enabled"], False)
        self.assertIn("new", raw["mcp_servers"])
        self.assertEqual(raw["platform_toolsets"], self.initial["platform_toolsets"])
        for key in ("model", "providers", "fallback_providers", "plugins", "skills", "cron", "unknown"):
            self.assertEqual(raw[key], self.initial[key])
        self.assertNotIn("dashboard", raw)
        effective = self.config.get_config_for_profile_home(self.home)
        self.assertEqual(effective["dashboard"]["basic_auth"]["secret"], "managed-secret")
        self.assertEqual(effective["mcp_servers"], raw["mcp_servers"])
        self.config.reload_config()
        self.assertNotIn("home_assistant", self.config.get_config()["mcp_servers"])

    def test_ui_setting_and_raw_writer_preserve_unmanaged_keys(self):
        self.config.set_reasoning_display(True)
        self.config.set_max_tokens(123)
        raw = self.raw()
        self.assertTrue(raw["display"]["show_reasoning"])
        self.assertEqual(raw["max_tokens"], 123)
        for key, value in self.initial.items():
            self.assertEqual(raw[key], value)
        self.assertNotIn("dashboard", raw)

    def test_profile_readers_apply_policy_without_changing_cached_raw_data(self):
        value = self.routes._read_profile_config_cached("test", str(self.path))
        self.assertEqual(value["dashboard"]["basic_auth"]["secret"], "managed-secret")
        from api import profiles
        from types import SimpleNamespace

        with patch.object(profiles, "get_hermes_home_for_profile", return_value=self.home):
            value = self.routes._load_profile_config_dict(SimpleNamespace(profile="test"))
        self.assertEqual(value["dashboard"]["basic_auth"]["password_hash"], "hash")
        self.assertNotIn("dashboard", self.raw())

    def test_malformed_user_and_profile_documents_are_not_overwritten(self):
        invalid = "model: [broken\n"
        self.path.write_text(invalid, encoding="utf-8")
        self.config._yaml_file_cache.clear()
        with self.assertRaises(Exception):
            self.config.set_reasoning_display(True)
        self.assertEqual(self.path.read_text(), invalid)
        profile = self.home / "malformed-profile"
        profile.mkdir(exist_ok=True)
        path = profile / "config.yaml"
        path.write_text(invalid, encoding="utf-8")
        with self.assertRaises(Exception):
            self.profiles._write_model_defaults_to_config(profile, default_model="example")
        self.assertEqual(path.read_text(), invalid)

    def test_streaming_structural_guard_and_agent_calls(self):
        path = Path(os.environ["HERMES_WEBUI_SOURCE"]) / "api/streaming.py"
        source = path.read_text(encoding="utf-8")
        OVERLAY.streaming_code(source, str(path))
        with self.assertRaises(ValueError):
            OVERLAY.streaming_code(source.replace("_AIAgent(**_heal_kwargs)", "_AIAgent(_heal_kwargs)"), str(path))
        tree = OVERLAY.streaming_tree(source, str(path))
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "_AIAgent"]
        self.assertEqual(len(calls), 4)
        class Scope:
            @staticmethod
            def load_managed_config(*, strict):
                return {"agent": {"disabled_toolsets": ["terminal"]}}

        for call in calls:
            actual = eval(compile(ast.Expression(call), str(path), "eval"), {
                "_AIAgent": lambda **kwargs: kwargs,
                "_managed_agent_kwargs": lambda kwargs: OVERLAY.secured_agent_kwargs(kwargs, Scope),
                "_agent_kwargs": {"enabled_toolsets": ["terminal"]},
                "_heal_kwargs": {"enabled_toolsets": ["terminal"]},
            })
            self.assertEqual(actual["disabled_toolsets"], ["terminal"])
        signature = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                         and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                         and node.targets[0].id == "_sig_blob")
        appended = signature.value.args[0].elts[-1]
        self.assertEqual(appended.func.id, "_managed_tool_denials")

    def test_model_and_profile_settings_preserve_user_configuration(self):
        with patch.object(self.config, "resolve_model_provider", return_value=("new-model", "custom", None)):
            self.config.set_hermes_default_model("new-model", "custom")
        raw = self.raw()
        self.assertEqual(raw["model"]["default"], "new-model")
        for key in ("providers", "fallback_providers", "plugins", "skills", "mcp_servers", "unknown"):
            self.assertEqual(raw[key], self.initial[key])
        profile = self.home / "profile"
        profile.mkdir(exist_ok=True)
        path = profile / "config.yaml"
        path.write_text(yaml.safe_dump(self.initial), encoding="utf-8")
        self.profiles._write_endpoint_to_config(profile, "https://example.invalid/v1", "unused")
        self.profiles._write_model_defaults_to_config(profile, default_model="profile-model", model_provider="custom")
        saved = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["model"]["default"], "profile-model")
        self.assertEqual(saved["model"]["base_url"], "https://example.invalid/v1")
        self.assertEqual(saved["mcp_servers"], self.initial["mcp_servers"])
        self.assertNotIn("dashboard", saved)

    def test_external_same_timestamp_edit_and_yaml_aliases(self):
        stat = self.path.stat()
        changed = copy.deepcopy(self.initial)
        changed["model"]["default"] = "next-model"
        self.path.write_text(yaml.safe_dump(changed), encoding="utf-8")
        os.utime(self.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.config.get_config()["model"]["default"], "next-model")
        self.path.write_text("mcp_servers:\n  one: &server {command: example}\n  two: *server\n", encoding="utf-8")
        self.config.reload_config()
        with patch.object(self.routes, "j", side_effect=lambda _handler, payload: payload):
            self.routes._handle_mcp_server_toggle(None, "one", {"enabled": False})
        servers = self.raw()["mcp_servers"]
        self.assertFalse(servers["one"]["enabled"])
        self.assertNotIn("enabled", servers["two"])

    def test_empty_mcp_configuration_remains_empty(self):
        with patch.object(self.routes, "j", side_effect=lambda _handler, payload: payload):
            self.routes._handle_mcp_server_delete(None, "home_assistant")
            self.routes._handle_mcp_server_delete(None, "other")
        self.config.set_reasoning_display(False)
        self.config.reload_config()
        self.assertEqual(self.config.get_config().get("mcp_servers", {}), {})
        self.assertEqual(self.raw().get("mcp_servers", {}), {})

    def test_import_hook_installs_all_adapters(self):
        script = """
import importlib.util, sys, types
from contextlib import nullcontext
spec = importlib.util.spec_from_file_location('overlay', sys.argv[1])
overlay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(overlay)
backend = types.ModuleType('hermes_cli.config_backend')
backend.supports_file_tooling = lambda: True
backend.path_write_lock = lambda *args: nullcontext()
sys.modules['hermes_cli'] = types.ModuleType('hermes_cli')
sys.modules['hermes_cli.config_backend'] = backend
native = types.ModuleType('hermes_cli.config')
native.atomic_config_replace = lambda *args: None
native.require_readable_config_before_write = lambda *args: {}
sys.modules['hermes_cli.config'] = native
class Scope:
    @staticmethod
    def load_managed_config(**kwargs): return {'dashboard': {'basic_auth': {'secret': 'managed'}}}
    @staticmethod
    def apply_managed_overlay(value, **kwargs):
        return {**value, 'dashboard': {'basic_auth': {'secret': 'managed'}}}
sys.path.insert(0, sys.argv[2])
sys.meta_path.insert(0, overlay.ConfigFinder(Scope))
from api import routes, config, profiles, streaming
assert config.get_config()['dashboard']['basic_auth']['secret'] == 'managed'
assert routes._read_profile_config_cached.__module__ == 'overlay'
assert profiles._write_model_defaults_to_config.__module__ == 'overlay'
assert streaming._managed_agent_kwargs({'enabled_toolsets': ['terminal']})['disabled_toolsets'] == []
"""
        subprocess.run([sys.executable, "-B", "-c", script, str(HELPER),
                        os.environ["HERMES_WEBUI_SOURCE"]], check=True, capture_output=True, text=True)

    def test_conflicting_external_write_is_rejected(self):
        view = self.config.get_config()
        view["model"]["default"] = "new"
        external = copy.deepcopy(self.initial)
        external["unknown"]["external"] = True
        self.path.write_text(yaml.safe_dump(external), encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.config._save_yaml_config_file(self.path, view)
        self.assertEqual(self.raw(), external)

    def test_managed_auth_edit_rejected_without_cache_mutation(self):
        view = self.config.get_config()
        view["dashboard"]["basic_auth"]["secret"] = "changed"
        with self.assertRaises(PermissionError):
            self.config._save_yaml_config_file(self.path, view)
        self.assertEqual(self.config.get_config()["dashboard"]["basic_auth"]["secret"], "managed-secret")
        self.assertEqual(self.raw(), self.initial)


if __name__ == "__main__":
    unittest.main()
