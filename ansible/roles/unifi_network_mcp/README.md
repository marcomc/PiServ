# UniFi Network MCP role

## Table of contents

- [Requirements](#requirements)
- [Credentials](#credentials)
- [Usage](#usage)
- [Policy](#policy)

## Requirements

Debian 13 or later with Python 3.13 or later, root privileges, and access to
PyPI. The role installs the Network server in a dedicated virtual environment.
It requires an existing runtime account and operator-provisioned credentials.

## Credentials

Provide a root-owned `/etc/unifi-network-mcp` directory with mode `0750` and
the runtime group as its group. Place the API key in `api-key`, owned by root
with that group and mode `0640`. For session operations also provide
`password` with the same metadata and set `unifi_network_mcp_username`.
The role checks access without reading or changing the secret contents.

Run `/usr/local/bin/unifi-network-mcp --check-credentials` as the runtime
user to check the installed launcher's credential paths. The probe opens
each required file, validates its metadata and closes it without reading it.
It prints `credentials-ok` on success and never starts MCP or contacts UniFi.

## Usage

Pass `unifi_network_mcp_host` as a hostname or IPv4 address without a scheme,
`unifi_network_mcp_runtime_user` and `unifi_network_mcp_credential_group`.
The default site is `default`. Set `unifi_network_mcp_version` to an exact
release or leave it at `latest`. The minimum supported release is 0.64.1.
The default trusts the upstream publisher and release channel to supply
code for privileged installation. Pin a reviewed version to prevent automatic
upgrades.

The launcher is `/usr/local/bin/unifi-network-mcp` and uses stdio.

TLS verification is enabled by default. For a self signed console certificate,
provide a verified SHA-256 certificate fingerprint in
`unifi_network_mcp_ssl_fingerprint`. A configured fingerprint takes precedence
over normal certificate verification in the upstream server.

## Policy

The launcher defaults to read only. Enabling `unifi_network_mcp_allow_writes`
requires a local username and password file. Writes require a preview token.
Set `unifi_network_mcp_allow_deletes` to enable deletion and the upstream
data-erasure gate as well.
Upstream policy is enforced by the MCP server and
does not replace operator approval or independent recovery access.
