# Freebox CLI role

## Table of Contents

- [Requirements](#requirements)
- [Role variables](#role-variables)
- [Authorization](#authorization)

Install the pinned [`freebox-cli`](https://github.com/KevinGallaccio/freebox-cli)
package and expose its `fbx` command for a selected runtime user. The role does
not create or copy Iliadbox credentials; the operator performs the one-time
front-panel authorization after deployment.

## Requirements

- Debian-based Linux with `python3-venv` available from APT.
- A runtime user with a real home directory.
- Network access to the Iliadbox when the command is used.

## Role variables

| Variable | Default | Description |
| --- | --- | --- |
| `freebox_cli_state` | `present` | Install or remove the CLI. |
| `freebox_cli_runtime_user` | empty | User that owns the pipx environment and API profile. |
| `freebox_cli_runtime_group` | empty | Group for the runtime files. |
| `freebox_cli_runtime_home` | empty | Exact passwd database home for the runtime user. |
| `freebox_cli_package_version` | `latest` | PyPI release policy, or an exact SemVer pin. |
| `freebox_cli_remove_credentials` | `false` | Remove the operator-owned API profile during removal. |

The role installs the selected release in a root-owned virtual environment under
`/usr/local/lib/freebox-cli`, creates the private `~/.config/fbx` directory,
and publishes a root-owned wrapper at `/usr/local/bin/fbx`. It preserves the
authorization directory and removes only `credentials.json` when
`freebox_cli_remove_credentials` is explicitly enabled.

## Authorization

After the playbook completes, run the command as the runtime user and press the
right-arrow button on the Iliadbox display:

```sh
fbx --host myiliadbox.iliad.it auth login
fbx auth status
```

The API token remains in the runtime user's private `~/.config/fbx` directory.
Do not put that file in Git or copy it into Ansible variables.
