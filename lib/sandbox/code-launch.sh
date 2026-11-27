#!/bin/bash
# cwrap: open VS Code in the GUI instance. The `code` CLI starts the main process, or hands the
# arguments to the one that runs already (through its socket in $XDG_RUNTIME_DIR, which all
# processes of the instance share).
# Log: ~/.cache/cwrap/code.log

set -u
dir="${CWRAP_CODE_DIR:-}"
if [ -z "${dir}" ] || [ ! -x "${dir}/bin/code" ]; then
    echo "cwrap: VS Code is not installed (ask your admin: cwrap admin fetch vscode)" >&2
    exit 2
fi
if [ -z "${DISPLAY:-}" ]; then
    echo "cwrap: VS Code needs the GUI instance (start it with: cwrap code)" >&2
    exit 2
fi
logdir="${XDG_CACHE_HOME:-$HOME/.cache}/cwrap"
mkdir -p "${logdir}"
log="${logdir}/code.log"

store="${CWRAP_CODE_PASSWORD_STORE:-auto}"
if [ "${store}" = auto ]; then
    store=basic
    if dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
            org.freedesktop.DBus.NameHasOwner string:org.freedesktop.secrets 2>/dev/null | grep -q true; then
        store=gnome-libsecret
    fi
fi
args=(--password-store="${store}")
case "${CWRAP_NO_SANDBOX:-auto}" in
    yes) args+=(--no-sandbox) ;;
    no) ;;
    *) unshare -Ur true 2>/dev/null || args+=(--no-sandbox) ;;
esac
echo "=== $(date -Iseconds) code ${args[*]} $*" >> "${log}"
exec "${dir}/bin/code" "${args[@]}" "$@" >> "${log}" 2>&1
