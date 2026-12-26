# Freebox CLI and Iliadbox access

## Purpose

Install and operate the `fbx` command on PiServ for read-oriented Iliadbox
inventory, including DHCP configuration, leases, reservations, and LAN hosts.

## Installation

Apply the dedicated playbook from the controller:

```sh
ansible-playbook ansible/playbooks/freebox-cli.yml
```

The full PiServ installation imports the same playbook. It installs the latest
`freebox-cli` release by default for `admin` and exposes `/usr/local/bin/fbx`.
PiServ exposes the project-level setting as
`piserv_freebox_cli_package_version`, defaulting to `latest`. Set that project
variable to an exact SemVer in an inventory override when a reproducible pin is
required.

## One-time authorization

Authorization is an operator action and is intentionally not automated. On
PiServ, run:

```sh
fbx --host myiliadbox.iliad.it auth login
```

When the Iliadbox displays the authorization prompt, press the right-arrow
button. Confirm the saved session with:

```sh
fbx auth status
```

The long-lived application token is stored in
`/home/admin/.config/fbx/credentials.json`, which must remain private and
outside the repository. The CLI renews short-lived API sessions from that token;
the Iliadbox web password is not used by this API flow.

## Read-only inventory

```sh
fbx --json dhcp config
fbx --json dhcp leases
fbx --json dhcp static
fbx --json lan devices --all
```

The JSON output is suitable for a later inventory or reconciliation job. Treat
`fbx api PUT`, `POST`, and `DELETE` calls as configuration changes and require
an explicit operator decision before using them.

## Removal

The normal absent-state cleanup removes the installed package and wrapper while
preserving the operator-owned authorization profile. To remove the token file as
well, set `freebox_cli_remove_credentials=true` for the explicit removal run.
