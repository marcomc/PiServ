# 0021: Hermes Agent Delegation over SSH Stdio MCP

## Status

Accepted on 2026-08-13.

## Context

PiServ runs the role-selected Hermes Agent runtime, currently `1.1.1`. MCP
clients need one direct tool that submits a task to this persistent agent
identity and returns its result.

The installed upstream provides three adjacent surfaces:

| Surface | Capability | Fit |
| --- | --- | --- |
| `hermes mcp-serve` | Messaging conversations, events, delivery, and approvals | No agent turn |
| `hermes acp` | Full agent session over ACP stdio | MCP clients cannot consume ACP |
| Hermes API server | Full agent turn over an OpenAI-compatible HTTP API | Requires a network listener or another protocol bridge |

The established non-interactive agent entry point is `hermes chat --query
PROMPT --quiet --source tool`. In Hermes `1.1.1`, every such turn executes
through a gateway. Reusing the ordinary gateway would also reuse its profile,
tool catalog, mounts, and lifecycle, so process isolation alone is
insufficient.

## Decision

Install a root-owned Python stdio MCP adapter with one tool:

```text
delegate_task(prompt)
```

The adapter uses the role-resolved runtime interpreter as `hermes-agent` and
executes `python -B -m hermes_cli.main chat --query`. It never uses the generic
Hermes launcher, whose package-manager discovery depends on the active profile.
The subprocess receives an explicit CLI-only toolset override containing
`delegation`, `file`, `memory`, `session_search`, `skills`, `terminal`, `todo`,
and every explicitly configured MCP integration, currently
`home-assistant-assist`. These are native tools in the real Hermes agent loop:
they are not represented as stateless callback tools on the outer MCP adapter.

Delegated turns use the persistent, private named-profile home at
`/var/lib/hermes-agent/profiles/delegation`. This gives them a separate gateway
lock, `state.db`, sessions, memory, skills, logs, and provenance audit while
retaining Hermes's supported read-through to the root `auth.json`. OAuth
fallback routes therefore share one rotating credential authority without
copying tokens into the delegation profile. The adapter removes any inherited
gateway URL, and a cross-process file lock permits only one turn to own this
home. The ordinary gateway is neither attached to nor stopped. The turn
subreaper synchronously stops the delegation gateway and all other descendants
before returning.

The named profile carries only two authenticated, service-owned control files:
`config.yaml` selects Hermes's native `gateway.standalone: true` mode, and
`profile.yaml` sets `visible: false`. The standalone setting excludes delegation
from the ordinary host gateway while preserving the endpoint-local broker
environment. The visibility metadata keeps the infrastructure-only profile out
of the integrated WebUI picker; Hermes CLI profile inventory still reports it.
Ansible creates these files only when absent and refuses any nonmatching
existing content. It preserves an existing service-owned, non-writable shared
`profiles/` parent while keeping every delegation-owned directory at `0700`.

Configuration and provider credentials come from the upstream
`HERMES_MANAGED_DIR` interface at the root-controlled
`/usr/local/lib/hermes-agent/delegation`. The writable profile must not contain
a local `.env` or `auth.json`; the adapter refuses the turn if either exists.
Its local `config.yaml` must match the standalone control above exactly. This
prevents profile-local policy or credential shadowing. The
managed environment carries only the provider credential required by the role.
The managed provenance plugin is rendered from the role's single template
source into the delegation profile, so delegated inference retains the release
audit contract.

