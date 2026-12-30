# Hermes Gateway delegation over SSH

The SSH principal `codex-hermes-delegate` exposes one MCP tool,
`delegate_task(prompt)`. The fixed command starts a temporary adapter as
the Hermes service user. That adapter connects to the active Gateway and
requests one `oneshot` session. The Gateway owns the workspace, configuration,
credentials, approvals and tool execution. It can use every connector and
tool enabled for that session, including writes. Treat every approved key
as trusted to request those actions.

The [messaging bridge](hermes-mcp-ssh.md) uses its own principal and MCP
registration. Changing one client registration leaves the other intact.

## Before deployment

1. Review the keys and the effective Gateway policy. The default
   `piserv_hermes_delegation_mcp_ssh_copy_admin_authorized_keys: true` copies
   all plain admin public keys with per-key restrictions. To manage a smaller
   list manually, set this option to `false` in the ignored
   `ansible/vars/hermes-agent.yml` before first deployment. The playbook
   creates an empty file for the operator. Existing lifecycle records pin
   the identity, paths and key-management mode.
2. On upgrades, verify and retire the old Home Assistant broker sudoers grant
   separately. Compare the configured path, contents, root ownership, regular
   file type, mode and link count with the previous deployment. Check for
   active use. Stop on any mismatch. Preserve a private recovery copy, remove
   only the verified obsolete grant and run `visudo -c`. Even if already
   absent, verify that `sudo -l -U hermes-agent` grants no equivalent
   permission. Record the outcome. Review historical profile and broker
   artifacts separately. Ansible leaves them untouched. Remove old
   adapter path overrides or use a distinct name ending in `.gateway.py`
   under `/usr/local/libexec/hermes-agent`.
3. Keep an independent admin session available. Run the normal installation
   or the two component playbooks in order.

```sh
ansible-playbook ansible/playbooks/hermes-agent.yml
ansible-playbook ansible/playbooks/hermes-gateway.yml
```

The Agent play checks native imports as the service user before changing SSH.
After SSH policy and key checks it installs the validated Gateway adapter at
its own path and atomically switches the delegation wrapper. An interrupted
switch leaves the previous pair on disk. Check the key set, correct the
failure and rerun the play. Retire the obsolete adapter separately after
verifying the new endpoint. Check mode defers imports when the runtime is fresh
or its installation or dependency bootstrap is pending. It still authenticates
any existing adapter; apply and converged checks require the native imports.
The Gateway play starts the owner. With messaging management disabled,
an installed messaging policy must still match the configured predecessor.

## Configure a client

Add this alias to the client's SSH configuration with the approved key.

```sshconfig
Host piserv-hermes-delegate
  HostName PiServ.local
  User codex-hermes-delegate
  IdentityFile ~/.ssh/id_ed25519
  IdentitiesOnly yes
  BatchMode yes
  RequestTTY no
```

If mDNS is unavailable, substitute the operator-confirmed current DHCP lease
from `PISERV_IP`. Verify the host key independently. Use the same stdio command
in any MCP client. Register it separately from `hermes-piserv` in Codex.

```sh
codex mcp add hermes-delegate-piserv -- ssh -T piserv-hermes-delegate
codex mcp get hermes-delegate-piserv --json
```

## Verify delegation

Confirm the delegation account has only its no-argument wrapper privilege.
The harness checks initialization and the exact tool list before sending a
single request. Use a unique marker for each run.

```sh
ssh admin@PiServ.local 'sudo -n sudo -l -U codex-hermes-delegate'
python3 scripts/test-hermes-delegation-mcp.py \
  --prompt 'Reply with GATEWAY_TEST_01 without using tools.' \
  -- ssh -T piserv-hermes-delegate
```

Match the marker to one new session on the existing Gateway. Confirm the
original owner stays healthy, no extra owner starts, the adapter unit exits
when the client closes and the messaging bridge still works. Repeat from a
new Codex task using `hermes-delegate-piserv.delegate_task`.

For a Home Assistant read, choose a uniquely identifiable exposed entity
and check its state directly. Request that exact entity using the configured
Home Assistant MCP only. Match the session's tool name, destination, target
and returned state to the independent read. A sibling entity, cached answer
or different tool fails this check. For separately authorized write tests,
also check a sibling before and after the change, then restore and verify
the original target state.

## Failures and revocation

The adapter requires a ready, full Gateway. A sessions-only owner or a
Gateway draining for restart is ineligible. The adapter never starts another
Gateway or automatically replays a request. If the owner disappears before
submission, restore the normal Gateway before trying again.
Timeout or disconnect can leave the outcome unknown. Cancellation requests
an interrupt within the grace period. Inspect the reported session ID,
Gateway history and actual target state before considering a retry.
The transient unit has a finite `RuntimeMaxSec`. Reconnect after it expires.

`codex mcp remove hermes-delegate-piserv` removes only the client registration.
To revoke server access, remove the key from the operator-managed delegation
file, or update the admin source and reapply the Agent play in automatic mode.
Changing the admin source affects every consumer of those keys. For immediate
containment, disable the affected dedicated key on the server and prevent
automatic republication. Setting management to false alone revokes nothing.
Close active sessions separately and verify a new connection is refused.
Restore a verified compatible adapter, wrapper and lifecycle record together
if rollback is necessary. Validate SSH and sudoers before reloading. Preserve
the messaging endpoint and leave the retired broker privilege disabled.

## Isolated regression tests

Use a Python environment with the deployment's MCP SDK, the matching
upstream `gateway_chat_view.py` and an ARM64 systemd fixture image containing
Ansible, sudo, ACL support and Python venv. The default Docker image name is
`piserv-hermes-fixture:local`. The disposable systemd fixture needs privileged
Docker access. No live Gateway or Home Assistant resource is used.

```sh
HERMES_TEST_PYTHON=/path/to/venv/bin/python \
HERMES_GATEWAY_CHAT_VIEW=/path/to/hermes_cli/gateway_chat_view.py \
PISERV_ISOLATED_SYSTEMD_FIXTURE=1 HERMES_REQUIRE_FULL_GATE=1 \
  bash scripts/tests/test-hermes-mcp-ssh-policy.sh
```

Require `HERMES_MCP_SSH_POLICY_OK`. The partial result omits one or more
integration checks. The full suite covers missing and disconnected owners,
cancelled turns, lost acknowledgements, SSH policy and adapter previews,
and bounded systemd cleanup.
