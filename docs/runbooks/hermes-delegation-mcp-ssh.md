# Hermes Delegation MCP over Restricted SSH

## Purpose

Expose one direct `delegate_task(prompt)` MCP tool that runs a bounded Hermes
agent turn on PiServ. This endpoint is separate from `hermes-piserv`, which is
the upstream messaging-conversation bridge and does not execute agent turns.

## Access Model

```text
MCP client on the Mac
  | SSH public-key authentication
  v
codex-hermes-delegate on PiServ
  | forced command, no PTY or forwarding
  v
root-owned wrapper and one-command sudoers rule
  | transient systemd sandbox as hermes-agent (no HASS token)
  v
hermes-agent: delegation MCP adapter
  | isolated HERMES_HOME and root-managed policy
  v
dedicated sessions-only gateway
  | role-selected Python, argv, no shell
  v
hermes_cli.main chat --query PROMPT --quiet --source tool
  | private per-session Unix socket
  v
root-supervised Home Assistant MCP broker
  | separate bounded systemd service reads the private token file
  v
configured Home Assistant `/api/mcp` target
```

Delegated turns use `/var/lib/hermes-agent/profiles/delegation` for their
gateway lock, state database, sessions, memory, skills, logs, plugins, and
inference audit. The service mounts a private view of the agent home. It exposes
the delegation profile for writes, the required runtime and workspace policy
for reads, and no global OAuth store. It has private process and network
namespaces. Shell commands run inside this boundary without direct LAN or
internet access. The ordinary Hermes gateway continues to use
`/var/lib/hermes-agent` and is never attached to or stopped by delegation. The
adapter does not filter Home
Assistant tools or add confirmations. Home Assistant's exposed entities and
credentials remain the accepted read/write capability boundary. Acceptance
tests use reads only unless an operator explicitly authorizes a write.

Only delegated CLI turns receive the explicit native Hermes toolsets
`delegation`, `file`, `memory`, `session_search`, `skills`, `terminal`, and
`todo`. The outer server still exposes only `delegate_task`; stateful tools run
inside the real Hermes agent loop and are not emulated as stateless MCP
callbacks. The dashboard and `hermes-piserv` conversations bridge retain their
separate managed policies. The delegated turn also receives the explicitly
configured `home-assistant-assist` MCP toolset.

The wrapper sets `HERMES_MANAGED_DIR` to the root-controlled
`/usr/local/lib/hermes-agent/delegation`. Ansible derives its `config.yaml`
from the authenticated managed config, writes a credential-free marker
to replace the old managed `.env`, removes the seven required native toolsets from
the global deny-list, disables memory and skill write staging, and omits
dashboard credentials. The named profile's local `config.yaml` contains only
Hermes's native `gateway.standalone: true` setting, while `profile.yaml` marks
the infrastructure-only profile invisible to the integrated WebUI picker;
Hermes CLI inventory still lists the profile. Both files are exact,
authenticated service-owned controls: Ansible creates only absent files and
refuses unknown content. An existing service-owned shared `profiles/` parent
keeps its non-writable mode; delegation-owned directories remain `0700`. The
adapter refuses local `.env` files and unknown `auth.json` content. Under the
turn lock it discards only the private, single-link cache for the expired
loopback relay, identified by its dummy-key fingerprint, local address,
provider and metadata schema. The managed provenance plugin is
rendered from the same role templates into the delegation profile. The
configuration replaces the Home Assistant MCP server with an unprivileged
socket client and explicitly forwards its per-turn socket variable. The broker
client, privileged supervisor, privileged broker, and root-side syntax checks use
`/usr/bin/python3 -I -B`. The adapter uses the role-selected Hermes dependency
environment through `python -B -m hermes_cli.main` only inside the transient
service after systemd applies the `hermes-agent` identity. This avoids generic
launcher discovery in the isolated profile and never lets root execute through
a service-replaceable runtime path.

The root SSH wrapper starts an endpoint-local supervisor. The
adapter requests a separate provider service for every turn. A loopback
relay inside the sandbox uses a dummy key and a private Unix socket. Only the
external service reads the OpenAI key from the ordinary agent's private
`.env`. It accepts bounded GPT-6 Luna requests for the fixed OpenAI API
destination. Request headers are rebuilt, redirects are rejected and errors
are sanitized. Responses requests always disable storage. All workers share
one per-turn request budget (`piserv_hermes_delegation_mcp_max_turns`),
including direct socket calls by the same service identity. Delegation has
no OAuth fallback. An authorized caller can still consume paid inference and
use the exposed Home Assistant tools. Disabling Home Assistant leaves the
provider broker, supervisor and delegated shell available.

