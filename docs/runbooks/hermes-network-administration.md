# Hermes network administration

## Table of contents

- [Scope](#scope)
- [Topology and naming](#topology-and-naming)
- [Capabilities](#capabilities)
- [Activation](#activation)
- [Change and recovery](#change-and-recovery)
- [Home Assistant and Apple Home](#home-assistant-and-apple-home)
- [Validation](#validation)
- [Regression coverage changes](#regression-coverage-changes)

## Scope

Network administration uses the controller or a client appropriate to each
device. Users may configure a UniFi Network MCP client in their private Hermes configuration.
PiServ and Hermes do not require a UniFi controller.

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

Hermes resolves bare `uvx` through its managed package store on supported
platforms. Configure MCP servers manually in the private Hermes user
configuration. For Python packages, use `uvx` as the command and specify the
desired package version in the arguments.
Review the package's permissions and configure credentials through an appropriate
private mechanism. Preserve any existing client installation and credentials.

The Agent playbook does not install a UniFi package, write its credentials,
edit user MCP entries, or restart services for connector changes. Restart the
affected consumer after an authorized configuration change. Verify the
intended controller and tool catalog separately.

## Recovering an existing user-owned connector

The existing connector may still reference
`/usr/local/bin/unifi-network-mcp`. Retaining its configuration alone cannot
restore that executable on a clean host. The Agent playbook does not migrate
it or remove the old installation.

The preferred path is a one-time operator-approved update to the existing
connector after verifying that Hermes can resolve `uvx`. Keep the old launcher
and runtime until the replacement and a clean restore have been verified.

1. Take a fresh private Hermes backup and verify that the user configuration
   and the separately registered credential files can be restored. Record
   the current connector identity and launcher metadata without printing
   configuration or credential contents. Preserve the current launcher and
   its runtime through a verified recovery source for rollback.
2. Have the operator verify the installed package version, interpreter and
   effective launcher policy locally. The previous launcher supplies the
   controller host and site, controller type, TLS verification and optional
   fingerprint, deferred initialization, WebSocket setting, permission mode,
   preview requirement, read-only and deletion gates, redaction, and optional
   username. Preserve the actual values and credential-file references.
   Do not substitute defaults or copy secret values into the connector.
   The retired launcher used `UNIFI_NETWORK_HOST`,
   `UNIFI_NETWORK_SITE`, `UNIFI_NETWORK_CONTROLLER_TYPE`,
   `UNIFI_NETWORK_VERIFY_SSL`, `UNIFI_NETWORK_SSL_FINGERPRINT` when set,
   `UNIFI_DEFER_CONTROLLER_INIT`, `UNIFI_NETWORK_WEBSOCKET_ENABLED`,
   `UNIFI_NETWORK_TOOL_PERMISSION_MODE`, `UNIFI_NETWORK_REQUIRE_PREVIEW_TOKEN`,
   `UNIFI_NETWORK_READ_ONLY`, `UNIFI_POLICY_NETWORK_DESTRUCTIVE`,
   `UNIFI_POLICY_NETWORK_DELETE` and `UNIFI_NETWORK_REDACT_SENSITIVE_FIELDS`.
   The API key and optional password were referenced through
   `UNIFI_NETWORK_API_KEY_FILE` and `UNIFI_NETWORK_PASSWORD_FILE`.
   Preserve `UNIFI_NETWORK_USERNAME` when present. Confirm the installed
   launcher's actual settings before updating.
3. Update only the existing connector through a supported configuration
   interface or an atomic operator edit. Use `uvx`
   with arguments `--from`, `unifi-network-mcp==<verified-version>`,
   `unifi-network-mcp`. Native uv defaults use the Hermes subprocess HOME
   and `.cache/uv` without a connector-specific cache setting. Check for
   existing user uv or XDG overrides before relying on that location.
   Preserve other connector fields,
   user settings and file-based credential references. Recheck that no
   concurrent user edit occurred before publishing. Retain the previous
   private configuration for rollback.
4. Verify the effective environment and policy against the old launcher
   locally, reporting only pass/fail for sensitive values. Hermes filters
   subprocess environments, so confirm the intended cache and policy reach
   the package. A direct uvx launch does not reproduce the launcher's exact
   environment allowlist. If that boundary is required, retain the launcher
   and its verified runtime until an equivalent approach is approved.
5. Under the Hermes identity, use read-only MCP discovery for the existing
   connector and compare the tool catalog and policy with the baseline.
   Verify the credential paths remain readable without displaying contents.
   Restart only the affected consumer if needed and authorized. Roll back the
   connector from the private copy if discovery or policy checks fail.

The Hermes package manager owns its uv toolchain. Tasks delegated through the
[SSH endpoint](hermes-delegation-mcp-ssh.md) run in the primary Gateway with
its enabled connectors and permissions. Review authorized keys before
enabling a connector that can change network state.

For a clean-host restore, restore the private configuration and credential
files with their recorded ownership and permissions, restore the Hermes
managed tool store or provision it with Hermes PM, and repeat discovery with
an empty standard uv cache. Verify the pinned package source is available. If
retaining the legacy connector, restore and verify the launcher **and** its
complete compatible virtual environment before starting Hermes.

The generic external-artifact backup list can preserve an exact protected
regular launcher file and its metadata when the backup identity can read it.
It cannot recursively capture a virtual environment or follow a launcher
symlink. Register credential files separately through the private external-file
list. Restore registered artifacts into the isolated restore directory first,
check their inventory, metadata and contents privately, then have an
administrator restore approved files to their recorded paths. A launcher
alone is insufficient. Retain a compatible, verified runtime recovery source
or a separately tested package and dependency reconstruction procedure.

Validate the isolated restore by checking the external-artifact inventory
under `.hermes-external-artifacts/inventory.json` and the private credential
inventory under `.hermes-external-files/inventory.json`. Compare restored
file contents and ownership, group and mode privately with the source.
Check the launcher executable and its interpreter and package dependencies.
For the migrated path, start with an empty uvx cache and run
`hermes mcp get unifi-network --probe --json` as the Hermes identity with
the service environment. Inspect only the probe status and tool names.
Compare the effective policy and catalog with the approved baseline.
A successful discovery does not verify controller writes.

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

Check the effective service environment and the intended MCP server separately.
Use a read-only inventory request to verify the configured controller. A
successful package launch alone does not establish controller access.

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

## Regression coverage changes

The dedicated UniFi installer and its activation fixtures have been retired.
The Agent managed-overlay tests retain user connector preservation and
selection checks. The shared WebUI/Gateway fixture retains service policy
checks. Verify a delegated read through the configured Gateway and match the
requested resource to the recorded tool call before enabling writes.
