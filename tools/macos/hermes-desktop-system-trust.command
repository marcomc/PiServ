#!/bin/sh
# Launch the signed Hermes app with macOS trust for its Node runtime.
set -eu

app="${HOME}/Applications/Homebrew/Hermes Agent.app"
requirement='=anchor apple generic and identifier "com.nousresearch.hermes-bundled" and certificate leaf[subject.OU] = "763K57MW7Z"'
mode=launch
case "$#:$*" in
    0:) ;;
    1:--check) mode=check ;;
    *) printf '%s\n' 'Usage: Hermes Agent (System Trust).command [--check]' >&2; exit 2 ;;
esac

if ! /usr/bin/codesign --verify --strict -R "${requirement}" "${app}"; then
    printf '%s\n' "Hermes signature verification failed: ${app}" >&2
    exit 1
fi

set -- /usr/bin/open --env NODE_USE_SYSTEM_CA=1 -a "${app}"
if [ "${mode}" = check ]; then
    printf 'Verified app: %s\n' "${app}"
    printf 'Launch argument: <%s>\n' "$@"
    if /usr/bin/pgrep -x 'Hermes Agent' >/dev/null; then
        printf '%s\n' 'Desktop is running. Quit it completely before launching.'
    else
        printf '%s\n' 'Desktop is not running.'
    fi
    exit 0
fi

if /usr/bin/pgrep -x 'Hermes Agent' >/dev/null; then
    printf '%s\n' 'Hermes Agent is already running. Quit it completely, then retry.' >&2
    exit 1
fi

exec "$@"
