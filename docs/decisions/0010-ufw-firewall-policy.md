# 0010: UFW Firewall Policy

## Status

Accepted on 2026-07-13 and updated for trusted-network host ingress. The
2026-12-18 Tailscale control-boundary revision is prepared in the firewall
branch; live convergence of that revision remains pending.

## Context

PiServ must remain reachable through the local LAN and Tailscale while denying
unnecessary access to other listening services. Tailscale was connected before
the firewall was enabled, providing a second verified administration path.

The live host had no conventional firewall. Tailscale's default netfilter mode
already accepted `tailscale0` traffic, rejected spoofed CGNAT source addresses,
and accepted Tailscale protocol traffic.

## Decision

PiServ uses UFW for the conventional host firewall and leaves Tailscale in its
default netfilter mode.

| Area | Policy |
| --- | --- |
| Incoming default | Deny |
| Outgoing default | Allow |
| Routed default | Deny |
| Logging | Low |
| Trusted IPv4 host ingress | Allow all ports and protocols from selected networks on any interface |
| Recovery IPv4 host ingress | SSH TCP `22`, plus TCP `80` and `443` for explicitly selected recovery prefixes |
| Jackett Docker ingress | Allow TCP `9117` from trusted IPv4 networks and `tailscale0` |
| LAN IPv6 ingress | Deny by default |
| Tailnet ingress | Allow traffic arriving on `tailscale0` |
| Tailscale subnet routing | Advertised routes, approvals and Tailnet grants govern routed access |
| Tailscale direct path | Allow UDP `41641` |
| Other unsolicited host ingress | Deny by default, except UDP `41641` |

Physical and VLAN discovery interfaces are selected in project group variables.
Host ingress uses either discovered networks with explicit additions and
exclusions, or a separately configured manual list. Missing interfaces and
virtual bridges fail closed. Tailscale discovers interface networks
independently of host mode and adds configured gateway networks to its route
advertisements. Host rules do not
bind an ingress interface. Glances and Hermes verify those rules before
exposing their listeners.

UFW IPv6 support remains enabled, but PiServ has no IPv6 LAN allow rules. This
keeps unsolicited IPv6 LAN traffic denied until an explicitly scoped dual-stack
management policy is designed and validated. The project has decided not to
add that dual-stack management policy unless the operational requirement
changes.

The fork integration of `oefenweb.ufw` owns generic UFW package, policy, rule,
and logging behavior. PiServ-specific network selections live in `ansible/group_vars/piserv.yml`;
`ansible/playbooks/firewall.yml` assembles the host rules. Project task files own the
preflight assertion, explicit UFW service state, and post-apply validation.
PiServ also removes UFW's package-default mDNS pre-rules from `before.rules`
and `before6.rules`; otherwise multicast UDP `5353` bypasses the declared LAN
source restriction.

The dependency is pinned to the reviewed fork commit while its mutation support
is under upstream review. The external role remains the source of truth for its
managed UFW configuration. When those files change, the role retains its
standard behavior of resetting UFW before rebuilding the declared policies and
rules in the same run.

Docker publishes bridge-network ports through NAT before UFW's normal input
chain. The Jackett playbook therefore owns an explicit `DOCKER-USER` policy:
it allows TCP `9117` from the resolved trusted IPv4 networks and traffic
arriving on `tailscale0`, then drops other sources before Docker's bridge accept
rule. This is separate from the UFW allowlist and must be validated with
`iptables -S
DOCKER-USER` after every Docker restart.

## Tailscale Boundary

Tailscale remains in netfilter mode `on`. In this mode, Tailscale evaluates its
own rules early and accepts tailnet traffic arriving through `tailscale0`.
Tailnet grants and ACLs therefore control which tailnet identities may connect;
the explicit UFW interface rule records that PiServ accepts authenticated
tailnet ingress.

Tailscale manages its own netfilter chains in `on` mode. On PiServ its
`ts-forward` chain runs before UFW and accepts traffic arriving on
`tailscale0`. Route advertisement, approval, and Tailnet grants determine
Tailscale subnet access. Kernel forwarding and Tailscale SNAT are configured
by the Tailscale playbook. See decision 0011 for the high-availability router
policy.

## Consequences

- Host listeners are reachable on all ports and protocols from both trusted
  IPv4 subnets, subject to service binding and upstream network policy.
- Jackett's Docker policy uses the same trusted IPv4 networks and `tailscale0`.
  Its separate playbook must run to reconcile Docker-published access.
- IPv6 LAN ingress remains denied by default; `tailscale0` is separate.
- UDP `41641` remains allowed from any source for Tailscale's direct path.
- Changes to the generated rule facts trigger the UFW role to rebuild its
  declared policy; review unmanaged rules before applying changes.

## Validation

Live validation on PiServ:

```sh
sudo ufw status verbose
systemctl is-enabled ufw.service
systemctl is-active ufw.service
tailscale status
mountpoint /mnt/pcloud
```

Observed result:

```text
UFW active
incoming deny, outgoing allow, routed deny
ufw.service enabled and active
new SSH and VNC connections over Tailscale succeeded
Tailscale remained on a direct peer path
pCloud remained mounted
```

Automation validation on 2026-07-13 applied
`ansible/playbooks/firewall.yml`; a repeat run completed with `changed=0` while
new LAN and Tailscale SSH connections remained available. Cockpit port `9090`
and Glances API port `61208` were added and LAN-validated on 2026-07-16.

On 2026-07-28, live `sudo ufw status verbose` validation showed no IPv6 LAN
allow rules. IPv6 listeners that bind wildcard addresses remain protected by
the default-deny incoming policy; IPv6 ingress through `tailscale0` remains
the separate authenticated Tailnet boundary.

## References

- [Tailscale: Use UFW to lock down a server](https://tailscale.com/docs/how-to/secure-ubuntu-server-with-ufw)
- [Tailscale netfilter modes](https://tailscale.com/docs/reference/netfilter-modes)
- [Tailscale firewall ports](https://tailscale.com/docs/reference/faq/firewall-ports)
- [Ansible `community.general.ufw`](https://docs.ansible.com/projects/ansible/latest/collections/community/general/ufw_module.html)
- [Docker packet filtering and UFW](https://docs.docker.com/engine/network/packet-filtering-firewalls/)
- [Upstream `ansible-ufw` PR #54](https://github.com/Oefenweb/ansible-ufw/pull/54)
