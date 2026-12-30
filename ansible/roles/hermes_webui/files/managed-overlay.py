"""Launch the pinned WebUI with the Agent's native managed configuration overlay.

The delivered checkout is never modified. The import adapter is deliberately
limited to the pinned config module; a source change requires a new review.
"""

import ast
import copy
import hashlib
import importlib.abc
import importlib.machinery
import os
import re
import runpy
import stat
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

CONFIG_SHA256 = "bb95e922cc961fe7f138e0fe08e5fa0b14d89693b0da23279a1eb3f9d91ff65b"
ROUTES_SHA256 = "f402873cf12ea81a20891ea2c16ff16a74175308cfdeb405c99c19dc60bd1294"
PROFILES_SHA256 = "9a93ef133ad76d0972dac58e1bb35c8b63c95684fde726bdbf89cd1e7b825467"
STREAMING_SHA256 = "f44f5ad637092f49d64cd8f113949a75e1bcbea1f739bb775b2754db1a8b85df"
MISSING = object()


def load_managed_policy(scope):
    directory = os.environ.get("HERMES_MANAGED_DIR")
    if directory and not (Path(directory) / "config.yaml").is_file():
        raise RuntimeError("Managed policy is missing")
    policy = scope.load_managed_config(strict=True)
    if not isinstance(policy, dict):
        raise ValueError("Invalid managed policy")
    return policy


def detached(value, parents=frozenset()):
    """Return independent containers even when YAML used aliases."""
    if isinstance(value, (dict, list)):
        if id(value) in parents:
            raise ValueError("Recursive YAML configuration is unsupported")
        parents = parents | {id(value)}
        if isinstance(value, dict):
            return {key: detached(item, parents) for key, item in value.items()}
        return [detached(item, parents) for item in value]
    return copy.deepcopy(value)


def project_user_config(raw, effective, submitted, managed):
    """Keep raw templates and user siblings; never persist managed leaves.

    Refuse edits to pinned values. Missing pinned values are retained from the
    original user document, if any, rather than copied from policy.
    """
    if managed is not MISSING and not (isinstance(managed, dict) and managed):
        if submitted is not MISSING and submitted != effective and submitted != raw:
            raise PermissionError("Cannot change an administrator managed setting")
        return copy.deepcopy(raw) if raw is not MISSING else MISSING
    if isinstance(managed, dict) and managed and submitted is not MISSING and not isinstance(submitted, dict):
        raise PermissionError("Cannot replace an administrator managed section")
    if managed is MISSING and submitted == effective:
        return copy.deepcopy(raw) if raw is not MISSING else MISSING
    if isinstance(submitted, dict) or (isinstance(managed, dict) and managed):
        old = raw if isinstance(raw, dict) else {}
        current = effective if isinstance(effective, dict) else {}
        new = submitted if isinstance(submitted, dict) else {}
        policy = managed if isinstance(managed, dict) else {}
        result = {}
        for key in old.keys() | new.keys() | policy.keys():
            value = project_user_config(
                old.get(key, MISSING), current.get(key, MISSING),
                new.get(key, MISSING), policy.get(key, MISSING),
            )
            if value is not MISSING:
                result[key] = value
        if not result and policy and raw is MISSING:
            return MISSING
        return result if result or submitted is not MISSING else MISSING
    return copy.deepcopy(submitted) if submitted is not MISSING else MISSING


