# Hermes network administration

## Table of contents

- [Scope](#scope)
- [Topology and naming](#topology-and-naming)
- [Capabilities](#capabilities)
- [Activation](#activation)
- [Change and recovery](#change-and-recovery)
- [Home Assistant and Apple Home](#home-assistant-and-apple-home)
- [Validation](#validation)

## Scope

Hermes runs on PiServ and talks directly to the local UniFi console through
the Network MCP server. The Mac is outside the runtime path. The role defaults
to read only. PiServ enables writes and deletions with preview tokens.
Deployment requires the verified console identity and dedicated credentials.
The Hermes CLI platform also enables the native file toolset.

## Topology and naming

The Networking project records the gateway, access points and an independent
switch. Its plan separates management, home automation, trusted clients and
guests. PiServ has interfaces on the home automation and management networks.
Wi-Fi recovery is particularly sensitive. Treat recorded addresses and leases
as historical until checked against live state.

Follow the existing `room-device-function` naming where applicable, for example
`living-room-relay-lights`. Interface A records use
`<name>.<network>.home.arpa`; short aliases may be CNAMEs to those records.
Client display names, DHCP reservations and DNS policies are separate objects.
Preserve existing names and reconcile MAC, lease and interface before editing.

## Capabilities

| Task | Approach and limits |
| --- | --- |
| Discovery and diagnostics | Read devices, clients, networks and health through MCP. Compare live leases, DNS and reachability; stale controller rows are inconclusive. |
| DHCP and client names | Session based client tools may expose fixed IP and display names. Verify each capability against the live UCG; an offline client may lack an active lease. |
| DNS aliases | The official API documents DNS policies including CNAME. Verify the console version, target and actual resolver answer separately. |
| VLAN and Wi-Fi | MCP offers network and WLAN controls. Check trunk membership, native VLAN, SSID mapping and the affected client path. These changes can disconnect management. |
| Recovery | Capture the specific configuration and independent access before changes. TP-Link and non-UniFi devices require their own tools; the UCG cannot configure their ports. |

The Networking repository also records Mac Docker tools and Unpoller. They
remain useful for local inspection and metrics; deploying them on PiServ is
unnecessary for this integration. The official Network API and MCP capability
descriptions are not proof of support on the current console.

## Activation

1. Verify the console identity and certificate from PiServ. Store the dedicated
   Network API key and local site administrator password in the operator vault.
2. Set the controller host, verified fingerprint and local username in the
   ignored Hermes vars file. Keep secrets out of the repository.
3. Use `hermes-unifi-network.yml` for a scoped deployment to an existing
   Hermes installation. To provision or rotate credentials, set
   `piserv_unifi_network_mcp_provision_credentials=true` and supply
   `piserv_unifi_network_mcp_api_key` and
   `piserv_unifi_network_mcp_password` through a protected Ansible vars source.
   The provisioning tasks publish root-owned files for the runtime group.
4. Run the scoped playbook with `--check`, then apply it after authorization.
   Configuration, policy, package, launcher or credential changes refresh
   the Gateway, dashboard and any active managed WebUI. An absent or stopped
   WebUI stays that way. Resolve foreign units and overrides before retrying.
   The playbook checks the WebUI listener and both read-only mounts against
   the published files. Rerunning repairs an interrupted WebUI restart.
   The scoped playbook requires an active Gateway and dashboard. The full
   Agent playbook reconciles an active Gateway with the installed policy
   and leaves initial startup to the separate Gateway playbook.
   Restart separately started interactive sessions to replace their MCP children.
   If activation fails, the scoped workflow restores the previous credentials
   and Hermes configuration, then refreshes the same set of consumers.
   An MCP package or launcher upgrade may remain after rollback. Always
   inspect it before retrying.
5. Check the live inventory, unconfirmed deletion preview and Hermes MCP
   discovery. Verify a real write only for an approved target with independent
   recovery access. The role does not create accounts or rotate vault entries.

## Change and recovery

For each change, obtain explicit approval of the target and impact. Capture
the current configuration and verify an independent management route before
changing VLANs, Wi-Fi, firewall, DHCP or management addressing. A second path
through the same AP or switch is not independent. Verify the precise resource,
DNS and connectivity from affected networks afterward. On uncertain outcome,
stop and inspect current state before any further write. Use the operator's
console or physical access for recovery; do not assume an automatic rollback.

## Home Assistant and Apple Home

The HA UniFi integration supports local users, presence and selected controls.
Use it for existing HA automations only after reviewing entity exposure; do not
give the Assist MCP broad network controls as a substitute for the Network MCP.
Review Settings > Devices & services for UniFi Network, HomeKit Bridge and
HomeKit Device. Their configuration is generally through the HA UI; preserve
existing pairings and bridge identifiers. Limit bridge exposure to intended
entities and check mDNS and allowed sessions across VLANs.

The existing Hermes path uses `hass-cli` and HA Assist MCP. Apple Home
verification uses the [acceptance runbook](hermes-home-apple-home.md) and
`homeclaw-cli` on the Mac. HomeClaw requires the running macOS app and HomeKit
permission; it cannot provide a reliable PiServ only path to Apple Home only
accessories. Some Home app items are not exposed by the public HomeKit API.
HomeClaw state and reachability are separate from HA state and bridge delivery.

For HA, check the UniFi integration's host, site, local account and TLS
settings in Devices & services. Review its enabled entities and any control
switches before exposing them to Assist. In HomeKit Bridge, review the entity
filter and exclusions before changing exposure. Use HomeKit Device only for
accessories paired into HA; do not remove and re-pair an existing bridge to
test discovery. Verify an intended noncritical entity in both HA and HomeClaw
using the existing acceptance procedure after approval.

## Validation

To test activation and rollback without a controller, follow the
[isolated WebUI fixture instructions](hermes-webui.md#local-regression-checks)
in a fresh container. Replace both Python test commands with
`HERMES_UNIFI_FIXTURE=1 /usr/bin/python3 ansible/tests/test-hermes-unifi-webui.py -v`.
The fixture uses real systemd mounts and synthetic Hermes services.

Run `ansible-playbook ansible/tests/test-unifi-network-mcp.yml -i localhost,`
for offline rendering and launcher policy checks. The role also tests live
device, client and network inventory and an unconfirmed deletion preview under
the Hermes identity. The preview must match the selected network and include
a token. No deletion is confirmed.

On 2026-12-28, the dedicated API key and local session returned HTTP 200.
The scoped deployment and Hermes UniFi and HA MCP probes passed. HomeKit
Bridge entries were loaded; no HA UniFi integration entry was present.
HomeClaw reported one ready home with a stale cache and its webhook disabled.
Apple Home delivery for individual entities remains unverified.

The Hermes chat also created, read and deleted a disabled test DNS record.
An independent MCP read confirmed that no matching record remained.
The full playbook passed in check mode after correcting the file toolset
validation. It reported six pending changes, which were not applied.
Review dashboard settings before applying the full playbook.
