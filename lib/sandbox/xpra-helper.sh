#!/bin/bash
# cwrap (runtime podman): main program of a profile's GUI helper container. The helper runs from
# cwrap's GUI tree (apps/gui: Debian with xpra and Xorg's dummy driver), has no network, no sandbox
# home and no access to the host's display:
#
#   apps (sandbox containers) --X11 socket--> Xdummy + xpra server --xpra socket--> xpra client --> host display
#
# The xpra client is not started here: cwrap's supervisor runs it in a container of its own, from
# the same tree, in the host's IPC namespace (MIT-SHM with the host X server); it restarts it, and
# asks whether to quit when the user disconnects.
#
# Directories (from the launcher):
#   /tmp/.X11-unix   the sandbox display's socket X$N; read-only in the sandboxes
#   /run/cwrap-x11   Xauthority: the cookie of the sandbox display (read-only in the sandboxes)
#   /run/cwrap-PROFILE  helper and client only: xpra.sock, host.xauth (cookie for the host display,
#                    used by the client), the client's mmap file, ready (named after the profile:
#                    the xpra tray menu shows the socket path)
# Environment:
#   CWRAP_XPRA_DISPLAY       display number of the sandbox display
#   CWRAP_XPRA_PRIV          the helper's own dir (above)
#   CWRAP_CLIPBOARD          off | both | to-sandbox | from-sandbox
#   CWRAP_XPRA_SERVER_ARGS   extra server options (whitespace separated)

set -u

N="${CWRAP_XPRA_DISPLAY:-100}"
PRIV="${CWRAP_XPRA_PRIV:-/run/cwrap-xpra}"
AUTH=/run/cwrap-x11/Xauthority
log() { printf 'cwrap-xpra: %s\n' "$*" >&2; }

export HOME=/tmp/xpra-home XDG_RUNTIME_DIR=/tmp/xpra-run XAUTHORITY="${AUTH}"
mkdir -p "${HOME}" && mkdir -p -m 0700 "${XDG_RUNTIME_DIR}"
rm -f "${PRIV}/ready" "${PRIV}/xpra.sock" "/tmp/.X11-unix/X${N}" "/tmp/.X${N}-lock"

# --- cookie of the sandbox display: wildcard family, so that it matches any container hostname -----
rm -f "${AUTH}" "${AUTH}.tmp"
cookie="$(mcookie 2>/dev/null || od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
xauth -q -f "${AUTH}.tmp" add ":${N}" MIT-MAGIC-COOKIE-1 "${cookie}"
xauth -q -f "${AUTH}.tmp" nlist ":${N}" | sed -e 's/^..../ffff/' | xauth -q -f "${AUTH}" nmerge -
rm -f "${AUTH}.tmp"
chmod 644 "${AUTH}"      # read by the sandboxes (the user's own processes: same uid)

case "${CWRAP_CLIPBOARD:-both}" in
    off)          CB=no;  CBDIR=disabled ;;
    both)         CB=yes; CBDIR=both ;;
    to-sandbox)   CB=yes; CBDIR=to-server ;;
    from-sandbox) CB=yes; CBDIR=to-client ;;
    *) log "unknown clipboard mode '${CWRAP_CLIPBOARD}', using off"; CB=no; CBDIR=disabled ;;
esac

# The X server: Xorg with xpra's dummy driver and xpra's xorg.conf ("Xdummy"). xpra resizes it to the
# client's monitors with their real sizes in mm (Xvfb cannot grow past its start size, and with it
# xpra shows a false "DPI Issue" after each resize). -configdir: an empty directory, so that nothing
# else configures it. -nolisten local: no abstract X socket; -dpi 96 until a client connects.
xargs_common="+extension GLX +extension RANDR +extension RENDER +extension Composite -extension DOUBLE-BUFFER -nolisten tcp -nolisten local -noreset -auth ${AUTH} -dpi 96"
if [ -x /usr/lib/xorg/Xorg ] && [ -f /usr/lib/xorg/modules/drivers/dummy_drv.so ] && [ -f /etc/xpra/xorg.conf ]; then
    mkdir -p "${HOME}/xorg.conf.d"
    xvfb="/usr/lib/xorg/Xorg -novtswitch -logfile ${HOME}/Xorg.log -configdir ${HOME}/xorg.conf.d -config /etc/xpra/xorg.conf ${xargs_common}"
else
    # a GUI tree from before Xdummy (cwrap admin fetch gui makes a new one)
    log "this GUI tree has no Xorg dummy driver: using Xvfb (xpra may show a false DPI notification)"
    xvfb="Xvfb -screen 0 8192x4096x24 ${xargs_common}"
fi
# XPRA_CLIENT_CAN_SHUTDOWN=0: the tray's "Shutdown Session" is greyed out (it would kill the apps
# without letting them save); --start-new-commands=no: no "Run Command" menu (it would run programs
# here, next to the sandboxes' display)
# shellcheck disable=SC2086
XPRA_CLIENT_CAN_SHUTDOWN=0 /usr/bin/xpra start ":${N}" --daemon=no \
    --bind="${PRIV}/xpra.sock" --mmap="${PRIV}" --xvfb="${xvfb}" \
    --mdns=no --pulseaudio=no --speaker=off --microphone=off --webcam=no --printing=no \
    --file-transfer=no --open-files=no --open-url=no --html=off --systemd-run=no \
    --start-via-proxy=no --dbus-launch= --notifications=yes --exit-with-children=no --start-new-commands=no \
    --dpi=96 --ssh-upgrade=no --clipboard="${CB}" --clipboard-direction="${CBDIR}" \
    ${CWRAP_XPRA_SERVER_ARGS:-} &
srv=$!

for _ in $(seq 160); do
    kill -0 "${srv}" 2>/dev/null && [ -S "${PRIV}/xpra.sock" ] && [ -S "/tmp/.X11-unix/X${N}" ] && break
    if ! kill -0 "${srv}" 2>/dev/null; then
        log "error: the xpra server exited during start-up"
        exit 1
    fi
    sleep 0.25
done
if ! kill -0 "${srv}" 2>/dev/null || [ ! -S "${PRIV}/xpra.sock" ]; then
    log "error: the xpra server did not become ready"
    exit 1
fi
touch "${PRIV}/ready"
log "ready: display :${N}, clipboard ${CWRAP_CLIPBOARD:-both}"
wait "${srv}"
st=$?
log "xpra server ended (status ${st})"
rm -f "${PRIV}/ready"
exit "${st}"
