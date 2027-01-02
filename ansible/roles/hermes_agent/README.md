# Ansible Role: hermes_agent

Install a locked-down [Nous Hermes Agent](https://github.com/NousResearch/hermes-agent)
service backed by the OpenAI Codex CLI. The role verifies upstream artifacts,
resolves the latest stable Hermes release by default, runs Hermes as an unprivileged system user, keeps the dashboard on
loopback by default, can expose it with native password authentication, and can
schedule private state backups to a caller-provided path.

This directory is prepared for later extraction into the planned
`marcomc.hermes_agent` Galaxy role. It is not published to Galaxy yet.

## Table of Contents

- [Requirements](#requirements)
- [Security Posture](#security-posture)
- [Installation](#installation)
- [Release selection](#release-selection)
- [Role Variables](#role-variables)
- [Example Playbook](#example-playbook)
- [User-owned MCP packages](#user-owned-mcp-packages)
- [Native managed configuration](#native-managed-configuration)
- [Scheduled jobs](#scheduled-jobs)
- [Dashboard Authentication](#dashboard-authentication)
- [Desktop SSH](#desktop-ssh)
- [Provider Login](#provider-login)
- [Backups](#backups)
- [Local Models](#local-models)
- [Testing](#testing)
- [Release](#release)
- [Recovery validation](#recovery-validation)
- [License](#license)

## Requirements

| Requirement | Value |
| --- | --- |
| Target OS | Debian 12 (Bookworm) or Debian 13 (Trixie) |
| Target CPU | ARM64 (`aarch64` or `arm64`) |
| Ansible | `ansible-core >= 2.16` |
| Privilege escalation | Required |
| Network | HTTPS access to GitHub release metadata and Hermes and Codex artifacts |

The role supports `openai-codex` and `openai-api` with a loopback-bound dashboard
by default. Provider authorization is performed by the operator.

## Security Posture

The initial CLI selection uses `hermes-cli` plus browser, code execution,
delegation, session search, web and cron. Tool selection
and memory and skill write preferences are editable by the runtime user.

The optional Home Assistant Assist MCP connector and the optional native
Home Assistant plugin are configured independently. The plugin can call
Home Assistant services directly; provision its credentials separately.

Hermes runs as the non-login `hermes-agent` system user. Its systemd services
use a private state directory, `NoNewPrivileges`, a cleared capability set, and
a strict read-only system filesystem with explicit writable paths.

The optional messaging MCP HTTP bridge binds to loopback and retains the
existing unauthenticated client interface. Any local process able to connect
can access its messaging tools, including message writes and, on some upstream
revisions, permission-response tools.
Enable it only on hosts where local users and processes are trusted, or
provide an independently managed local access restriction.

The dashboard binds to `127.0.0.1` by default. A consuming deployment may bind
to `0.0.0.0` only with `hermes_agent_dashboard_manage_basic_auth: true`; the
role creates a random one-time password, persists only an scrypt hash and a
session-signing secret in Hermes state, and writes the proposed password to a
root-only file. The consuming deployment remains responsible for ingress
firewall and Tailnet policy.

When `hermes_agent_manage_dashboard_chat` is enabled, the role builds the
terminal UI into a separate root-owned runtime directory and configures
`HERMES_TUI_DIR` for the dashboard service. The unprivileged service therefore
executes a prebuilt bundle instead of attempting an `npm install` at chat time.
A root-owned revision marker rebuilds that bundle whenever the resolved Hermes
revision changes.

## Release selection

The default `latest` resolves the latest stable GitHub release during each
playbook run. The role resolves its tag to a commit and verifies the installer
against the checksum computed from that commit. A later run installs a newer
release when the resolved commit changes. Check mode also queries GitHub.

To pin a release, set `hermes_agent_repo_version` to its full commit SHA,
`hermes_agent_version` to the expected CLI version and
`hermes_agent_installer_checksum` to `sha256:<digest>`. The installer URL
defaults to the upstream file at that commit.

## Installation

After the role has been extracted and imported into Galaxy, install a pinned
release:

```sh
ansible-galaxy role install marcomc.hermes_agent,0.1.0
```

Until then, include the local role by its role directory name:

```yaml
---
- name: Install Hermes Agent
  hosts: arm64_hosts
  become: true
  roles:
    - role: hermes_agent
```

## Role Variables

| Variable | Default | Description |
| --- | --- | --- |
| `hermes_agent_user` | `hermes-agent` | Dedicated non-login runtime user. |
| `hermes_agent_group` | `hermes-agent` | Runtime group. |
| `hermes_agent_home` | `/var/lib/hermes-agent` | Private persistent state. |
| `hermes_agent_install_dir` | `/usr/local/lib/hermes-agent` | Root-owned Hermes checkout. |
| `hermes_agent_managed_dir` | `{{ hermes_agent_install_dir }}/.hermes-managed` | Root-owned native managed scope, mode `0750`. |
| `hermes_agent_service_inaccessible_paths` | `[]` | Optional additional paths masked from managed services. |
| `hermes_agent_backup_external_files` | `[]` | Explicit root-owned private credential files included in backups. |
| `hermes_agent_backup_external_artifact_files` | `[]` | Explicit external files streamed by the unprivileged backup service. |
| `hermes_agent_reseed_home_assistant_mcp` | `false` | Restore the configured Home Assistant connector for one run. |
| `hermes_agent_managed_config_path` | `{{ hermes_agent_managed_dir }}/config.yaml` | Root-owned managed overlay, mode `0640`. |
| `hermes_agent_venv_state_file` | `{{ hermes_agent_install_dir }}/.hermes-venv-managed.yml` | Root-private revision and digest record for the installed virtual environment. |
| `hermes_agent_expected_repo_origin` | canonical upstream URL | Required origin for an existing checkout. |
| `hermes_agent_binary_path` | `/usr/local/bin/hermes` | Fixed Hermes CLI path installed upstream. |
| `hermes_agent_repo_version` | `latest` | Resolve the latest stable GitHub release on each run, or specify a full commit SHA. |
| `hermes_agent_version` | `latest` | Expected CLI version when explicitly pinning a commit. |
| `hermes_agent_python_extras` | `[]` | Hermes PM extras maintained in the service user's environment; an omitted extra is not removed. |
| `hermes_agent_python_extra_imports` | `{}` | Requested extra names mapped to modules that must import from the selected environment; failed imports trigger native PM repair. |
| `hermes_agent_installer_url` | upstream commit URL | Installer URL for an explicit pin. |
| `hermes_agent_installer_path` | `/usr/local/libexec/hermes-agent-installer` | Root-owned local installer path outside shared temporary directories. |
| `hermes_agent_uv_python_install_dir` | `/usr/local/share/uv/python` | uv Python runtime directory. |
| `hermes_agent_uv_python_bin_dir` | `/usr/local/share/uv/bin` | uv binary directory. |
| `hermes_agent_installer_checksum` | empty | Required SHA-256 for an explicit pin. |
| `hermes_agent_supported_architectures` | `aarch64`, `arm64` | CPU architectures permitted by the role. |
| `hermes_agent_packages` | role list | Debian package prerequisites. |
| `hermes_agent_model` | `gpt-5.5` | Hermes default model. |
| `hermes_agent_provider` | `openai-codex` | Provider accepted by role policy. |
| `hermes_agent_fallback_providers` | `[]` | Ordered provider/model pairs used only after primary-provider failures. |
| `hermes_agent_reasoning_effort` | `medium` | Default reasoning effort for Hermes model calls. |
| `hermes_agent_reasoning_overrides` | `{}` | Per-model reasoning-effort overrides. |
| `hermes_agent_model_aliases` | `{}` | Named session model selectors with provider and model values. |
| `hermes_agent_manage_inference_provenance` | `false` | Install and enable the managed response-provenance audit plugin. |
| `hermes_agent_inference_provenance_plugin_name` | `inference-provenance` | Managed response-provenance plugin identifier. |
| `hermes_agent_inference_provenance_label` | `Codex` | Deployment-specific response provenance label. |
| `hermes_agent_inference_provenance_default_models` | `[]` | Models recorded as the configured default route. |
| `hermes_agent_inference_provenance_fallback_models` | `[]` | Models recorded as fallback or operator-selected routes. |
| `hermes_agent_manage_home_assistant_mcp` | `false` | Enable the official Home Assistant Assist MCP capability gateway. |
| `hermes_agent_home_assistant_mcp_name` | `home-assistant-assist` | MCP server identifier. |
| `hermes_agent_home_assistant_mcp_url` | empty | Full Home Assistant MCP URL, ending in `/api/mcp`. |
| `hermes_agent_home_assistant_mcp_token_env_file` | `{{ hermes_agent_home }}/home-assistant-mcp.env` | Pre-provisioned private `KEY=value` token file; its `0700` parent and `0600` file must belong to the runtime identity. |
| `hermes_agent_home_assistant_mcp_token_env_var` | `HASS_MCP_TOKEN` | Token variable name referenced from the managed config. |
| `hermes_agent_home_assistant_mcp_timeout` | `30` | Per-request MCP timeout in seconds (`1`-`300`). |
| `hermes_agent_home_assistant_mcp_connect_timeout` | `15` | Initial MCP connection timeout in seconds (`1`-`60`, no greater than the request timeout). |
| `hermes_agent_enabled_toolsets` | Native CLI composite and requested opt-ins | Initial CLI selection in the user configuration. |
| `hermes_agent_disabled_toolsets` | `[]` | Initial disabled toolsets in the user configuration. |
| `hermes_agent_bootstrap_plugins` | `[]` | Native catalog names to install and enable once, e.g. `[homeassistant]`. |
| `hermes_agent_reseed_bootstrap_plugins` | `false` | Reinstall missing requested plugins for this run. Preserve disabled installations. |
| `hermes_agent_dashboard_public_url` | Empty | Canonical HTTPS origin for a reverse proxy. Requires managed dashboard authentication. |
| `hermes_agent_dashboard_secondary_url` | Empty | Optional independent HTTPS origin without a port. Requires loopback, managed authentication and `ss`. Shares the main dashboard policy and home on port 9120. |
| `hermes_agent_dashboard_host` | `127.0.0.1` | Dashboard bind address. |
| `hermes_agent_dashboard_port` | `9119` | Dashboard port. |
| `hermes_agent_dashboard_service_name` | `hermes-agent-dashboard.service` | Role-marked dashboard systemd unit target. |
| `hermes_agent_dashboard_service_managed_state_file` | systemd unit directory marker | Root-only name and checksum record used to retire a renamed dashboard unit safely. |
| `hermes_agent_dashboard_bind_read_only_paths` | `[]` | Source/destination mappings published read-only to the dashboard. |
| `hermes_agent_manage_dashboard` | `true` | Build and run the dashboard. |
| `hermes_agent_manage_dashboard_chat` | `false` | Build and enable the dashboard terminal chat bundle. |
| `hermes_agent_dashboard_tui_runtime_dir` | `/usr/local/lib/hermes-agent-runtime/tui` | Root-owned prebuilt terminal UI bundle. |
| `hermes_agent_dashboard_tui_runtime_revision_file` | runtime `.hermes-revision` file | Root-owned revision marker for the terminal UI bundle. |
| `hermes_agent_dashboard_tui_runtime_manifest_file` | runtime `.hermes-managed-state.yml` file | Root-owned content fingerprint for the terminal UI adaptation. |
| `hermes_agent_dashboard_manage_basic_auth` | `false` | Enable native password authentication. Required for `0.0.0.0`. |
| `hermes_agent_dashboard_basic_auth_username` | empty | Dashboard username. |
| `hermes_agent_dashboard_basic_auth_state_file` | `/root/hermes-agent-dashboard-auth.yaml` | Root-only scrypt hash and session-secret state. |
| `hermes_agent_dashboard_basic_auth_bootstrap_password_file` | root-only path | One-time generated password file tracked by a sibling managed-state record. |
| `hermes_agent_dashboard_basic_auth_session_ttl_seconds` | `43200` | Authenticated session lifetime (60-86400 seconds). |
| `hermes_agent_dashboard_rotate_basic_auth` | `false` | Generate replacement credentials on this convergence. |
| `hermes_agent_codex_version` | `latest` | Resolve the latest stable Codex release or specify a version. |
| `hermes_agent_download_cache_dir` | `/var/cache/hermes-agent` | Canonical, root-owned, role-marked verified-download cache separated from runtime roots. |
| `hermes_agent_codex_archive_url` | resolved upstream URL | ARM64 Codex archive URL. |
| `hermes_agent_codex_archive_checksum` | empty | SHA-256 required for an explicit pin. |
| `hermes_agent_codex_archive_binary_name` | `codex-aarch64-unknown-linux-musl` | Binary name in the archive. |
| `hermes_agent_codex_install_dir` | versioned path | Root-owned Codex installation directory. |
| `hermes_agent_codex_binary_path` | `/usr/local/bin/codex` | Active Codex CLI symlink. |
| `hermes_agent_codex_home` | `{{ hermes_agent_home }}/codex` | Private Codex state directory. |
| `hermes_agent_manage_backup` | `false` | Install a scheduled Hermes-state backup timer. |
| `hermes_agent_defer_backup` | `false` | Defer backup reconciliation, preserving existing units and timers. |
| `hermes_agent_backup_group` | empty | Existing group permitted to access the backup path. |
| `hermes_agent_backup_dir` | `/var/backups/hermes-agent` | Backup archive directory. |
| `hermes_agent_backup_service_name` | `hermes-agent-backup.service` | Role-marked backup systemd service target. |
| `hermes_agent_backup_stage_service_name` | Home-derived name | Sandboxed private-record staging unit. |
| `hermes_agent_backup_service_managed_state_file` | systemd unit directory marker | Root-only name and checksum record used to retire a renamed backup service safely. |
| `hermes_agent_backup_timer_name` | `hermes-agent-backup.timer` | Role-marked backup systemd timer target. |
| `hermes_agent_backup_timer_managed_state_file` | systemd unit directory marker | Root-only name and checksum record used to retire a renamed backup timer safely. |
| `hermes_agent_backup_retention_days` | `30` | Retention period for backup ZIP files. |
| `hermes_agent_backup_on_calendar` | `*-*-* 03:20:00` | systemd calendar schedule. |
| `hermes_agent_backup_timezone` | `UTC` | Time zone used by the schedule. |
| `hermes_agent_backup_randomized_delay` | `30m` | Maximum random start delay. |
| `hermes_agent_manage_local_models` | `false` | Install local llama.cpp benchmark services. |
| `hermes_agent_local_model_packages` | role list | Debian packages used by the benchmark helper. |
| `hermes_agent_local_model_runtime_version` | `latest` | Resolve the latest supported llama.cpp release or specify a build. |
| `hermes_agent_local_model_runtime_archive_url` | resolved upstream URL | ARM64 llama.cpp archive URL. |
| `hermes_agent_local_model_runtime_archive_checksum` | empty | SHA-256 required for an explicit pin. |
| `hermes_agent_local_model_runtime_dir` | versioned path | Root-owned llama.cpp installation directory. |
| `hermes_agent_local_model_llama_cli_path` | `/usr/local/bin/llama-cli` | Active llama.cpp CLI. |
| `hermes_agent_local_model_llama_server_path` | `/usr/local/bin/llama-server` | Active llama.cpp server. |
| `hermes_agent_local_models_dir` | sibling `hermes-models` directory | Model storage directory, kept outside Hermes state backups. |
| `hermes_agent_local_models_results_dir` | `benchmark-results` child | Benchmark result directory. |
| `hermes_agent_local_models_min_free_bytes` | `10737418240` | Required remaining free space after download. |
| `hermes_agent_local_models_host` | `127.0.0.1` | Local-model service bind address. |
| `hermes_agent_local_models_context_size` | `65536` | Context window used by services. |
| `hermes_agent_local_models_threads` | `3` | Inference and batch thread count. |
| `hermes_agent_local_models_benchmark_max_tokens` | `128` | Completion-token budget for the synthetic probe. |
| `hermes_agent_local_models_cache_type_k` | `q4_0` | Key-cache quantization for memory control. |
| `hermes_agent_local_models_cache_type_v` | `q4_0` | Value-cache quantization for memory control. |
| `hermes_agent_local_models_address_space_limit` | `4G` | Process address-space hard limit, independent of cgroup memory support. |
| `hermes_agent_local_models_memory_high` | `2500M` | systemd memory pressure threshold. |
| `hermes_agent_local_models_memory_max` | `3200M` | systemd memory hard limit. |
| `hermes_agent_local_models_memory_swap_max` | `512M` | systemd swap limit. |
| `hermes_agent_local_models_managed_state_file` | systemd unit directory manifest | Canonical root-owned checksum manifest used to remove obsolete managed model units, including after disablement. |
| `hermes_agent_local_model_benchmark_helper_path` | `/usr/local/libexec/hermes-agent/benchmark-local-model` | Root-owned benchmark helper path outside shared temporary directories. |
| `hermes_agent_local_models` | role list | Model records and their checksum-pinned sources. |
| `hermes_agent_local_models_benchmark_request_timeout` | `120` | Bounded synthetic completion request timeout in seconds (1-600). |

The full variable contract, including types, is in
[meta/argument_specs.yml](meta/argument_specs.yml).

Bind sources are authenticated before service publication. Each source must be
an existing canonical, root-owned regular file without group or world write
permission. Every ancestor through `/` must likewise be canonical, root-owned,
and not group or world writable. Missing paths, symlinks, directories, other
file types, non-root ownership, and writable sources or ancestors fail closed
in both normal and check mode.

## Example Playbook

```yaml
---
- name: Install a private Hermes Agent dashboard
  hosts: arm64_hosts
  become: true
  roles:
    - role: marcomc.hermes_agent
      vars:
        hermes_agent_manage_backup: true
        hermes_agent_backup_group: backups
        hermes_agent_backup_dir: /srv/backups/hermes-agent
        hermes_agent_backup_timezone: UTC
```

The backup group and directory are deployment values. Do not put host-specific
mount paths, credentials, or provider tokens into the role defaults.

## User-owned MCP packages

Hermes resolves bare `uvx` commands through its own package manager on
supported platforms. Configure MCP commands and arguments in the private user
configuration. Pin package versions when reproducibility is required.
The role does not install or remove individual MCP packages or change their
credentials. Clients that delegate to the active Gateway use its configured
connectors, runtime identity and effective permissions.

## Native managed configuration

The dashboard and Gateway use the root-owned native overlay while
`config.yaml` stays private and writable. Models, providers, fallbacks,
plugins, connectors, skills and scheduled jobs belong to the user. The managed
policy retains dashboard authentication. Models, toolsets, memory and skill
approval settings are user preferences. Initial provisioning seeds memory and
profile enablement, disables write approval for memory and skills, and enables
the agent-created skill guard. Subsequent runs preserve user changes. Hermes
expands its native CLI composite; MCP selections follow Hermes rules.
When managed provenance is enabled, validation requires its plugin to be
enabled in the user configuration and rejects an explicit disablement.

The role accepts a list of native catalog names in
`hermes_agent_bootstrap_plugins`. It installs and enables each missing plugin
as the service user, including its declared dependencies. It adopts an
existing installation without changing its enabled state. A private receipt
preserves manual removal across deployments. To reinstall missing entries,
use `hermes_agent_reseed_bootstrap_plugins: true` for one run. Resolve an
interrupted installation with the native CLI before retrying if its
registration is incomplete.

The administrator owns the checkout and its separate installer home at
`{{ hermes_agent_home }}-core`. The service group has read access to the
core interpreter and install stamp. The service identity manages its own
tools and package environments under the user home. Run plugin and package
commands with that identity, the same `HOME` and `HERMES_HOME`, and the
configured `HERMES_MANAGED_DIR`. Leave `HERMES_INSTALL_STATE_DIR` unset.
The native launcher selects and leases the current dependency generation.
Restart the dependent services after package changes to activate the new
generation. Rerun the role to reconcile them with the current selection.
The role adopts an existing valid user environment, initializes a fresh one
and synchronizes packages on a core revision change.
It checks known service PM paths before runtime replacement and refuses
incompatible ownership or file types. Preserve and migrate existing state
separately before retrying. Check mode reports pending bootstrap and defers
dependent runtime validation; it cannot establish that the future runtime works.

On initial provisioning, `hermes_agent_manage_home_assistant_mcp` seeds an
initially enabled Home Assistant connector. A durable
`.hermes-mcp-bootstrap-v1` marker is saved inside the home and included in
backups. Once initialized, convergence does not recreate or overwrite the
connector. To restore the configured definition deliberately, set
`hermes_agent_reseed_home_assistant_mcp: true` for one run and remove the
variable afterward. The role fails if an existing managed installation loses
its bootstrap marker. Restore the marker and configuration together, or use
the explicit reseed operation after reviewing the state. If initial migration
is interrupted, a pending marker stops retries. Review the saved configuration
and private pre-migration copy before recovering the marker and retrying.

Migration retains existing user values and fills absent values from the legacy
policy and installation defaults. A private `config.yaml.pre-overlay-*` copy
preserves the original bytes. The legacy `.hermes-config.yaml` is retained for
recovery. Complete any pending dashboard rotation before migration.

The startup guard runs with the selected Hermes Python for native loader imports
and loads PyYAML from the root-controlled Debian `python3-yaml` package. It does
not add the system package directory to the venv search path or modify the PM
environment. The guard authenticates the managed path and checks the native
loader's effective dashboard authentication policy. A Hermes release without the
required managed-scope API fails startup. Restart services after policy changes.
Additional service-specific credential masks can be supplied through
`hermes_agent_service_inaccessible_paths` by the consuming deployment.

Dependent clients must use the same effective configuration. WebUI versions
that read raw YAML require an integration change to apply the native overlay
for reads while writing only the user file. External integration tasks and
SSH wrappers must use the current paths and avoid full-file binds.

Scheduled backups include the user home, the overlay, the startup guard and
its tool policy and runtime provenance record.
`hermes_agent_backup_external_files` may list exact, private, root-owned
regular files outside the home, including external integration credentials
and WebUI's `.hermes-webui-password` and `.env`. The role validates their paths,
ancestors, ownership and permissions before service changes, then validates
them again during each backup. Sources are staged temporarily for the
unprivileged archive writer and included in the private archive. The archive
contains the source path and file metadata as well as file contents. An
isolated restore places these files under `.hermes-external-files/`, with an
`inventory.json` mapping. An administrator must review and restore each file
to its original location. Restore the WebUI password and environment together
so that the existing password is preserved.

User data includes nested virtual environments, dependencies and Git metadata.
Backups retain the selected native workspace and lockfile, package selection,
optional-package preferences, tool store and bootstrap receipts. The writer
uses both native publication locks until verification. A concurrent update
can defer a backup. Generated environments, previous generations, nested
backups, transient downloader locks and standard `cache/uv`, `cache/pnpm`
and `.cache/uv` caches are excluded. Other cache data stays in scope.

Extract into a private empty directory on disk. For recovery, provide the
same UID/GID and install the recorded core revision at the original checkout
path. With all consumers stopped, restore the home at its recorded location
and run the role. The recovery marker binds the archived package inputs to
the home, checkout and revision. The role verifies it before and after native
`pm repair` and removes it only after accepting the new generation. Keep
the archive until the restored configuration, plugins and services have been
validated. Package sources must be reachable to rebuild missing dependencies.
The archive does not include the separate administrator-owned core.

External artifacts must also be visible inside the backup service. Paths under
`/home`, `/root`, `/run/user`, `/tmp` and `/var/tmp` are rejected because
`ProtectHome` or `PrivateTmp` hides or replaces them.

External paths are not automatically captured. Register individual external model or other artifact files using
`hermes_agent_backup_external_artifact_files`. The unprivileged backup service
streams readable files directly into the archive and records their original
paths and metadata under `.hermes-external-artifacts/`. It does not stage
large files in `/run`.

External symlink targets are not copied automatically. Backups fail when a
plugin, skill or scheduled-job tree points outside the home unless the target
is an explicitly registered artifact file. Inventory those resources and
maintain a verified reinstall or separate backup before relying on recovery.
The external credential option is limited to root-owned private files up to
1 MiB. Both external options accept files only. Register every required file
and keep a separate recovery plan for external directories and symlink targets. Verify Desktop/backend, WebUI and Gateway
catalogs and a complete isolated restore before deployment.

## Scheduled jobs

Enable `cronjob` in the user CLI toolset when scheduled jobs should run. The
role resolves the effective selection using the installed Hermes runtime.
Include the role as root with
`tasks_from: gateway.yml`. Pass the same home, installation directory, user,
group and read-only workspace bindings used by the dashboard.

The entry point verifies the managed policy and writable user configuration and
selects the installed Python from package-manager state or a legacy virtual
environment. It starts and enables `hermes-gateway.service`. When the user enables
`cronjob`, it waits for `cron status` to confirm automatic execution. It rejects foreign units,
overrides and incomplete installations. The separate `webui-runtime.yml`
entry point validates this shared runtime for a dependent WebUI without
managing its service. Rerun dependent entry points after upgrades or changes
to the shared policy, workspace bindings or service credentials.

## Dashboard Authentication

For a network dashboard, set a valid username, enable
`hermes_agent_dashboard_manage_basic_auth`, and bind to `0.0.0.0`. After the
first convergence, retrieve the generated proposal over SSH:

```sh
sudo cat /root/hermes-agent-dashboard-bootstrap-password
```

Treat it as a password-manager entry and remove the file after recording it:

```sh
sudo rm /root/hermes-agent-dashboard-bootstrap-password
```

To rotate, set `hermes_agent_dashboard_rotate_basic_auth: true` for one
convergence, retrieve the replacement, then return the variable to `false`.

## Provider Login

Authenticate Codex after deployment as the runtime user:

```sh
sudo -u hermes-agent -H env \
  HERMES_HOME=/var/lib/hermes-agent \
  CODEX_HOME=/var/lib/hermes-agent/codex \
  hermes auth add openai-codex
```

For `openai-api`, provision `OPENAI_API_KEY` in the runtime user's private
Hermes `.env` file, or supply `hermes_agent_openai_api_key` from an Ansible
Vault or other protected variable source. The role preserves existing entries
when this variable is empty. A nonempty value updates the private `.env` even
when the managed overlay already exists. The role checks for a key when the API
provider is the default during initial provisioning or when a value is supplied.
Never commit the key. API billing and ChatGPT OAuth quotas are separate.

## Backups

When `hermes_agent_manage_backup` is true, the role creates a systemd timer that
runs `hermes backup`, retains archives for the configured number of days, and
uses `RequiresMountsFor` for the backup target. Set `hermes_agent_backup_group`
to an existing group that authorizes the runtime user to access the parent
storage path.

## Local Models

`hermes_agent_manage_local_models` is disabled by default. When enabled, the
role installs the resolved ARM64 llama.cpp release and checksum-pinned model files,
then provides one loopback-only systemd service per configured model. It does
not create, format, mount, or otherwise adopt storage.

Set `hermes_agent_local_models_dir` in the consuming playbook when models belong
on a dedicated volume. The role checks the filesystem containing that directory
for enough space for the configured files plus
`hermes_agent_local_models_min_free_bytes`.

The capability is intentionally inert when `hermes_agent_manage_local_models` is
false: it installs no model packages, runtime, model files, systemd units, or
benchmark helper. When enabled on a future host, the role requires a mounted
cgroup v2 filesystem with the `memory` controller before installing the model
services. It also validates bounded memory/address-space settings and their
ordering before rendering systemd units. A host that cannot complete a guarded
64K provider proof while preserving its protected-service reserve is not a
supported local-model provider target.

## Desktop SSH

The optional `desktop-ssh` task entry point configures a dedicated SSH
principal for Hermes Desktop. Invoke it with `include_role` and
`tasks_from: desktop-ssh` after installing the Agent.

Supply `hermes_agent_desktop_ssh_public_key` and any required
`hermes_agent_desktop_ssh_bindings` with `source` and `destination` paths.
Use `hermes_agent_desktop_ssh_supplementary_groups` for the service groups
needed by the session. The launcher runs commands as the Agent user in a
systemd sandbox. The SSH principal can forward to loopback ports and has
access to the Agent's state through the launcher.

Set `hermes_agent_desktop_ssh_environment_file` to a private, service-owned
`.env` file under the Agent home when the session needs the Home Assistant
token. The sandbox reads the unquoted bearer token assigned to
`hermes_agent_desktop_ssh_environment_variable` as the Agent user.

The entry point requires OpenSSH, sudo and systemd. It validates the SSH
configuration before reloading SSH and restores managed files on failure.
SSH reloads only when its configuration changes or a pending reload needs
retrying after an interruption.

## Testing

The embedded Molecule scenarios use local fixture artifacts. They do not fetch
Hermes, Codex, or use a provider account. Docker must be running.

The parent repository runs role lint and Python unit tests on pull requests
and pushes to `main` that change the role, its workflow, or lint configuration.
Release branches use the pull request run, avoiding a second push run.
The `essential` scenario runs for changes to role code, fixtures, or the
workflow and lint configuration. Markdown-only role changes skip `essential`.
Use the workflow's manual dispatch to run the full gate on any branch.
CI runs the unit tests as root on its disposable Linux runner to include
ownership and access checks.
`essential` is the required validation gate while the role is developed inside its parent repository. It
remains deployment-agnostic and covers fresh check mode, convergence,
idempotence, the fixture Hermes and Codex installation, the loopback dashboard
and terminal UI, scheduled backups, and the default-disabled local-model
capability. Its driver collections and the Docker inventory-filtering dependency
are pinned to official upstream Git release commits.

`default` retains the exhaustive security, path-alias, failure-recovery, rename,
and optional local-model lifecycle matrix. It is intentionally an opt-in suite
during this incubation phase because many cases dynamically include the entire
role and therefore repeat all preflight and convergence work. A complete
`default` run becomes a release gate before extraction or Galaxy publication.

Review scope during incubation is the behavior enabled by the consuming
repository plus the generic security invariants in role code. Missing optional
feature combinations in the exhaustive scenario are deferred coverage, not a
claim that defects in implemented behavior should be ignored.

```sh
uv venv --python 3.13
uv pip install --python .venv/bin/python -r requirements-dev.txt
.venv/bin/ansible-galaxy collection install -r molecule/essential/collections.yml
.venv/bin/ansible-lint .
.venv/bin/python -m unittest discover -s tests -p 'test_*.py'
.venv/bin/molecule test -s essential
```

CI runs the essential verification in five independent groups. Every group
performs fresh check, convergence, idempotence, and its assigned checks. The
workflow fails if any selected group fails. This shortens elapsed time with
parallel runners and increases total runner usage. The default local command
above runs every group in the original sequence. To run one group locally:

```sh
HERMES_MOLECULE_GROUP=messaging .venv/bin/molecule test -s essential
```

The supported groups are `services-backup`, `runtime-preflight`,
`provenance-lifecycle`, `messaging`, and `runtime-contracts`. Use a separate
`MOLECULE_EPHEMERAL_DIRECTORY` for each simultaneous local run.

Run the retained exhaustive suite explicitly:

```sh
.venv/bin/molecule test -s default
```

Before standalone publication:

- make the exhaustive scenario a required CI gate;
- split its lifecycle groups so independent groups can run in parallel;
- remove repeated full-role convergence where a focused task preflight proves
  the same invariant;
- complete the optional-feature compatibility matrix promised by the public
  role interface.

While the role remains nested in its current parent repository, run the commands
from this directory.

## Release

See [docs/releasing.md](docs/releasing.md). The guide applies after this role
directory is extracted into its own public repository; it does not publish or
import anything from the current parent repository.

## Recovery validation

The restore preflight reads the frozen dependency inputs as root because
archived installer metadata can be root-owned and private. It checks the
service-owned home and restricts reads to regular, unlinked files owned by
the service, readable plugin declarations or recognized private root records.
It checks service access to ordinary inputs and their directories. Native PM
replay still runs as the service identity using the frozen workspace and lock.
Upstream plugin provenance treats unreadable sidecars as absent during
discovery. Plugin management commands that require those sidecars can fail.
No ownership or permissions are changed.

## License

MIT. See [LICENSE](LICENSE).
