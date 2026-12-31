# macOS client tools

## Contents

- [Hermes Desktop launcher](#hermes-desktop-launcher)
- [PiServ CLI](#piserv-cli)
- [Certificate trust](#certificate-trust)
- [Commands](#commands)

## Hermes Desktop launcher

The launcher starts the signed Hermes Agent desktop app with
`NODE_USE_SYSTEM_CA=1`, so its Node runtime uses macOS trust for the PiServ
HTTPS certificate. It verifies the app signature and refuses to start a second
instance. First verify the server's public certificate fingerprint over trusted
SSH and explicitly trust it for SSL in the login keychain; see the
[Hermes Desktop runbook](../../docs/runbooks/hermes-webui.md).

The launcher expects `~/Applications/Homebrew/Hermes Agent.app`.
Quit Hermes before opening
`~/Applications/Hermes Agent (System Trust).command` in Finder.

## PiServ CLI

The interactive `hermes-piserv` wrapper connects over SSH and starts Hermes
as the service user. The managed zsh aliases make `hermes` use PiServ and
retain the bundled local CLI as `hermes-local`. Start a new shell after
installing or removing the aliases. The wrapper requires the existing SSH
configuration and does not install or remove SSH keys.
It uses the `piserv` SSH alias by default; set `PISERV_SSH_TARGET` to use
another configured SSH destination.

## Certificate trust

After obtaining the public certificate and independently checking its SHA-256
fingerprint over trusted SSH as described in the runbook, set
`HERMES_CERT_SHA256` to that fingerprint. `HERMES_CERT` can select another
certificate file. Set `HERMES_DESKTOP_HOST` to the verified Desktop hostname.

```sh
export HERMES_CERT_SHA256='verified fingerprint'
export HERMES_DESKTOP_HOST='hermes.example.home.arpa'
make trust-install
make trust-status
make trust-test
make trust-remove
```

Installation and removal use the macOS user trust domain and can prompt for
authorization. Removal explicitly revokes that user trust for all clients,
including trust originally configured outside this tool; use it only when that
is intended. It refuses to remove entries with additional policies and leaves
the certificate file and system-wide trust unchanged. Trust is managed
separately from the launcher and is not changed by `make remove`.

## Commands

Run these commands from this directory. `make` alone shows the help.

```sh
make install
make status
make test
make remove
```

`test` checks the shell scripts, then exercises installation and removal in
temporary homes with a simulated signature check. `status-desktop` verifies
the actual signed app. Use `install-desktop`, `status-desktop`, or
`remove-desktop` for the launcher alone; use the corresponding `-cli` targets
for the CLI and aliases. The tools refuse modified or symlinked files and
conflicting aliases. Byte-identical existing launchers and the explicitly
recognized legacy aliases are treated as managed; `remove` removes them.
Removing the launcher leaves the app and certificate
trust unchanged. Removing the CLI leaves the bundled local CLI and SSH keys
unchanged.

`make test-connection` separately checks SSH access and the PiServ Gateway;
the normal `test` target does not connect to PiServ.
