#!/usr/bin/env bash

set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
role_root="${repo_root}/ansible/roles/hermes_agent"
overlay_task="${role_root}/tasks/configure-managed-overlay.yml"
validate_path="${role_root}/tasks/validate-install.yml"
catalog_path="${role_root}/tasks/validate-tool-catalog.yml"

require_literal() {
  grep --fixed-strings --quiet -- "$1" "$2"
}

for value in \
  'dest: "{{ hermes_agent_managed_config_path }}"' \
  'owner: root' \
  'group: "{{ hermes_agent_group }}"' \
  'mode: "0640"' \
  'no_log: true'; do
  require_literal "${value}" "${overlay_task}"
done

for value in \
  'hermes_agent_managed_config_state.stat.isreg' \
  'not hermes_agent_managed_config_state.stat.islnk' \
  "hermes_agent_managed_config_state.stat.pw_name == 'root'" \
  'hermes_agent_managed_config_state.stat.gr_name == hermes_agent_group' \
  "hermes_agent_managed_config_state.stat.mode == '0640'"; do
  require_literal "${value}" "${validate_path}"
done

for consumer in \
  "${role_root}/templates/hermes-agent-dashboard.service.j2" \
  "${role_root}/templates/hermes-gateway.service.j2"; do
  require_literal 'User={{ hermes_agent_user }}' "${consumer}"
  require_literal 'Environment=HERMES_MANAGED_DIR={{ hermes_agent_managed_dir }}' "${consumer}"
  require_literal '.hermes-managed-guard.py {{ hermes_agent_managed_dir }}' "${consumer}"
done
require_literal "\"--uid={{ hermes_agent_user }}\"" "${catalog_path}"
require_literal "\"--gid={{ hermes_agent_group }}\"" "${catalog_path}"
require_literal "\"--setenv=HERMES_MANAGED_DIR={{ hermes_agent_managed_dir }}\"" "${catalog_path}"

apple="${repo_root}/scripts/verify-hermes-home-apple-home.py"
restore="${repo_root}/scripts/verify-hermes-home-assistant-backup-restore.sh"
require_literal "MANAGED_DIR = \"/usr/local/lib/hermes-agent/.hermes-managed\"" "${apple}"
require_literal 'HERMES_MANAGED_DIR=' "${restore}"
require_literal 'cmp --silent --' "${restore}"
if grep --fixed-strings --quiet -- '.hermes-config.yaml' "${apple}" "${restore}"; then
  printf '%s\n' 'Recovery harnesses must use native managed policy.' >&2
  exit 1
fi
