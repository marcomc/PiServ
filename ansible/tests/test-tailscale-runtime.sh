#!/bin/sh
set -eu

fixture_dir=$(mktemp -d "${TMPDIR:-/tmp}/piserv-tailscale-test.XXXXXXXX")
chmod 0700 "${fixture_dir}"
fixture_file=''
trap 'for fixture_file in tailscale mode prefs.json check.log apply.log repeat.log; do if [ -f "${fixture_dir}/${fixture_file}" ]; then rm -- "${fixture_dir}/${fixture_file}"; fi; done; rmdir -- "${fixture_dir}"' EXIT
trap 'exit 1' HUP INT TERM
cp ansible/tests/fixtures/tailscale/tailscale "${fixture_dir}/tailscale"
printf '%s\n' '{"AdvertiseRoutes":["192.0.2.0/24"],"RouteAll":false,"NoSNAT":false}' > "${fixture_dir}/prefs.json"

for initial_mode in off nodivert; do
  printf '%s\n' "${initial_mode}" > "${fixture_dir}/mode"
  ansible-playbook -i localhost, ansible/tests/test-tailscale-runtime.yml \
    --check -e "tailscale_fixture_dir=${fixture_dir}" > "${fixture_dir}/check.log"
  actual_mode=$(cat "${fixture_dir}/mode")
  test "${actual_mode}" = "${initial_mode}"
  grep -Eq 'changed=[1-9][0-9]*' "${fixture_dir}/check.log"
  ansible-playbook -i localhost, ansible/tests/test-tailscale-runtime.yml \
    -e "tailscale_fixture_dir=${fixture_dir}" > "${fixture_dir}/apply.log"
  actual_mode=$(cat "${fixture_dir}/mode")
  test "${actual_mode}" = on
  grep -Eq 'changed=[1-9][0-9]*' "${fixture_dir}/apply.log"
  ansible-playbook -i localhost, ansible/tests/test-tailscale-runtime.yml \
    -e "tailscale_fixture_dir=${fixture_dir}" > "${fixture_dir}/repeat.log"
  grep -Eq 'changed=0[[:space:]]+unreachable=0[[:space:]]+failed=0' "${fixture_dir}/repeat.log"
done
# Each subnet-router preference must report drift in check mode without writes.
printf '%s\n' on > "${fixture_dir}/mode"
for fixture_scenario in routes accept_routes snat; do
  case "${fixture_scenario}" in
    routes) fixture_prefs='{"AdvertiseRoutes":[],"RouteAll":false,"NoSNAT":false}' ;;
    accept_routes) fixture_prefs='{"AdvertiseRoutes":["192.0.2.0/24"],"RouteAll":true,"NoSNAT":false}' ;;
    snat) fixture_prefs='{"AdvertiseRoutes":["192.0.2.0/24"],"RouteAll":false,"NoSNAT":true}' ;;
    *) exit 1 ;;
  esac
  printf '%s\n' "${fixture_prefs}" > "${fixture_dir}/prefs.json"
  ansible-playbook -i localhost, ansible/tests/test-tailscale-runtime.yml \
    --check -e "tailscale_fixture_dir=${fixture_dir}" > "${fixture_dir}/check.log"
  actual_prefs=$(cat "${fixture_dir}/prefs.json")
  test "${actual_prefs}" = "${fixture_prefs}"
  grep -Eq 'changed=[1-9][0-9]*' "${fixture_dir}/check.log"
done
printf '%s\n' 'Tailscale fixture passed: check, convergence, idempotence, and preference drift.'
exit 0
