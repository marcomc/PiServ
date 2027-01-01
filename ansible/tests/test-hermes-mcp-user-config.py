"""Verify the Hermes wrapper preserves the native managed overlay."""

import shlex
import subprocess
import unittest
from pathlib import Path
from jinja2 import Environment, StrictUndefined



ROOT = Path(__file__).resolve().parents[2]


class WrapperOverlayTest(unittest.TestCase):
    def test_primary_wrapper_uses_native_overlay_without_config_mount(self):
        template = ROOT / "ansible/playbooks/templates/hermes-mcp-ssh-wrapper.sh.j2"
        environment = Environment(undefined=StrictUndefined, trim_blocks=True)
        environment.filters["quote"] = shlex.quote
        environment.filters["bool"] = bool
        rendered = environment.from_string(template.read_text()).render(
            hermes_agent_user="hermes-agent",
            hermes_agent_group="hermes-agent",
            hermes_agent_home="/var/lib/hermes-agent",
            hermes_agent_install_dir="/usr/local/lib/hermes-agent",
            hermes_agent_codex_home="/var/lib/hermes-agent/codex",
            hermes_agent_binary_path="/usr/local/bin/hermes",
            hermes_agent_home_assistant_mcp_token_env_file="/var/lib/hermes-agent/home-assistant-mcp.env",
            piserv_hermes_agent_manage_home_assistant_mcp=False,
        )
        self.assertIn("--setenv=HERMES_HOME=/var/lib/hermes-agent", rendered)
        self.assertIn("--setenv=HERMES_MANAGED_DIR=/usr/local/lib/hermes-agent/.hermes-managed", rendered)
        self.assertIn("EnvironmentFile=-/var/lib/hermes-agent/home-assistant-mcp.env", rendered)
        self.assertNotIn("/config.yaml", rendered)
        self.assertIn("BindReadOnlyPaths=/etc/hermes-agent/policies/smart-home-AGENTS.md:", rendered)
        self.assertIn("--property=ProtectSystem=strict", rendered)
        self.assertIn("--setenv=PATH=/usr/local/bin:/usr/bin:/bin", rendered)
        self.assertNotIn("UV_CACHE_DIR", rendered)
        subprocess.run(["/bin/sh", "-n"], input=rendered, text=True, check=True)



if __name__ == "__main__":
    unittest.main()
