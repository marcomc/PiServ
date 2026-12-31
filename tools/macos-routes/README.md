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

A root-owned lifecycle lock in `/var/run` serializes installation and removal.
It remains until reboot so concurrent operations always share the same lock
inode. The daemon's separate runtime lock is removed with the service.
