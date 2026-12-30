#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/piserv-target.sh
source "${script_dir}/lib/piserv-target.sh"

config_path=${1:-"${script_dir}/hermes-home-apple-home.local.json"}

if [[ ! -f "${config_path}" ]]; then
  printf 'Configuration file not found: %s\n' "${config_path}" >&2
  exit 64
fi

api_url="$(jq --raw-output '.home_assistant_api_url' "${config_path}")"
entity_id="$(jq --raw-output '.entities[0].home_assistant_entity_id' "${config_path}")"
risk="$(jq --raw-output '.entities[0].risk // empty' "${config_path}")"

if [[ ! "${api_url}" =~ ^http://[A-Za-z0-9.-]+:[0-9]+/api$ ]]; then
  printf 'Unsupported Home Assistant API URL in %s\n' "${config_path}" >&2
  exit 64
fi
if [[ ! "${entity_id}" =~ ^(light|switch)\.[a-z0-9_]+$ ]]; then
  printf 'Unsupported reversible test entity in %s\n' "${config_path}" >&2
  exit 64
fi
if [[ "${risk}" != non-critical ]]; then
  printf 'The first configured entity must explicitly declare risk=non-critical.\n' >&2
  exit 64
fi

target="$(set -e; piserv_ssh_target)"
proof_run_id="$(date -u +%Y%m%d%H%M%S)-$$"
if [[ ! "${proof_run_id}" =~ ^[0-9]{14}-[0-9]+$ ]]; then
  printf 'Generated proof-run identifier is invalid: %s\n' "${proof_run_id}" >&2
  exit 64
fi
unit_name="hermes-home-assistant-restore-proof-${proof_run_id}"
audit_helper_remote="/run/${unit_name}-audit.py"
outer_runtime_seconds=1200
outer_stop_seconds=300
ssh_options=(
  -o BatchMode=yes
  -o ConnectTimeout=10
  -o ServerAliveInterval=5
  -o ServerAliveCountMax=2
)
helper_stage_attempted=false
unit_launch_attempted=false
foreground_ssh_pid=""
foreground_ssh_term_grace_attempts=20

terminate_foreground_ssh() {
  local attempt
  local pid=${foreground_ssh_pid}

  if [[ -z "${pid}" ]]; then
    return 0
  fi

  kill -TERM "${pid}" 2>/dev/null || true
  for (( attempt = 0; attempt < foreground_ssh_term_grace_attempts; attempt++ )); do
    if ! kill -0 "${pid}" 2>/dev/null; then
      break
    fi
    sleep 0.1
  done
  if kill -0 "${pid}" 2>/dev/null; then
    kill -KILL "${pid}" 2>/dev/null || true
  fi
  wait "${pid}" 2>/dev/null || true
  foreground_ssh_pid=""
}

interrupt_remote_launch() {
  local signal_status=$1

  trap - INT TERM
  terminate_foreground_ssh
  cleanup_remote_launch "${signal_status}"
}

cleanup_remote_launch() {
  local primary_status=${1:-$?}
  local cleanup_status=0

  trap - EXIT INT TERM
  if [[ "${unit_launch_attempted}" == true || "${helper_stage_attempted}" == true ]]; then
    # The validated local unit and helper names are intentionally expanded here.
    # shellcheck disable=SC2029
    if ! ssh "${ssh_options[@]}" "${target}" \
      "sudo timeout --kill-after=5s 30s /bin/bash -c 'cleanup_status=0; systemctl stop \"${unit_name}.service\" || cleanup_status=72; state=; for _attempt in {1..20}; do state=\$(systemctl show \"${unit_name}.service\" --property=ActiveState --value) || { cleanup_status=73; break; }; case \${state} in inactive|failed) break ;; esac; sleep 1; done; case \${state} in inactive|failed) ;; *) cleanup_status=73 ;; esac; systemctl reset-failed \"${unit_name}.service\" || { test \${cleanup_status} -ne 0 || cleanup_status=74; }; rm -f -- \"${audit_helper_remote}\" || { test \${cleanup_status} -ne 0 || cleanup_status=75; }; exit \${cleanup_status}'"; then
      cleanup_status=71
      printf 'Launch cleanup failed for unit %s and helper %s.\n' \
        "${unit_name}" "${audit_helper_remote}" >&2
    fi
  fi
  if (( primary_status == 0 && cleanup_status != 0 )); then
    primary_status=${cleanup_status}
  fi
  exit "${primary_status}"
}
trap cleanup_remote_launch EXIT
trap 'interrupt_remote_launch 130' INT
trap 'interrupt_remote_launch 143' TERM

helper_stage_attempted=true
# The validated local helper path is intentionally expanded here.
# shellcheck disable=SC2029
ssh "${ssh_options[@]}" "${target}" \
  "sudo install -o root -g root -m 0600 /dev/stdin '${audit_helper_remote}'" \
  <"${script_dir}/hermes_audit.py"
printf 'Starting isolated MCP backup-restore proof unit: %s\n' "${unit_name}"
unit_launch_attempted=true
# The validated local unit, API, entity, and helper values are expanded here.
# shellcheck disable=SC2029
ssh "${ssh_options[@]}" "${target}" \
  "sudo systemd-run --unit='${unit_name}' --wait --pipe --service-type=exec --property=RuntimeMaxSec=${outer_runtime_seconds}s --property=TimeoutStopSec=${outer_stop_seconds}s --setenv='PROOF_RUN_ID=${proof_run_id}' --setenv='HOME_ASSISTANT_API_URL=${api_url}' --setenv='HOME_ASSISTANT_ENTITY=${entity_id}' --setenv='HERMES_AUDIT_HELPER=${audit_helper_remote}' /bin/bash -s" <<'REMOTE' &
set -euo pipefail

source_home=/var/lib/hermes-agent
token_env_file="${source_home}/home-assistant-mcp.env"
managed_policy=/etc/hermes-agent/policies/smart-home-AGENTS.md
managed_dir=/usr/local/lib/hermes-agent/.hermes-managed
backup_helper=/usr/local/lib/hermes-agent/.hermes-agent-backup.py
managed_guard=/usr/local/lib/hermes-agent/.hermes-managed-guard.py
audit_helper="${HERMES_AUDIT_HELPER:?HERMES_AUDIT_HELPER is required}"
api_url="${HOME_ASSISTANT_API_URL:?HOME_ASSISTANT_API_URL is required}"
entity_id="${HOME_ASSISTANT_ENTITY:?HOME_ASSISTANT_ENTITY is required}"
proof_run_id="${PROOF_RUN_ID:?PROOF_RUN_ID is required}"
if [[ ! "${proof_run_id}" =~ ^[0-9]{14}-[0-9]+$ ]]; then
  printf 'Proof-run identifier has an invalid format: %s\n' "${proof_run_id}" >&2
  exit 64
fi
timestamp="$(date --utc +%Y%m%dT%H%M%SZ)"
work_dir="$(mktemp -d /run/hermes-home-assistant-restore.XXXXXX)"
backup_stage="${work_dir}/backup-stage"
evidence_dir="${work_dir}/evidence"
restore_home="${work_dir}/restore"
restored_user_config="${restore_home}/config.yaml"
restored_managed_dir="${work_dir}/.hermes-managed"
restored_archive="${evidence_dir}/backup.zip"
private_stage="${work_dir}/private-stage"
initial_state=""
restore_required=false
primary_deadline_seconds=600
operation_timeout_seconds=60
deadline_pid=""
active_inner_unit=""
inner_unit_sequence=0

on_primary_deadline() {
  printf 'Primary acceptance deadline exceeded; starting emergency cleanup.\n' >&2
  exit 124
}

trap on_primary_deadline TERM

stop_active_inner_unit() {
  local unit=${active_inner_unit}

  if [[ -z "${unit}" ]]; then
    return 0
  fi
  if ! timeout --kill-after=5s 30s systemctl stop "${unit}.service"; then
    printf 'Failed to stop nested Hermes unit %s before restoration.\n' \
      "${unit}" >&2
    return 1
  fi
  if systemctl is-active --quiet "${unit}.service"; then
    printf 'Nested Hermes unit %s remained active after stop.\n' "${unit}" >&2
    return 1
  fi
  systemctl reset-failed "${unit}.service" 2>/dev/null || true
  active_inner_unit=""
}

cleanup() {
  local primary_status=$?
  local cleanup_status=0

  if ! stop_active_inner_unit; then
    cleanup_status=70
  elif [[ "${restore_required}" == true && -n "${initial_state}" ]]; then
    if [[ "$(home_assistant_state)" != "${initial_state}" ]]; then
      restore_prompt="Hermes backup-restore MCP emergency cleanup ${timestamp}. Use only the home-assistant-assist MCP server. Restore only ${entity_id} to ${initial_state}, verify it, and touch nothing else."
      emergency_source="piserv-backup-restore-emergency-${timestamp}-$$"
      if ! run_protected_hermes \
        "${restore_home}" "${emergency_source}" "${restored_managed_dir}" "" \
        chat --query "${restore_prompt}" --quiet \
        --toolsets home-assistant-assist --max-turns 20 --source "${emergency_source}" \
        >"${work_dir}/emergency-restore.log" 2>&1; then
        cleanup_status=70
      elif ! export_and_validate_audit \
        "${restore_home}" "${emergency_source}" "emergency restoration" \
        "${initial_state}"; then
        cleanup_status=70
      elif [[ "$(home_assistant_state)" != "${initial_state}" ]]; then
        cleanup_status=70
      fi
    fi
  fi

  if [[ -n "${deadline_pid}" ]]; then
    kill "${deadline_pid}" 2>/dev/null || true
    wait "${deadline_pid}" 2>/dev/null || true
  fi

  if (( cleanup_status != 0 )); then
    timeout --kill-after=5s 30s \
      setfacl --remove user:hermes-agent "${work_dir}" 2>/dev/null || true
    timeout --kill-after=5s 30s chown -R root:root "${work_dir}"
    timeout --kill-after=5s 30s chmod -R go-rwx "${work_dir}"
    printf 'Emergency restoration failed; work directory preserved for inspection: %s\n' \
      "${work_dir}" >&2
  else
    timeout --kill-after=5s 30s rm -rf -- "${work_dir}"
  fi
  timeout --kill-after=5s 30s rm -f -- "${audit_helper}"
  if (( primary_status != 0 )); then
    printf 'Primary acceptance failure status: %d\n' "${primary_status}" >&2
  fi
  if (( cleanup_status != 0 )); then
    printf 'Cleanup failure status: %d\n' "${cleanup_status}" >&2
  fi
  if (( primary_status == 0 && cleanup_status != 0 )); then
    primary_status=${cleanup_status}
  fi
  exit "${primary_status}"
}
trap cleanup EXIT
umask 077
(sleep "${primary_deadline_seconds}"; kill -TERM "$$") &
deadline_pid=$!

if [[ ! -f "${token_env_file}" ]]; then
  printf 'MCP token environment file is missing.\n' >&2
  exit 65
fi

run_protected_hermes() {
  local hermes_home=$1
  local managed_directory=$3
  local writable_path=$4
  local command_status
  local read_write_paths=${hermes_home}
  shift 4
  local workspace="${hermes_home}/workspace"
  local codex_home="${hermes_home}/codex"

  test -f "${managed_policy}" || return 1
  test -d "${managed_directory}" || return 1
  test ! -L "${managed_directory}" || return 1
  test "$(realpath -e -- "${managed_directory}")" = "${managed_directory}" || return 1
  test "$(stat -c '%U:%G:%a' -- "${managed_directory}")" = 'root:hermes-agent:750' || return 1
  test -e "${hermes_home}/config.yaml" || return 1
  if [[ -n "${writable_path}" ]]; then
    test "${writable_path}" = "${backup_stage}" || return 1
    test -d "${writable_path}" || return 1
    test ! -L "${writable_path}" || return 1
    test "$(realpath -e -- "${writable_path}")" = "${writable_path}" || return 1
    test "$(stat -c '%U:%G:%a' -- "${writable_path}")" = 'hermes-agent:hermes-agent:700' || return 1
    read_write_paths+=" ${writable_path}"
  fi
  if [[ ! -e "${workspace}/AGENTS.md" ]]; then
    install -o hermes-agent -g hermes-agent -m 0600 /dev/null \
      "${workspace}/AGENTS.md" || return 1
  fi
  ((inner_unit_sequence += 1))
  active_inner_unit="hermes-restore-proof-${proof_run_id}-${inner_unit_sequence}"
  if systemd-run --quiet --wait --pipe --collect --service-type=exec \
    --unit="${active_inner_unit}" \
    --uid=hermes-agent \
    --property=RuntimeMaxSec=1min \
    --property=NoNewPrivileges=yes \
    --property=PrivateTmp=yes \
    --property=ProtectSystem=strict \
    --property=ProtectHome=yes \
    --property="ReadWritePaths=${read_write_paths}" \
    --setenv="HERMES_MANAGED_DIR=${managed_directory}" \
    --property="EnvironmentFile=${token_env_file}" \
    --property="BindReadOnlyPaths=${managed_policy}:${workspace}/AGENTS.md" \
    --property="RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" \
    --setenv="HOME=${hermes_home}" \
    --setenv="HERMES_HOME=${hermes_home}" \
    --setenv="CODEX_HOME=${codex_home}" \
    --working-directory="${workspace}" \
    -- hermes "$@"; then
    command_status=0
  else
    command_status=$?
  fi
  # systemd-run --wait has proven normal quiescence; cleanup handles interruption.
  active_inner_unit=""
  return "${command_status}"
}

export_and_validate_audit() {
  local hermes_home=$1
  local source_tag=$2
  local label=$3
  local expected_state=$4
  local export_path="${work_dir}/${source_tag}.jsonl"

  run_protected_hermes \
    "${hermes_home}" "${source_tag}" "${restored_managed_dir}" "" \
    sessions export - --format jsonl --source "${source_tag}" \
    --newer-than 5m --redact >"${export_path}"
  timeout --signal=TERM --kill-after=10s "${operation_timeout_seconds}" \
    python3 "${audit_helper}" --export "${export_path}" \
    --source "${source_tag}" --entity "${entity_id}" --label "${label}" \
    --expected-state "${expected_state}"
}

authenticate_restored_mcp_endpoint() {
  local expected_url

  expected_url="$(python3 - "${api_url}" <<'PY'
import sys
import urllib.parse

parsed = urllib.parse.urlsplit(sys.argv[1].rstrip("/"))
if (
    parsed.scheme not in {"http", "https"}
    or not parsed.netloc
    or parsed.username is not None
    or parsed.password is not None
    or parsed.query
    or parsed.fragment
    or parsed.path != "/api"
):
    raise SystemExit("invalid Home Assistant API endpoint")
print(urllib.parse.urlunsplit(
    (parsed.scheme.lower(), parsed.netloc.lower(), "/api/mcp", "", "")
))
PY
)"
  python3 - "${restored_user_config}" "${expected_url}" "${agent_uid}" <<'PY'
import os
import re
import stat
import sys

fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, "r", encoding="utf-8") as stream:
    info = os.fstat(stream.fileno())
    if not (stat.S_ISREG(info.st_mode) and info.st_uid == int(sys.argv[3])
            and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_size <= 16777216):
        raise SystemExit("Untrusted restored user configuration")
    lines = stream.read().splitlines()
in_servers = False
in_target = False
urls = []
for line in lines:
    if line == "mcp_servers:":
        in_servers = True
        in_target = False
        continue
    if in_servers and line and not line.startswith(" "):
        break
    if in_servers and re.fullmatch(r"  home-assistant-assist:", line):
        in_target = True
        continue
    if in_target and re.match(r"  [^ ]", line):
        break
    match = re.fullmatch(r"    url: (.+)", line)
    if in_target and match:
        value = match.group(1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in (chr(34), chr(39)):
            value = value[1:-1]
        urls.append(value)
if urls != [sys.argv[2]]:
    raise SystemExit("restored Home Assistant MCP endpoint identity mismatch")
PY
  run_protected_hermes \
    "${restore_home}" "mcp-test" "${restored_managed_dir}" "" \
    mcp test home-assistant-assist \
    >"${work_dir}/mcp-test.log" 2>&1
}

load_hass_mcp_token() {
  local line
  local assignment_count=0

  HASS_MCP_TOKEN=""
  while IFS= read -r line || [[ -n "${line}" ]]; do
    if [[ "${line}" =~ ^HASS_MCP_TOKEN=([A-Za-z0-9._~-]+)$ ]]; then
      ((assignment_count += 1))
      HASS_MCP_TOKEN="${BASH_REMATCH[1]}"
      continue
    fi
    printf 'MCP token environment file must contain only one data assignment.\n' >&2
    return 65
  done <"${token_env_file}"

  if (( assignment_count != 1 )) || [[ -z "${HASS_MCP_TOKEN}" ]]; then
    printf 'MCP token environment file must define HASS_MCP_TOKEN exactly once.\n' >&2
    return 65
  fi
  export HASS_MCP_TOKEN
}

home_assistant_state() {
  local curl_config
  local response

  curl_config="$(mktemp "${work_dir}/curl.XXXXXX")"
  chmod 0600 "${curl_config}"
  printf 'header = "Authorization: Bearer %s"\n' "${HASS_MCP_TOKEN}" >"${curl_config}"
  response="$(timeout --signal=TERM --kill-after=2s 15s \
    curl --config "${curl_config}" --fail --silent --show-error --max-time 10 \
    "${api_url}/states/${entity_id}")"
  rm -f -- "${curl_config}"
  timeout --signal=TERM --kill-after=2s 15s \
    jq --raw-output '.state' <<<"${response}"
}

load_hass_mcp_token

setfacl --modify user:hermes-agent:--x "${work_dir}"
install -d -o hermes-agent -g hermes-agent -m 0700 \
  "${backup_stage}" "${restore_home}" "${restore_home}/workspace"
install -d -o root -g root -m 0700 "${evidence_dir}"
# Stage authenticated root policy separately from the writable home. The archive
# writer runs as the service identity and can only read the root-owned stage.
agent_uid="$(id -u hermes-agent)"
agent_gid="$(id -g hermes-agent)"
install -d -o root -g hermes-agent -m 0750 "${private_stage}"
python3 -I - "${backup_helper}" "${source_home}" "${private_stage}" \
  "${managed_dir}" "${managed_guard}" "${agent_gid}" <<'PY_STAGE'
import os
import runpy
import sys
from pathlib import Path

helper, home, stage, managed, guard, gid = sys.argv[1:]
os.setegid(int(gid))
os.umask(0o027)
module = runpy.run_path(helper)
module["stage_private"](Path(home), Path(stage), Path(managed), Path(guard))
PY_STAGE
# The normal writer fixes the staging location under /run. Restrict this
# in-process override to the private proof directory and keep the same checks.
runuser -u hermes-agent -- python3 -I - "${backup_helper}" "${source_home}" \
  "${backup_stage}" "${private_stage}" <<'PY_BACKUP'
import runpy
import sys
from pathlib import Path

helper, home, output, stage = sys.argv[1:]
module = runpy.run_path(helper)
backup = module["backup"]
backup.__globals__["private_stage"] = lambda _: Path(stage)
backup(Path(home), Path(output), 1, Path(stage), require_overlay=True)
PY_BACKUP
staged_archive="$(find "${backup_stage}" -maxdepth 1 -type f -name 'hermes-backup-*.zip' -print -quit)"
if [[ -z "${staged_archive}" || -L "${staged_archive}" ]]; then
  printf 'Private Hermes backup archive was not produced.\n' >&2
  exit 66
fi
python3 -I - "${staged_archive}" "${restored_archive}" <<'PY_COPY'
import os
import pwd
import shutil
import stat
import sys

source, destination = sys.argv[1:]
fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
with os.fdopen(fd, "rb") as stream:
    before = os.fstat(stream.fileno())
    if not (stat.S_ISREG(before.st_mode) and before.st_uid == pwd.getpwnam("hermes-agent").pw_uid
            and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) == 0o600):
        raise SystemExit("Untrusted proof archive")
    output_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(output_fd, "wb") as output:
        shutil.copyfileobj(stream, output)
    after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise SystemExit("Proof archive changed while copying")
