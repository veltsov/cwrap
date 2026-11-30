#!/bin/bash
# cwrap: main program of a profile's GUI instance (run by entry.sh as the sandbox's first process).
#
# Starts, in this order:
#   1. one private D-Bus session bus on a path socket ($DBUS_SESSION_BUS_ADDRESS, never abstract),
#   2. the sandbox GNOME keyring, unlocked with the password the launcher put in /run/cwrap,
#   3. the xpra server with its own Xvfb (display $DISPLAY), listening on /run/cwrap/xpra.sock,
# then creates /run/cwrap/ready and lives as long as the xpra server. Apps are added later by
# `cwrap desktop|code|browser`, which join this instance's namespaces.
#
# With runtime podman (CWRAP_RUNTIME=podman) this is the desktop sandbox: Xvfb and xpra run in the
# separate GUI helper container, whose X socket and cookie are mounted read-only here. Steps 4 and 5
# are skipped; this lives until cwrap ends the container. Apps come with `podman exec`.
#
# Environment (set by the launcher):
#   DISPLAY, XAUTHORITY, DBUS_SESSION_BUS_ADDRESS   as described above
#   CWRAP_XPRA_ROOT      extracted xpra tree inside the sandbox (empty: host xpra from /usr)
#   CWRAP_CLIPBOARD      off | both | to-sandbox | from-sandbox
#   CWRAP_XPRA_SERVER_ARGS  extra server options (whitespace separated)

set -u

RUN=/run/cwrap
LIB="${CWRAP_LIB:-/run/cwrap/lib}"
log() { printf 'cwrap-instance: %s\n' "$*" >&2; }

rm -f "${RUN}/ready" "${RUN}/xpra.sock"       # leftovers of an earlier instance

# --- leftovers of an earlier instance in the persistent home and /tmp -----------------------------
# This is a new PID namespace: no Electron app of this profile runs yet, so their single-instance
# locks are stale (and could point at a pid that exists again).
for d in "${HOME}/.config/Claude" "${HOME}/.config/Code" "${HOME}/.mozilla/firefox"/*; do
    rm -f "$d"/SingletonLock "$d"/SingletonSocket "$d"/SingletonCookie "$d"/lock "$d"/.parentlock 2>/dev/null
done
n="${DISPLAY#:}"
if [ "${CWRAP_RUNTIME:-}" != podman ]; then
    rm -f "/tmp/.X${n}-lock" "/tmp/.X11-unix/X${n}"
    mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix 2>/dev/null
fi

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

if [ "${CWRAP_RUNTIME:-}" = podman ]; then
    if [ ! -S "/tmp/.X11-unix/X${n}" ] || [ ! -r "${XAUTHORITY:-}" ]; then
        log "error: the GUI helper's display ${DISPLAY} is not available"
        exit 1
    fi
    touch "${RUN}/ready"
    log "ready: display ${DISPLAY} (GUI helper)"
    while :; do sleep 3600; done
fi

# --- 4. X cookie: only processes of this instance (they get XAUTHORITY) can use the display --------
# (XAUTHORITY is the instance's own file in its private /run/user tmpfs, set by the launcher)
case "${XAUTHORITY:-}" in
    /run/user/*) ;;
    *) log "error: unexpected XAUTHORITY '${XAUTHORITY:-}'"; exit 1 ;;
esac
rm -f "${XAUTHORITY}"
cookie="$(mcookie 2>/dev/null || od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
xauth -q -f "${XAUTHORITY}" add "${DISPLAY}" MIT-MAGIC-COOKIE-1 "${cookie}"
chmod 600 "${XAUTHORITY}"

# --- 5. xpra server ----------------------------------------------------------------------------------
case "${CWRAP_CLIPBOARD:-both}" in
    off)          CB=no;  CBDIR=disabled ;;
    both)         CB=yes; CBDIR=both ;;
    to-sandbox)   CB=yes; CBDIR=to-server ;;
    from-sandbox) CB=yes; CBDIR=to-client ;;
    *) log "unknown clipboard mode '${CWRAP_CLIPBOARD}', using off"; CB=no; CBDIR=disabled ;;
esac

if [ -n "${CWRAP_XPRA_ROOT:-}" ]; then
    xpra=(env PYTHONPATH="${CWRAP_XPRA_ROOT}/usr/lib/python3/dist-packages"
          XDG_CONFIG_DIRS="/etc/xdg:${CWRAP_XPRA_ROOT}/etc"
          XPRA_INSTALL_PREFIX="${CWRAP_XPRA_ROOT}/usr"
          python3 "${LIB}/xpra-server.py" "${CWRAP_XPRA_ROOT}/usr/bin/xpra")
else
    xpra=(python3 "${LIB}/xpra-server.py" "$(command -v xpra)")
fi
# xpra-server.py: plain xpra without the false "DPI Issue" desktop notification after it resizes
# the screen to the client's size (see the file)
# -nolisten local: no abstract X socket (it would be visible in the host network namespace)
# -dpi 96: a sane physical size for the virtual screen (Xvfb's default gives ~51x35 DPI)
xvfb="Xvfb -screen 0 8192x4096x24 -dpi 96 +extension GLX +extension RANDR +extension RENDER +extension Composite -extension DOUBLE-BUFFER -nolisten tcp -nolisten local -noreset -auth ${XAUTHORITY}"
# shellcheck disable=SC2086
# XPRA_CLIENT_CAN_SHUTDOWN=0: the tray's "Shutdown Session" is greyed out (it would kill the apps
# without letting them save); --start-new-commands=no: no "Run Command"/"Start" menu (programs
# started there would bypass cwrap's tracking of running apps)
XPRA_CLIENT_CAN_SHUTDOWN=0 "${xpra[@]}" start "${DISPLAY}" --daemon=no --bind="${RUN}/xpra.sock" --xvfb="${xvfb}" \
    --mdns=no --pulseaudio=no --speaker=off --microphone=off --webcam=no --printing=no \
    --file-transfer=no --open-files=no --open-url=no --html=off --systemd-run=no \
    --start-via-proxy=no --dbus-launch= --notifications=yes --exit-with-children=no --start-new-commands=no \
    --dpi=96 --ssh-upgrade=no --clipboard="${CB}" --clipboard-direction="${CBDIR}" \
    ${CWRAP_XPRA_SERVER_ARGS:-} &
srv=$!

for _ in $(seq 120); do
    kill -0 "${srv}" 2>/dev/null && [ -S "${RUN}/xpra.sock" ] && [ -S "/tmp/.X11-unix/X${n}" ] && break
    if ! kill -0 "${srv}" 2>/dev/null; then
        log "error: the xpra server exited during start-up"
        exit 1
    fi
    sleep 0.25
done
if ! kill -0 "${srv}" 2>/dev/null || [ ! -S "${RUN}/xpra.sock" ]; then
    log "error: the xpra server did not become ready"
    exit 1
fi
touch "${RUN}/ready"
log "ready: display ${DISPLAY}, clipboard ${CWRAP_CLIPBOARD:-both}"
wait "${srv}"
log "xpra server ended (status $?)"
rm -f "${RUN}/ready"
