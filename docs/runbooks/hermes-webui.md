# Hermes WebUI, Gateway and Desktop

## Access

| Client | HTTPS endpoint | Local upstream |
| --- | --- | --- |
| Hermex, Tailscale | `https://webui-hermes.<tailnet-dns-suffix>/` | WebUI on `127.0.0.1:8787` |
| Desktop, Tailscale | `https://hermes.<tailnet-dns-suffix>/` | Authenticated dashboard on port 9119 |
| Hermex, LAN | `https://<webui-lan-hostname>/` | Caddy to WebUI on port 8787 |
| Desktop, LAN | `https://<desktop-lan-hostname>/` | Caddy to authenticated dashboard on port 9120 |

Connect the iPhone to the Tailnet for its Tailscale URL and use the WebUI
password. Desktop uses separate dashboard credentials. The LAN WebUI URL
uses a dedicated self-signed certificate. Install and explicitly trust it on
each client before connecting. Obtain the public certificate over trusted SSH
and compare its SHA-256 fingerprint with the certificate presented for the
LAN hostname before installing trust. On iOS, manually installed certificates
also require explicit TLS trust in Certificate Trust Settings.

Both services use `HERMES_HOME=/var/lib/hermes-agent`. Desktop sessions may
carry a `Local` label. Compare the session ID and messages through
`/api/sessions` and `/api/session?session_id=...`. Sharing history does not
imply that clients use the same credentials or display the same filters.

## Desktop SSH

The optional SSH principal `hermes-desktop-ssh` runs Desktop commands as
`hermes-agent` with the existing home and workspace. Its SSH policy permits
local forwarding to loopback and disables terminal allocation and agent
forwarding. Commands run with the full permissions of the Hermes service
account. Only authorize a key trusted for that access.

The launcher runs commands in a systemd sandbox with the same filesystem
restrictions as the Gateway, including the read-only workspace policy.
Detached Desktop backends retain those restrictions. The playbook validates
the SSH configuration and reloads SSH when the configuration changes. A private
pending record permits a retry after interruption. Failed reconciliation restores
the previous managed files.

Supply a single public key in a local variables file as
`hermes_desktop_ssh_public_key`, then run

```sh
ansible-playbook ansible/playbooks/hermes-desktop-ssh.yml --limit piserv01 \
  -e "ansible_host=$PISERV_HOST" -e @ansible/vars/hermes-agent.yml \
  -e @desktop-ssh-local.yml
```

Use the same Hermes variables as the Agent deployment. When Home Assistant
MCP is enabled, the sandbox reads its private token file as the Hermes user.
The token is never included in the SSH command or launcher.

In Desktop, use `hermes-desktop-ssh` as the SSH user and
`/usr/local/bin/hermes` as the executable. Select the corresponding SSH key.
Desktop creates its temporary token under the service account's
`~/.hermes/desktop-ssh`. The playbook validates the effective SSH policy
before reloading SSH. It leaves the running Hermes services unchanged.

Verify the identity and CLI before connecting

```sh
ssh hermes-desktop-ssh@"$PISERV_HOST" 'id; /usr/local/bin/hermes serve --help'
```

The SSH identity should be `hermes-agent` and the help should include
`--ssh-session-token-file` and `--ssh-owner-nonce`. Confirm the desired
session appears in Desktop after connecting.

On 2026-12-31, the Desktop SSH playbook was applied to PiServ with the
existing authorized key and Home Assistant setting. The second application
reported `changed=0` and `failed=0`. A fresh SSH command reported the
`hermes-agent` identity and confirmed the Home Assistant environment was
present without displaying its value. Desktop reported connected afterward.
Repeat the verification after future SSH policy or credential changes.

On 2026-12-31, the macOS routing lifecycle was installed from the release
candidate. With LAN and Tailscale available, the managed job selected LAN
across repeated runs. HTTPS returned `200` with certificate verification on
both interfaces. During a controlled removal of the managed host route, system
routing selected Tailscale and HTTPS remained verified; reloading the job
restored LAN preference. Tailscale was not disconnected for this test.

## Native Hermes Mobile

