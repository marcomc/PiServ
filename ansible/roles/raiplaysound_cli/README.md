# Ansible Role: raiplaysound_cli

Install RaiPlaySound CLI and optionally manage a user-scoped daily sync timer.

## Table of Contents

- [Purpose](#purpose)
- [Requirements](#requirements)
- [Role Variables](#role-variables)
- [Example Playbook](#example-playbook)
- [Behavior](#behavior)
- [Validation](#validation)
- [License](#license)

## Purpose

This role automates the validated RaiPlaySound CLI install path:

- install Debian runtime packages
- check out the RaiPlaySound CLI source
- run the project's standalone `make install` path for a runtime user
- write an environment-style config file
- optionally manage a user-scoped systemd service and timer

## Requirements

| Requirement | Value |
| --- | --- |
| Target OS | Debian-family OS |
| Ansible | `ansible-core >= 2.15` |
| Privilege escalation | Required |
| Network | Target must reach GitHub, Debian package repositories, and PyPI |

## Role Variables

| Variable | Default | Description |
| --- | --- | --- |
| `raiplaysound_cli_runtime_user` | `ansible_user`, with a remote fact or `root` fallback | User that owns the install |
| `raiplaysound_cli_source_dir` | `/opt/raiplaysound-cli` | Source checkout path |
| `raiplaysound_cli_repo_url` | GitHub repository URL | Source repository |
| `raiplaysound_cli_release` | `latest` | GitHub release tag to install, or `latest` to resolve the latest stable release |
| `raiplaysound_cli_latest_release_api` | GitHub API URL | Endpoint used to resolve `latest` |
| `raiplaysound_cli_expected_version` | empty | Optional version assertion |
| `raiplaysound_cli_config_path` | runtime user config dir | Config file path |
| `raiplaysound_cli_config_mode` | `managed` | Config behavior: `managed`, `create`, or `unmanaged` |
| `raiplaysound_cli_config_favorites` | `[]` | Favorites used by the default config |
| `raiplaysound_cli_config_defaults` | default CLI config map | Base config values |
| `raiplaysound_cli_config` | `{}` | Partial config overrides merged with defaults |
| `raiplaysound_cli_manage_user_timer` | `false` | Manage user service and timer |
| `raiplaysound_cli_timer_on_calendar` | `*-*-* 08:00:00` | Timer schedule |
| `raiplaysound_cli_service_exec_start_pre` | `[]` | Optional preflight commands |

See `defaults/main.yml` for the full variable set.

The role checks GitHub's latest-release API on each run when
`raiplaysound_cli_release: latest` is selected, then checks out that release's
tag. Set the variable to a release tag such as `v2.5.0` to install a specific
release. The source checkout is updated on each run so newly published tags are
available without changing the playbook.

## Example Playbook

```yaml
---
- name: Install RaiPlaySound CLI
  hosts: raspberry_pi
  gather_facts: true
  roles:
    - role: marcomc.raiplaysound_cli
      vars:
        raiplaysound_cli_runtime_user: podcast
        raiplaysound_cli_manage_user_timer: true
        raiplaysound_cli_config:
          TARGET_BASE: /srv/podcasts/raiplaysound
          FAVORITES: musicalbox,profili
          RSS_FEED: true
```

## Behavior

The role installs the CLI for the selected runtime user under that user's
`~/.local/share/raiplaysound-cli` tree, matching the upstream `make install`
workflow.

The role does not manage mail credentials. If email-related config values are
omitted, the daily sync command still runs and skips the email summary.

`raiplaysound_cli_config` is intentionally partial. Values set there override
matching keys from `raiplaysound_cli_config_defaults`; omitted keys keep their
role defaults.

For CLI 2.6.0 and later, `EMAIL_FORMAT` selects `grouped` (the default
compact HTML layout), `timeline` (HTML grouped by episode date), or `text`
(plain text only). Set it in `raiplaysound_cli_config` to override the
default. Create-only mode preserves an existing config file, including its
current email format.

Config management modes:

| Mode | Variables | Behavior |
| --- | --- | --- |
| Managed | `raiplaysound_cli_config_mode: managed` | Rewrite config on every role run |
| Create-only | `raiplaysound_cli_config_mode: create` | Create config when missing, preserve existing edits |
| Unmanaged | `raiplaysound_cli_config_mode: unmanaged` | Never write config; assert it exists when managing the timer |

Use `raiplaysound_cli_service_exec_start_pre` to gate scheduled writes on a
site-specific mount or storage health check.

## Validation

```sh
ANSIBLE_ROLES_PATH=.. ansible-playbook --syntax-check tests/test.yml
ansible-playbook -i localhost, -c local tests/test-email-format.yml
ansible-lint .
python3 tests/test_release_resolution.py
python3 tests/test_install_transition.py
```

## License

MIT. See `LICENSE`.
