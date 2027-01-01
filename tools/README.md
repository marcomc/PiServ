# macOS PiServ tools

## Table of contents

- [Lifecycle](#lifecycle)
- [Ownership](#ownership)

## Lifecycle

From this directory, `make` shows the available commands. `make test`,
`make status`, `make install`, and `make remove` operate on both the client
tools and routing service. Aggregate installation and removal check both
components before changing either. Routing changes require administrator
authorization.

Pass an absolute `ROUTES_CONFIG` path to the first installation. Use the
`-client` or `-routes` targets to operate on one component. See
[macOS routing](macos-routes/README.md) and
[macOS Hermes clients](macos/README.md) for configuration and trust commands.

## Ownership

Tailscale, Hermes Desktop, existing SSH keys, system DNS and certificate trust
are shared resources. Aggregate removal leaves them in place.
