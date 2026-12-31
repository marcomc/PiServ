# macOS routing tools

## Table of contents

- [Requirements](#requirements)
- [Configuration](#configuration)
- [Lifecycle](#lifecycle)
- [Ownership](#ownership)

## Requirements

Run on macOS with a service name that resolves through the effective system DNS
and a certificate trusted by macOS. A normal LAN connection works with
Tailscale off. For remote access, sign in to Tailscale and accept the intended
peer's advertised routes and DNS. Installation and removal require administrator
authorization and coordination with the owner of the active routes.

## Configuration

Create a JSON file outside the bundle using verified deployment names. The
peer is the Tailscale DNS label and the service is its fully qualified DNS
name. This example uses placeholders.

```json
{
  "peer": "peer",
  "service": "service.peer.example"
}
```

Set `ROUTES_CONFIG` to the absolute path for the first installation. Subsequent
commands use the installed configuration by default.

## Lifecycle

| Command | Effect |
| --- | --- |
| `make` | Show help |
| `make test` | Run offline tests and validate the plist |
| `make plan ROUTES_CONFIG=/path/to/config.json` | Verify current paths without changes |
| `make install ROUTES_CONFIG=/path/to/config.json` | Install or update with administrator approval |
| `make status` | Inspect the managed service |
| `make remove` | Stop the service and remove its owned routes and files |

The helper uses system DNS and verifies HTTPS with normal certificate
validation. When an authenticated Tailscale route is selected, it can install
a single host route over a separately verified LAN interface. It removes its
own override when the address or LAN path changes and checks the actual
fallback. With Tailscale off it leaves ordinary LAN routing alone. Missing or
ambiguous system DNS, untrusted TLS and unavailable paths are reported.

The helper never publishes or changes DNS resolver files. Configure system
DNS separately if it does not resolve the service correctly.

## Ownership

The lifecycle owns the `com.marcomc.home-local-routes` daemon, its helper,
configuration and recorded host routes. Installed file hashes are checked
against the root-owned installation receipt before changes. Removal checks
route ownership before stopping the daemon. An older installation or existing
resolver ownership state requires a separately reviewed transition. Preserve
that state and do not install a second copy under another label.

macOS does not expose a creator identity for a routing-table entry. The helper
therefore verifies the explicit static host-table row, destination, gateway and
interface before deleting a recorded route. An external replacement with the
same tuple is indistinguishable from the helper's route at the OS boundary and
remains an operational limitation. A changed tuple or an inspection failure
preserves state and stops for review. Incomplete or duplicate lookup fields and
malformed or duplicate rows for the target address are also treated as unknown,
even when unrelated table rows are valid.

A root-owned private directory under `/var/db` holds the lifecycle lock,
runtime lock and route state. The lifecycle lock remains in place so concurrent
operations always share the same inode. The runtime lock is removed with the
service.

An interrupted or failed route addition may leave a pending record. If the
route matches that record, the helper stops without claiming or deleting it.
Review the actual route and pending record manually before recovery. A failed
installation restores verified prior files and reloads the prior daemon when
possible. Any rollback failure is reported for operator review.
