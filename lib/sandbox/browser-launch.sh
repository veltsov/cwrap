#!/bin/bash
# cwrap: open a web page in the sandbox's browser (Firefox with its own profile in the sandbox
# home). A running Firefox opens it in a new tab. Used for sign-in: the claude:// link at the end
# reaches Claude Desktop in the same instance.
# Log: ~/.cache/cwrap/browser.log

set -u
fx="${CWRAP_FIREFOX:-}"
if [ -z "${fx}" ] || [ ! -x "${fx}" ]; then
    echo "cwrap: no usable browser (host Firefox missing or a snap/flatpak; ask your admin: cwrap admin fetch firefox)" >&2
    exit 2
fi
if [ -z "${DISPLAY:-}" ]; then
    echo "cwrap: the browser needs the GUI instance (start it with: cwrap browser)" >&2
    exit 2
fi
logdir="${XDG_CACHE_HOME:-$HOME/.cache}/cwrap"
mkdir -p "${logdir}"
echo "=== $(date -Iseconds) firefox $*" >> "${logdir}/browser.log"
cd "${HOME}" || true
exec "${fx}" "$@" >> "${logdir}/browser.log" 2>&1
