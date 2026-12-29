# Hermes WebUI, Gateway and Desktop

## Access

| Client | HTTPS endpoint | Local upstream |
| --- | --- | --- |
| Hermex on iPhone | `https://<node>.<tailnet>.ts.net/` | WebUI on `127.0.0.1:8787` |
| Hermes Agent on Mac | `https://<node>.<tailnet>.ts.net:8443` | Authenticated dashboard on port 9119 |
| Desktop on LAN, optional | `https://<desktop-hostname>/` | Caddy to authenticated dashboard on port 9120 |

Use the node DNS name reported by `sudo tailscale serve status`. Connect the
iPhone to the same Tailnet and use the WebUI password. In Desktop, select
the remote machine and sign in with the separate dashboard credentials.
Changing Desktop access leaves the Hermex URL unchanged.

Both services use `HERMES_HOME=/var/lib/hermes-agent`. Desktop sessions may
carry a `Local` label. Compare the session ID and messages through
`/api/sessions` and `/api/session?session_id=...`. Sharing history does not
imply that clients use the same credentials or display the same filters.

## Deployment

Set `PISERV_HOST` to the verified SSH hostname. First complete the
[Agent prerequisites](hermes-agent.md), including operator variables, storage,
provider access and any required integration token. Authenticate Tailscale
and reserve node port 443 for Hermex. The ordered full install includes the
Agent, Gateway and WebUI. For a scoped deployment run the following from the
repository root.

```sh
for play in hermes-agent hermes-gateway hermes-webui; do
  ansible-playbook "ansible/playbooks/$play.yml" --limit piserv01 \
    -e "ansible_host=$PISERV_HOST" || break
done
```

Repeat after changing the Agent runtime, configuration, policy or credentials.
If an upgrade finishes but a restart is missed, rerun all three playbooks.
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
runs the pinned Python server directly with a private link to Debian PyYAML.
This avoids changing the Agent environment or silently using a stale Python.
The native systemd deployment shares the existing Agent profile. Docker is
used for isolated tests only.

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
list, logs out and publishes the route.

Set `piserv_hermes_webui_state=absent` for one run to remove the exact
WebUI Serve route and its service. The checkout, secrets, shared Agent home,
Gateway and Desktop endpoint remain. The next normal install reuses them.
If a route conflicts or Funnel is enabled, inspect the node's Serve
configuration and reconcile ownership first. Do not reset unrelated routes
or expose a wildcard listener.

## Scheduled jobs

The Agent playbook enables the `cronjob` tool. The separate Gateway playbook
validates that policy without rewriting it, enables the daemon and waits for
a positive scheduler signal. If the installed Agent enables UniFi, the
Gateway must be able to open the API key and any password required by the
installed launcher. Upgrade the launcher with the Agent playbook before
running the standalone Gateway playbook. The probe uses the Gateway mount
namespace and service identity. It makes no controller requests.
Run the following on the host.

```sh
sudo systemctl is-enabled hermes-agent-dashboard hermes-gateway hermes-webui
sudo systemctl is-active hermes-agent-dashboard hermes-gateway hermes-webui
sudo systemctl show hermes-gateway -p DropInPaths
sudo tailscale serve status
curl -fsS http://127.0.0.1:8787/health
```

Expect enabled and active services, no Gateway override and a healthy
loopback response. Direct Tailnet access to port 8787 must fail. In WebUI,
check Scheduled Jobs, schedule a one-shot local reply, wait for the
scheduler to execute it and compare the job ID and output under
`/var/lib/hermes-agent/cron/output`. Remove only the test job if retained.

If an installer-owned last-good snapshot blocks backup rotation, the Agent
writes a fresh private snapshot from its validated configuration as the
runtime user. This leaves the previous copies untouched. The upstream
retention policy governs future rotation.

## Desktop HTTPS

For a Tailscale Desktop connection, set
`piserv_hermes_agent_dashboard_public_url` in the ignored Agent vars file
to the exact HTTPS node origin including `:8443`. Enable managed basic
authentication and run the Agent playbook first. Keep the listener on
`127.0.0.1`. Verify `/api/health` through the HTTPS URL reports
`auth_required: true` and that an anonymous `/api/config` request returns
401. A successful loopback probe alone can miss a rejected external Host.

Both Desktop playbooks are optional. The Tailnet route requires an
authenticated upstream and a free or matching node route on port 8443.

```sh
ansible-playbook ansible/playbooks/hermes-desktop-tailnet.yml --limit piserv01 \
  -e "ansible_host=$PISERV_HOST"
```

Pass `-e '{"piserv_hermes_desktop_tailnet_enabled":false}'` to withdraw that
route alone. Keep Hermex on port 443.

For the LAN endpoint, arrange one private DNS name resolving to a local
address. In the ignored `ansible/vars/hermes-agent.yml`, set
`piserv_hermes_desktop_hostname` to that bare DNS name and run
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

## Operator verification

On the existing deployment, `systemctl show hermes-gateway -p DropInPaths`
reported no override. A one-shot local job produced output. A Mac Desktop
test reply was present in the Agent database and the authenticated HTTPS
session API under the same ID. Repeat these probes after convergence and
verify the reply in Hermex on the iPhone. A successful health response alone
does not establish chat or scheduler functionality.

## Local regression checks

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