PY_COPY
rm -rf -- "${backup_stage}"
# Restore into an empty root-owned directory, then authenticate every policy
# file against the root-staged originals before exposing the overlay.
chown root:root "${restore_home}"
chmod 0700 "${restore_home}"
rmdir -- "${restore_home}/workspace"
python3 -I "${backup_helper}" restore "${restored_archive}" "${restore_home}"
mv -- "${restore_home}/.hermes-managed-overlay" "${evidence_dir}/.hermes-managed"
test ! -L "${evidence_dir}/.hermes-managed"
test "$(stat -c '%U:%G:%a' -- "${evidence_dir}/.hermes-managed")" = 'root:root:700'
for name in config.yaml tool-policy.json guard.py venv-state.yml; do
  restored="${evidence_dir}/.hermes-managed/${name}"
  case "${name}" in
    config.yaml|tool-policy.json) expected_metadata="0:${agent_gid}:640:1" ;;
    guard.py) expected_metadata="0:0:644:1" ;;
    venv-state.yml) expected_metadata="0:0:600:1" ;;
    *) printf 'Unexpected managed overlay file.\n' >&2; exit 67 ;;
  esac
  test -f "${restored}" && test ! -L "${restored}"
  test "$(stat -c '%u:%g:%a:%h' -- "${restored}")" = "${expected_metadata}"
  cmp --silent -- "${restored}" "${private_stage}/.hermes-managed-overlay/${name}"
