# 0022: Hermes UniFi Network integration

## Status

Superseded for installation by the user-owned MCP configuration and generic
uvx capability. [Decision 0021](0021-hermes-agent-delegation-mcp.md)
supersedes the separate delegated profile and its credential restrictions.
This record preserves the original integration rationale.

Activated on PiServ on 2026-12-28 for the 0.7.0 release candidate.
Live inventory and a Hermes DNS create, read and delete test passed.
Changes to operational network resources still require an approved target
and a recovery plan.

## Decision

Run the third party `sirkirby/unifi-mcp` Network server as a stdio child of
Hermes on PiServ. Install it through a dedicated Ansible role. The role defaults
to read only. The PiServ example requests writes and deletions with preview
tokens. Installation requires a verified console identity and credentials.
The upstream data-erasure gate is enabled with deletions. Do not grant the
delegated Hermes profile access to the UniFi credential directory.

The official local Network Integration API is the preferred source where
available. Its API key supports inventory and documented operations such as
DNS policies; the MCP also uses the controller session API for operations
whose fields or writes are not exposed by the official API. These interfaces
have different identifiers and compatibility guarantees. Verify each operation
against the installed Network version before enabling writes.

## Alternatives

| Option | Assessment |
| --- | --- |
| Official Network API | Local API key and version specific documentation; suitable for inventory and documented DNS policies. Verify actual endpoint coverage on the console. |
| Site Manager API | Cloud account and fleet scope; unnecessary for one local UCG and insufficient for local administration. |
| `sirkirby/unifi-mcp` | Broad Network tool catalog, local stdio, explicit read only and preview controls; requires session credentials for some operations. Its meta tools remain visible even when writes are denied. |
| `unifly` | Installed third party CLI with network, client, DNS, Wi-Fi and diagnostic commands. Its existing profile failed the credential check; a CLI wrapper would need a separate policy boundary. |
| Home Assistant UniFi | Useful for presence and selected controls; local user and entity permissions constrain coverage. It does not replace full network administration. |
| Ansible collections | `abn.unifi_network` covers declarative network, Wi-Fi, DHCP and firewall resources; `domnikl.unifi_network` focuses on API resources including DNS. They manage controller state, not the MCP runtime. Do not add them until a reviewed desired state is available. |

No official general purpose Ubiquiti Network CLI or MCP was identified in the
review. The Galaxy role search returned HTTP 503; available controller and
collection projects do not install this MCP runtime. The local role follows the
existing CLI installation pattern. Recheck Galaxy before publishing the role.

## Boundaries

Hermes uses its existing protected mode policy. A preview token proves a
preview occurred; it does not prove a human approved it. The agent policy
requires explicit approval for network changes and independent recovery access
for changes affecting management. The same runtime identity can read its
credentials, so this is not a hard human approval boundary. Stronger enforcement
would require a separate credential broker and authenticated approval service.

Home Assistant remains the gateway for smart home control. HomeKit Bridge
exports selected HA entities to Apple Home; HomeKit Device imports compatible
accessories into HA. HomeClaw remains an independent Mac observer and is not
required by Hermes. See the [runbook](../runbooks/hermes-network-administration.md).

## References

- [Official UniFi API guide](https://help.ui.com/hc/en-us/articles/30076656117655-Getting-Started-with-the-Official-UniFi-API)
- [Network API: connected clients](https://developer.ui.com/network/v11.1.61/getconnectedclientoverviewpage)
- [Network API: DNS policies](https://developer.ui.com/network/v10.6.106/dns-policies)
- [UniFi MCP Network configuration](https://github.com/sirkirby/unifi-mcp/blob/main/apps/network/docs/configuration.md)
- [UniFi MCP permissions](https://github.com/sirkirby/unifi-mcp/blob/main/docs/permissions.md)
- [Home Assistant UniFi](https://www.home-assistant.io/integrations/unifi/)
- [HomeKit Bridge](https://www.home-assistant.io/integrations/homekit/)
- [HomeClaw](https://github.com/omarshahine/HomeClaw)
