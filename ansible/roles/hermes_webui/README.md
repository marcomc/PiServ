# Hermes WebUI Ansible role

Run the [native Python WebUI](https://github.com/nesquena/hermes-webui)
under the existing Hermes Agent identity on Debian with systemd.

## Table of Contents

- [Requirements](#requirements)
- [Configuration](#configuration)
- [Credentials](#credentials)
- [Service lifecycle](#service-lifecycle)
- [Testing](#testing)

## Requirements

Use privilege escalation for package, credential and service management.
The existing unprivileged Agent user needs a private home (0700), a writable
`workspace` directory and an interpreter that can import `run_agent.AIAgent`.
Set the selected interpreter explicitly for package-managed Agent releases.
Keep the parent of the dedicated installation root under administrator
control. Use an existing configured profile with trusted local users.

The role installs Git, CA certificates and Debian PyYAML. It exposes only
the YAML package in a private Python search path. The Agent environment
and system Python packages stay separate. Git operations and the service
use the runtime account. The application listens on IPv4 loopback only.

## Configuration

```yaml
- name: Start WebUI on an existing Agent installation
  hosts: agents
  become: true
  roles:
    - role: marcomc.hermes_webui
      hermes_webui_launcher_python: "{{ installed_agent_venv }}/bin/python"
```

| Variable | Purpose |
| --- | --- |
| `hermes_webui_runtime_user`, `hermes_webui_runtime_group` | Existing Agent account and group. |
| `hermes_webui_hermes_home` | Shared Agent profile, workspace and history. |
| `hermes_webui_hermes_agent_dir` | Agent checkout used by the selected interpreter. |
| `hermes_webui_launcher_python` | Absolute Python path. Defaults to the legacy Agent venv. |
| `hermes_webui_repo_root` | Dedicated root for the checkout, YAML link and private files. |
| `hermes_webui_repo_version` | Exact 40-character upstream commit. |
| `hermes_webui_repo_update` | Permit a deliberate update to a new pin. Local source changes fail validation. |
| `hermes_webui_bind_port` | Loopback port, default 8787. |
| `hermes_webui_managed_dir` | Required Agent managed directory, containing `config.yaml`. |
| `hermes_webui_workspace_policy` | Optional read-only workspace policy source. |
| `hermes_webui_agent_generation` | Optional SHA-256 fingerprint of the installed Agent runtime. A new value triggers a restart. |
| `hermes_webui_agent_env_files` | Optional list of Agent integration environment files within the shared home. |

The caller must validate the policy sources and integration
environment before supplying them. The service uses the same home and
permissions as the Agent. Limit client access to trusted operators through
an authenticated private proxy.

Supply the environment files needed by user-configured integrations through
the generic list. The launcher reads them in order as the runtime user.
Keep credentials in those files and restrict access to the runtime identity
and administrators. Reserved runtime variables cannot be supplied this way.
Restart the service after changing an environment file.

The service reads the Agent's native managed overlay through a runtime adapter.
It writes user settings to the shared home’s `config.yaml`, keeping managed
values out of the user document. Models, providers, fallback settings, plugins,
MCPs and skills remain user editable unless the Agent explicitly manages a leaf.
Cron job records live separately in the shared home. The Agent may seed the
Home Assistant MCP on first setup. Removing it from the user configuration does
not cause the WebUI to recreate it.

The adapter checks the pinned `api/config.py`, `api/routes.py`,
`api/profiles.py` and `api/streaming.py` hashes. It also checks the Agent
construction and session cache structure before protecting session tool
overrides. Updating the WebUI revision requires reviewing the adapter and
updating those hashes and tests. The delivered checkout remains clean.

## Credentials

First installation generates a random password on the host. The private
`.hermes-webui-password` and `.env` files must be root-owned regular files
with mode 0600 under the installation root. The stored credential overrides
`hermes_webui_password` on normal runs. A missing credential beside an existing
environment or an invalid password stops convergence.

Set `hermes_webui_password_regenerate: true` for one run only to authorize a
replacement. Use a protected variable source for a supplied replacement or
leave the value empty to generate a random one. Valid characters are ASCII
letters, digits and `._~+/=-`. Serialize complete deployments. A bounded
kernel lock protects credential file updates. A normal rerun after an
interruption repairs the environment and restarts a stale process.

## Service lifecycle

Set `hermes_webui_service_started` and `hermes_webui_service_enabled` to
control runtime and boot separately. The role verifies the process owns its
loopback socket, anonymous session access is rejected and an authenticated
login can list sessions. It compares configured read-only mounts to the
source inodes in the running process namespace and logs out the probe.
The environment also records the pinned revision and policy fingerprints. A normal deployment
recovers after a source, mount or credential update interrupted before
the restart.

For an already active managed service, run `tasks_from: preflight.yml`
before changing shared policy. Then use `tasks_from: refresh-policy.yml`
with the same mount sources and `hermes_webui_policy_restarted` set to
whether the caller already restarted the service. This checks both mounts
and listener ownership without redeploying credentials or application code.

`hermes_webui_state: absent` removes the managed unit and preserves the
checkout, credentials and shared state. Withdraw any separately managed
proxy before stopping the service. Back up these files and the Agent state
before changing the upstream pin or identity.

## Testing

Run `python3 -B -m unittest discover -s tests -v` from the role directory.
The credential tests require a disposable Linux container as root. To exercise
the pinned WebUI config, profile and MCP routes, set `HERMES_WEBUI_SOURCE` to
an isolated checkout of the pinned revision and install PyYAML. These tests use
a simulated managed scope and lock. Verify the native Agent integration on a
disposable deployment before release.