def install_adapter(module, scope, lock_factory=None):
    """Adapt the upstream cache, profile reads and atomic YAML writer."""
    refresh = module._refresh_config_cache
    profile_read = module.get_config_for_profile_home
    save = module._save_yaml_config_file
    reads = threading.local()
    cache_version = None
    cache_policy = None
    yaml_versions = {}

    if lock_factory is None:
        from hermes_cli.config import atomic_config_replace, require_readable_config_before_write
        from hermes_cli.config_backend import path_write_lock, supports_file_tooling

        if not supports_file_tooling():
            raise RuntimeError("WebUI requires the local Agent config backend")
        lock_factory = lambda path: path_write_lock(path, "config")
        def save(path, data):
            require_readable_config_before_write(path)
            atomic_config_replace(path, data)
            with module._yaml_file_cache_lock:
                module._yaml_file_cache.pop(str(path), None)

    def fingerprint(path):
        try:
            return hashlib.sha256(path.read_bytes()).digest()
        except FileNotFoundError:
            return None

    @contextmanager
    def observed(path):
        before = fingerprint(path)
        yield
        if fingerprint(path) != before:
            raise RuntimeError("Configuration changed during read. Reload and retry.")
        if not hasattr(reads, "paths"):
            reads.paths = {}
        reads.paths[str(path)] = before

    def track_read(reader, path_getter):
        def tracked(*args, **kwargs):
            path = path_getter(*args, **kwargs)
            with observed(path):
                return reader(*args, **kwargs)
        return tracked

    def load_policy():
        return load_managed_policy(scope)

    def overlay(config):
        load_policy()
        return scope.apply_managed_overlay(config, strict=True)

    def refresh_overlay(config_path=None):
        nonlocal cache_version, cache_policy
        path = config_path or module._get_config_path()
        before = fingerprint(path)
        policy = load_policy()
        refresh(config_path)
        if fingerprint(path) != before or load_policy() != policy:
            cache_version = None
            raise RuntimeError("Configuration changed during reload. Retry.")
        merged = copy.deepcopy(overlay(module._cfg_cache))
        module._cfg_cache.clear()
        module._cfg_cache.update(merged)
        module._cfg_fingerprint = module._fingerprint_config(module._cfg_cache)
        cache_version = (str(path), before)
        cache_policy = copy.deepcopy(policy)

    def read_profile(profile_home):
        return overlay(profile_read(profile_home))

    def save_user(config_path, config_data):
        import yaml

        with lock_factory(config_path):
            snapshots = getattr(reads, "paths", {})
            key = str(config_path)
            if key not in snapshots or snapshots[key] != fingerprint(config_path):
                raise RuntimeError("Configuration changed or was not read. Reload and retry.")
            try:
                raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                raw = {}
            if raw is None:
                raw = {}
            if not isinstance(raw, dict):
                raise ValueError("User config must be a YAML mapping")
            expanded = module._expand_env_vars(copy.deepcopy(raw))
            module._apply_config_defaults(expanded)
            effective = overlay(expanded)
            policy = load_policy()
            projected = project_user_config(raw, effective, config_data, policy)
            save(config_path, projected)
            snapshots.pop(key, None)

    raw_reader = module._load_yaml_config_file_raw

    def read_raw(path, **kwargs):
        version = fingerprint(path)
        if yaml_versions.get(str(path), MISSING) != version:
            with module._yaml_file_cache_lock:
                module._yaml_file_cache.pop(str(path), None)
            yaml_versions[str(path)] = version
        return raw_reader(path, **kwargs)

    module._load_yaml_config_file_raw = track_read(read_raw, lambda path, **_: path)
    load_expanded = module._load_yaml_config_file

    def load_effective(path):
        return overlay(load_expanded(path))

    module._load_yaml_config_file = track_read(load_effective, lambda path: path)
    read_config = track_read(module.get_config, lambda: module._get_config_path())

    def current_config():
        path = module._get_config_path()
        if cache_version != (str(path), fingerprint(path)) or cache_policy != load_policy():
            module.reload_config()
        return detached(read_config())

    module.get_config = current_config
    module.get_config_snapshot = current_config
    module._refresh_config_cache = refresh_overlay
    module.get_config_for_profile_home = read_profile
    module._save_yaml_config_file = save_user
    module.reload_config()
    module.CLI_TOOLSETS = module._resolve_cli_toolsets()


