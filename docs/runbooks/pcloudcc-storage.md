# pCloud Console Client Storage Runbook

## Table of Contents

- [Purpose](#purpose)
- [Status](#status)
- [Preconditions](#preconditions)
- [Target Shape](#target-shape)
- [Client Installation](#client-installation)
- [Credential Bootstrap](#credential-bootstrap)
- [Credential Storage and Session Behavior](#credential-storage-and-session-behavior)
- [Deauthorization](#deauthorization)
- [Validation Plan](#validation-plan)
- [Health Checks](#health-checks)
- [Client Selection and Recovery](#client-selection-and-recovery)
- [Automation Follow-Up](#automation-follow-up)

## Purpose

Validate the official `pcloudcc` console client as PiServ's pCloud-backed
storage layer for scheduled podcast-producing jobs.

## Status

Client installation is complete on PiServ, including a local CLI patch that
adds TOTP and recovery-code prompts. Credential bootstrap with the real pCloud
account, pCloud mount validation, and podcast target write tests have passed.
User-scoped systemd startup, saved-auth service restart, and credential
permission hardening have passed. Reboot recovery, external pCloud visibility,
repeatable health-check automation, and scheduled workload integration have
passed.

## Preconditions

- PiServ is reachable as `admin@PiServ.local`.
- `admin` has sudo access.
- The pCloud account email is supplied by the operator during setup.
- The pCloud data region is European Union.
- The pCloud password is provided interactively during first login.
- If TOTP is enabled, use the patched CLI prompt documented below.
- No pCloud credentials are written into this repository.

## Target Shape

| Item | Decision |
| --- | --- |
| Backend | Official `pcloudcc` console client |
| Mount type | FUSE |
| Service manager | systemd user service |
| Runtime user | `admin` |
| pCloud account email | Operator-provided; do not store in docs |
| pCloud data region | European Union |
| Mount root | `/mnt/pcloud` |
| Podcast target | `/mnt/pcloud/My Music/Podcasts/raiplaypodcast` |
| Podcast producer | `raiplaysound-cli-daily-sync` |
| Credential bootstrap | Manual first login with `pcloudcc -p -s -t` as `admin` |
| Required preflight | Mount present, writable, and round-trip file test passes |
| Account scope | Existing user pCloud account with full pCloud access |

## Client Installation

The `pcloudcc` client was built and installed live on PiServ on 2026-07-08.

Observed install facts:

| Item | Value |
| --- | --- |
| Source repository | `https://github.com/pcloudcom/console-client.git` |
| Source revision | `980d2cadf670f1b14642c7dbe015f95bd2306175` |
| Desired client version | `2.0.1` |
| Source path | `/opt/pcloudcc/console-client` |
| Installed binary | `/usr/local/bin/pcloudcc` |
| Installed library | `/usr/local/lib/libpcloudcc_lib.so` |
| Help/version line | `pCloud console client v.2.0.1` |
| TOTP options | `--trustdevice`, `--recoverycode` |
| Mount directory | `/mnt/pcloud`, owned by `admin` |

Use the Ansible reproduction path:

```sh
ansible-playbook ansible/playbooks/pcloudcc-install.yml
```

The observed installation used version 2.0.1 at the revision recorded above.
The role now resolves `pcloudcc_release_version` and validates the installed
client against the version declared in the selected source.

The role applies a Debian 13 `arm64` source patch because the official source
contains x86 `-mtune=core2` compiler tuning and legacy C constructs rejected by
current Debian GCC. The patch removes the x86 tuning flag, relaxes GCC 14 C
diagnostics that block the legacy code, and fixes several pointer/conversion
sites needed for a successful `arm64` build.

The role also applies a CLI TOTP prompt patch because the upstream sync library
contains two-factor APIs but the console-client wrapper did not expose TOTP or
recovery-code entry.

After manual credential bootstrap, the role can harden saved pCloud state and
manage the user-scoped mount service. It does not store credentials.

## Authentication monitoring

The notification timer checks the pcloudcc user-service journal every five
minutes. On `BAD_LOGIN_TOKEN` it sends the recovery commands through the
system sendmail transport to the local `root` alias. Verify that the alias
routes to the intended inbox before deployment. An alert is sent once until
a healthy client status is observed. Delivery failures are retried on the next
check. An absent journal status does not establish authentication health.

Install only the notification components with

```sh
ansible-playbook ansible/playbooks/pcloudcc-notification.yml
```

Inspect the timer and its last execution with

```sh
systemctl status pcloudcc-auth-notify.timer
journalctl -u pcloudcc-auth-notify.service
```

The monitor reads journal status only. It never starts the client or changes
its database. A stopped service with a retained last token error can trigger
an alert. Journal rotation can remove the evidence before a check.

### Live notification validation

On 2026-12-18, the notification-only playbook was applied to PiServ. The
existing journal reported `BAD_LOGIN_TOKEN`. The timer became active and
enabled, the oneshot returned `0`, and the notification marker was created.
The system mail transport accepted the message. Inbox receipt was confirmed by the operator on
2026-12-18.

| Command | Result | Follow-up |
| --- | --- | --- |
| `ansible-playbook ansible/playbooks/pcloudcc-notification.yml` | Installed the helper and timer; a repeat run reported `changed=0` | Keep the timer enabled |
| `systemctl status pcloudcc-auth-notify.timer` | Active and enabled | Inspect the service journal if delivery fails |
| `systemctl start pcloudcc-auth-notify.service` | Exit `0`; marker unchanged on a repeated check | Recipient confirmed inbox receipt |

The monitor was validated with the client stopped and the mount absent.
The pCloud database, cache and recovery copy were left untouched. Complete
the manual login before resuming the mount.

## Credential Bootstrap

The official `pcloudcc` client documents `-s` / `--savepassword` as the
password persistence mechanism. Source and live database inspection show that
successful saved login stores a reusable `auth` token and `saveauth` flag, then
removes the saved `pass` entry. It does not document a password config file or
password environment variable.

Run first login manually on PiServ as `admin`:

```sh
sudo install -d -o admin -g admin -m 0755 /mnt/pcloud
pcloudcc -u "PCLOUD_ACCOUNT_EMAIL" -p -s -t -m /mnt/pcloud
```

`pcloudcc` prompts for the pCloud password and writes saved session state to
the local pCloud client database for the Unix user running the command. Do not
put the password in the command line, a systemd unit, an environment file,
Ansible variables, or this repository.

If TOTP is not enabled on the account, the non-TOTP form is:

```sh
pcloudcc -u "PCLOUD_ACCOUNT_EMAIL" -p -s -m /mnt/pcloud
```

Use `-r` / `--recoverycode` only when entering a pCloud recovery code instead
of an authenticator-app TOTP.

### TOTP Support

Observed on PiServ on 2026-07-08:

| Check | Result |
| --- | --- |
| Command | `pcloudcc -u "PCLOUD_ACCOUNT_EMAIL" -p -s -m /mnt/pcloud` |
| Client output | `LOGIN_REQUIRED`, then `Unrecognized status` |
| Mount state | `/mnt/pcloud` was not mounted |
| Client log | pCloud API error `2297 Two factor authentication required` |

The installed `pcloudcc` binary was patched and rebuilt on PiServ on
2026-07-08. It now exposes:

| Option | Purpose |
| --- | --- |
| `-t`, `--trustdevice` | Ask pCloud to trust PiServ after successful two-factor login |
| `-r`, `--recoverycode` | Treat the entered two-factor value as a recovery code |

The patched TOTP login passed on PiServ on 2026-07-08. The foreground client
mounted `/mnt/pcloud` as FUSE source `pCloud.fs`, and the podcast target passed
a write/read/delete test.

The console can print numeric events during initial scan:

| Event | Meaning |
| --- | --- |
| `1073741824` | `PEVENT_USERINFO_CHANGED` |
| `1073741825` | `PEVENT_USEDQUOTA_CHANGED` |

These are expected user/account metadata events. The upstream console wrapper
prints them numerically because it only formats file, folder, and share events.

After any failed TOTP login, stop the foreground `pcloudcc` process and remove
`/tmp/psync_err.log`; the log can contain authentication-derived material.

After first login succeeds, non-interactive startup should pass only the
mount point:

```sh
pcloudcc -m /mnt/pcloud
```

The PiServ user service runs that command as `admin` with no account email,
password, TOTP, or recovery code in the unit.

EU-region login has been validated live. No explicit region setting was needed
for the source-built client.

## Credential Storage and Session Behavior

Observed on PiServ on 2026-07-08 after service hardening:

| Check | Result |
| --- | --- |
| State directory | `/home/admin/.pcloud`, mode `0700` |
| State files | `/home/admin/.pcloud/data.db*`, mode `0600` |
| Service command | `/usr/local/bin/pcloudcc -m /mnt/pcloud` |
| Stored DB keys | `auth`, `saveauth`, `username` |
| Missing DB key | `pass` |
| Linger | `Linger=yes` for `admin` |

The saved `auth` token is sensitive. It is protected by Unix ownership and
permissions, not by a desktop keychain or repository-managed encryption.

Service restart was validated by stopping `pcloudcc.service`, auditing the DB,
starting the service again, and confirming `/mnt/pcloud` remounted as
`pCloud.fs` without a password, email, or TOTP prompt.

Expected long-running behavior:

| Scenario | Expected Behavior | Operator Action |
| --- | --- | --- |
| Normal restart | Saved auth token is reused | None |
| TOTP still trusted | No TOTP prompt during service start | None |
| pCloud invalidates token or device | Client moves back to login-required state | Stop service and rerun manual login |
| Password or 2FA settings change | Saved auth may be revoked | Rerun manual `-p -s -t` login |

The session should be treated as persistent but not permanent. TOTP is only
needed when pCloud requires a fresh login. The service is intentionally
non-interactive; if pCloud rejects saved auth, the operator must run:

```sh
systemctl --user stop pcloudcc.service
pcloudcc -u "PCLOUD_ACCOUNT_EMAIL" -p -s -t -m /mnt/pcloud
systemctl --user start pcloudcc.service
```

## Deauthorization

Use this when deliberately removing PiServ's trusted pCloud session:

```sh
systemctl --user stop pcloudcc.service
fusermount -u /mnt/pcloud || true
rm -f ~/.pcloud/data.db ~/.pcloud/data.db-shm ~/.pcloud/data.db-wal
systemctl --user start pcloudcc.service
systemctl --user is-active pcloudcc.service && exit 1 || true
```

Then revoke PiServ from the pCloud account's trusted devices or active sessions
through the pCloud account-security UI. After local cleanup and remote
revocation, the service must not remount until a fresh manual login is completed.

## Validation Plan

1. Install build prerequisites on PiServ.
2. Build `pcloudcc` from the official pCloud console-client source.
3. Run the patched TOTP bootstrap path for the current account. Done.
4. Run the manual first login with `-p -s -t` as `admin`. Done.
5. Start `pcloudcc` manually with `/mnt/pcloud` as the mount point. Done.
6. Confirm the mount appears in `findmnt`. Done.
7. Confirm `My Music/Podcasts/raiplaypodcast` exists under the mount. Done.
8. Write, read, and delete a small test file through the podcast target. Done.
9. Confirm the file appears in pCloud from another client. Done.
10. Wrap the mount in systemd without passing the pCloud password. Done.
11. Reboot PiServ and confirm the mount recovers without manual shell state.
    Done.
12. Run `raiplaysound-cli-daily-sync` with health-check gating. Done.

## Health Checks

Use the project wrapper from the repository root:

```sh
scripts/check-pcloudcc-health.sh
```

Or run the Ansible health-check entry point:

```sh
ansible-playbook ansible/playbooks/pcloudcc-health-check.yml
```

Minimum checks before any scheduled podcast job writes output:

```sh
target="/mnt/pcloud/My Music/Podcasts/raiplaypodcast"
findmnt --mountpoint /mnt/pcloud
test -d "${target}"
test -w "${target}"
test_payload="piserv-pcloudcc-$$(date +%s)"
printf '%s\n' "${test_payload}" > "${target}/.piserv-write-test"
grep -Fx "${test_payload}" "${target}/.piserv-write-test"
rm -f "${target}/.piserv-write-test"
```

The target path contains a space in `My Music`; quote it in shell commands.

## Client Selection and Recovery

The role defaults to `latest` within the selected generation, which defaults
to v2. Pin a version with `pcloudcc_release_version: "2.0.1"` or use a
constraint such as `"2.1.x"` or `"latest <=2.3"`. A full v2 commit SHA
can also be selected. V2 versions are resolved from the upstream 2.x source
history because upstream does not publish v2 release tags. The source patches
must apply cleanly. The role README lists supported constraints.

For an isolated v3 trial, set these values in inventory or pass them to the
installation playbook. Use a separate mount root for the trial.

```yaml
pcloudcc_major_version: 3
pcloudcc_release_channel: preview
pcloudcc_release_version: latest
pcloudcc_mount_root: /mnt/pcloud-v3-test
pcloudcc_manage_user_service: false
```

The role downloads the official ARM64 Debian package and verifies its
SHA-256. Use an exact tag such as `v3.0.0-preview-06` to pin it. Stable
requires an official stable v3 release. Notification support currently
requires preview-06; other releases require an explicit notification disable
until their IPC protocol is verified.

Run `pcloudcc-login` as the configured runtime user after installation.
For v3, open the URL printed by the client within the login timeout. The
isolated v3 home is `/var/lib/pcloud-cli/<user>`. The helper does not store a
password. For v2 recovery it backs up the database privately and clears only
the auth row after checking the last service status and receiving explicit
operator confirmation. Historical status may predate a manual login. If login fails,
it restores the previous auth row when no replacement exists and leaves the
service stopped. Inspect the service and mount before retrying.

V3 does not migrate the v2 database or pending uploads. Review the existing
queue and the selected mount before enabling the v3 service, then set
`pcloudcc_v3_queue_reviewed: true` and
`pcloudcc_manage_user_service: true`. Stop the previous client before changing
generations. A v2 rebuild or v3 package change also requires a stopped service
and an unmounted target. The first v2 run with the new revision marker may
require a rebuild. Preserve the v2 cache, database and recovery backup. A successful
v3 mount alone does not establish that the v2 queue has been processed.

The notification-only playbook must use the same client generation as the
installed user unit. Persist the selection in inventory. The playbook rejects
a mismatch when the unit exists.

The new helper and v3 path have been validated locally with fixtures and
upstream release metadata. Live login, FUSE mounting and queue migration remain
unverified. Do not apply a generation switch to PiServ without coordinating
the queue and mount transition.

## Automation Follow-Up

- Keep password bootstrap manual; automate only non-secret service settings.