When Home Assistant is enabled the supervisor also starts a fresh Home
Assistant broker through the same authenticated control socket.
The broker validates the socket directory and forwards
bounded JSON-RPC frames only to the configured target. It opens the canonical
systemd credential without following links, validates its owner and mode, and
parses bounded plain `NAME=value` assignments as data. URL and header
`${NAME}` references resolve only from this file. Values must be unquoted
ASCII without control characters or backslashes. Duplicate names are rejected.
`LoadCredential` copies the service-owned source into the transient unit's
private read-only credential directory. The generated broker is root-only.
The broker reserves transport headers and accepts the configured HTTP(S)
endpoint path and query, including reverse-proxy prefixes. Requests cannot
change the configured destination. It rejects missing references and unsafe
header values.
Its systemd unit has a runtime limit and control-group cleanup. The supervisor
confirms the broker has stopped before acknowledging turn cleanup. The wrapper
stops the adapter and supervisor on exit. The broker exits when its client
disconnects, including during a blocked upstream request. A subsequent turn
receives a new broker.
If the Home Assistant broker fails before its socket becomes ready and its
cleanup is confirmed, the turn continues without Home Assistant toolsets and
reports their unavailability. Provider startup and unconfirmed cleanup failures
still abort the turn. A remote Home Assistant outage after local socket readiness
returns a broker error when a tool is called. It does not trigger this startup
fallback. Invalid or missing runtime credentials can also cause the startup
fallback. Correct the credential or connector configuration before retrying.
One cross-process lock serializes all turns that use the delegation home. Each
turn also runs under a Linux subreaper that stops and reaps the dedicated
gateway and any other descendants that create new sessions. If cleanup cannot
be confirmed, the adapter exits and systemd stops its control group.
The stdio transport answers the unsupported `server/discover` probe with
JSON-RPC `-32601`, allowing current Codex clients to fall back to
`initialize`. The supported Hermes runtime's native `MCPServer` transport
provides this response and is validated before adapter publication.
Hermes runs with `--yolo` because this
non-interactive endpoint has no approval callback. This policy exists only
inside the transient delegation service; the dashboard and conversations MCP
remain unchanged.

The Home Assistant broker uses only a private Unix socket. The SSH account is password-locked and
cannot obtain a shell, PTY, forwarding, arbitrary remote command, or general
sudo access. Its wrapper reuses the hardened conversations-MCP transient
systemd sandbox, including `ProtectSystem=strict`, `NoNewPrivileges`, private
temporary storage, a root-managed policy scope, a read-only workspace policy bind, and an
`InaccessiblePaths` bind over the managed Home Assistant token file.
`ProtectSystem=strict` limits terminal and file writes to the explicitly
writable Hermes home even though recoverable Hermes approval prompts are
disabled for delegated turns.

## External credential masks

When delegation is enabled, declare
`piserv_hermes_delegation_mcp_credential_paths` in the ignored
`ansible/vars/hermes-agent.yml` file. List the absolute credential files or
directories to hide from delegated processes, for example

```yaml
piserv_hermes_delegation_mcp_credential_paths:
  - /etc/example-service
```

Carry forward all existing masks before upgrading. An explicit `[]` permits
an installation with no external masks. The same list applies to the SSH
wrapper and catalog discovery. Paths must contain only letters, digits,
slashes, dots, underscores or hyphens, with no traversal components.
Review the local list in check mode before deployment.

## Deploy

The tracked defaults enable both MCP SSH endpoints. An ignored local variables
file may override them:

```yaml
piserv_hermes_mcp_ssh_manage: true
piserv_hermes_delegation_mcp_ssh_manage: true
piserv_hermes_delegation_mcp_ssh_copy_admin_authorized_keys: true
```

Apply the Hermes playbook after local validation:

```sh
ansible-playbook ansible/playbooks/hermes-agent.yml
```

Automatic key mode copies the same plain `admin` public keys into a separate
forced-command `authorized_keys` file. Set the delegation copy flag to `false`
only for an operator-managed key lifecycle. Select that mode before the first
deployment: the lifecycle provenance refuses a later automatic/manual change
until the existing endpoint is deliberately removed.