The official Hermes Agent mobile app connects to the Agent backend, using the
Desktop URL, rather than the separate Hermex WebUI endpoint. Over Tailscale,
enter `https://hermes.<tailnet-dns-suffix>` without `:9120`. Tailscale
terminates HTTPS on port 443 and forwards it to the local Agent dashboard on
port 9119. The independent LAN Desktop listener uses local port 9120.

The dashboard may use user-managed username/password authentication. Confirm
that the installed mobile app accepts the configured method before considering
its connection verified. The upstream mobile guide recommends Nous Portal OAuth.

## Deployment

Set `PISERV_HOST` to the verified SSH hostname. First complete the
[Agent prerequisites](hermes-agent.md), including operator variables, storage,
provider access and any required integration token. Authenticate Tailscale
before publishing the dedicated Services. The ordered full install includes the
Agent, Gateway, WebUI, Tailscale Services and LAN HTTPS. The LAN HTTPS playbook
must be integrated before using the combined entrypoint. For a scoped deployment
run the following from the repository root.

```sh
for play in hermes-agent hermes-gateway hermes-webui hermes-tailscale-services hermes-desktop-https; do
  ansible-playbook "ansible/playbooks/$play.yml" --limit piserv01 \
    -e "ansible_host=$PISERV_HOST" || break
done
```

Repeat after changing the Agent runtime, configuration, policy or credentials.
If an upgrade finishes but a restart is missed, rerun the playbooks.
The services compare the installed Agent revision, dependency digest and
interpreter path with the generation loaded at startup. The installer withdraws
the runtime record before making changes. Both standalone playbooks reject
an incomplete installation or a fingerprint mismatch.