def install_route_adapter(module, scope):
    """Apply policy to WebUI's separate session-profile config readers."""
    def effective(reader):
        def read(*args, **kwargs):
            value = reader(*args, **kwargs)
            return scope.apply_managed_overlay(value, strict=True) if isinstance(value, dict) else value
        return read

    module._read_profile_config_cached = effective(module._read_profile_config_cached)
    module._load_profile_config_dict = effective(module._load_profile_config_dict)


def install_profile_adapter(module):
    """Use the guarded writer for the two upstream profile model writers."""
    def update_model(profile_dir, updates):
        from api import config

        path = profile_dir / "config.yaml"
        data = config._load_yaml_config_file_raw(path)
        model = data.get("model")
        if not isinstance(model, dict):
            model = {}
        model.update(updates)
        data["model"] = model
        config._save_yaml_config_file(path, data)

    def write_endpoint(profile_dir, base_url=None, api_key=None):
        if base_url:
            update_model(profile_dir, {"base_url": base_url})

    def write_defaults(profile_dir, *, default_model=None, model_provider=None):
        default_model, model_provider = module._split_webui_provider_model_value(default_model, model_provider)
        updates = {}
        if default_model:
            updates["default"] = default_model
        if model_provider:
            updates["provider"] = model_provider
        if updates:
            update_model(profile_dir, updates)

    module._write_endpoint_to_config = write_endpoint
    module._write_model_defaults_to_config = write_defaults


def managed_denials(scope):
    policy = load_managed_policy(scope)
    agent = policy.get("agent", {})
    if not isinstance(agent, dict):
        raise ValueError("Invalid managed agent policy")
    denied = agent.get("disabled_toolsets", [])
    if not isinstance(denied, list) or not all(isinstance(item, str) and item for item in denied):
        raise ValueError("Invalid managed tool restrictions")
    return sorted(set(denied))


def secured_agent_kwargs(kwargs, scope):
    """Apply managed denials after the WebUI chooses session toolsets."""
    selected = kwargs.get("disabled_toolsets") or []
    if not isinstance(selected, (list, tuple)) or not all(isinstance(item, str) for item in selected):
        raise ValueError("Invalid disabled toolsets")
    return {**kwargs, "disabled_toolsets": sorted(set(selected) | set(managed_denials(scope)))}


def streaming_tree(source, filename):
    """Protect every Agent construction and include policy in the cache identity."""
    tree = ast.parse(source, filename=filename)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == "_AIAgent"]
    signatures = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                  and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                  and node.targets[0].id == "_sig_blob"]
    if len(calls) != 4 or len(signatures) != 1:
        raise ValueError("Unsupported WebUI Agent construction structure")
    for call in calls:
        if call.args or len(call.keywords) != 1 or call.keywords[0].arg is not None or not (
            isinstance(call.keywords[0].value, ast.Name)
            and call.keywords[0].value.id in {"_agent_kwargs", "_heal_kwargs"}
        ):
            raise ValueError("Unsupported WebUI Agent arguments")
        call.keywords[0].value = ast.Call(func=ast.Name(id="_managed_agent_kwargs", ctx=ast.Load()),
                                          args=[call.keywords[0].value], keywords=[])
    signature = signatures[0].value
    if not (isinstance(signature, ast.Call) and isinstance(signature.func, ast.Attribute)
            and isinstance(signature.func.value, ast.Name) and signature.func.value.id == "_json"
            and signature.func.attr == "dumps" and len(signature.args) == 1
            and isinstance(signature.args[0], ast.List)):
        raise ValueError("Unsupported WebUI Agent cache structure")
    signature.args[0].elts.append(ast.Call(func=ast.Name(id="_managed_tool_denials", ctx=ast.Load()),
                                          args=[], keywords=[]))
    return ast.fix_missing_locations(tree)


def streaming_code(source, filename):
    return compile(streaming_tree(source, filename), filename, "exec")