## Add a Manual Key

After the first successful manual-mode deployment, use a known administrator
connection to install a local public key. The procedure authenticates this
endpoint's dedicated lifecycle record before it modifies the recovered
`authorized_keys` path, preserves existing plain keys, and is idempotent for
the supplied key. Replace the key path if the Mac uses another key type.

```sh
ssh-keygen -lf ~/.ssh/id_ed25519.pub

cat ~/.ssh/id_ed25519.pub | \
  ssh "admin@${PISERV_IP:-PiServ.local}" \
  'sudo -n /bin/sh -ceu '\''
    state=/usr/local/libexec/hermes-agent/.codex-hermes-delegation-mcp-state.json
    test -f "$state" && test ! -L "$state"
    test "$(/usr/bin/stat -c "%U:%G:%a" -- "$state")" = "root:root:600"
    read_manual_lifecycle() {
      test -f "$state" && test ! -L "$state"
      test "$(/usr/bin/stat -c "%U:%G:%a" -- "$state")" = "root:root:600"
      /usr/bin/python3 - "$state" <<'\''PY'\''
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    state = json.load(source)
if state.get("schema") != "piserv-hermes-mcp-ssh-state-v1":
    raise SystemExit("unexpected lifecycle schema")
user = state.get("mcp_ssh_user")
group = state.get("mcp_ssh_group")
home = state.get("mcp_ssh_home")
keys = state.get("authorized_keys_path")
key_provenance = state.get("key_provenance")
if state.get("phase") != "active":
    raise SystemExit("Hermes delegation MCP SSH lifecycle is not active")
if not all(isinstance(value, str) for value in (user, group, home, keys, key_provenance)):
    raise SystemExit("lifecycle identity is incomplete")
if key_provenance != "manual-operator-managed":
    raise SystemExit("manual keys require manual-operator-managed lifecycle provenance")
if not re.fullmatch(r"[a-z_][a-z0-9_-]*", user):
    raise SystemExit("unexpected lifecycle user")
if not re.fullmatch(r"[a-z_][a-z0-9_-]*", group):
    raise SystemExit("unexpected lifecycle group")
if not re.fullmatch(r"/var/lib/[a-z0-9_-]+", home):
    raise SystemExit("unexpected lifecycle home")
if keys != f"{home}/.ssh/authorized_keys":
    raise SystemExit("unexpected lifecycle authorized_keys path")
print("|".join((user, group, home, keys)))
PY
    }
    lifecycle_values=$(read_manual_lifecycle)
    IFS="|" read -r user group home keys <<EOF
$lifecycle_values
EOF
    test -n "$user" && test -n "$group" && test -n "$home" && test -n "$keys"

    publication=$(/usr/bin/sudo -n -u "$user" /bin/sh -ceu '\''
      user=$1
      group=$2
      home=$3
      keys=$4
    test -f "$keys" && test ! -L "$keys"
    test "$(/usr/bin/stat -c "%U:%G:%a" -- "$keys")" = "$user:$group:600"

    IFS= read -r key
    test -n "$key"
    case "$key" in
      ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-nistp256\ *|ecdsa-sha2-nistp384\ *|ecdsa-sha2-nistp521\ *|sk-ssh-ed25519@openssh.com\ *|sk-ecdsa-sha2-nistp256@openssh.com\ *) ;;
      *) exit 1 ;;
    esac
    if IFS= read -r extra; then exit 1; fi

    if /usr/bin/grep -Fqx -- "$key" "$keys"; then
      printf "%s\n" unchanged
    else
      key_directory=${keys%/*}
      test -d "$key_directory" && test ! -L "$key_directory"
      test "$(/usr/bin/stat -c "%U:%G:%a" -- "$key_directory")" = "$user:$group:700"
      umask 077
      staged=$(mktemp "${keys}.XXXXXX")
      /usr/bin/awk "1" "$keys" >"$staged"
      printf "%s\n" "$key" >>"$staged"
      chmod 0600 "$staged"
      printf "%s\n" "$staged"
    fi
    '\'' sh "$user" "$group" "$home" "$keys")
    if test "$publication" != unchanged; then
      key_directory=${keys%/*}
      staged=$publication
      test "${staged%/*}" = "$key_directory"
      test -f "$staged" && test ! -L "$staged"
      test "$(/usr/bin/stat -c "%U:%G:%a" -- "$staged")" = "$user:$group:600"
      cleanup_staged() { rm -f -- "$staged"; }
      trap cleanup_staged EXIT

      reauthenticated_lifecycle_values=$(read_manual_lifecycle)
      test "$reauthenticated_lifecycle_values" = "$lifecycle_values"
      mv -- "$staged" "$keys"
      trap - EXIT
    fi
  '\''
```

