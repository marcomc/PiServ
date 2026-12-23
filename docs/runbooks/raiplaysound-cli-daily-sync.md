# RaiPlaySound CLI Daily Sync Runbook

## Table of Contents

- [Purpose](#purpose)
- [Status](#status)
- [Runtime Shape](#runtime-shape)
- [Install or Update](#install-or-update)
- [Config Management](#config-management)
- [Operate](#operate)
- [Validation](#validation)
- [Rollback](#rollback)
- [Evidence Log](#evidence-log)

## Purpose

Operate the PiServ `raiplaysound-cli-daily-sync` scheduled workload that writes
RaiPlaySound podcast output directly into the pCloud-backed podcast target.

## Status

The scheduled service was installed and validated on 2026-07-08. On
2026-12-23, the installed CLI reported 2.6.0, the user timer was active and
enabled, and the existing config specified `EMAIL_FORMAT="grouped"`. This
check did not run the daily sync or send email.

## Runtime Shape

| Item | Value |
| --- | --- |
| Runtime user | `admin` |
| CLI version | `2.6.0` reported by the active launcher |
| Runtime tree | `/home/admin/.local/share/raiplaysound-cli` |
| Command | `/home/admin/.local/bin/raiplaysound-cli-daily-sync` |
| Config | `/home/admin/.config/raiplaysound-cli/piserv-daily-sync.conf` |
| Log | `/home/admin/.local/state/raiplaysound-cli/daily-sync.log` |
| Service | `raiplaysound-cli-daily-sync.service` |
| Timer | `raiplaysound-cli-daily-sync.timer` |
| Schedule | Daily at 08:00 local time, randomized up to five minutes |
| Target | `/mnt/pcloud/My Music/Podcasts/raiplaypodcast` |
| Storage model | Direct write to the pCloud FUSE mount |

The service runs the pCloud health helper as `ExecStartPre`. If the pCloud
service, mount, target directory, or write/read/delete check fails, the sync
does not start.

New PiServ configs include non-secret email wiring that sends to local recipient
`root` through the system `msmtp` config. The existing live config has been
updated with the same non-secret keys.

## Install or Update

Run from the PiServ repository root:

```sh
ansible-playbook ansible/playbooks/raiplaysound-cli-daily-sync.yml
```

The playbook installs Debian dependencies, resolves the latest stable GitHub
release, runs the upstream `make install` path for `admin`, creates the PiServ
config when missing, installs the pCloud health helper, and manages the user
service/timer. To select a specific release, set
`raiplaysound_cli_release` in `ansible/playbooks/raiplaysound-cli-daily-sync.yml`
to its Git tag, for example `v2.5.0`.

The PiServ playbook selects the published `v2.6.0` release, which includes
the email layout options. Running the playbook installs that release.

## Config Management

PiServ uses create-only config management:

| Role variable | PiServ value | Effect |
| --- | --- | --- |
| `raiplaysound_cli_config_mode` | `create` | Create the config from role defaults when missing and preserve later direct edits |

`EMAIL_FORMAT` defaults to `grouped`. Change the existing config to `timeline`
for the date-based HTML layout or `text` for plain text only. The current PiServ
config explicitly sets `EMAIL_FORMAT="grouped"`.

Edit the active config directly on PiServ:

```sh
ssh admin@PiServ.local \
  'nano ~/.config/raiplaysound-cli/piserv-daily-sync.conf'
```

After editing, validate the next run manually:

```sh
ssh admin@PiServ.local \
  'systemctl --user start raiplaysound-cli-daily-sync.service'
```

If the config file is deliberately deleted, the next playbook run recreates it
from the `raiplaysound_cli` role defaults plus PiServ's non-secret partial
overrides for the podcast target, RSS base URL, and local mail summary wiring.

When overrides are needed, define only changed keys in `raiplaysound_cli_config`.
The role merges those partial values with `raiplaysound_cli_config_defaults`.

The PiServ config includes these mail keys:

```text
EMAIL_TO="root"
EMAIL_CONFIG="/etc/msmtprc"
EMAIL_FROM="operator@example.com"
EMAIL_FROM_NAME="PiServ RaiPlaySound"
EMAIL_SUBJECT_PREFIX="[PiServ raiplaysound-cli]"
MSMTP_BIN="/usr/local/bin/msmtp-system"
EMAIL_FORMAT="grouped"
```

`EMAIL_FORMAT` selects the daily sync email layout. `grouped` is the compact
HTML default, `timeline` groups episodes by date, and `text` sends only the
compact plain-text report. Edit the existing config directly to change it;
Ansible's create-only mode preserves that choice.

## Operate

Check the timer:

```sh
ssh admin@PiServ.local \
  'systemctl --user list-timers --all | grep raiplaysound || true'
```

Run the service manually:

```sh
ssh admin@PiServ.local \
  'systemctl --user start raiplaysound-cli-daily-sync.service'
```

Inspect service status:

```sh
ssh admin@PiServ.local \
  'systemctl --user status raiplaysound-cli-daily-sync.service --no-pager'
```

Follow the sync log:

```sh
ssh admin@PiServ.local \
  'tail -f ~/.local/state/raiplaysound-cli/daily-sync.log'
```

Verify pCloud health before a run:

```sh
scripts/check-pcloudcc-health.sh
```

## Validation

Expected successful service result:

```text
Process: ExecStartPre=...check-pcloudcc-health-remote.sh (status=0/SUCCESS)
Process: ExecStart=...raiplaysound-cli-daily-sync ... (status=0/SUCCESS)
```

First validated direct-write log ending before mail wiring:

```text
Favourites run completed: done=10, errors=0
EMAIL_TO is not configured; skipping email summary.
```

The first validated direct-write run wrote one new `seigradi` audio file and
refreshed metadata, feeds, cover assets, and the target index under the pCloud
mount.

Current email-summary validation uses the installed Python environment to call
only the mail-summary path with `dry_run=True`; it does not start a podcast
download and does not send email.

## Rollback

Stop and disable the timer:

```sh
ssh admin@PiServ.local \
  'systemctl --user disable --now raiplaysound-cli-daily-sync.timer'
```

Remove the user units if deliberately decommissioning the workload:

```sh
ssh admin@PiServ.local \
  'rm -f ~/.config/systemd/user/raiplaysound-cli-daily-sync.{service,timer}'
ssh admin@PiServ.local 'systemctl --user daemon-reload'
```

Rollback does not delete downloaded podcast files.

## Evidence Log

| Date | Check | Result |
| --- | --- | --- |
| 2026-07-08 | Install playbook | Passed; CLI, config, service, and timer installed |
| 2026-07-08 | Timer | Active and waiting for the next 08:00 run |
| 2026-07-08 | pCloud preflight | Passed with `pcloudcc_health=ok` |
| 2026-07-08 | Manual service run | Passed with `done=10`, `errors=0` |
| 2026-07-08 | Direct-write proof | New `seigradi` `.m4a` written under the pCloud target |
| 2026-07-08 | Email wiring | Existing live config now uses local `root` and `/usr/local/bin/msmtp-system` |
| 2026-07-08 | Email dry run | `send_email_summary(..., dry_run=True)` returned `0` without sending |
| 2026-10-24 | Ansible CLI refresh | Passed with `changed=1`, `failed=0`; source revision remained `dba70a4` |
| 2026-10-24 | Email-layout candidate | Installed from a separate local source snapshot and virtualenv; both launchers point to the candidate |
| 2026-10-24 | Email layout and MIME checks | `grouped`, `timeline`, and `text` passed with `dry_run=True`; no email or daily service run |