class ConfigLoader(importlib.abc.Loader):
    def __init__(self, loader, scope):
        self.loader = loader
        self.scope = scope

    def create_module(self, spec):
        return self.loader.create_module(spec)

    def exec_module(self, module):
        if module.__name__ == "api.streaming":
            filename = module.__spec__.origin
            code = streaming_code(Path(filename).read_text(encoding="utf-8"), filename)
            module._managed_agent_kwargs = lambda kwargs: secured_agent_kwargs(kwargs, self.scope)
            module._managed_tool_denials = lambda: managed_denials(self.scope)
            exec(code, module.__dict__)
            return
        self.loader.exec_module(module)
        if module.__name__ == "api.config":
            install_adapter(module, self.scope)
        elif module.__name__ == "api.routes":
            install_route_adapter(module, self.scope)
        else:
            install_profile_adapter(module)


class ConfigFinder(importlib.abc.MetaPathFinder):
    def __init__(self, scope):
        self.scope = scope

    def find_spec(self, fullname, path, target=None):
        if fullname not in ("api.config", "api.routes", "api.profiles", "api.streaming"):
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or spec.loader is None:
            raise ImportError("Cannot locate pinned WebUI config module")
        spec.loader = ConfigLoader(spec.loader, self.scope)
        return spec


def main():
    source = Path(sys.argv[1]).resolve()
    for relative, expected in (("api/config.py", CONFIG_SHA256), ("api/routes.py", ROUTES_SHA256),
                               ("api/profiles.py", PROFILES_SHA256), ("api/streaming.py", STREAMING_SHA256)):
        if hashlib.sha256((source / relative).read_bytes()).hexdigest() != expected:
            raise SystemExit("WebUI source differs from the reviewed overlay adapter")
    streaming_code((source / "api/streaming.py").read_text(encoding="utf-8"), str(source / "api/streaming.py"))
    if sys.argv[2:] == ["--verify"]:
        return
    sys.path.insert(0, os.getcwd())
    if (Path.cwd() / "hermes_bootstrap.py").is_file():
        # Hermes may relaunch under its user-managed Python. Preserve the adapter
        # entry point until bootstrap completes, then restore the private PyYAML path.
        importlib.import_module("hermes_bootstrap")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(0, str(source))
    load_integration_environment()
    from hermes_cli import managed_scope

    managed_dir = os.environ.get("HERMES_MANAGED_DIR")
    if not managed_dir or not (Path(managed_dir) / "config.yaml").is_file():
        raise SystemExit("A readable managed policy is required")
    import yaml

    policy = yaml.safe_load((Path(managed_dir) / "config.yaml").read_text(encoding="utf-8")) or {}
    if not isinstance(policy, dict) or managed_scope.load_managed_config(strict=True) != policy:
        raise SystemExit("The Agent does not honor the managed policy")
    if "api.config" in sys.modules:
        raise SystemExit("WebUI config was imported before the adapter")
    sys.meta_path.insert(0, ConfigFinder(managed_scope))
    sys.argv = [str(source / "server.py"), *sys.argv[2:]]
    runpy.run_path(sys.argv[0], run_name="__main__")


def load_integration_environment():
    """Read optional integration files as the runtime user."""
    from hermes_cli.profile_env import load_env_file

    home = Path(os.environ["HERMES_HOME"])
    for name in filter(None, os.environ.get("HERMES_WEBUI_AGENT_ENV_FILES", "").split(":")):
        path = Path(name)
        if path.parent != home or home.resolve() != home:
            raise RuntimeError("Invalid integration environment file")
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Invalid integration environment file")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                raise RuntimeError("Invalid integration environment file")
        finally:
            os.close(fd)
        values = load_env_file(path)
        for key in values:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or (
                key.startswith(("HERMES_", "PYTHON", "LD_", "DYLD_"))
                or key in {"HOME", "PATH", "CODEX_HOME", "XDG_CACHE_HOME"}
            ):
                raise RuntimeError("Integration environment contains a reserved variable")
        os.environ.update(values)


if __name__ == "__main__":
    main()
