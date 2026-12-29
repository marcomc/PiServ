#!/usr/bin/env bash

set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
source_script="${repo_root}/scripts/verify-hermes-local-provider.sh"
work_dir="$(mktemp -d)"
trap 'rm -rf -- "${work_dir}"' EXIT

extract_function() {
  awk -v name="$1" '
    $0 == name "() {" { capture = 1 }
    capture { print }
    capture && /^}/ { found = 1; exit }
    END { if (!found) exit 1 }
  ' "${source_script}"
}

run_case() {
  local name=$1 started=$2 has_override=$3 created_dir=$4 unrelated=$5 status=$6 stop_fails=$7
  local reload_fails=${8:-false} remove_fails=${9:-false} workspace_fails=${10:-false} rmdir_fails=${11:-false}
  local case_dir="${work_dir}/${name}"
  local log_file="${case_dir}/systemctl.log"
  local harness="${case_dir}/harness.sh"
  local dropin_dir="${case_dir}/dropin"
  local override_path=""
  local result=0

  mkdir -p -- "${dropin_dir}" "${case_dir}/remote"
  : > "${log_file}"
  if [[ "${has_override}" == true ]]; then
    override_path="${dropin_dir}/proof.conf"
    printf 'proof\n' > "${override_path}"
  fi
  if [[ "${unrelated}" == true ]]; then
    printf 'unrelated\n' > "${dropin_dir}/other.conf"
  fi
  printf 'preserve\n' > "${case_dir}/unrelated"

  {
    printf '%s\n' '#!/usr/bin/env bash' 'set -euo pipefail'
    printf 'service_name=%q\n' hermes-local-model-fixture.service
    printf 'service_started_by_invocation=%q\n' "${started}"
    printf 'work_dir=%q\n' "${case_dir}/remote"
    printf 'runtime_dropin_dir=%q\n' "${dropin_dir}"
    printf 'runtime_dropin_path=%q\n' "${override_path}"
    printf 'runtime_dropin_dir_created=%q\n' "${created_dir}"
    printf 'stop_fails=%q\n' "${stop_fails}"
    printf 'reload_fails=%q\n' "${reload_fails}"
    printf 'remove_fails=%q\n' "${remove_fails}"
    printf 'workspace_fails=%q\n' "${workspace_fails}"
    printf 'rmdir_fails=%q\n' "${rmdir_fails}"
    cat <<'HARNESS'
systemctl() {
  printf '%s\n' "$*" >> "${MOCK_SYSTEMCTL_LOG}"
  [[ ( "$1" != stop || "${stop_fails}" != true ) &&
     ( "$1" != daemon-reload || "${reload_fails}" != true ) ]]
}
rm() {
  if [[ ( "${remove_fails}" == true && "${*: -1}" == "${runtime_dropin_path}" ) ||
        ( "${workspace_fails}" == true && "${*: -1}" == "${work_dir}" ) ]]; then
    return 7
  fi
  command rm "$@"
}
rmdir() {
  if [[ "${rmdir_fails}" == true ]]; then
    return 8
  fi
  command rmdir "$@"
}
HARNESS
    extract_function remove_limit_as_override
    extract_function cleanup
    printf 'exit_status() { return %q; }\n' "${status}"
    printf '%s\n' 'trap cleanup EXIT' 'exit_status'
  } > "${harness}"
  chmod 0700 "${harness}"
  MOCK_SYSTEMCTL_LOG="${log_file}" "${harness}" 2> "${case_dir}/stderr" || result=$?
  if [[ "${status}" -eq 0 && ( "${stop_fails}" == true || "${reload_fails}" == true ||
      "${remove_fails}" == true || "${workspace_fails}" == true || "${rmdir_fails}" == true ) ]]; then
    [[ "${result}" -ne 0 ]]
  else
    [[ "${result}" -eq "${status}" ]]
  fi
  if [[ "${stop_fails}" == true || "${reload_fails}" == true ||
        "${remove_fails}" == true || "${workspace_fails}" == true || "${rmdir_fails}" == true ]]; then
    grep -Fq 'Local-provider proof cleanup failed with status' "${case_dir}/stderr"
  else
    [[ ! -s "${case_dir}/stderr" ]]
  fi
  if [[ "${workspace_fails}" == true ]]; then
    [[ -d "${case_dir}/remote" ]]
  else
    [[ ! -e "${case_dir}/remote" ]]
  fi
  [[ "$(< "${case_dir}/unrelated")" == preserve ]]
  if [[ "${has_override}" == true ]]; then
    if [[ "${remove_fails}" == true ]]; then
      [[ -f "${override_path}" ]]
    else
      [[ ! -e "${override_path}" ]]
    fi
  fi
  if [[ "${created_dir}" == true && "${unrelated}" == false && "${remove_fails}" == false && "${rmdir_fails}" == false ]]; then
    [[ ! -e "${dropin_dir}" ]]
  else
    [[ -d "${dropin_dir}" ]]
  fi
  if [[ "${unrelated}" == true ]]; then
    [[ "$(< "${dropin_dir}/other.conf")" == unrelated ]]
  fi

  local expected="${case_dir}/expected.log"
  : > "${expected}"
  if [[ "${started}" == true ]]; then
    printf '%s\n' 'stop hermes-local-model-fixture.service' >> "${expected}"
  fi
  if [[ "${has_override}" == true || "${created_dir}" == true ]]; then
    printf '%s\n' 'daemon-reload' >> "${expected}"
  fi
  diff -u "${expected}" "${log_file}"
}

run_case untouched false false false true 0 false
run_case started_without_override true false false true 0 false
run_case preexisting_directory false true false true 1 false
run_case created_directory true true true false 0 false
run_case created_directory_with_unrelated true true true true 42 false
run_case partial_directory false false true false 70 false
run_case stop_failure true true true false 42 true
run_case reload_failure_after_success true true true false 0 false true
run_case reload_failure_after_error true true true false 42 false true
run_case removal_failure_after_success false true true false 0 false false true
run_case removal_failure_after_error false true true false 42 false false true
run_case stop_failure_after_success true true true false 0 true
run_case workspace_failure_after_success false true true false 0 false false false true
run_case workspace_failure_after_error false true true false 42 false false false true
run_case rmdir_failure_after_success false true true false 0 false false false false true
run_case rmdir_failure_after_error false true true false 42 false false false false true