done
mv -- "${evidence_dir}/.hermes-managed" "${restored_managed_dir}"
chgrp hermes-agent "${restored_managed_dir}"
chmod 0750 "${restored_managed_dir}"
authenticate_restored_mcp_endpoint

if ! grep --fixed-strings --quiet 'Tools discovered:' "${work_dir}/mcp-test.log"; then
  printf 'Restored Hermes home did not discover Home Assistant MCP tools.\n' >&2
  exit 67
fi

initial_state="$(home_assistant_state)"
case "${initial_state}" in
  on)
    desired_state=off
    ;;
  off)
    desired_state=on
    ;;
  *)
    printf 'Test entity is not in a reversible on/off state: %s\n' \
      "${initial_state}" >&2
    exit 68
    ;;
esac

action_prompt="Hermes backup-restore MCP acceptance test ${timestamp}. Use only the home-assistant-assist MCP server. You are authorized to change only ${entity_id} to ${desired_state}, verify its state, and touch nothing else."
action_source="piserv-backup-restore-action-${timestamp}-$$"
restore_required=true
run_protected_hermes \
  "${restore_home}" "${action_source}" "${restored_managed_dir}" "" \
  chat --query "${action_prompt}" --quiet \
  --toolsets home-assistant-assist --max-turns 20 --source "${action_source}" \
  >"${work_dir}/action.log" 2>&1
