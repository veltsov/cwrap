#!/bin/bash
# cwrap: start Claude Desktop in the GUI instance, or hand the arguments (e.g. a claude:// sign-in
# link) to the one that runs already (Electron's single-instance lock forwards them and exits).
#
#  - the instance's private session bus and unlocked keyring hold Desktop's encryption key
#    (--password-store=gnome-libsecret; without a keyring: basic),
#  - Chromium's own sandbox if nested user namespaces work, otherwise --no-sandbox (cwrap is the
#    sandbox); override with CWRAP_NO_SANDBOX=yes|no|auto.
# Log: ~/.cache/cwrap/desktop.log

set -u
bin="${CWRAP_DESKTOP_BIN:-}"
if [ -z "${bin}" ] || [ ! -x "${bin}" ]; then
    echo "cwrap: Claude Desktop is not installed (ask your admin: cwrap admin fetch claude-desktop)" >&2
    exit 2
fi
if [ -z "${DISPLAY:-}" ]; then
    echo "cwrap: Claude Desktop needs the GUI instance (start it with: cwrap desktop)" >&2
    exit 2
fi
logdir="${XDG_CACHE_HOME:-$HOME/.cache}/cwrap"
mkdir -p "${logdir}"
log="${logdir}/desktop.log"

store=basic
if dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
        org.freedesktop.DBus.NameHasOwner string:org.freedesktop.secrets 2>/dev/null | grep -q true; then
    store=gnome-libsecret
fi
args=(--password-store="${store}")
case "${CWRAP_NO_SANDBOX:-auto}" in
    yes) args+=(--no-sandbox) ;;
    no) ;;
    *) unshare -Ur true 2>/dev/null || args+=(--no-sandbox) ;;
esac
echo "=== $(date -Iseconds) claude-desktop ${args[*]} $*" >> "${log}"
cd "${HOME}" || true
exec "${bin}" "${args[@]}" "$@" >> "${log}" 2>&1