To rotate a key, add and validate the replacement with this command first.
Then remove the old key through an administrator session only after confirming
the replacement opens the restricted `piserv-hermes-delegate` MCP transport.
Reapply the playbook after any manual key change; it preserves the managed
manual-key file contents.

## Configure SSH

Add a distinct host alias; do not reuse `piserv-hermes-mcp` because its remote
user is permanently bound to the `hermes mcp-serve` plugin command:

```sshconfig
Host piserv-hermes-delegate
  HostName PiServ.local
  User codex-hermes-delegate
  IdentityFile ~/.ssh/id_ed25519
  IdentitiesOnly yes
  BatchMode yes
  RequestTTY no
```

If mDNS is unavailable, use the current operator-supplied DHCP address as
`HostName`. Do not guess a previous address.

## Configure Codex

Register a separately named stdio MCP server:

```sh
codex mcp add hermes-delegate-piserv -- \
  ssh -T piserv-hermes-delegate
codex mcp get hermes-delegate-piserv --json
```

The existing registration remains unchanged:

```text
hermes-piserv          -> messaging and conversation bridge
hermes-delegate-piserv -> delegate_task(prompt) agent turn
```

## Configure Other MCP Clients

Claude Desktop, McpOne, and other stdio MCP clients use the same process:

```json
{
  "mcpServers": {
    "hermes-delegate-piserv": {
      "command": "ssh",
      "args": ["-T", "piserv-hermes-delegate"]
    }
  }
}
```

Do not configure an MCP URL or bearer token. SSH key authentication is the
transport credential.

## Validate

Confirm the local SSH resolution:

```sh
ssh -G piserv-hermes-delegate | \
  rg '^(hostname|user|identityfile|batchmode|requesttty) '
```

Confirm the server-side privilege is exactly one no-argument wrapper:

```sh
ssh admin@PiServ.local \
  'sudo -n sudo -l -U codex-hermes-delegate'
```

Exercise MCP initialization, exact tool discovery, and a harmless real Home
Assistant read:

```sh
scripts/test-hermes-delegation-mcp.py \
  --prompt 'Use Home Assistant to report the current state of one exposed entity. Do not change anything.' \
  -- ssh -T piserv-hermes-delegate
```

Then start a new Codex task and invoke
`hermes-delegate-piserv.delegate_task` with an equivalent read-only prompt.
This proves Codex client discovery and the complete Hermes-to-Home-Assistant
path, not only raw SSH transport.

The playbook also runs an isolated `hermes tools list --platform cli` command
inside the delegation sandbox. It must report exactly the approved native
toolsets and the configured `home-assistant-assist` integration. Treat a
successful playbook without that catalog assertion as a failed delegation
deployment.

## Operator Acceptance Matrix

Run this matrix after a delegation policy, Hermes version, or Home Assistant
endpoint change. Choose an approved, reversible entity in ignored local
variables; do not use an entity with uncertain restoration. The state-changing
row requires explicit operator authorization before it runs.

| Check | Procedure | Required evidence |
| --- | --- | --- |
| Ordinary gateway coexistence | Record the ordinary gateway identity, run two delegated reads, and inspect both state stores. | The ordinary gateway remains healthy and unchanged; delegated `source=tool` sessions and provenance records exist only under `/var/lib/hermes-agent/profiles/delegation`; every per-turn broker and delegation gateway exits. |
| Exact target state | Read the approved target and sibling directly through Home Assistant, delegate the authorized reversible target transition, then read both again and restore the target. | Target reaches only the requested state; the sibling is unchanged; restoration succeeds. |
| Configured target forwarding | Run the playbook catalog assertion and the raw MCP harness against `piserv-hermes-delegate`. | The catalog lists only `home-assistant-assist`; the delegation response identifies the approved target from the configured Home Assistant endpoint. |
| Source-scoped tool call | Prompt `delegate_task` to use only `home-assistant-assist` for the approved read or authorized transition. Confirm the broker's fixed-target request in the Home Assistant MCP audit/log and retain the redacted method and entity identifier. | One broker-mediated request reaches the configured `/api/mcp` target; no terminal or unrelated MCP source is accepted as proof. |
| Sibling-entity negative | Include a distinct sibling in the before/after direct reads while requesting an action only for the approved target. | The sibling state is byte-for-byte unchanged. |
| Unreachable-dependency negative | In the isolated broker regression fixture, use an unreachable configured endpoint and submit one bounded frame. | The broker returns a bounded MCP error, sends no fallback request, and the delegation configuration remains unchanged. |

