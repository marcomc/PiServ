# Hermes Agent

## Table of Contents

- [Purpose](#purpose)
- [Current State](#current-state)
  - [2026-07-31 snapshot](#2026-07-31-snapshot)
  - [Policy and Home Assistant](#policy-and-home-assistant)
- [User configuration and plugin bootstrap](#user-configuration-and-plugin-bootstrap)
- [Speech-to-text](#speech-to-text)
- [Planned Inference Routing](#planned-inference-routing)
- [Model Selection and Escalation](#model-selection-and-escalation)
- [Upgrade validation and rollback](#upgrade-validation-and-rollback)
- [Home Assistant Capability Gateway](#home-assistant-capability-gateway)
- [Configure the Home Assistant Token](#configure-the-home-assistant-token)
- [Local Model Benchmarks](#local-model-benchmarks)
- [Verify Persistence](#verify-persistence)
- [Deploy](#deploy)
- [Complete ChatGPT Login](#complete-chatgpt-login)
- [Open the Dashboard](#open-the-dashboard)
- [Validate](#validate)
- [Backup and Restore](#backup-and-restore)
- [Recovery](#recovery)

## Purpose

Operate the PiServ-resident Nous Hermes Agent with Codex authenticated through
the operator's ChatGPT subscription. Hermes owns persistent memory, skills,
sessions, and audit data; Codex is the initial inference provider.

## Current State

### 2026-07-31 snapshot

Historical live state observed on 2026-07-31:

| Item | State |
| --- | --- |
| Hermes target | Latest stable GitHub release, resolved on each deployment |
| Runtime identity | `hermes-agent`, system account with no login shell |
| Persistent data | `/var/lib/hermes-agent`, mode `0700` |
| Codex CLI | Latest stable release, official ARM64 archive with SHA-256 verification |
| Provider | `openai-api` with `OPENAI_API_KEY`; `openai-codex` through ChatGPT device authorization |
| Enabled toolsets | `memory`, `skills`, `terminal`, `cronjob` |
| Write gates | Memory and skill writes require approval; smart-home writes follow the managed activity policy |
| Disabled toolsets | File, browser, code execution, built-in Home Assistant, and all other bundled toolsets |
| Dashboard | Authenticated HTTPS via Tailscale Serve and an optional separate LAN listener |
| Dashboard chat | Prebuilt terminal UI bundle; no runtime `npm install` |
| Backups | Daily full archive on `/mnt/external-data/backups/hermes-agent` |

The first live dashboard probe returned HTTP `200`. The first backup contained
2,749 files, compressed 218.6 MB to 72.3 MB, and completed in 11 seconds.
After the Ansible convergence restart, the idle dashboard process used about
135 MiB RSS; the host retained about 2.7 GiB available memory.
A forced process failure restarted automatically and returned HTTP `200` with a
new PID after 13 seconds.
On 2026-07-31, Hermes returned a minimal authenticated `openai-codex` response
in 10 seconds. The direct Codex CLI returned an equivalent read-only response
in 22 seconds without an API key.

The inspected upstream revision contained a tracked, process-specific
`.lazy-refresh-incomplete` marker. The role removes it after installation so
the unprivileged runtime does not attempt package repair on every command.

### Policy and Home Assistant

For Home Assistant work, the policy permits `hass-cli`, Home Assistant and
other appropriate authorized interfaces. The Agent playbook can provision the
CLI from a compatible configured Home Assistant connector. The policy source
is `ansible/playbooks/files/hermes-smart-home-AGENTS.md`; its deployed copy is
mounted read-only into the workspace by the services.

After changing this source, run the Agent, Gateway and WebUI playbooks in that
order so each reconciles its own policy mount. An Agent-only run can leave the
other services using the previous mounted file. Verify their effective policy
and start a new conversation for the behavior check. The managed policy is
tracked in Git; the user-home backup contains the underlying workspace file,
not the policy mounted over it.

On 2026-12-30, the proposed general-assistant policy was deployed early with
`ansible.builtin.copy`, owned by `root:root` with mode `0644`. Both dashboards,
the Gateway and WebUI were restarted; each running process exposed the new
policy checksum, and WebUI `/health` returned HTTP 200. A second copy reported
`changed=false`. The previous policy remains in a private host rollback
directory. Until this change is merged, applying an older playbook may restore
the previous policy. Integrate the reviewed source and repeat the service and
new-conversation checks after the full deployment.

The Agent playbook provisions the CLI after resolving the effective connector
when the terminal is enabled and the connector has a plain HTTP(S)
`/api/mcp` endpoint and a single bearer token reference. It uses the configured
private token file and reference name. Removed or disabled connectors skip CLI
provisioning. Connectors with additional headers, URL references or other paths
remain available through MCP and skip automatic CLI setup.

Set `piserv_homeassistant_cli_manage` to false to disable automatic CLI setup.
For explicit REST setup, run `ansible-playbook ansible/playbooks/homeassistant-cli.yml`
after provisioning the Hermes identity and private token file. Set
`piserv_homeassistant_cli_standalone_manage` to true and configure
`piserv_homeassistant_cli_server`, and optionally
`piserv_homeassistant_cli_token_env_file` and
`piserv_homeassistant_cli_token_env_var`, for that entry point.

## User configuration and plugin bootstrap

The role keeps dashboard authentication in the root-owned overlay. The runtime
user owns models, providers, tool selection, memory and skill write preferences,
MCP definitions and plugins. Initial provisioning seeds the native `hermes-cli`
selection and browser, code execution, delegation, session search, web and cron
toolsets, turns off memory and skill write approval and enables the
agent-created skill guard. Existing user settings remain authoritative.
When the project provenance plugin is managed, service validation requires it
to be enabled and not disabled in the user configuration. During transition,
check that selection explicitly before starting services that require audit records.

PiServ requests the optional `homeassistant` catalog plugin independently of
the Assist MCP connector. Its REST and WebSocket credentials are separate;
configure `HASS_TOKEN` and, if needed, `HASS_URL` in the private Hermes environment.
The plugin can call Home Assistant services directly. Review its access before
enabling it.

The reusable role defaults to an empty plugin list. PiServ selects
`homeassistant`. To override that list for an installation, set
`HERMES_BOOTSTRAP_PLUGINS='["homeassistant"]'` or use `'[]'` to opt out.
The values are catalog names. The role adopts an existing installation or
installs and enables it once. Later updates, disablement and removal remain
under user control. To reinstall a missing baseline plugin, pass
`-e '{"hermes_agent_reseed_bootstrap_plugins":true}'` for one run.

Use the native Hermes CLI as the service account for manual changes. Leave
`HERMES_INSTALL_STATE_DIR` unset so Hermes can publish and select the new
environment. Keep the existing provider settings when adding dependencies.

```sh
sudo -u hermes-agent -H env HERMES_HOME=/var/lib/hermes-agent \
  HERMES_MANAGED_DIR=/usr/local/lib/hermes-agent/.hermes-managed \
  /usr/local/bin/hermes plugins list --json
```

For macOS client installation and removal, use the
[Hermes client Makefile](../../tools/macos/README.md). On 2026-12-31,
`make -C tools/macos install` succeeded twice and `make -C tools/macos
test-connection` confirmed SSH and Gateway availability. Starting the `hermes`
alias opened the PiServ workspace with the Home Assistant and UniFi MCP
servers listed; `/quit` ended the test session. Repeat the connection test
after changing the SSH destination or Gateway configuration.

On 2026-12-31, the Agent playbook applied the release candidate on PiServ
using the active firewall policy and dashboard origins. It completed with
`failed=0`; a second application reported `changed=0` and `failed=0`.
Gateway, both dashboards and WebUI were active, and the backup timer was
waiting. A delegated read-only Home Assistant CLI request returned exactly the
requested light entity ID and state in its recorded terminal tool result.
Sibling-negative and unavailable-dependency acceptance remain open.

For an optional native extra, use the same command prefix with
`hermes pm install --extra voice`. Voice dependencies, the model download
and provider selection are separate operations. The plugin bootstrap leaves
all three to the operator. Run `hermes pm repair` only to reconstruct the
recorded dependency graph. A new generation can coexist with the previous
one until all consumers release their leases. Restart the Gateway, dashboard
listeners, MCP HTTP bridge and WebUI after changing packages. Reconnect any
long-lived MCP clients. Confirm the new selection and exercise the plugin
from each entry point. The WebUI plugin list alone proves discovery only.

Before a transition from the older managed policy, back up the home and runtime
and compare the effective model, toolsets, write settings and connectors with
the writable configuration. Reconcile only the values the operator intends to
retain. Verify the native plugin catalog and permissions, client access, backup
restore and a second convergence before retiring the old delegation path.

## Speech-to-text

The PiServ Agent playbook requests the `stt-whisper` extra in the
service-owned Hermes environment. Hermes downloads model weights on first use.
Installing the extra does not select a speech-to-text provider: use the Hermes
settings to choose Local Whisper or OpenAI for the relevant profile. OpenAI
transcription requires suitable credentials and may incur API charges.

The PiServ playbook maintains this extra on subsequent runs, including after
manual removal, and repairs the recorded environment if its import fails.
Check mode reads recorded extras without starting PM; it cannot verify imports
or dependency currency. If a legacy runtime or service store needs migration,
check mode reports pending work and defers dependent service probes. Apply
refuses incompatible service PM paths before replacing the runtime; preserve
the existing package state and follow a separately verified transition before
retrying. To stop maintaining the extra, remove both its entry
and import probe from the project playbook;
this does not uninstall an existing copy. Desktop audio routed to this Agent is
processed on PiServ when Local Whisper is selected.

On 2027-01-01, the selected service interpreter ran
`_transcribe_local(sample, "tiny", language="it")` with a synthetic Italian
WAV and cached model in a network-isolated systemd unit. The local backend
returned the expected keyword in 4.6 seconds with about 292 MiB peak RSS.
The configuration digest stayed unchanged. Verify microphone capture and
client forwarding separately when enabling voice input.

The PiServ Agent playbook also reconciles an already active WebUI against the
selected generation. It leaves an absent or stopped WebUI untouched and
preserves service enablement and the existing password. When invoking the
reusable Agent role directly, run `ansible-playbook
ansible/playbooks/hermes-webui.yml` separately to refresh the WebUI.

## Planned Inference Routing

Codex is an operator-pre-authorized inference provider. When route selection
and non-text handling are enabled, Hermes may send an eligible request or
attachment to Codex without a per-request confirmation. Each response must
include a compact provider-provenance note when Codex analyzed its context;
the note must not block text, audio, or structured results.

The corresponding audit record must contain the provider, route reason, data
classification, timestamp, request ID, and outcome without persisting request
or response contents. Provider routing does not authorize a write operation or
enable any currently disabled toolset.

The current deployment uses ordered provider-failure fallback, not
task-complexity routing, and keeps the vision toolset disabled.

## Model Selection and Escalation

The default is `gpt-6-luna` through `openai-api`. On an eligible
provider failure Hermes tries `gpt-6-luna`, `gpt-6.1-terra`, then
`gpt-6.2-sol` through `openai-codex`.
The chain runs automatically for failures that Hermes considers eligible.
A shared Codex quota can affect all three models. The chain does not route
by task complexity.

The default reasoning effort is `medium`. Terra uses `high` and Sol uses
`xhigh`. The operator can select a model in the current Desktop chat or use
one of the interactive session commands below.

```text
/model luna --session
/model luna-oauth --session
/model terra --session
/model sol --session
```

Session selection preserves the conversation. Use `--global` only to change
the persistent default. Do not enable `smart_model_routing` without verifying
its behavior for the deployed Hermes release.

The Desktop Remote URL gateway supports session model selection. A previous
controlled gateway test switched Luna to Terra and retained the conversation.

A response with a matching observed provider carries a compact provider/model
note. The plugin skips attribution when it cannot match the final text to an
API response. It appends a private JSONL audit record containing
only timestamp, event ID, session ID, provider, model, route reason, data
classification, platform, and outcome. It does not store prompt or response
content.

## Upgrade validation and rollback

The messaging MCP discovery probe passes `HOME` and `HERMES_HOME` to the
SDK's stdio child so the launcher selects the runtime environment. Other
application environment variables are not forwarded by the probe.

The version probe runs as the Hermes runtime identity with a process-local
Git `safe.directory` entry for the configured checkout. This permits upstream
version discovery in the root-owned checkout without changing Git configuration
for services or other commands. The probe clears inherited safe-directory
entries for its process before adding the checkout. Preflight rejects checkout
paths ending in `/*`, which Git interprets as a wildcard.

Terminal UI fingerprints exclude `node_modules`, `dist` and managed markers
at every depth, matching the rsync exclusions. The role verifies the runtime
source digest after synchronization before recording it. A previously
incorrect manifest can converge in place when the canonical source and
runtime fingerprints match and the existing runtime metadata is recognized.
Unrecognized runtime source drift still stops the deployment.

A previous v1.1.1 upgrade attempt was rolled back. The
release resolver initially hit the unauthenticated GitHub API rate limit.
The revised resolver uses the public release redirect and Git tag lookup.
The subsequent installation reached v1.1.1, but the existing messaging MCP
service could not import `mcp_serve`. The gateway also reported an incompatible
MCP client argument. Runtime state ownership and the tool catalog required
changes during the attempt.

The rollback restored the previous revision and CLI version. The gateway,
dashboard, messaging MCP and WebUI services were active after restoration.
The operator retained the backup and
failed upgrade artifacts in a private root-owned directory.

The read-only SSH inspection confirmed the restored revision and version.
The legacy messaging launcher imports `mcp_serve`. Home Assistant discovery
completed successfully.

The role resolves the official messaging plugin repository HEAD on each
deployment, or uses an explicitly configured commit. It retrieves each file
from the selected commit and verifies its SHA-256 on the target. The plugin
is installed in the root-owned Hermes checkout. The managed config enables it
without the optional tools surface.

The role migrates the recognized loopback HTTP launcher with a systemd
override, preserving other environment settings and applying the configured
port after any environment files. It verifies that the service process owns
the loopback listener and checks the messaging tool catalog under the runtime
identity. A failed migration restores the prior managed files. A fresh host
receives a loopback service. Start an existing service with environment files
before migration so the role can inspect its effective settings. The Home
Assistant checks use the SDK and Hermes client without calling any tools.

The messaging HTTP endpoint has no application authentication. Loopback
binding permits access from other local processes, including access to
messaging write tools and, on some upstream revisions, permission-response
tools. Before enabling it on a
multi-user host, establish a local access restriction compatible with the
existing clients.

The default resolves the latest stable release on every deployment.
PiServ accepts the upstream publisher risk of privileged installation for
Hermes. The generic uv installation uses the Python package index.
A digest obtained with a release checks consistency
but cannot independently authenticate a compromised publisher. Use reviewed
pins to avoid automatic upgrades.

Codex
and the optional llama.cpp runtime also resolve their releases and verify
the published archive digest. A missing compatible artifact stops the
deployment. To pin,
set the full `hermes_agent_repo_version` commit, `hermes_agent_version`,
`hermes_agent_installer_url` and `hermes_agent_installer_checksum` together.
Review the resolved release and plugin compatibility before authorizing a live
upgrade. A second convergence must report no unexpected changes.

Integrate the routing policy before deploying this upgrade. Preserve the
GPT-6 provider order and the enabled `cronjob` toolset, and validate the
complete catalog against that policy. The upgrade branch alone contains the
previous model selection.

After authorization and a fresh private backup of the source checkout,
runtime environment, Hermes home, service units and overrides, apply the
integrated playbook to the verified host.

```sh
ansible-playbook ansible/playbooks/hermes-agent.yml --limit piserv01 \
  -e ansible_host=piserv.example.com
```

Run the same command a second time and inspect the change count. Verify
gateway and dashboard health, messaging discovery, Home Assistant discovery,
runtime ownership and the exact tool catalog. Preserve the existing WebUI URL.

The CLI can omit the opt-in `a2a` plugin from its list. The role keeps
`a2a` in the deny policy and accepts its absence only after the installed
resolver confirms it is disabled, including when explicitly opted in for a
non-persistent check. All other visible names and statuses must match exactly.
If the resolver interface changes or the check fails, stop and inspect the
installed version before retrying.

If the upgrade fails, restore the pre-upgrade runtime, home and service
configuration from the fresh backup, reload systemd, restart the affected
services and repeat the read-only checks. The launcher recovery restores
its managed files; a runtime rollback also requires the matching source and
dependency environment.

### Package Environment Recovery

An ordinary reinstall can reuse an existing package environment even when its
contents have changed. The Agent, Gateway and WebUI check the installed Git
revision and full dependency fingerprint against the private installation
record. A missing or mismatched record for a package-managed environment
stops deployment. Save the failed state separately before recovery.

1. Select a verified private backup that includes the checkout, its
   `.hermes-venv-managed.yml`, the matching `installs` selection, tools and
   dependency generation. Check the revision, lock and recorded digest before
   restoring. Keep the current credentials, configuration and databases.
2. Stop the affected services for the switch. Restore the matching code,
   package state and record together at their original paths. If no verified
   set exists, rebuild from the pinned release in a clean environment and
   validate it independently. Never certify the damaged environment by
   updating its record.
3. Run the Agent, Gateway and WebUI playbooks in order and repeat them.
   Check the active generation, authenticated sessions, scheduler and MCP
   discovery. Keep the rollback set until the second run is unchanged.

The upstream PM filters `UV_LINK_MODE` from its uv subprocess. A fresh
generation can therefore share wheel files with `home/cache/uv/archive-v0`
and other generations. The role verifies shared files against the
root-controlled extracted cache and atomically replaces only the selected
copies before setting their ownership and permissions. Unrecognized hard links
and writable cache files stop reconciliation. The empty uv `venv/.lock` is
replaced while holding a nonblocking lock. Do not run another installer or uv
operation against the selected environment during reconciliation. The original
cache inodes are never changed. If reconciliation fails, preserve the failed artifacts and
restore the matching pre-upgrade runtime before retrying.

## Home Assistant Capability Gateway

The Assist integration connects Hermes to Home Assistant's official MCP
endpoint at `/api/mcp`. The optional native `homeassistant` plugin is a separate
integration with direct service-call tools and separate credentials.

Home Assistant controls which entities and operations its MCP server exposes.
PiServ does not add a second write restriction, so approved Home Assistant MCP
tools can perform available actions through the same audited Hermes runtime.
This broader write surface is an accepted project decision; review the
Home Assistant Assist exposure list before enabling or changing entities.
See [Decision 0019](../decisions/0019-hermes-home-assistant-mcp-write-surface.md).

On 2026-08-05, PiServ authenticated to its configured Home Assistant host and
discovered 21 MCP tools. An end-to-end Hermes chat read the state of the
exposed upstairs stairs light, then invoked `HassTurnOn` and `HassTurnOff` in
separate requests with a controlled four-second interval. Home Assistant
confirmed both actions and the final state was `off`.

A newly seeded or explicitly reseeded HA connector remains pending validation
until both discovery probes pass. A failed deployment retries the probes on
the next run without reseeding the connector. If the connector is manually
removed or disabled, the next run clears the pending validation without
recreating it. Restore the token and rerun to recover a pending connection,
or explicitly reseed to replace the HA entry.

The connector name identifies the user-owned HA entry. Agent validation uses
that entry's current URL and headers, with environment references resolved from
the configured private token file. Gateway and dashboard units load the same
file when the entry is enabled. Removing or disabling the entry removes that
binding on the next configuration run.

Set `piserv_hermes_agent_home_assistant_mcp_token_env_file` to select a
private environment file inside the Hermes home. The running Gateway loads
the file for an enabled connector. Delegated tasks use the same Gateway and
connector configuration as other Gateway sessions. Before replacing an older
delegation installation, follow the external legacy-retirement preflight in
[the delegation runbook](hermes-delegation-mcp-ssh.md).

## Configure the Home Assistant Token

Create a dedicated long-lived token in Home Assistant rather than reusing a
personal integration token:

1. Open Home Assistant and select your user profile in the sidebar.
2. Open the **Security** tab.
3. Under **Long-lived access tokens**, select **Create token**.
4. Name it `PiServ Hermes MCP`, create it, and copy it immediately. Home
   Assistant displays the secret only once.
5. Enable the **Model Context Protocol Server** integration under
   **Settings > Devices & services**. Home Assistant controls the entities and
   operations exposed through that server.
6. Open **Settings > Voice assistants > Expose**, then expose the intended
   entity to **Assist**. The MCP Server uses the Assist exposure list; it has
   no separate per-entity configuration page.

On PiServ, create or replace the private runtime environment file. Do not put
the token in Ansible variables, Git, shell history, or chat:

```sh
sudo install -o hermes-agent -g hermes-agent -m 0600 /dev/null \
  /var/lib/hermes-agent/home-assistant-mcp.env
sudoedit /var/lib/hermes-agent/home-assistant-mcp.env
```

The file must contain one assignment for the configured token variable.
Additional plain assignments can supply URL and header references:

```text
HASS_MCP_TOKEN=<long-lived-access-token>
```

Copy `ansible/vars/hermes-agent.yml.example` to the ignored
`ansible/vars/hermes-agent.yml` and set the local MCP URL ending in `/api/mcp`.
Home Assistant seeding is enabled by default; set
`piserv_hermes_agent_manage_home_assistant_mcp: false` to opt out. Then apply
the role. Verify the token without
displaying it:

```sh
sudo -u hermes-agent -H bash -c '
HASS_MCP_TOKEN="$(sed -n "s/^HASS_MCP_TOKEN=//p" /var/lib/hermes-agent/home-assistant-mcp.env)"
test -n "$HASS_MCP_TOKEN"
curl_config="$(mktemp)"
trap "rm -f -- \"$curl_config\"" EXIT
chmod 0600 "$curl_config"
printf "%s\\n" "header = \\\"Authorization: Bearer ${HASS_MCP_TOKEN}\\\"" >"$curl_config"
curl --config "$curl_config" --fail --silent --show-error --max-time 10 \
  http://<home-assistant-host>:8123/api/ >/dev/null
'
echo HOME_ASSISTANT_AUTH_OK
```

For a different Home Assistant host, replace only the final URL. Rotate the
token by generating a replacement in Home Assistant, replacing the token
assignment, restarting `hermes-agent-dashboard.service`, then revoking the old
token in Home Assistant.

## Local Model Benchmarks

The Hermes deployment also manages a loopback-only `llama.cpp` benchmark
runtime. It stores checksum-pinned model files outside Hermes state, on the
filesystem containing `/var/lib/hermes-models`, and the benchmark starts exactly one service
before stopping it on completion. No local model is configured as the Hermes
provider until it passes the benchmark and a separate provider-migration test.

| Model ID | Model | Context | Purpose |
| --- | --- | ---: | --- |
| `gemma-4-e2b` | Gemma 4 E2B text-only Q4_0 | 64K configured | Primary PiServ candidate |
| `granite-3-3-2b` | Granite 3.3 2B Instruct Q4_K_M | 64K configured | Direct open-license comparison |
| `llama-3.2-1b-instruct` | Llama 3.2 1B Instruct Q4_K_M | 64K configured | Lightweight comparison |

### Current 4 GB Host Result

The live cgroup v2 memory controller is active. Guarded 64K full-provider
tests stopped Gemma 4 E2B and Granite 3.3 2B after each crossed PiServ's
1.5 GiB host-reserve threshold. The guards stopped only the relevant model
service and the dashboard remained reachable with HTTP `200`, but neither
model has sufficient headroom for a safe 64K Hermes provider on this 4 GB
host. Their GGUF files and systemd units have been removed from PiServ.

The reusable benchmark and deployment framework remains in the repository but
`hermes_agent_manage_local_models` is disabled in the PiServ playbook. Re-enable
it only on a host with at least 8 GB RAM, then repeat the guarded full-provider
proof before selecting either model. Codex remains the current provider.

On 2026-08-04, a Q4_K_M Llama 3.2 1B artifact generated locally from Meta's approved official source revision
`9213176726f574b556790deb65791e0c5aa438b6` passed a loopback-only 64K synthetic
response test. Its SHA-256 is
`257a0a37301cd78f6dab4ed2a65d0ace8e1d0fc43d4f1070b0cf595a0426208f`; it returned
`HERMES_LOCAL_MODEL_OK` in 1.2 seconds with about 1.50 GiB cgroup memory, no
cgroup memory events, and dashboard HTTP `200`. The test service was stopped
afterwards.

The subsequent isolated full-provider proof cloned Hermes state, loaded a
read-only skill and memory marker, and used a loopback-only Llama service with
`MemoryHigh=2 GiB`, `MemoryMax=2500 MiB`, and `MemorySwapMax=512 MiB`. While
processing the 2,038-token Hermes prompt, the model reached 47% prompt progress;
the Pi then became unreachable and the next boot reported unclean journal and
filesystem recovery. No OOM, cgroup `memory.events`, thermal, undervoltage, or
kernel-panic record survived before the interruption. The evidence is therefore
insufficient to assign a physical cause, but sufficient to reject Llama as a
safe default provider on this 4 GB host. The temporary unit and copied model
artifact were removed. Repeat the complete proof only after upgrading to at
least 8 GB RAM.

The model files consume about 4.1 GiB. Deployment checks the filesystem that
contains the configured model directory and refuses to download unless it has
at least 10 GiB beyond the configured files. With the default PiServ path,
this is the root filesystem; the external `/dev/sda1` SSD is not used for
model files. Keeping the weights outside `HERMES_HOME` prevents Hermes state
backups from archiving reproducible, checksum-pinned model files. Both server units bind only to
`127.0.0.1`, use a `q4_0` KV cache for the 64K benchmark, set a 4 GiB process
address-space cap, and conflict with each other. The cgroup values are enforced
on PiServ. A failed 64K model start must stop rather than enable a fallback or
keep a model resident.

Live benchmarks on 2026-07-31 used a synthetic non-sensitive response check:

| Model | Result | Available memory after response | Throughput |
| --- | --- | ---: | --- |
| Granite 3.3 2B | Visible response; clean shutdown | 650 MiB | 19.2 prompt tok/s; 5.9 generation tok/s |
| Gemma 4 E2B | Visible response; clean shutdown | 1.3 GiB | 19.1 prompt tok/s; 3.7 generation tok/s |

Gemma's initial 64-token probe was truncated because it generated about 102
tokens of `reasoning_content` before its five-token visible response. The
benchmark now uses 128 completion tokens, records the completion reason and
reasoning-channel metadata without storing that reasoning, and fails when a
model finishes without visible content. Both models are provider-migration
candidates for endpoint-only transport; neither is selected as Hermes'
provider. The later guarded full-provider tests showed that both models cross
the 1.5 GiB host reserve on this 4 GB host. Do not start either model here;
repeat the proof only after upgrading to at least 8 GB RAM.

Llama 3.2 1B remains a possible lower-memory comparison but is not included in
the automated download because Meta gates its official source weights behind
licence acceptance. Do not substitute an unverified community conversion; add
it only after the operator accepts the upstream terms, retrieves checksum-pinned
official weights, and records the SHA-256 of a locally generated GGUF artifact.

### Obtain Official Llama 3.2 Source Weights

1. Sign in to Hugging Face and request access at
   <https://huggingface.co/meta-llama/Llama-3.2-1B-Instruct>. Wait until Meta
   approves the request; token authentication alone is insufficient.
2. Create a read-only Hugging Face token with permission to read the approved
   gated repository. Do not store it in Ansible variables, shell history, or
   the repository.
3. On PiServ, install the official client in `admin`'s isolated `pipx`
   environment, then authenticate interactively:

   ```sh
   sudo apt-get install --yes pipx
   pipx install huggingface_hub
   ~/.local/bin/hf auth login
   ```

   Paste the token only into the interactive prompt and decline Git credential
   storage when offered.
4. Confirm both identity and gated-repository access without printing the
   token:

   ```sh
   ~/.local/bin/hf auth whoami
   HF_HUB_DISABLE_PROGRESS_BARS=1 \
     ~/.local/bin/hf download meta-llama/Llama-3.2-1B-Instruct --dry-run
   ```

5. Download the official source snapshot to the Hugging Face cache, convert it
   locally with the pinned llama.cpp converter, record the source revision and
   generated GGUF SHA-256 in the model record, then run the guarded 64K proof.

The client stores the active token under `admin`'s private Hugging Face cache.
Remove it with `~/.local/bin/hf auth logout` when the Pi no longer needs to
download gated models.

After re-enabling local-model management on a future 8 GB-or-larger host, run
one benchmark at a time:

```sh
ssh "admin@${PISERV_IP:-PiServ.local}" \
  'sudo /usr/local/libexec/hermes-agent/benchmark-local-model granite-3-3-2b'
ssh "admin@${PISERV_IP:-PiServ.local}" \
  'sudo /usr/local/libexec/hermes-agent/benchmark-local-model gemma-4-e2b'
```

Each command writes a synthetic, non-sensitive JSON result under
`/var/lib/hermes-models/benchmark-results/`. It records actual configured
server properties, response timings, memory availability before and after the
response, and cgroup memory figures. The test does not query Cloud Corpus, Home
Assistant, or Hermes tools.

## Verify Persistence

Run the controller-side verifier to test built-in memory and a reviewed local
skill across a dashboard restart, a private Hermes backup, restoration into an
isolated home, and a temporary switch of that restored home to a bounded,
loopback Granite OpenAI-compatible endpoint:

```sh
scripts/verify-hermes-persistence.sh
```

The verifier uses only a generated non-sensitive marker. It requires a selected
and deployed local model, so it is not runnable while local-model management is
disabled on the current 4 GB host. It restarts the
production dashboard without modifying its state, then imports a temporary
clone below `/run` before creating the memory and skill fixtures. Both backup
archives, cloned homes, dashboard, and local model are removed during cleanup;
a power cycle also clears the temporary clone. The backup contains Hermes state,
including built-in memory and local skills, but not checksum-pinned model
weights stored outside `HERMES_HOME`.

The restored clone declares the managed 64K minimum context required by Hermes.
Its temporary Granite server is capped at 8K, two CPU threads, 32 output
tokens, and an address-space limit. The verifier reads its generated marker
from restored built-in memory, resolves the named provider through Hermes, and
sends a minimal Chat Completions request to the resolved endpoint. The reviewed
local skill is asserted after both restart and restore. This proves the state
and provider-transport migration boundaries, not full-agent performance at 8K
or 64K. It avoids an unbounded inference request during a state-persistence
test.

## Deploy

The Hermes backup policy requires the external SSD and the `external-data`
group. Local-model files do not: they use the filesystem containing the
configured model directory, which is the root filesystem on PiServ today.

When mDNS is unavailable, export the current operator-supplied DHCP lease
before running the controller scripts or SSH examples below:

```sh
export PISERV_IP=<current-dhcp-lease>
```

Without `PISERV_IP`, the commands use `PiServ.local`.

```sh
findmnt /mnt/external-data
getent group external-data
```

Apply the dedicated playbook:

```sh
ansible-playbook ansible/playbooks/hermes-agent.yml
```

The full installation entry point imports this playbook after external storage
and the Home Assistant MQTT Agent.

The privileged installer runs in a transient systemd unit with the service
home masked. It manages the checkout and the private installer home
`/var/lib/hermes-agent-core`. The role binds that directory to the checkout.
The service can read the core launcher and its install stamp. It owns
`/var/lib/hermes-agent/tools` and the native package state under
`/var/lib/hermes-agent/installs`. A core upgrade synchronizes the service
store as `hermes-agent`. SSH delegation starts from the core interpreter
and activates the current user selection before importing MCP and invoking
the existing Gateway. No separate delegation profile is created.

Allow space for the core, service tools, browser, package downloads and a
second environment during a change. The Debian ARM64 fixture used roughly
1.7 GiB for the core home and 1.8 GiB for the initial service home with
Chromium and computer-use tooling. A second generation with Langfuse raised
the service home to about 2.1 GiB. Download caches and retained generations
can increase this figure. Check free disk space before updates and restores.

Dashboard validation accepts a successful SPA page or a login redirect when
authentication is enabled. It also requires an unauthenticated request to
`/api/config` to return HTTP 401. A failed upgrade leaves the runtime record
unpublished so the next run cannot treat the installation as verified. Inspect
the installation and restore a verified runtime before retrying if the role
reports an unverified package environment.

## Complete ChatGPT Login

Run the prepared operator helper:

```sh
scripts/hermes-chatgpt-login.sh
```

Open each displayed URL, enter its device code, and authorize the ChatGPT Pro
account. Codex CLI and Hermes each maintain their own ChatGPT device session;
the helper runs the Hermes flow only when its provider session is absent. It
then restarts the dashboard and prints the Codex, Hermes, and tool-policy
states.

The underlying first login command is:

```sh
ssh -t "admin@${PISERV_IP:-PiServ.local}" \
  'sudo -u hermes-agent -H env \
  CODEX_HOME=/var/lib/hermes-agent/codex \
  codex login --device-auth'
```

Hermes creates its own refresh session. Routine Codex CLI use does not rotate
the Hermes provider token.

## Open the Dashboard

The managed deployment binds to wildcard IPv4 only after verifying UFW's
source-scoped LAN rule and Tailscale ingress. Hermes native password
authentication is mandatory for this bind. On 2026-08-05, the login endpoint
was verified through both PiServ's LAN and Tailnet IPv4 addresses.

Retrieve the initially proposed password once over SSH, add it to the password
manager, then remove the root-only proposal file:

```sh
ssh admin@<piserv-host> \
  'sudo cat /root/hermes-agent-dashboard-bootstrap-password'
ssh admin@<piserv-host> \
  'sudo rm /root/hermes-agent-dashboard-bootstrap-password'
```

Follow [Desktop HTTPS](hermes-webui.md#desktop-https) for Tailscale and
LAN access. Keep both upstream ports on loopback. The LAN instance follows
primary service restarts, including dashboard credential rotation.

The username is a deployment variable. Hermes stores an scrypt hash and
session-signing secret in its private state. To rotate only the dashboard password,
run the dedicated playbook from the
repository root. It prompts privately when the controller environment variable
is unset.

```sh
ansible-playbook ansible/playbooks/hermes-dashboard-credential-rotation.yml \
  --limit piserv01
```

For unattended use, set `HERMES_DASHBOARD_PASSWORD` in the controller's
environment through your secret manager. Avoid putting the value in command
arguments, shell history or tracked variables. The private bootstrap copy is
stored on the host at the configured dashboard password path. The playbook
requires an existing verified installation and preserves the other policy
settings. It restarts the dashboard and refreshes the active Gateway when the
managed configuration changes. Update the Desktop client after rotation.
The playbook retains a root-only recovery journal until the dashboard passes
its runtime policy check and authenticates the new password and session identity.
A failed login or identity check restores the previous generation. After an
interrupted run, rerun the playbook to
restore the previous generation before rotating. If recovery fails, retain
the journal and repair the reported service or installation issue before retrying.
Run only one dashboard rotation or Agent deployment at a time.
If the controller disconnects, the transient lock service can remain active.
Check `systemctl list-units 'hermes-dashboard-rotation-*.service'` on the host.
After confirming no rotation or deployment is running, stop the listed service
with `systemctl stop <unit>` and rerun the rotation. Keep the private lock file;
the service locks its inode. If recovery reports intervening changes, reconcile
them manually before removing the journal.

The normal Agent role also supports
`hermes_agent_dashboard_rotate_basic_auth: true` for one run and generates a
random password on the Pi. Ordinary deployments preserve existing credentials.

Keep SSH tunneling available as the recovery path:

```sh
ssh -N -L 9119:127.0.0.1:9119 "admin@${PISERV_IP:-PiServ.local}"
```

Open `http://127.0.0.1:9119`.

If the chat tab reports `Chat unavailable: 1`, inspect the dashboard journal:

```sh
ssh admin@<piserv-host> \
  'sudo journalctl -u hermes-agent-dashboard.service -n 100 --no-pager'
```

The managed deployment builds the terminal UI under
`/usr/local/lib/hermes-agent-runtime/tui` and exposes it through
`HERMES_TUI_DIR`. A healthy chat launch must not emit `Installing TUI
dependencies` or `npm install failed`.

## Validate

Verify service, provider, tool policy, and both runtimes:

```sh
ssh "admin@${PISERV_IP:-PiServ.local}" '
  sudo systemctl --no-pager status hermes-agent-dashboard.service
  curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:9119/
  sudo -u hermes-agent -H env \
    HERMES_HOME=/var/lib/hermes-agent \
    CODEX_HOME=/var/lib/hermes-agent/codex \
    hermes auth status openai-codex
  sudo -u hermes-agent -H env \
    HERMES_HOME=/var/lib/hermes-agent \
    hermes tools list --platform cli
  sudo -u hermes-agent -H env \
    CODEX_HOME=/var/lib/hermes-agent/codex \
    codex login status
'
```

Expected results after login:

- Dashboard service is active; anonymous HTTP requests redirect to login, and
  a valid password login returns `200`.
- Hermes and Codex report authenticated ChatGPT sessions.
- Only `memory`, `skills`, and `terminal` are enabled.
- `file`, `browser`, `code_execution`, `homeassistant`, and all other bundled
  toolsets remain disabled.

Complete the first inference test in the dashboard. Do not enable additional
tools as part of the login test.

### 0.5.0 deployment validation

On 2026-08-11, `ansible-playbook ansible/playbooks/hermes-agent.yml` converged
on PiServ with `changed=0`, `failed=0`. The live catalog included the new `bfl`
toolset and an appended MCP-server section; the deployment explicitly disabled
`bfl`, removed toolsets absent from the pinned Hermes catalog, and kept exact
built-in catalog validation.

Direct checks confirmed the dashboard and backup timer active and enabled, the
policy and authoritative configuration mounted read-only, anonymous dashboard
access redirected to login, UFW limited port `9119` to the trusted LAN, and
`hass-cli info` authenticated as `hermes-agent`. No follow-up action remains.

## Backup and Restore

The full PiServ installation defers backup reconciliation until after WebUI
installation. It then registers the WebUI password and environment together
when WebUI is desired present. Existing backup units and timers remain
unchanged during the first phase. On a fresh host no timer is enabled until
the complete inventory passes validation. Explicit connector files are validated before
Agent changes. If the service account does not yet exist, artifact access is
checked against the configured groups' mode bits and checked again as the
actual account before registration.

Register custom external files in the ignored `ansible/vars/hermes-agent.yml`
before relying on a backup. Set `piserv_hermes_agent_backup_external_files` to the
exact root-owned private credential files and
`piserv_hermes_agent_backup_external_artifact_files` to the exact external
artifact files readable by the Hermes backup identity. Both lists default to
empty. Review the role's path, ownership, access and file-count requirements
before applying them.

Standalone Agent runs use the same WebUI inventory and require the credentials
to exist already. Install WebUI first or use the full installation entry point.
The finalization playbook can reconcile the inventory without rerunning the
Agent role after a completed WebUI installation.

After installing WebUI or changing the explicit inventory, run the finalizer
and inspect its result before relying on the next scheduled archive.

```sh
ansible-playbook ansible/playbooks/hermes-agent-backup.yml --limit piserv
```

The finalizer requires an installed, verified Agent runtime. In check mode it
defers validation of credentials that the preceding WebUI installation would
create. Missing custom files and unsafe existing files still fail validation.

Register credential files for every manually configured external connector. Register
external artifacts required by skills, plugins or jobs, or maintain a verified
separate recovery source. The user-owned `config.yaml`, manual MCP settings and
skills in the Hermes home remain user-managed and are included in the home
archive under the role's documented exclusions. External files are not included
just because the user configuration refers to them.

Restore into an isolated directory and inspect the external-file and artifact
inventories before an administrator restores those files to their original
paths. Reinstall runtime components separately where required. Preserve the
WebUI password and environment as a matching pair.

The local registration fixture verifies empty defaults and explicit file lists.
An optional disposable-container fixture verifies backup and isolated restore
of four synthetic external files with both supported private ownership modes.

```sh
python3 -B ansible/tests/test-hermes-backup-registration.py
docker run --rm --network none \
  --mount "type=bind,src=$PWD,dst=/project,readonly" --workdir /project \
  --env PISERV_BACKUP_REGISTRATION_FIXTURE=1 --entrypoint /usr/bin/python3 \
  geerlingguy/docker-debian13-ansible:latest \
  -B /project/ansible/tests/test-hermes-backup-external-registration.py -v
```

Run an on-demand full backup:

```sh
ssh "admin@${PISERV_IP:-PiServ.local}" \
  'sudo systemctl start hermes-agent-backup.service'
```

Inspect the timer and archives:

```sh
ssh "admin@${PISERV_IP:-PiServ.local}" '
  sudo systemctl list-timers hermes-agent-backup.timer --no-pager
  sudo find /mnt/external-data/backups/hermes-agent \
    -maxdepth 1 -type f -name "hermes-backup-*.zip" -printf "%f %s bytes\n"
'
```

On 2026-12-31, the scheduled service published an archive and reported
`Result=success`. An isolated, network-disabled Linux container restored that
archive using the release helper. The restored `config.yaml` and `state.db`
matched their archived SHA-256 digests, and SQLite `integrity_check` returned
`ok`. The private test copy was removed. This verifies archive extraction, not
an exact-path package-manager replay or a production recovery.

On 2027-01-01, the finalizer above with `--check` predicted one helper
replacement. Applying it changed only that helper. Repeating the same command
reported `changed=0` and `failed=0`. Running
`sudo systemctl start hermes-agent-backup.service` published a new archive
and left the timer active. A network-isolated systemd unit mounted an empty
private directory at the original home inside its own mount namespace.
The installed helper restored the digest-verified copy with 33,038 entries.
Its `check-recovery` command accepted the home, checkout and revision.
Configuration, database and recovery metadata matched the manifest, and
SQLite integrity passed. The live home and Gateway PID stayed unchanged.
The private copy was removed. Rebuild the recorded package environment and
test startup on an isolated replacement before retiring rollback data.

Archives include credentials and therefore remain owned by `hermes-agent` in a
`0700` directory, with files set to `0600`. The timer retains managed archives
for 30 days. Existing upstream-format archives are left untouched.

The archive writer runs without capabilities as the Hermes identity. A separate
systemd oneshot stages root-owned installer records at the home and profile
roots, including the corrupt spawn ledger, plugin installation metadata, JSON
update receipts and the mobile-push preview key and lock. It also stages the
registered external private files. Its filesystem namespace exposes the Hermes
home and registered external parent directories read-only, the system runtime
and a private runtime directory. The directory is removed when the backup no
longer needs it. Source permissions and private keys remain unchanged.
Unexpected unreadable files fail the backup.

The writer verifies every payload against its SHA-256 inventory before atomic
publication. Failed runs remove their partial archive and leave prior archives
and retention untouched. SQLite databases are copied through the online backup
API in one read transaction per database and checked for integrity. This keeps
a consistent view of committed WAL data across batches on a read-only mount.
Hermes downloader coordination locks under `cache/partials/.locks` are excluded
and recreated by Hermes. Other downloader cache files remain in the archive.

External credential staging holds shared locks on their parent directories.
The WebUI credential publisher holds an exclusive lock on its directory across
both file publications. A busy publisher fails the backup before publication;
retry after it completes. Other credential publishers must use the same
directory-lock convention to obtain a consistent multi-file snapshot.

The writer locks native package publication in upstream order
(`.install.lock` then `locks/install.lock`) until archive verification.
A busy store or unfinished publication fails the backup before publication
or pruning. Retry after the package operation completes. The archive keeps
the selected workspace, frozen lock, facts, opt-outs, bootstrap receipts,
user plugin files and the native `tools` store. It excludes generated
environments, nested backups, database sidecars, Unix sockets and standard
`cache/uv`, `cache/pnpm` and `.cache/uv` directories. Other cache data,
including `cache/scratch` and `cache/plugin-selection.json`, remains in scope.
Explicit uv or XDG cache overrides may use other paths that remain in scope. After an
isolated restore, the next uvx launch recreates its cache from the configured
package source. This requires network access for uncached packages. Pin package
versions and retain access to the package source.

Use the role's restore helper for new archives. It restores recorded ownership,
permissions, timestamps and symlinks into an existing empty private directory.
Keep that directory inside a root-only parent during verification. For example,
on PiServ with a selected archive path in `archive`:

```sh
parent=$(sudo mktemp -d /var/lib/hermes-restore-XXXXXX)
sudo install -d -m 0700 "$parent/home"
sudo chmod =700 "$parent/home"
sudo /usr/bin/python3 -I /usr/local/lib/hermes-agent/.hermes-agent-backup.py \
  restore "$archive" "$parent/home"
sudo stat -c '%n %a %u:%g' "$parent/home/config.yaml"
sudo cat "$parent/home/.hermes-pm-recovery.json"
```

Inspect `journalctl -u hermes-agent-backup.service` and the staging unit
when a run fails. Check the service result and a restored record's content and
metadata before treating a new archive as usable. Legacy ZIP files retain
their original upstream restore procedure.

Keep the extracted home offline. For a test extraction only, remove its
temporary parent after checking its contents. For a full recovery use an
approved maintenance window and a separate, verified rollback copy.

1. Prepare the replacement host with the same service UID/GID, the original
   checkout path and revision, Debian PyYAML and the external credentials,
   policy and artifacts listed in the archive. Keep the core installer state
   separate. Set `hermes_agent_repo_version` to the archived commit,
   `hermes_agent_version` to its release and `hermes_agent_installer_checksum`
   to the verified matching installer digest for this recovery run. Install
   the pristine checkout before promoting the restored home.
2. Stop all Hermes consumers and timers. Keep the previous home intact in
   private storage. Promote the verified home to its original location,
   retaining `.hermes-pm-recovery.json` and all recorded permissions.
3. Run the Agent playbook with the matching release inputs. The recovery
   check validates the recorded paths and dependency inputs before native
   replay. Hermes checks absolute generation and lock paths under its
   checkout-specific install key. PiServ additionally requires a matching
   revision and unchanged package inputs. Extraction elsewhere is safe.
   Relocating a frozen environment is outside this procedure.
4. The service identity runs `pm repair`, which may download packages.
   The role verifies the regenerated selection and removes the recovery
   marker. On a mismatch, keep the archive, correct the paths or pinned
   revision and retry from an unchanged extraction.
5. Apply the dependent service playbooks, verify the plugin catalog, session
   history and scheduled jobs, then perform a delegated read. Repeat the
   Agent playbook and check for zero unexpected changes before releasing the
   rollback copy.

### Optional native PM restore fixture

From the repository root, set `HERMES_CLI` to a working Hermes executable and
`HERMES_PM_TOOLS` to its populated PM tools directory containing `facts.json`,
Python and uv. Run the fixture with a local Python 3 interpreter.

```sh
python3 -B ansible/tests/test-hermes-native-pm.py \
  --hermes "$HERMES_CLI" --pm-tools "$HERMES_PM_TOOLS" \
  --backup-helper ansible/roles/hermes_agent/files/backup-state.py
```

The fixture copies the selected tools into a temporary home, shadows `uvx` on
PATH, and probes a synthetic MCP before and after backup and restore. It checks
credential bytes and permissions and rebuilds the excluded cache offline.
The local wheel lives outside the backed-up home and remains available during
the simulated restore. The fixture removes its temporary files on exit. It
does not test a clean PM download, external package availability or systemd.

### PiServ validation on 2026-12-28

`sudo systemctl start hermes-agent-backup.service` completed with status 0 as
`hermes-agent` with an empty capability bounding set. The new archive
`hermes-backup-20261228T192352350447Z.zip` contained 2,920 entries. An isolated
restore verified the content, ownership and permissions of all 27 private
records, the configuration and three SSH private keys. SQLite integrity checks
passed. The 33 existing archives were preserved.

The timer remained enabled and active, and the staging directory was removed
after the run. The next check is the scheduled service result and archive
validation after the next timer activation.

### User state and historical copies

Run the disposable round-trip regression from the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
  -s ansible/roles/hermes_agent/tests -p test_backup_state.py
```

It covers manual MCP configuration, credentials, memory, skills, plugins,
jobs and a profile's committed SQLite history. A passing fixture does not
prove that a live archive contains external resources or a working runtime.
For live recovery, select a verified archive and use the isolated restore
procedure above. Keep restored jobs and messaging inactive. Verify the
registered external files, runtime revision and dependency fingerprint
before starting any restored service.

A scheduled home archive omits the installed runtime and host units. Keep a
matching runtime recovery copy and verify it before relying on an archive for a
complete host recovery.

When reviewing historical copies, compare message fingerprints from consistent
SQLite snapshots that include committed WAL data. Matching session IDs alone
is insufficient. Compare configuration, skills and cron files separately by
relative path and content. Preserve missing files and distinct historical
versions in a private recovery copy before deduplicating identical content.
Keep recovered cron jobs inactive during review and record the source snapshot
for each retained version. Defer cleanup until the recovery copy is verified.

## Recovery

Inspect service logs:

```sh
ssh "admin@${PISERV_IP:-PiServ.local}" \
  'sudo journalctl -u hermes-agent-dashboard.service -n 100 --no-pager'
```

Reapply configuration without changing credentials:

```sh
ansible-playbook ansible/playbooks/hermes-agent.yml
```

The role does not manage `auth.json`, `.env` secrets, memory, skills, sessions,
or backup contents. Reapplication preserves those runtime-owned files.