If the package manager selected an unverified environment, stop and follow
the [Agent recovery procedure](hermes-agent.md#package-environment-recovery)
before running the playbooks again. Do not edit the digest or remove files
from the selected environment to force convergence.

The Gateway and WebUI resolve Python from the installed package manager, with
a legacy venv fallback only when no package environments exist. WebUI
launches the pinned Python server through the managed overlay adapter, using
a private link to Debian PyYAML.
The deployment import check uses the service's managed install-state environment
so Hermes bootstrap preserves that private PyYAML path.
This avoids changing the Agent environment or silently using a stale Python.
The native systemd deployment shares the existing Agent profile. Docker is
used for isolated tests only.

## Shared configuration

Desktop, WebUI and Gateway use the same Agent home. The Agent's native
managed directory holds administrator policy, including dashboard authentication
when enabled. User settings remain in the home's `config.yaml`. The WebUI
adapter applies the native overlay on reads and writes user settings through
the Agent configuration lock. Managed values are never copied into the user
file. A concurrent change can reject a save. Reload the page and retry after
checking the current settings.

Models, providers, fallback settings, plugins, MCP servers and skills are user
settings unless explicitly managed by the Agent. The Agent can seed the Home
Assistant connection on initial setup. After deletion it stays deleted on
redeploy. Cron jobs are stored separately under the Agent home and run in the
Gateway. Preserve those files when restoring the home.

Use the WebUI settings available for model selection, MCP management, skills
and scheduled jobs. WebUI display settings stored in its own `settings.json`
are local to WebUI. Some provider, plugin and advanced configuration options
require the native Agent interface or a deliberate edit of the user config.
Session tool selections can restrict an individual session. An explicit MCP
name in `platform_toolsets.cli` also restricts native MCP resolution to named
servers. Remove such names from the CLI list to include all enabled servers,
while retaining the intended built-in toolsets. An explicit empty list or
`no_mcp` can disable MCP resolution.

After changing shared settings, check the selected model and MCP list in each
client. Verify a benign tool call from each intended client and a scheduled
job in the Gateway. Confirm the removed test connection remains absent after
the next deployment. Avoid printing configuration values or credentials.
The WebUI adapter is pinned to the reviewed upstream files. A WebUI upgrade
requires updating its source hashes and running the focused tests before use.
Managed disabled toolsets apply after any session tool override, including
credential recovery. The session cache includes that policy in its identity.

A fresh check-mode run reports deferred prerequisites. A normal run requires
matching managed and runtime configuration, a private Agent home, a readable
workspace policy and a clean checkout. Agent, Gateway and WebUI use one
read-only validator. It checks the root-owned Git metadata before running Git,
then compares the origin, index and tracked files with the installed revision.
If validation fails, inspect the checkout without running privileged Git there.
Restore the dedicated clone and matching runtime from a verified backup.
Do not bless unknown files by changing their ownership.

An absent policy mount point is created privately. A safe existing workspace file keeps its contents and
permissions. Existing foreign units or overrides
stop the deployment. Before adopting a previously installed service, back up
the unit and secrets privately, inspect `systemctl cat` and compare against
the known previous deployment. Retire a verified legacy unit in a maintenance
window. Never mark arbitrary content as managed.

## Password and recovery

The tracked `ansible/vars/hermes-webui.yml` contains deployment settings only.
An ordinary deployment keeps the existing private password file. Retrieve the
value privately on the host when needed. Never copy a password into Git,
a command argument, a PR, a report or chat.

```sh
sudo cat /usr/local/lib/hermes-webui/.hermes-webui-password
```

For an **intentional rotation only**, run once and update Hermex afterward.

```sh
ansible-playbook ansible/playbooks/hermes-webui.yml --limit piserv01 \
  -e "ansible_host=$PISERV_HOST" -e piserv_hermes_webui_password_regenerate=true
```

Supply `piserv_hermes_webui_password` through an encrypted variable file for
a specific initial password or replacement. Otherwise the host generates it.
Serialize deployments. A normal rerun recovers an interrupted rotation from
the saved password. If the file is lost, restore it from a private backup
with root ownership and mode 0600 or explicitly rotate. The anonymous API
must return 401 before the playbook logs in, reads the authenticated session
list and logs out. The dedicated Service playbook handles publication.

Before setting `piserv_hermes_webui_state=absent`, withdraw the dedicated
WebUI Service and any legacy node route. The WebUI playbook refuses to stop
a listener while its route remains configured. After verifying ownership,
use `tailscale serve drain svc:webui-hermes` and
`tailscale serve clear svc:webui-hermes` for the dedicated Service only.
The checkout, secrets, shared Agent home, Gateway and Desktop endpoint remain.
Inspect conflicting routes before changing them. Do not reset unrelated routes
or expose a wildcard listener.

## Scheduled jobs

The Agent playbook enables the `cronjob` tool. The separate Gateway playbook
validates that policy without rewriting it, enables the daemon and waits for
a positive scheduler signal. UniFi is an optional client installed separately
with the UniFi Network playbook. The Gateway does not require the UniFi
launcher or credentials to run scheduled jobs. Verify UniFi access through
the Agent client workflow when that integration is enabled.
Run the following on the host.

```sh
sudo systemctl is-enabled hermes-agent-dashboard hermes-gateway hermes-webui
sudo systemctl is-active hermes-agent-dashboard hermes-gateway hermes-webui
sudo tailscale serve status
curl -fsS http://127.0.0.1:8787/health
```

Expect enabled and active services and a healthy loopback response. Direct Tailnet access to port 8787 must fail. In WebUI,
check Scheduled Jobs, schedule a one-shot local reply, wait for the
scheduler to execute it and compare the job ID and output under
`/var/lib/hermes-agent/cron/output`. Remove only the test job if retained.

If an installer-owned last-good snapshot blocks backup rotation, the Agent
writes a fresh private snapshot from its validated configuration as the
runtime user. This leaves the previous copies untouched. The upstream
retention policy governs future rotation.

## Desktop HTTPS

For Tailscale Desktop, configure the exact Service origin
`https://hermes.<tailnet-dns-suffix>` and the configured basic authentication.
Keep the listener on `127.0.0.1:9119`. Verify `/api/health` through the
Service URL reports `auth_required: true`, an anonymous `/api/config` returns
401, and an authenticated client can obtain a WebSocket ticket. A loopback
probe alone can miss a rejected external Host.

The full install leaves Tailnet routes unchanged by default. Set
`piserv_hermes_tailnet_services_enabled: true` to reconcile both Services.
LAN HTTPS runs when `piserv_hermes_desktop_hostname` is set. Without that
hostname, the play leaves the existing Caddy configuration unchanged.
The legacy `hermes-desktop-tailnet.yml` playbook is outside the full
install. It leaves the existing node-level port 8443 URL untouched unless
`piserv_hermes_desktop_tailnet_enabled` is explicitly supplied. Set it to
true to retain or publish that URL, or false to withdraw it. Changes require
`piserv_hermes_tailscale_exclusive_administration: true` and the same
exclusive administration window used for Service changes. Use the dedicated
Service playbook for the current Desktop endpoint.

For the LAN endpoint, arrange one private DNS name resolving to a local
address. The Desktop hostname is configured in `ansible/group_vars/piserv.yml`.
If the ignored `ansible/vars/hermes-agent.yml` overrides it, keep that value
consistent. Run
`ansible-playbook ansible/playbooks/hermes-agent.yml --limit piserv01`
before publishing the LAN endpoint. Use that same name below. The Agent
role runs `hermes-agent-dashboard-lan.service` on `127.0.0.1:9120` with
its own public origin. Both instances use the same credentials, workspace,
policy and history. Only one Gateway runs scheduled jobs.

Use this playbook only on a host with a dedicated Caddyfile. The existing
single-host route to port 9119 can migrate to 9120 with the certificate
intact. An interrupted reload can be retried with the same command.
A fresh or interrupted install can replace Debian's unmodified Caddyfile
only when the packaged service is inactive and its sockets are free. The
playbook binds the LAN address, preserves existing TLS material and checks the
loaded service. If live routes differ from the dedicated configuration,
the playbook stops before writing or reloading. Check the Caddy admin state before
retrying. Restrict any firewall allowance to the intended ingress
and client. Validate DNS and the certificate from that client.

```sh
ansible-playbook ansible/playbooks/hermes-desktop-https.yml --limit piserv01 \
  -e "ansible_host=$PISERV_HOST" \
  -e "piserv_hermes_desktop_hostname=$DESKTOP_LAN_HOSTNAME"
```

Compare the public certificate fingerprint against
`/etc/caddy/hermes-desktop/cert.pem` over trusted SSH before trusting it
on the Mac. The private key stays on the server. Plan renewal before the
365-day certificate expires. If the app rejects the LAN certificate, keep
using Desktop's Tailnet HTTPS endpoint.

After verifying the hostname and fingerprint and explicitly trusting the
public certificate in macOS, fully quit Desktop. The tested Electron runtime
required `NODE_USE_SYSTEM_CA=1` to use macOS trust. Launch the installed app
executable with the operator-provided app bundle path

```sh
executable=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' \
  "$HERMES_DESKTOP_APP/Contents/Info.plist")
NODE_USE_SYSTEM_CA=1 "$HERMES_DESKTOP_APP/Contents/MacOS/$executable"
```

This setting applies to that launch only and preserves hostname verification.
The tested launch connected successfully, and `curl` reported TLS verification
result `0` for the LAN URL.

The managed Caddy configuration keeps the Desktop LAN route when the WebUI
route is withdrawn. Before removing the Desktop listener, review the active
Caddy routes and decide how to retire the Desktop route. The playbook does not
provide a Desktop-only withdrawal operation. The Agent role rejects implicit
retirement while the secondary unit exists.

## WebUI LAN HTTPS

The optional LAN route uses the same WebUI password and history as Hermex.
It requires a dedicated Caddyfile containing only the managed Hermes routes.
The WebUI stays on loopback. The playbook verifies the service process,
socket and policy mounts before checking that anonymous sessions return 401.
The Tailscale route remains independent.

Choose a distinct private `home.arpa` name and resolve it to the same
private IPv4 address as the Desktop name on PiServ and on the client.
Set the following in a private operator variable file, replacing the
examples with the verified names. Supply the existing dashboard public origin
in the ignored Agent vars file if that legacy Tailnet endpoint is in use.

```yaml
piserv_hermes_desktop_hostname: desktop.example.home.arpa
piserv_hermes_webui_lan_hostname: webui.example.home.arpa
```

Run the Agent and WebUI playbooks first. Then apply the dedicated Caddy
configuration with the private file and the verified SSH hostname.

```sh
ansible-playbook ansible/playbooks/hermes-desktop-https.yml --limit piserv01 \
  -e "ansible_host=$PISERV_HOST" -e "@$HERMES_LAN_VARS"
```

Verify DNS and HTTPS from the intended client. Compare the public certificate
fingerprint over trusted SSH with `/etc/caddy/hermes-webui/cert.pem` before
trusting the self-signed certificate. Keep the key on PiServ. Restrict
firewall access to the intended LAN clients.

Before expiry, back up the certificate and key privately and replace them
with a matching server certificate for the same DNS name. Rerun the playbook
to validate the pair and reload Caddy if the served certificate is stale.
Verify the new fingerprint before updating client trust. The playbook does
not automatically renew an existing certificate.

To withdraw only WebUI LAN access, keep both original names in the private
file and pass the following additional override for one run.

```sh
ansible-playbook ansible/playbooks/hermes-desktop-https.yml --limit piserv01 \
  -e "ansible_host=$PISERV_HOST" -e "@$HERMES_LAN_VARS" \
  -e '{"piserv_hermes_webui_lan_enabled":false}'
```

Confirm the WebUI LAN route is gone and Desktop and Hermex still work.
The certificate and key remain on the host. Retain the disabled setting in
the private file until access is intentionally restored.

The WebUI loads the configured HA token file when the effective Agent
configuration enables the named HA connector. The name and token-file path
come from the same Agent settings used by the Gateway. Additional configured
integration environment files are also loaded. Missing optional files are
skipped, including after manual removal of the connector and token. Present
symlinks and nonregular files are rejected. Agent deployment still validates
newly seeded HA connections through its discovery probes.

## Entry-point integration verification

The Tailscale verifier recognizes the managed `python/managed-overlay.py`
launcher and the ordinary `source/server.py` launcher. It checks the managed
adapter is root controlled, the source checkout belongs to the WebUI runtime
user, and the service and listener match the configured entry point. The
runtime user can change its checkout; the ownership check excludes other
writers but does not authenticate checkout contents.

## Operator verification

On the existing deployment, a one-shot local job produced output. A Mac Desktop
test reply was present in the Agent database and the authenticated HTTPS
session API under the same ID. Repeat these probes after convergence and
verify the reply in Hermex on the iPhone. A successful health response alone
does not establish chat or scheduler functionality.

## Local regression checks

For the overlay tests, supply an isolated checkout of the pinned WebUI revision.
Run from the repository root with PyYAML installed.

```sh
HERMES_WEBUI_SOURCE="$WEBUI_CHECKOUT" python3 -B -m unittest discover \
  -s ansible/roles/hermes_webui/tests -p test_managed_overlay.py -v
```

The tests use the pinned WebUI code with a simulated managed scope and lock.
They cover user settings, managed authentication, MCP deletion, profile reads,
conflicting writes and YAML aliases. Verify the native Agent lock and service
lifecycle in a disposable deployment before release.

The Debian fixture uses a real loopback process, local Git and test doubles
for service control and Serve. Installer isolation requires systemd as PID 1.
Use a disposable Docker host for the privileged container. Stream tracked
files from the repository root so local credentials stay outside the fixture.

```sh
(
  set -e
  cid=$(docker run --rm -d --privileged --cgroupns=host \
    -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
    geerlingguy/docker-debian13-ansible:latest /lib/systemd/systemd)
  trap 'docker stop "$cid" >/dev/null' EXIT
  git ls-files -z -- ansible ansible.cfg | tar -cf - --null -T - | docker exec -i "$cid" /bin/sh -ec '
    mkdir /repo
    cd /repo
    tar -xf -
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git acl python3-venv python3-yaml python3-jinja2 sudo
    export ANSIBLE_ROLES_PATH=/repo/ansible/roles
    export ANSIBLE_LOCAL_TEMP=/tmp/ansible-controller
    export ANSIBLE_PIPELINING=true
    /usr/bin/python3 -m unittest discover -s ansible/roles/hermes_webui/tests -v
    /usr/bin/python3 ansible/tests/test-hermes-webui-gateway.py -v
  '
)
```

## Tailscale Service routes

The project playbook `ansible/playbooks/hermes-tailscale-services.yml` reconciles
`svc:hermes` to `127.0.0.1:9119` and `svc:webui-hermes` to `127.0.0.1:8787`.
The suffix is derived from the connected node. An optional
`piserv_hermes_tailnet_suffix` in the ignored
`ansible/vars/hermes-tailnet.local.yml` or an explicit extra-vars file pins the expected
suffix. Copy `ansible/vars/hermes-tailnet.yml.example` to that ignored file.
A mismatch fails before publication. Replace `<tailnet-dns-suffix>`
in the examples with the verified suffix.

Before Service publication, provide
`piserv_hermes_desktop_auth_user`, `piserv_hermes_desktop_auth_password`
and `piserv_hermes_webui_auth_password` in a private Ansible Vault file or
another private variable source. The playbook tests a successful Desktop Basic
authentication request and a WebUI login, session listing and logout. It
also verifies process identity, loopback listeners and anonymous rejection.
It does not create or rotate user-managed credentials.

For a full install, pass the private variables with an extra-vars file so
that the Agent, Tailnet and LAN plays share the same values. Include the
Desktop hostname and optional WebUI LAN hostname in that file when LAN
publication is wanted. Enable Tailnet publication only after preparing the
credentials and exclusive administration window described below. An omitted
hostname or disabled Tailnet publication leaves existing routes unchanged.

Route changes require a bounded exclusive administration window. Set
`piserv_hermes_tailscale_exclusive_administration: true` only while all other
Serve and Tailscale preference writers are stopped. The local lock serializes
this playbook, and ETags guard Serve writes. Tailscale stores Service
advertisements in separate preferences without a conditional update. The
playbook never modifies those preferences. It reports missing advertisements,
which the operator must add after inspecting the exact Service configuration
and while maintaining the same exclusive window. Rerun the playbook after
advertising. External writers can still race the checks if the exclusive window
is not respected.

The Tailscale administrator must approve PiServ as a host for each Service.
Advertisement alone does not establish approval or client reachability.

Legacy node-level routes are retained by default. To retire the exact old
node routes on ports 8443 and 443 after both Services are published, explicitly
set `piserv_hermes_migrate_legacy_node_routes: true` for one run. The migration
refuses conflicting handlers or public Funnel access. Verify client access
and administrator approval before requesting migration. A check-mode run
reports pending changes and defers upstream checks for inactive services.
Check mode verifies anonymous access but does not perform authenticated login.
Fresh hosts also defer Service checks until Tailscale is installed.

## LAN DNS prerequisites

Create DNS records in the DNS system used by your LAN for the Desktop and
WebUI hostnames. Each must resolve to the PiServ LAN address. CNAME records
may point to an existing PiServ hostname, or A records may point directly to
its address. DNS configuration is managed separately from PiServ.

Set the Desktop and WebUI LAN hostnames in the project configuration.
Before deploying, verify both names resolve
to the same intended private address and that the WebUI upstream requires
authentication. The WebUI HTTPS certificate is generated separately from the
Desktop certificate. Clients must trust the WebUI certificate before using the
LAN URL.

## Retiring WebUI

Withdraw the WebUI Service and any legacy Tailnet route before stopping the
listener. Disable the LAN WebUI route by running
`hermes-desktop-https.yml` with the same Desktop and WebUI hostnames and
`piserv_hermes_webui_lan_enabled: false`. Keep the Desktop hostname set so
the play can identify the dedicated Caddy configuration. Confirm withdrawal
before running the WebUI play with its state set to absent or its service
stopped. The retirement guard checks both the persisted and active Caddy
configuration and refuses an unverifiable state. It requires the packaged
Caddy unit with the supported Caddyfile command and no unit drop-ins. Disable
or mask the alternate Caddy service before retiring WebUI. During retirement,
stop other Caddy service, process, configuration and admin API changes until
the WebUI listener has stopped. The guard checks identifiable Caddy processes
with TCP listeners or unconnected UDP sockets across their network namespaces
and authenticates ownership of the managed admin socket. The check identifies
Caddy by its process or executable name. Non-loopback TCP and UDP port 443
sockets must belong to managed Caddy or to the authenticated Tailscale service
on an address assigned to an up `tailscale0` interface. Wildcard listeners
are treated as LAN listeners. Other ports and loopback-only sockets are not
classified as LAN HTTPS.
The Tailnet check
examines Services, foreground routes and TCP forwarding, and rejects
unrecognized upstream targets.