Hermes applies `agent.disabled_toolsets` after `--toolsets`, so the command-line
override alone cannot enable the required stateful tools. Ansible therefore
derives a delegation-only config from the authenticated managed config, removes
only the required native toolsets from its global deny-list, disables the
memory and skill write-approval staging gates, and omits dashboard credentials.
It replaces the Home Assistant MCP configuration with a fixed socket stdio
client and explicitly forwards only the per-turn broker socket through the MCP
child's safe environment. The delegation service receives no Home Assistant token
environment and an `InaccessiblePaths` bind hides the private token file. The
broker runs in a separate root-supervised transient service, reads the token
from a private systemd credential copied from the fixed source, and forwards
bounded JSON-RPC only to the configured `/api/mcp` target. The service-owned
source is handled as opaque data and is never loaded as root process
configuration.
Root-side broker, supervisor, and source-validation commands use the trusted
system Python. The role-selected Hermes environment is invoked only by a
transient service after it assumes the `hermes-agent` identity. The adapter
uses the native `MCPServer` stdio API exposed by the supported Hermes runtime.
Before any privileged publication, Ansible authenticates and canonicalizes
the complete existing ancestor chain for the managed scope, libexec files,
sudoers policy, and persistent profile. An absent managed directory is created
only below an authenticated parent.
The endpoint-local supervisor starts a broker per turn and confirms its stop
before the adapter returns. The sandbox retains `NoNewPrivileges`.
The wrapper selects the root-controlled managed scope, applies `MemoryMax` and
`LimitAS` containment, and starts Hermes with `--yolo`; the dashboard and
conversations MCP retain their original config, gateway, state, and
confirmation policy. The delegation layer adds no read-only or confirmation
boundary. Existing Hermes hardline guards, the systemd filesystem sandbox,
Home Assistant exposure, and Home Assistant credentials remain the actual
capability boundaries.

Keep transport identities separate:

```text
hermes-piserv                 hermes-delegate-piserv
       |                               |
codex-hermes-mcp              codex-hermes-delegate
       |                               |
hermes mcp-serve              bounded delegate_task adapter
```

Both accounts are password-locked and forced-command-only. Each has one exact
no-argument sudo rule for its root-owned wrapper. The wrapper launches a
transient systemd service as `hermes-agent`, reusing the conversations MCP
sandbox, root-controlled managed scope, read-only policy bind, private
temporary directory, and Home Assistant environment-file boundary while
preserving MCP stdio. Neither endpoint permits a shell, SSH forwarding, a PTY,
arbitrary remote commands, general sudo, or a network listener.

When both endpoints are managed, the delegation endpoint accepts the
preceding messaging policy only if it matches the full SSH template rendered
for that account. A fresh check-mode run may defer a missing policy that
Ansible plans to install. It still validates any existing policy.

The adapter accepts a non-empty UTF-8 prompt up to 32 KiB, permits one active
turn, limits Hermes to 50 tool turns and 300 seconds, bounds stdout and stderr
to 1 MiB each. A Linux subreaper owns each turn and stops adopted descendants,
including processes that create a new session. It confirms that no children
remain before the adapter returns. Prompt text is one
subprocess argv value and never enters a shell. Child stderr is not returned,
preventing accidental credential disclosure; failures become MCP tool errors
with only bounded status information.

## Consequences

- MCP clients can delegate one complete task while retaining Hermes state and
  enabled integrations.
- Delegation history, memory, skills, and inference audit are persistent but
  separate from ordinary Hermes conversations.
- Only one delegated turn runs at a time across all adapter processes.
- The task prompt is visible transiently in the PiServ process argument list
  while Hermes runs because the upstream CLI accepts `--query` as an argument.
- The 300-second synchronous contract is suitable for direct delegation, not
  long-lived background jobs.
- The existing messaging MCP remains compatible and independently revocable.
- Upstream ACP is preferable for a future ACP-native client that needs streamed
  tool activity or interactive approvals.

## Validation

Source validation renders both SSH wrappers, the credential broker, and the
adapter; runs ShellCheck; compiles the rendered Python; and exercises literal
prompt handling, profile isolation, cross-process exclusion, failure
redaction, child-process cleanup, broker forwarding, oversized frames, fresh
check mode, and output bounds. The playbook verifies the effective sandboxed
Hermes tool catalog after every convergence. Live acceptance must additionally
prove exact SSH/sudo policy, MCP discovery, ordinary-gateway coexistence,
delegation-only session and audit records, a harmless Home Assistant read, and
the runbook's target-specific matrix before an authorized write.

## References

- [Hermes Agent repository](https://github.com/NousResearch/hermes-agent)
- [Hermes Home Assistant MCP write decision](0019-hermes-home-assistant-mcp-write-surface.md)
- [Hermes delegation MCP runbook](../runbooks/hermes-delegation-mcp-ssh.md)
