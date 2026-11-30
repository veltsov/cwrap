#!/bin/bash
# cwrap: main program of a profile's GUI instance: the desktop sandbox (run by entry.sh as the
# sandbox's first process). Xvfb and the xpra server run in the separate GUI helper container, whose
# X socket and cookie are mounted read-only here.
#
# Starts, in this order:
#   1. one private D-Bus session bus on a path socket ($DBUS_SESSION_BUS_ADDRESS, never abstract),
#   2. the sandbox GNOME keyring, unlocked with the password the launcher put in /run/cwrap,
#   3. the handlers for claude:// and web links,
# then creates /run/cwrap/ready and lives until cwrap ends the container. Apps are added later by
# `cwrap desktop|code|browser` with `podman exec`.
#
# Environment (set by the launcher):
#   DISPLAY, XAUTHORITY, DBUS_SESSION_BUS_ADDRESS   as described above
#   CWRAP_KEYRING        password | ask | off

set -u

RUN=/run/cwrap
LIB="${CWRAP_LIB:-/run/cwrap/lib}"
log() { printf 'cwrap-instance: %s\n' "$*" >&2; }

rm -f "${RUN}/ready"                          # leftover of an earlier instance

# --- leftovers of an earlier instance in the persistent home and /tmp -----------------------------
# This is a new PID namespace: no Electron app of this profile runs yet, so their single-instance
# locks are stale (and could point at a pid that exists again).
for d in "${HOME}/.config/Claude" "${HOME}/.config/Code" "${HOME}/.mozilla/firefox"/*; do
    rm -f "$d"/SingletonLock "$d"/SingletonSocket "$d"/SingletonCookie "$d"/lock "$d"/.parentlock 2>/dev/null
done
n="${DISPLAY#:}"

# --- 1. private session bus ----------------------------------------------------------------------
bus_path="${DBUS_SESSION_BUS_ADDRESS#unix:path=}"
rm -f "${bus_path}"
dbus-daemon --config-file="${LIB}/dbus-session.conf" --address="${DBUS_SESSION_BUS_ADDRESS}" \
    --nofork --nopidfile --syslog-only &
for _ in $(seq 50); do [ -S "${bus_path}" ] && break; sleep 0.1; done
if [ ! -S "${bus_path}" ]; then
    log "error: the session bus did not start"
    exit 1
fi

# --- 2. keyring ------------------------------------------------------------------------------------
if ! command -v gnome-keyring-daemon >/dev/null 2>&1; then
    log "warning: gnome-keyring is not installed; apps keep their secrets in the basic store"
else
    case "${CWRAP_KEYRING:-password}" in
        password)
            if [ -r "${RUN}/keyring-password" ]; then
                "${LIB}/keyring-unlock.sh" "${RUN}/keyring-password"
                rm -f "${RUN}/keyring-password"   # needed only once; the host keeps the original
            else
                log "warning: no keyring password from the launcher; apps use the basic store"
            fi
            ;;
        ask)
            # ask_keyring_password = yes: nothing stored on the host. gnome-keyring shows its own
            # dialogs (gcr-prompter, on this instance's display): set a password the first time, then
            # unlock at each start, when an app first needs a secret.
            "${LIB}/keyring-daemon.sh" --start --components=secrets >/dev/null
            log "keyring: will ask for its password when an app needs it"
            ;;
        off) ;;
    esac
fi

# --- 3. handlers: claude:// to Claude Desktop, web links to the sandbox browser ---------------------
apps="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
mkdir -p "${apps}"
# Claude Desktop registers itself as the claude:// handler under the name com.anthropic.Claude.desktop
# when it starts; a file of that name here wins over the host's /usr/share/applications (which may
# hold a host install of Claude Desktop).
for f in cwrap-claude.desktop com.anthropic.Claude.desktop; do
    cat > "${apps}/${f}" <<EOF
[Desktop Entry]
Type=Application
Name=Claude (cwrap)
Exec=${LIB}/desktop-launch.sh %u
MimeType=x-scheme-handler/claude;
NoDisplay=true
EOF
done
cat > "${apps}/cwrap-browser.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Web browser (cwrap)
Exec=${LIB}/browser-launch.sh %u
MimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;
NoDisplay=true
EOF
if command -v xdg-mime >/dev/null 2>&1; then
    xdg-mime default cwrap-claude.desktop x-scheme-handler/claude 2>/dev/null
    xdg-mime default cwrap-browser.desktop x-scheme-handler/http x-scheme-handler/https 2>/dev/null
fi

if [ ! -S "/tmp/.X11-unix/X${n}" ] || [ ! -r "${XAUTHORITY:-}" ]; then
    log "error: the GUI helper's display ${DISPLAY} is not available"
    exit 1
fi
touch "${RUN}/ready"
log "ready: display ${DISPLAY} (GUI helper)"
while :; do sleep 3600; done