Do not substitute successful tool discovery or a generic agent response for any
matrix row. Record the command, observed result, and any follow-up in this
runbook after each live acceptance.

## Recorded Acceptance

On 2026-12-29, `ansible-playbook ansible/playbooks/hermes-agent.yml` deployed
the separate provider service. The first read revealed that Hermes caches
its dummy-key fingerprint between turns. After applying the cache handling
under the turn lock, `scripts/test-hermes-delegation-mcp.py` confirmed
`id -un` returned `hermes-agent` and the Home Assistant tool returned
`Lampadina Salotto` on with brightness value 38. Direct state matched. The
ordinary Gateway PID stayed unchanged, the tool sessions appeared only in
the delegation profile, and the per-turn units stopped. Repeat both reads
after provider or Hermes updates. No state-changing action was requested.

On 2026-08-14, `ansible-playbook ansible/playbooks/hermes-agent.yml` completed
with `failed=0`. The raw MCP harness completed a read-only Home Assistant
request through `delegate_task`, reporting `Lampadina Salotto: on, brightness
38% (Salotto)`; no Home Assistant write was issued.

On 2026-08-15 Europe/Rome (2026-08-14 UTC), the updated Codex client invoked
`hermes-delegate-piserv.delegate_task` through the registered SSH stdio server.
Hermes reported one exposed Home Assistant media-player entity as `off`; no
changes were made. This completed client discovery and the harmless end-to-end
read acceptance for the original delegation deployment. The hardened broker
deployment requires the matrix above before it can claim an equivalent live
acceptance.

On 2026-08-15, the targeted hardened deployment completed with `failed=0`.
The sandboxed catalog listed exactly `delegation`, `file`, `memory`,
`session_search`, `skills`, `terminal`, and `todo`, plus only
`home-assistant-assist`. A `tools/list` request sent through the earlier
`hermes-agent` broker sudo rule reached the configured Home Assistant MCP target
and returned its tool catalog; no entity state or other Home Assistant data was
changed. The state-changing matrix row remains pending explicit operator
authorization.

## Revoke and Roll Back

Remove the local client registration without changing PiServ:

```sh
codex mcp remove hermes-delegate-piserv
```

To revoke server access immediately, empty the dedicated
`/var/lib/codex-hermes-delegate/.ssh/authorized_keys` file through an
administrator session. The steady-state playbook does not delete an active
access path.

For permanent removal, the [teardown script](../../scripts/teardown-hermes-delegation-mcp.py)
supports the tracked default identity and paths with Home Assistant enabled.
It refuses unknown identities, unexpected artifact metadata or markers, unsafe
SSH configuration context, active sessions, and active broker units. Run it on PiServ as root through an administrator
session. The default invocation authenticates without deleting anything.

```sh
ssh "admin@${PISERV_IP:-PiServ.local}"   'sudo -n python3 -' < scripts/teardown-hermes-delegation-mcp.py
```

After reviewing the preflight, explicitly execute the removal with
`sudo -n python3 - --execute` in the same SSH command. The script installs
and verifies a temporary SSH deny policy before removing the account, keys,
sudo rules, wrapper, adapter, root-managed configuration and broker files. It
compares the conversation endpoint's effective SSH policy before and after the
drain and removal. The persistent delegation state at
`/var/lib/hermes-agent/profiles/delegation` is retained intentionally for an explicit
backup or disposal decision. On failure it
leaves the deny policy and lifecycle record for administrator inspection.
Remove the local Codex registration and set
`piserv_hermes_delegation_mcp_ssh_manage: false` after successful removal.
Custom paths require a separately reviewed teardown. The conversations bridge
has its own lifecycle and must remain untouched.
