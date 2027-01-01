# UFW Firewall Policy

## Table of Contents

- [Purpose](#purpose)
- [Policy](#policy)
- [Preconditions](#preconditions)
- [Apply](#apply)
- [Verify](#verify)
- [Change Rules](#change-rules)
  - [Recovery web validation](#recovery-web-validation)
- [Recovery](#recovery)
- [Observed PiServ State](#observed-piserv-state)

## Purpose

Apply, verify, change, and recover the PiServ UFW policy without losing LAN or
Tailscale administration access.

## Policy

| Traffic | Result |
| --- | --- |
| Established connections | Allowed by UFW state tracking |
| Outgoing host traffic | Allowed |
| Routed traffic | Default denied; Tailscale and Docker may accept packets before UFW |
| Trusted IPv4 host ingress | Allowed on all ports and protocols, regardless of ingress interface |
| Recovery IPv4 host ingress | SSH TCP `22`, optional host TCP `80` and `443` per selected prefix |
| Jackett TCP `9117` | Docker permits trusted IPv4 networks and `tailscale0` |
| IPv6 LAN ingress | Denied by default |
| Ingress on `tailscale0` | Allowed |
| Routed from `tailscale0` | Tailscale evaluates grants; current `ts-forward` accepts before UFW |
| UDP `41641` | Allowed for direct Tailscale connections |
| Other unsolicited ingress | Denied |

Tailscale stays in netfilter mode `on`; tailnet grants and ACLs remain the
identity-level access control for traffic arriving through `tailscale0`.

PiServ uses Tailscale netfilter mode `on`. Its `ts-forward` chain handles
Tailnet forwarding before UFW. Tailscale route advertisements, admin-console
approvals, and Tailnet grants govern access to routed networks. The Tailscale
HA runbook records the observed approvals and current grants.

Docker-published ports bypass UFW's normal input chain. The Jackett playbook
therefore manages a persistent `DOCKER-USER` rule set that allows TCP `9117`
from the resolved trusted IPv4 networks and `tailscale0`, then drops other
sources before Docker accepts bridge traffic. Do not add a UFW port `9117` rule
as a substitute.

## Preconditions

Verify both administration paths before applying changes:

```sh
ssh admin@PiServ.local 'sudo -n true'
ssh admin@PISERV_TAILSCALE_IP 'sudo -n true'
```

Confirm the current LAN and Tailscale interfaces:

```sh
ip -4 -brief address
ip -4 route
tailscale status
tailscale ip -4
sudo sysctl -n net.ipv4.ip_forward
```

## Apply

Activate the controller Python environment containing `ansible-playbook`, then
install its dependencies and run the playbook:

```sh
ansible-galaxy role install -r ansible/requirements.yml --roles-path .ansible/roles --force
ansible-galaxy collection install -r ansible/requirements.yml --force
python -m pip install -r ansible/controller-requirements.txt
ansible-playbook ansible/playbooks/firewall.yml
```

Run the playbook with `--check` to preview changes. The runtime policy
assertions verify the resulting firewall after a real application.
When UFW or `/etc/ansible/facts.d` is absent, check mode reports the pending
bootstrap and policy application; detailed UFW changes become available once
those prerequisites exist. If UFW is present but its configuration files or
systemd unit are missing, check mode asks for the installation to be repaired.

The role dependency is pinned to the reviewed PiServ fork commit of
`oefenweb.ufw`. The role remains the source of truth for its managed UFW files.
When those files change, its standard behavior resets UFW and then rebuilds the
declared policies and rules in the same run. Verify both administration paths
before applying configuration changes.

Runtime validation also compares the complete `ufw show added` inventory
with the declared rules. An unexpected rule fails validation even when the
managed rules have converged. Inspect the rule inventory and verify an
independent administration path before removing any unexpected rule.

The `--force` flags make a changed pin or collection version take effect on a
controller that already has the dependencies installed.

The PiServ default uses the operator-supplied JSON list
`PISERV_TRUSTED_IPV4_CIDRS` for trusted ingress. Supply
`PISERV_RECOVERY_IPV4_CIDRS` separately for host recovery access. Use an
explicit empty list when no recovery network is permitted. Missing or invalid
inputs stop the affected playbook before firewall changes.

In `auto` mode, discovered CIDRs form the trusted policy, minus exact matches in
`piserv_firewall_excluded_cidrs`, plus `piserv_firewall_additional_trusted_cidrs`.
An exclusion must match a discovered network and cannot overlap any remaining
trusted network. In `manual` mode, only
`piserv_firewall_manual_trusted_cidrs` is used for trusted ingress. Inactive
mode settings are ignored. Tailscale discovery is independent of the host
selection. Recovery networks allow SSH on TCP `22` by default and must not overlap
trusted networks or active automatic exclusions.

IPv4 prefixes are calculated from each selected interface, including multiple
addresses and VLAN interfaces backed by physical links. Docker bridges, veth
pairs, tunnels, and VLANs backed by those devices are rejected. Automatic host
selection and Tailscale discovery require every selected interface to have a
global IPv4 address. If Wi-Fi is temporarily offline, restore it before those
operations rather than silently withdrawing its network. Manual host selection
uses its configured CIDRs independently of interface discovery.

Gateway-reachable networks are configured once in the ignored
`ansible/vars/tailscale-network.yml` as `piserv_tailscale_gateway_ipv4_cidrs`
and included in Tailscale route advertisements. Tailscale grants and
admin-console approvals manage access to those advertised routes. Reconcile
the gateway list with any other subnet-router changes before integrating them.

Changes to discovered networks alter the role-managed facts and trigger the
role's UFW reset and rebuild on the next playbook run. Verify Tailscale
management first. This also removes unmanaged UFW rules; inventory them before
applying. Discovery is not continuous: after an address or topology change,
rerun the firewall and Tailscale playbooks to converge the policies.

IPv6 support remains enabled in UFW, but this policy intentionally permits no
IPv6 LAN ingress. Add IPv6 management rules only through a separately reviewed
and live-validated dual-stack policy.

## Verify

Run on PiServ:

```sh
sudo ufw status verbose
systemctl is-enabled ufw.service
systemctl is-active ufw.service
sudo nft list ruleset
sudo iptables -S DOCKER-USER
tailscale status
mountpoint /mnt/pcloud
```

Run from a LAN client:

```sh
PISERV_IP=<current-DHCP-lease>
nc -vz PiServ.local 22
nc -vz PiServ.local 5900
curl -kfsS -o /dev/null -w '%{http_code}\n' https://PiServ.local:9090/
curl -sS -o /dev/null -w '%{http_code}\n' http://PiServ.local:61208/api/4/status
dns-sd -Q PiServ.local A
dig @"${PISERV_IP}" -p 5353 PiServ.local A +norecurse +short
curl -sS -o /dev/null -w '%{http_code}\n' http://PiServ.local:9117/
```

Run from a Tailscale client:

```sh
tailscale ping piserv
nc -vz PISERV_TAILSCALE_IP 22
nc -vz PISERV_TAILSCALE_IP 5900
curl -kfsS -o /dev/null -w '%{http_code}\n' https://PISERV_TAILSCALE_IP:9090/
curl -sS -o /dev/null -w '%{http_code}\n' http://PISERV_TAILSCALE_IP:61208/api/4/status
curl -sS -o /dev/null -w '%{http_code}\n' http://PISERV_TAILSCALE_DOMAIN:9117/
ssh admin@PISERV_TAILSCALE_IP true
```

Run from a remote Tailscale client against a non-Tailscale LAN device:

```sh
ping LAN_DEVICE_IPV4
nc -vz LAN_DEVICE_IPV4 PORT
```

Re-run the playbook. The steady-state result must be `changed=0`.

## Change Rules

Obtain the current trusted and recovery CIDRs from the network operator's
source and export them as JSON arrays in `PISERV_TRUSTED_IPV4_CIDRS` and
`PISERV_RECOVERY_IPV4_CIDRS`. No controller credentials are needed on PiServ.
Automatic interface discovery cannot identify routed trusted networks and can
include a recovery interface. Use the default manual policy for this topology.

For host web access, export `PISERV_RECOVERY_WEB_IPV4_CIDRS` as a JSON list
of exact prefixes from the approved recovery list on every deployment.
Use the network source to derive the prefixes. Omitting the variable or
setting it to `[]` restores SSH-only access on the next firewall deployment.
The exception covers all host listeners on TCP `80` and `443`. It does not
create a listener, change Docker access or grant general trusted ingress.
Use HTTPS for Hermes.

Preview both playbooks with the same environment:

```sh
ansible-playbook ansible/playbooks/firewall.yml --check
ansible-playbook ansible/playbooks/jackett.yml --check
```

Review the previews and verify an independent administration path before
removing or rebuilding UFW rules. Apply each playbook after review. The Jackett
playbook also installs or updates upstream components; use the managed ingress
tasks alone when only the firewall helper needs updating.

Update `piserv_tailscale_gateway_ipv4_cidrs` when gateway-route prefixes change,
then reconcile the advertised routes and Tailnet approvals. The separate
Jackett Docker policy remains managed by its own playbook. After changing the
trusted networks, run both the firewall and Jackett playbooks to update both
ingress paths. IPv6 management access requires a separately reviewed dual-stack
policy.

### Recovery web validation

On PiServ, `ansible-playbook ansible/playbooks/firewall.yml --check --diff`
showed only two additional host rules and the role's fact-triggered reset.
After verifying the exact existing inventory and separate SSH access, the
additive deployment used `--skip-tags ufw-configure-reset` once. The normal
playbook then reported `changed=0`. Do not skip the reset for removals.

An interface-bound `curl` to the dashboard returned the HTTPS login redirect
on Ethernet, Wi-Fi and Tailscale. SSH still worked, UFW blocked an unrelated
management port and the Docker chain was unchanged. Port 80 refused the
connection because there was no HTTP listener. Keep using HTTPS.

## Recovery

If a deployment stops between publishing UFW facts and rebuilding the rules,
compare `sudo ufw show added` with the declared inventory before retrying.
Unchanged facts alone cannot prove that stale exceptions were revoked.

If a rule change blocks ordinary LAN access, connect through the already
verified Tailscale path or use the physical touchscreen and keyboard.

Inspect and disable UFW temporarily:

```sh
sudo ufw status numbered
sudo ufw disable
```

Restore the managed policy:

```sh
ansible-playbook ansible/playbooks/firewall.yml
```

Do not run `ufw reset` manually during ordinary recovery. The role may reset UFW
after a managed configuration change and then rebuild the declared allowlist in
the same playbook run.

## Observed PiServ State

On 2026-12-18, `ansible-playbook ansible/playbooks/firewall.yml -e
ansible_host=$PISERV_TAILSCALE_IP` rebuilt the UFW policy with `changed=7`; a second
run returned `changed=0`. From a trusted local client, new SSH
connections to the Ethernet, Wi-Fi, and Tailscale addresses succeeded. The
interfaces' receive counters increased during the respective Ethernet and
Wi-Fi tests. UFW showed both trusted IPv4 networks, `tailscale0`, and UDP
`41641`, with default incoming and routed deny. The four previous UFW
forwarding rules were removed; Tailscale netfilter mode and the Jackett Docker
chain remained unchanged. The shared listener preflight passed. A separate
client in the other trusted network and routed Tailnet destinations still need
testing.

The post-apply `mountpoint /mnt/pcloud` check reported that the directory was
not mounted, while `pcloudcc.service` was active. Its state was not captured
immediately before this run, so the cause and timing remain unknown; inspect
the pCloud service separately before relying on that mount.

On 2026-12-18, `ansible-playbook ansible/playbooks/firewall.yml -e
ansible_host=$PISERV_TAILSCALE_IP` converged in `auto` mode with `changed=0`.
Fresh SSH connections to the Ethernet, Wi-Fi, and Tailscale addresses succeeded.
The Tailscale playbook check also returned `changed=0`; its advertised routes
were unchanged. Keep the existing route and Docker-policy validations when
changing mode or prefixes. Manual mode and exclusions were tested with local
fixtures, not applied to the live host.

On 2026-12-17, the dynamic-interface firewall playbook detected the Ethernet
and Wi-Fi prefixes and converged with `changed=0` against the existing policy.
The Tailscale check run likewise returned `changed=0` with four advertised
routes. SSH to both interface addresses and the Tailscale address succeeded;
the shared listener preflight passed. Docker's Jackett policy was unchanged.

On 2026-12-17, the previous firewall policy rebuilt UFW and a
second run returned `changed=0`. New SSH connections from the Default network
to the Ethernet and Wi-Fi addresses and to the Tailscale address succeeded.
`ufw status verbose` showed both selected host ingress networks and all four
selected Tailscale forwarding destinations. The Tailscale playbook check run
reported `changed=0` and confirmed the four existing route advertisements.
The shared listener preflight passed. Docker's Jackett chain remained unchanged;
a separate client on the Domotica network and end-to-end forwarding to every
advertised destination remain to be tested.

On 2026-12-17, `ansible-playbook ansible/playbooks/firewall.yml -e
ansible_host=$PISERV_TAILSCALE_IP` rebuilt UFW after a role-managed facts file changed.
`sudo ufw status verbose` showed both unrestricted IPv4 subnet rules, incoming
and routed defaults denied, `tailscale0` allowed, and UDP `41641` allowed.
SSH from a trusted local client and over Tailscale both succeeded. The rebuild
removed three unmanaged Hermes host-specific rules; access from an outside
network is no longer permitted by those rules. `iptables -S DOCKER-USER` and
`iptables -S PISERV-JACKETT-SEARCH` showed the existing Jackett Docker policy
still permits the default-route LAN and `tailscale0` only. Validate access
from a separate client on the other trusted network when one is available.

Validated on 2026-07-13:

| Check | Result |
| --- | --- |
| UFW package | `0.36.2-9` |
| UFW runtime | Active |
| UFW service | Enabled, active |
| Default policies | Incoming deny, outgoing allow, routed deny |
| LAN allowlist | IPv4 SSH, VNC, Cockpit HTTPS, mDNS |
| LAN Glances API | TCP `61208` from the IPv4 LAN |
| IPv6 LAN ingress | Denied by default |
| Tailscale allowlist | `tailscale0`, UDP `41641` |
| Tailscale routed allowlist | `tailscale0` to local IPv4 LAN |
| Tailscale after enable | Connected, direct peer path |
| New Tailscale SSH connection | Passed |
| New Tailscale VNC TCP connection | Passed |
| Cockpit LAN HTTPS connection | Passed on 2026-07-16 |
| pCloud mount | Remained mounted |

On 2026-07-27, a fresh macOS mDNS query was observed as unicast UDP from a LAN
client to PiServ on port `5353`. The former destination-specific multicast rule
dropped that query. The rule applied at that time allowed UDP `5353` from the LAN
CIDR to any destination so both multicast discovery and valid unicast mDNS
queries work. The applied
`ansible/playbooks/firewall.yml` configured the generic LAN rule and removed
UFW's default mDNS pre-rules;
`dns-sd -Q PiServ.local A` and
`dig @"${PISERV_IP}" -p 5353 PiServ.local A +norecurse +short` both returned the
current PiServ IPv4 address. The playbook also removes UFW's unrestricted IPv4
and IPv6 default mDNS pre-rules. The current trusted-network host rules
cover the same traffic.

The same validation found that PiServ accepted an overlapping Tailscale LAN
route. That sent replies to local clients through `tailscale0`, so direct LAN
connections could not complete. Disabling accepted routes restored LAN access.
Tailscale uses its managed forwarding chain for HA subnet-router participation.

The firewall automation was applied on 2026-07-13. A second playbook run
returned `changed=0`; LAN and Tailscale SSH remained available. At that time,
the subnet route awaited approval; see the Tailscale HA runbook for its current
status.
