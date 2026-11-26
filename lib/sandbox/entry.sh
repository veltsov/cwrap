#!/bin/bash
# cwrap: first process inside every sandbox (run by bwrap, as the user).
#
# 1. applies the host umask so files get the same permissions as outside,
# 2. sets up the sandbox environment (profile.sh),
# 3. initialises an empty / outdated sandbox home (init-home.sh, idempotent and fast when done),
# 4. changes to CWRAP_START_DIR (or its nearest existing parent) if the launcher asked for it,
# 5. execs the requested command (default: the user's shell as a login shell).

CWRAP_LIB="${CWRAP_LIB:-/run/cwrap/lib}"

if [ -n "${CWRAP_UMASK:-}" ]; then
    umask "${CWRAP_UMASK}"
fi

# shellcheck source=profile.sh
. "${CWRAP_LIB}/profile.sh"

if [ "${CWRAP_SKIP_INIT:-0}" != 1 ]; then
    if ! /bin/bash "${CWRAP_LIB}/init-home.sh"; then
        echo "cwrap: warning: sandbox home initialisation did not complete (see messages above)" >&2
    fi
fi

# The launcher did not mount the host's current directory (home parent, system or credentials
# directory) and asks to start in the sandbox's own directory of that name instead.
if [ -n "${CWRAP_START_DIR:-}" ]; then
    d="${CWRAP_START_DIR}"
    while [ "$d" != / ] && [ ! -d "$d" ]; do
        d="${d%/*}"; d="${d:-/}"
    done
    if cd "$d" 2>/dev/null && [ "$d" != "${CWRAP_START_DIR}" ]; then
        echo "cwrap: ${CWRAP_START_DIR} does not exist in the sandbox; starting in $d" >&2
    fi
fi
unset CWRAP_START_DIR CWRAP_SKIP_INIT

if [ $# -eq 0 ]; then
    sh="${CWRAP_SHELL:-/bin/bash}"
    [ -x "${sh}" ] || sh=/bin/bash
    set -- "${sh}" -l
fi
exec "$@"