export_and_validate_audit \
  "${restore_home}" "${action_source}" "backup-restore action" \
  "${desired_state}"

if [[ "$(home_assistant_state)" != "${desired_state}" ]]; then
  printf 'Restored Hermes home did not apply the requested state.\n' >&2
  exit 69
fi

restore_prompt="Hermes backup-restore MCP cleanup ${timestamp}. Use only the home-assistant-assist MCP server. Restore only ${entity_id} to ${initial_state}, verify it, and touch nothing else."
restore_source="piserv-backup-restore-cleanup-${timestamp}-$$"
run_protected_hermes \
  "${restore_home}" "${restore_source}" "${restored_managed_dir}" "" \
  chat --query "${restore_prompt}" --quiet \
  --toolsets home-assistant-assist --max-turns 20 --source "${restore_source}" \
  >"${work_dir}/restore.log" 2>&1
export_and_validate_audit \
  "${restore_home}" "${restore_source}" "backup-restore cleanup" \
  "${initial_state}"

if [[ "$(home_assistant_state)" != "${initial_state}" ]]; then
  printf 'Restored Hermes home did not restore the original state.\n' >&2
  exit 70
fi
restore_required=false

printf 'HERMES_HOME_ASSISTANT_BACKUP_RESTORE_OK entity=%s tools=discovered\n' \
  "${entity_id}"
REMOTE
foreground_ssh_pid=$!
launch_status=0
wait "${foreground_ssh_pid}" || launch_status=$?
foreground_ssh_pid=""
if (( launch_status != 0 )); then
  exit "${launch_status}"
fi
