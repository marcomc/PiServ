"""Regression tests for Home Assistant CLI playbook orchestration."""

import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLAYBOOKS = REPO_ROOT / "ansible" / "playbooks"


def load_yaml(path: Path) -> list[dict]:
    """Load one playbook as a list of plays or import entries."""
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


class HomeAssistantCliOrchestrationTests(unittest.TestCase):
    """Verify disabled and enabled orchestration contracts."""

    def test_full_install_does_not_repeat_cli_after_hermes(self) -> None:
        entries = load_yaml(PLAYBOOKS / "piserv-install.yml")
        imports = [entry.get("import_playbook") for entry in entries]
        self.assertNotIn("homeassistant-cli.yml", imports)

    def test_effective_connector_controls_automatic_cli(self) -> None:
        (play,) = load_yaml(PLAYBOOKS / "hermes-agent.yml")
        post_task = next(
            task for task in play["post_tasks"]
            if task["name"] == "Configure the CLI for the effective Home Assistant connector"
        )
        post_task["ansible.builtin.include_tasks"] = str(
            REPO_ROOT / "ansible/tasks/hermes-homeassistant-cli.yml"
        )
        derive = str(REPO_ROOT / "ansible/roles/hermes_agent/tasks/derive-service-capabilities.yml")
        default = {"url": "http://ha.example/api/mcp",
                   "headers": {"Authorization": "Bearer ${HASS_MCP_TOKEN}"}}
        custom = {"url": "https://proxy.example/home/api/mcp",
                  "headers": {"authorization": "Bearer ${CUSTOM_TOKEN}"}}
        cases = [
            ("fresh default", {"ha": default}, ["terminal"], True,
             "http://ha.example", "/private/default.env", "HASS_MCP_TOKEN"),
            ("removed", {}, ["terminal"], False, "", "", ""),
            ("disabled", {"ha": {**default, "enabled": False}}, ["terminal"], False, "", "", ""),
            ("custom path and token", {"ha": custom}, ["terminal"], True,
             "https://proxy.example/home", "/private/custom.env", "CUSTOM_TOKEN"),
            ("custom headers", {"ha": {**custom, "headers": {**custom["headers"], "X-Client": "x"}}},
             ["terminal"], False, "", "", ""),
            ("URL reference", {"ha": {**custom, "url": "${HA_BASE}/api/mcp"}},
             ["terminal"], False, "", "", ""),
            ("terminal disabled", {"ha": default}, [], False, "", "", ""),
        ]
        plays = []
        for label, servers, tools, expected, server, token_file, token_var in cases:
            path = "/private/custom.env" if label == "custom path and token" else "/private/default.env"
            plays.append({
                "name": label, "hosts": "localhost", "connection": "local", "gather_facts": False,
                "vars": {
                    "hermes_agent_home_assistant_mcp_name": "ha",
                    "hermes_agent_home_assistant_mcp_token_env_file": path,
                    "hermes_agent_runtime_user_available": True,
                    "hermes_agent_effective_policy": {
                        "mcp_servers": servers, "platform_toolsets": {"cli": tools},
                        "agent": {"disabled_toolsets": []},
                    },
                },
                "tasks": [
                    {"ansible.builtin.set_fact": {"fixture_cli": {}}},
                    {"ansible.builtin.include_tasks": derive},
                    post_task,
                    {"ansible.builtin.assert": {"that": [
                        f"((fixture_cli | length) > 0) == {str(expected).lower()}",
                        f"fixture_cli.get('server', '') == {server!r}",
                        f"fixture_cli.get('file', '') == {token_file!r}",
                        f"fixture_cli.get('var', '') == {token_var!r}",
                    ]}},
                ],
            })
        with tempfile.TemporaryDirectory(prefix="hermes-cli-fixture-") as directory:
            root = Path(directory)
            role = root / "roles/homeassistant_cli/tasks/main.yml"
            role.parent.mkdir(parents=True)
            role.write_text(yaml.safe_dump([{"ansible.builtin.set_fact": {"fixture_cli": {
                "server": "{{ homeassistant_cli_server }}",
                "file": "{{ homeassistant_cli_token_env_file }}",
                "var": "{{ homeassistant_cli_token_env_var }}",
            }}}]), encoding="utf-8")
            fixture = root / "fixture.yml"
            fixture.write_text(yaml.safe_dump(plays), encoding="utf-8")
            for mode in ([], ["--check"]):
                with self.subTest(mode=mode):
                    result = subprocess.run(
                        ["ansible-playbook", "-i", "localhost,", *mode, str(fixture)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def run_standalone(self, enabled: bool) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "ansible-playbook",
                "--inventory",
                "piserv,",
                "--connection",
                "local",
                "--check",
                "--extra-vars",
                "piserv_hermes_agent_manage_home_assistant_mcp=true",
                "--extra-vars",
                f"piserv_homeassistant_cli_standalone_manage={str(enabled).lower()}",
                "--extra-vars",
                "piserv_homeassistant_cli_server=",
                str(PLAYBOOKS / "homeassistant-cli.yml"),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_standalone_playbook_gates_role_at_runtime(self) -> None:
        (play,) = load_yaml(PLAYBOOKS / "homeassistant-cli.yml")
        self.assertEqual(play["roles"][0].get("role"), "homeassistant_cli")
        self.assertEqual(
            play["roles"][0].get("when"),
            "piserv_homeassistant_cli_standalone_manage | default(false) | bool",
        )

        disabled = self.run_standalone(False)
        self.assertEqual(disabled.returncode, 0, disabled.stdout + disabled.stderr)
        self.assertRegex(
            disabled.stdout,
            r"Validate Home Assistant CLI inputs[^\n]*\n+skipping: \[piserv\]",
        )

        enabled = self.run_standalone(True)
        self.assertNotEqual(enabled.returncode, 0)
        self.assertIn("Validate Home Assistant CLI inputs", enabled.stdout)
        self.assertIn("Home Assistant CLI requires a runtime identity", enabled.stdout)


if __name__ == "__main__":
    unittest.main()
