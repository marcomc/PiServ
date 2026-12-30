"""Probe a local uvx MCP through Hermes before and after an isolated backup restore."""

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


SERVER = '''import json
import sys

def main():
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request.get("method")
        if method == "initialize":
            result = {"protocolVersion": request["params"]["protocolVersion"],
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fixture-mcp", "version": "1.0"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "fixture_read", "description": "Fixture read",
                                 "inputSchema": {"type": "object", "properties": {}}}]}
        elif method == "ping":
            result = {}
        else:
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                              "error": {"code": -32601, "message": "Method not found"}}),
                  flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
'''


def make_wheel(path):
    """Build a dependency-free local package for uvx's offline resolver."""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("fixture_mcp.py", SERVER)
        archive.writestr("fixture_mcp-1.0.dist-info/METADATA",
                         "Metadata-Version: 2.1\nName: fixture-mcp\nVersion: 1.0\n")
        archive.writestr("fixture_mcp-1.0.dist-info/WHEEL",
                         "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr("fixture_mcp-1.0.dist-info/entry_points.txt",
                         "[console_scripts]\nfixture-mcp = fixture_mcp:main\n")
        archive.writestr("fixture_mcp-1.0.dist-info/RECORD", "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes", required=True, type=Path)
    parser.add_argument("--pm-tools", required=True, type=Path)
    parser.add_argument("--backup-helper", required=True, type=Path)
    args = parser.parse_args()
    # Import the supplied helper without writing bytecode into the checkout.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("backup_state", args.backup_helper)
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    args.hermes = args.hermes.absolute()
    args.pm_tools = args.pm_tools.absolute()
    facts = json.loads((args.pm_tools / "facts.json").read_text())
    selected = {name: facts["packages"][name] for name in ("python", "uv")}
    with tempfile.TemporaryDirectory(prefix="hermes-native-pm-") as directory:
        root = Path(directory).resolve()
        home, output, restored = root / "home", root / "backups", root / "restored"
        tools = home / "tools"
        tools.mkdir(parents=True)
        for record in selected.values():
            shutil.copytree(args.pm_tools / record["entry"], tools / record["entry"], symlinks=True)
        (tools / "facts.json").write_text(json.dumps(dict(facts, packages=selected)))
        sentinel = root / "sentinel"
        sentinel.mkdir()
        fake = sentinel / "uvx"
        fake.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nPath({str(root / 'wrong-uvx')!r}).touch()\nraise SystemExit(77)\n")
        fake.chmod(0o755)
        wheel = root / "fixture_mcp-1.0-py3-none-any.whl"
        make_wheel(wheel)
        # The wheel is outside the backed-up home and survives the simulated restore.
        (home / "config.yaml").write_text(json.dumps({
            "security": {"allow_lazy_installs": False},
            "mcp_servers": {"fixture": {
                "command": "uvx", "args": ["--offline", "--from", str(wheel), "fixture-mcp"]
            }},
        }))
        credential = home / "credentials.env"
        credential.write_text("FIXTURE_SECRET=preserve\n")
        credential.chmod(0o600)

        def probe():
            env = {"HOME": str(home), "HERMES_HOME": str(home),
                   "HERMES_RUNTIME_DIR": str(tools), "PATH": f"{sentinel}:{os.defpath}",
                   "XDG_CONFIG_HOME": str(home / ".config"),
                   "PYTHONDONTWRITEBYTECODE": "1", "LANG": "en_US.UTF-8"}
            result = subprocess.run([str(args.hermes), "mcp", "get", "fixture", "--probe", "--json"],
                                    env=env, text=True, capture_output=True, timeout=90)
            if result.returncode:
                raise RuntimeError(f"Probe failed: {result.stdout} {result.stderr}")
            payload = json.loads(result.stdout)
            assert payload["probe"]["ok"]
            assert [tool["name"] for tool in payload["probe"]["tools"]] == ["fixture_read"]
            assert not (root / "wrong-uvx").exists(), "PATH uvx was unexpectedly used"
            assert (home / ".cache/uv").is_dir()
        probe()
        assert credential.read_text() == "FIXTURE_SECRET=preserve\n"
        output.mkdir(mode=0o700)
        restored.mkdir(mode=0o700)
        name, count = backup.backup(home, output, 30)
        with zipfile.ZipFile(output / name) as archive:
            members = archive.namelist()
            assert archive.read("credentials.env") == b"FIXTURE_SECRET=preserve\n"
            assert "tools/facts.json" in members
            assert f"tools/{selected['uv']['entry']}/uvx" in members
            assert not any(n.startswith(".cache/uv/") for n in members)
        backup.restore(output / name, restored)
        home.rename(root / "original")
        restored.rename(home)
        assert not (home / ".cache/uv").exists()
        assert wheel.is_file()
        assert (home / "credentials.env").stat().st_mode & 0o777 == 0o600
        probe()
        assert (home / "credentials.env").read_text() == "FIXTURE_SECRET=preserve\n"
        print(f"NATIVE_PM_DISCOVERY_RESTORE_OK entries={count} uv={selected['uv']['version']}")


if __name__ == "__main__":
    main()
