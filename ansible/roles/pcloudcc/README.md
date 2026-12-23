# Ansible Role: pcloudcc

Build and install the official pCloud console client on Raspberry Pi OS or
Debian.

## Table of Contents

- [Purpose](#purpose)
- [Requirements](#requirements)
- [Installation](#installation)
- [Role Variables](#role-variables)
- [Example Playbook](#example-playbook)
- [Supported Platforms](#supported-platforms)
- [Behavior](#behavior)
- [Task Layout](#task-layout)
- [Validation](#validation)
- [Release Notes](#release-notes)
- [License](#license)
- [Support](#support)

## Purpose

The role installs either the legacy pcloudcc v2 client from source or the
official pcloud-cli v3 ARM64 Debian package. It can manage a user systemd mount,
install an interactive recovery helper and enable authentication notifications.
Notifications are enabled by default and use the system mail transport.

Login remains an operator action. The role never stores a password or performs
an interactive login. V3 uses a separate state home and does not migrate the
v2 database, cache or pending uploads.

## Requirements

| Requirement | Value |
| --- | --- |
| Target hardware | Raspberry Pi or Debian-compatible `arm64` host |
| Target OS | Debian-family OS |
| Tested OS | Debian 13 / Raspberry Pi OS Trixie |
| Ansible | `ansible-core >= 2.15` |
| Privilege escalation | Required |
| Network | Target must reach GitHub and Debian package repositories |

## Installation

After the role is published to Ansible Galaxy:

```sh
ansible-galaxy role install marcomc.pcloudcc
```

Pinned install example:

```sh
ansible-galaxy role install marcomc.pcloudcc,0.1.0
```

Standalone role syntax validation:

```sh
ansible-playbook --syntax-check tests/test.yml
```

## Role Variables

| Variable | Default | Description |
| --- | --- | --- |
| `pcloudcc_major_version` | `3` | Client generation, `2` or `3` |
| `pcloudcc_release_channel` | `preview` for v3, `stable` for v2 | `stable` or `preview`; v2 supports stable only |
| `pcloudcc_release_version` | `latest` | Version constraint, exact v3 tag, or full v2 commit SHA |
| `pcloudcc_v3_sha256` | empty | Optional package checksum override |
| `pcloudcc_v3_queue_reviewed` | `false` | Confirm queue disposition before enabling the v3 service |
| `pcloudcc_v3_home` | `/var/lib/pcloud-cli/<user>` | Isolated v3 state home |
| `pcloudcc_switching_enabled` | `false` | Install both clients and enable the shared-mount switch |
| `pcloudcc_switch_v2_release_version` | `latest` | Legacy version selector when switching is enabled |
| `pcloudcc_switch_state_file` | `~/.local/state/pcloudcc/selected-version` | Private runtime selection |
| `pcloudcc_login_command` | `/usr/local/bin/pcloudcc-login` | Interactive recovery helper |
| `pcloudcc_auth_notification_enabled` | `true` | Enable the journal monitor and timer |
| `pcloudcc_auth_notification_recipient` | `root` | System mail recipient |
| `pcloudcc_runtime_user` | `ansible_user`, with a remote fact or `root` fallback | User that owns the checkout and mount root |
| `pcloudcc_install_root` | `/opt/pcloudcc` | Parent directory for pcloudcc source |
| `pcloudcc_source_dir` | `/opt/pcloudcc/console-client-<revision>` | Official source checkout path |
| `pcloudcc_repo_url` | pCloud console-client GitHub repository | Upstream source repository |
| `pcloudcc_version` | Resolved v2 version | Expected pcloudcc client version after install |
| `pcloudcc_repo_update` | `false` | Fetch or refresh an existing checkout |
| `pcloudcc_repo_force` | `false` | Allow Git to discard local checkout changes during updates |
| `pcloudcc_mount_root` | `/mnt/pcloud` | Mount point prepared for later pcloudcc use |
| `pcloudcc_patch_files` | Debian arm64 and CLI TOTP patches | Source patches applied before build |
| `pcloudcc_force_rebuild` | `false` | Rebuild even when `pcloudcc` is installed |
| `pcloudcc_harden_credentials` | `true` | Restrict the runtime user's `.pcloud` state tree |
| `pcloudcc_manage_user_service` | `false` | Manage a user-scoped systemd service |
| `pcloudcc_user_service_name` | `pcloud-cli.service` for v3, `pcloudcc.service` for v2 | User service name |
| `pcloudcc_user_service_enabled` | `true` | Enable the user service |
| `pcloudcc_user_service_state` | `started` | Desired user service state |
| `pcloudcc_enable_linger` | `true` | Enable linger for the runtime user |
| `pcloudcc_user_service_restart_sec` | `15` | Restart delay for the user service |
| `pcloudcc_build_jobs` | CPU count or `2` | Parallel make job count |
| `pcloudcc_expected_version_output` | `pCloud console client v.{{ pcloudcc_version }}` | Expected help/version output |
| `pcloudcc_apt_packages` | See `defaults/main.yml` | Debian packages required to build pcloudcc |

## Example Playbook

```yaml
---
- name: Install pcloudcc
  hosts: raspberry_pi
  gather_facts: true
  roles:
    - role: marcomc.pcloudcc
```

Override the source checkout path:

```yaml
---
- name: Install pcloudcc under a custom source path
  hosts: raspberry_pi
  gather_facts: true
  roles:
    - role: marcomc.pcloudcc
      vars:
        pcloudcc_install_root: /srv/build/pcloudcc
        pcloudcc_mount_root: /mnt/pcloud
```

## Supported Platforms

| Platform | Status |
| --- | --- |
| Debian 13 / Raspberry Pi OS Trixie on Raspberry Pi 5 `arm64` | Tested |
| Debian 12 / Raspberry Pi OS Bookworm `arm64` | Metadata-supported, not yet live-tested |

## Behavior

The default client is v3 on the preview channel until a stable v3 release
is selected explicitly. The default `latest` selects the highest version in
the selected generation and channel. Set `pcloudcc_major_version` to `2`
to select the legacy client and its stable channel.
The selector stays within that generation. V3 preview releases require the
`preview` channel.

| Selector | Meaning |
| --- | --- |
| `latest` | Highest available version |
| `2.x` or `2` | Highest version in the 2.x series |
| `2.1` or `2.1.x` | Highest version in the 2.1 series |
| `2.1.4` | Exact version |
| `latest <=2.3` | Highest version through 2.3.x |
| `>=2.1 <2.3` | Versions from 2.1.0 through 2.2.x |
| `^2.1.4` or `~2.1` | Compatible major or minor range |

Quote selectors in YAML, especially numeric versions and comparison operators.
V2 has no upstream release tags. The resolver reads the version declarations
in the first-parent history of `2.x` and selects the latest revision for the
matching version. Ansible creates and removes a temporary checkout on the
controller. The filter compares versions and selects the revision boundary.
Resolution also runs in check mode and requires access to the upstream Git
repository. A full commit SHA can also be selected. Versions absent from
that history fail clearly. Each revision has a separate checkout. The Debian
arm64 and TOTP patches must apply, and the installed version is checked against
the resolved source version.

For v3 the same constraints apply to official releases. An exact tag can be used, such as
`v3.0.0-preview-06`. The role verifies the ARM64 Debian package against the
release SHA-256 digest or the supplied override. Notifications currently support
only the verified preview-06 IPC protocol. Disable them explicitly for other
v3 releases until their protocol is validated. A stable v3 release must exist
to select `3` with `stable`. The preview uses browser-based authentication.

For an initial installation or a generation change, set
`pcloudcc_manage_user_service: false` and install the selected client. Run
the initial login as the runtime user. V2 requires the account email:

```sh
pcloudcc -u "PCLOUD_ACCOUNT_EMAIL" -p -s -t -m /mnt/pcloud
```

For v3, use the configured isolated home (substitute the configured user):

```sh
HOME=/var/lib/pcloud-cli/USER pcloud-cli auth login
```

Complete the password and TOTP prompts for v2 or open the URL printed by v3
within the login timeout. Stop any foreground mount before enabling the service.
The v2 recovery helper requires an existing saved user. Enable
service management only after checking the selected state and setting
`pcloudcc_v3_queue_reviewed: true` for v3. Stop the previous
service and verify the mount and queue before switching generations. A v2
rebuild or v3 package change also requires the running client to be stopped. V3 does not
consume the v2 queue. Keep the old state and recovery backups until migration
has been independently verified.

When a matching managed service exists, the helper stops it, performs login
and starts it again after successful login. For v2, it makes a private SQLite
backup and removes only the auth row when the last service status is
`BAD_LOGIN_TOKEN` and the operator confirms replacement. Historical status
cannot establish that the current token is still rejected. It refuses to clear auth when the evidence is missing or
inconsistent. On a failed login the helper restores the old auth row if no new
row was saved and attempts to restore the previously active service. A hard crash
may require inspecting the private backup.
The helper never stores a password. Notifications use this helper for recovery.

Example isolated v3 trial:

```yaml
pcloudcc_major_version: 3
pcloudcc_release_channel: preview
pcloudcc_release_version: latest
pcloudcc_mount_root: /mnt/pcloud-v3-test
pcloudcc_manage_user_service: false
```

Persist the same selection in inventory for the notification-only playbook.
Do not enable both generations on the same mount point.

## Shared Mount Switching

Set `pcloudcc_switching_enabled: true` with managed user services and v3 as
the initial default. The role installs both clients and units. The selected
version is preserved across deployments and reboots.

```sh
pcloudcc-switch --version 3
pcloudcc-login --version 3
```

Switching to v2 requires `pcloudcc-switch --version 2 --allow-v2-queue`.
This can replay old uploads, renames and deletions. The command requires
saved credentials and restores the previous service if the mount fails.
The login command without a version uses the saved selection. An explicit
version stops the selected client, runs interactive login for the target,
and enables the target after verifying its mount. A failed login attempts to
restore the previously active service when saved authentication remains usable.
To activate V2, acknowledge its pending queue explicitly.

```sh
pcloudcc-login --version 2 --allow-v2-queue
```

The switch never copies or removes either client's state. Review the legacy
queue before explicitly allowing v2 to start.

## Task Layout

`tasks/main.yml` is only an orchestrator. Scoped operations live in dedicated
task files:

| File | Scope |
| --- | --- |
| `validate-target.yml` | Debian-family `arm64` assertion |
| `packages.yml` | Build dependency packages |
| `resolve-version.yml` | Resolve the selected generation and release |
| `source.yml` | V2 source checkout, patches, and mount root |
| `install-v3.yml` | Verified v3 package and isolated state home |
| `login-helper.yml` | Install the interactive recovery helper |
| `build.yml` | pcloudcc build and install |
| `validate-install.yml` | Installed binary, library, and mount root validation |
| `credentials.yml` | Runtime user's `.pcloud` permission hardening |
| `user-service.yml` | Optional user-scoped systemd service management |

## Validation

Role validation:

```sh
ansible-playbook --syntax-check tests/test.yml
ansible-lint .
```

Role validation after Galaxy-style export:

```sh
ansible-playbook --syntax-check tests/test.yml
```

Live idempotence validation used during development:

```text
ansible-playbook site.yml
ansible-playbook site.yml
```

The second run should report `changed=0`.

## Release Notes

See [CHANGELOG.md](CHANGELOG.md).

Publication steps are documented in [docs/releasing.md](docs/releasing.md).

## License

MIT. See [LICENSE](LICENSE).

This role clones pCloud's upstream repository and carries a small build patch,
but it does not vendor or redistribute the full pCloud source code in the
Galaxy role package.

## Support

Use the repository issue tracker after the standalone public role repository is
created. pCloud account, service, and product issues should be directed to
pCloud support.
