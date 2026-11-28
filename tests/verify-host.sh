#!/bin/bash
# cwrap end-to-end check on a real computer: does the sandbox isolate what it should, and do the
# pieces work together? Run it after installing cwrap on a new machine or OS release.
#
#   tests/verify-host.sh [--gui] [--keep]
#
#   --gui    also start a GUI instance (needs a graphical session: an xpra tray icon appears for a
#            few seconds; no app windows open)
#   --keep   keep the scratch directory (for debugging)
#
# Nothing of yours is used or changed: the checks run in a throwaway profile "verify" with its own
# config dir, a fake home ($T/home) and its own sandbox base, all in a scratch directory under
# ~/.cache that is removed at the end. The sandbox keyring password goes to a file there, not to
# your keyring. Exit status: 0 when no check failed (warnings are allowed).

set -u
gui=no
keep=no
for a in "$@"; do
    case "$a" in
        --gui) gui=yes ;;
        --keep) keep=yes ;;
        -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $a" >&2; exit 2 ;;
    esac
done

cwrap="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)/bin/cwrap"
[ -x "${cwrap}" ] || { echo "cannot find bin/cwrap next to tests/" >&2; exit 2; }

n_ok=0; n_warn=0; n_fail=0
ok()   { n_ok=$((n_ok + 1));     printf '  \033[32mOK\033[0m    %s\n' "$*"; }
warn() { n_warn=$((n_warn + 1)); printf '  \033[33mWARN\033[0m  %s\n' "$*"; }
bad()  { n_fail=$((n_fail + 1)); printf '  \033[31mFAIL\033[0m  %s\n' "$*"; }
check() {  # check DESCRIPTION COMMAND...: OK if the command succeeds
    local what="$1"; shift
    if "$@" >/dev/null 2>&1; then ok "${what}"; else bad "${what}"; fi
}
section() { printf '\n\033[1m%s\033[0m\n' "$*"; }

# --- scratch environment ------------------------------------------------------------------------------
real_home="${HOME}"
mkdir -p "${real_home}/.cache"
T="$(mktemp -d "${real_home}/.cache/cwrap-verify.XXXXXX")" || exit 2
case "${T}" in
    "${real_home}"/.cache/cwrap-verify.??????) ;;
    *) echo "unexpected scratch directory ${T}" >&2; exit 2 ;;
esac
T_made="${T}"
T="$(readlink -f "${T}")"          # cwrap works with real paths (~/.cache may be a symlink)
export XDG_CONFIG_HOME="${T}/config"
export HOME="${T}/home"
export SSH_AUTH_SOCK="/cwrap-verify-leak"           # must not reach the sandbox
mkdir -p "${HOME}/.ssh" "${HOME}/proj" "${XDG_CONFIG_HOME}/cwrap/profiles" "${T}/live" "${T}/live2"
echo "host secret" > "${HOME}/.ssh/id_verify"
echo "host only" > "${HOME}/marker"
echo "live bind" > "${T}/live/hello"
echo "live bind 2" > "${T}/live2/hello"
cat > "${XDG_CONFIG_HOME}/cwrap/profiles/verify.ini" <<EOF
[sandbox]
base = ${T}/base
[claude]
install = none
[desktop]
keyring = file
[gui]
idle_stop = 5m
[links]
/cwrap-verify-link = /usr/share
EOF

cw() { "${cwrap}" --profile verify "$@"; }
inside() { (cd "${HOME}/proj" && cw run "$@" 2>/dev/null); }

cleanup() {
    if [ "$(systemctl --user is-active cwrap-verify.service 2>/dev/null)" = active ]; then
        cw stop --force >/dev/null 2>&1
    fi
    cw wrkunbind --all >/dev/null 2>&1
    if [ "${keep}" = yes ]; then
        echo "scratch directory kept: ${T}"
    else
        HOME="${real_home}" rm -rf "${T_made}/"
    fi
}
trap cleanup EXIT

echo "cwrap: $("${cwrap}" version 2>/dev/null)   scratch: ${T}"

# --- setup ------------------------------------------------------------------------------------------------
section "setup"
if cw init >"${T}/init.log" 2>&1; then
    ok "cwrap init (sandbox home, identity files)"
else
    bad "cwrap init failed:"; sed 's/^/        /' "${T}/init.log"
    exit 1
fi
if cw doctor >"${T}/doctor.log" 2>&1; then
    ok "cwrap doctor: no FAIL ($(grep -c WARN "${T}/doctor.log") warnings, see below)"
else
    bad "cwrap doctor reports failures:"
    grep FAIL "${T}/doctor.log" | sed 's/^/        /'
fi
grep WARN "${T}/doctor.log" | sed 's/^/        doctor: /'

# --- isolation (standalone sandbox) -----------------------------------------------------------------------
section "isolation"
[ "$(inside id -un)" = "$(id -un)" ] && ok "user name resolves inside ($(id -un))" || bad "user name does not resolve inside"
if inside grep -qE '^(passwd|group):.*\b(sss|winbind|ldap)\b' /etc/nsswitch.conf; then
    bad "nsswitch.conf inside still uses network sources"
else
    ok "nsswitch.conf inside uses local files only"
fi
check "the real home's files are not visible (own sandbox home)" inside sh -c '! test -e "$HOME/marker"'
check "the real ~/.ssh is not visible" inside sh -c '! test -e "$HOME/.ssh/id_verify"'
if inside env | grep -q '^SSH_AUTH_SOCK='; then bad "host environment leaks (SSH_AUTH_SOCK)"; else ok "host environment is not passed (SSH_AUTH_SOCK)"; fi
check "/usr is read-only" inside sh -c '! touch /usr/cwrap-verify 2>/dev/null'
[ "$(inside findmnt -n -o FSTYPE /run)" = tmpfs ] && ok "/run is a private tmpfs" || bad "/run is not a tmpfs"
n="$(inside sh -c 'ls -d /proc/[0-9]* | wc -l')"
[ -n "${n}" ] && [ "${n}" -lt 20 ] && ok "own PID namespace (${n} processes visible)" || bad "host processes visible (${n:-?})"
check "[links] symlink exists inside" inside test -L /cwrap-verify-link
check "cwrap's host-side run directory is not visible (/run/cwrap holds only lib, apps)" \
    inside sh -c '[ -z "$(ls -A /run/cwrap | grep -vx "lib\|apps")" ] && ! ls -A "/run/user/$(id -u)" | grep -qx cwrap'

# --- what is shared on purpose ----------------------------------------------------------------------------
section "sharing"
inside sh -c 'echo from-sandbox > written' && [ -f "${HOME}/proj/written" ] &&
    ok "current directory is mounted read-write at its own path" || bad "current directory is not shared"
inside sh -c 'echo t > /tmp/cwrap-verify' && [ -f "${T}/base/verify/tmp/cwrap-verify" ] &&
    ok "/tmp is the profile's own persistent directory" || bad "/tmp is not the profile's directory"
if inside getent hosts example.org >/dev/null; then ok "DNS works inside"; else warn "DNS lookup failed inside (no network here?)"; fi
[ "$(cw --no-cwd --net none run sh -c 'tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " "' 2>/dev/null)" = lo ] &&
    ok "--net none: only the loopback interface" || bad "--net none still has network interfaces"
t="$(cat /proc/sys/dev/tty/legacy_tiocsti 2>/dev/null)"
case "${t}" in
    0) ok "kernel blocks TIOCSTI terminal injection" ;;
    1) warn "kernel allows TIOCSTI: interactive sandboxes could inject input into your terminal (see docs/SECURITY.md)" ;;
    *) warn "kernel has no TIOCSTI switch (older than 6.2): see docs/SECURITY.md" ;;
esac

# --- live binds -------------------------------------------------------------------------------------------
section "live binds"
if command -v bindfs >/dev/null; then
    cw --no-cwd run sh -c "for i in \$(seq 50); do [ -e '/wrk${T}/live/hello' ] && exit 0; sleep 0.2; done; exit 1" \
        >/dev/null 2>&1 &
    waiter=$!
    sleep 1
    if cw wrkbind "${T}/live" >/dev/null 2>&1 && wait "${waiter}"; then
        ok "cwrap wrkbind: a directory appears in an already running sandbox as /wrk/<path>"
    else
        bad "cwrap wrkbind: the directory did not appear in the running sandbox"
    fi
    check "/wrk is read-only inside" inside sh -c '! touch /wrk/x 2>/dev/null'
    cw wrkunbind --all >/dev/null 2>&1
    [ -z "$(cw wrkbind 2>/dev/null | grep '\[wrk\]\|\[own+wrk\]')" ] && ok "cwrap wrkunbind --all" || bad "binds left after wrkunbind --all"
else
    warn "bindfs is not installed: live binds not checked"
fi

# --- GUI instance -----------------------------------------------------------------------------------------
if [ "${gui}" = yes ]; then
    section "GUI instance"
    if [ -z "${DISPLAY:-}" ]; then
        bad "--gui needs a graphical session (DISPLAY is not set)"
    elif ! cw --gui run true >"${T}/gui.log" 2>&1; then
        bad "the GUI instance did not start:"; tail -5 "${T}/gui.log" | sed 's/^/        /'
    else
        ok "GUI instance started (cwrap-verify.service)"
        d="$(cw --gui run sh -c 'echo $DISPLAY' 2>/dev/null)"
        [ -n "${d}" ] && [ "${d}" != "${DISPLAY}" ] && ok "apps use the sandbox display (${d}), not yours" || bad "sandbox display: '${d}'"
        busid='busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus GetId'
        mine="$(${busid} 2>/dev/null)"
        theirs="$(cw --gui run sh -c "${busid}" 2>/dev/null)"
        if [ -n "${theirs}" ] && [ "${theirs}" != "${mine}" ]; then
            ok "private session bus (not yours)"
        else
            bad "session bus: ${theirs:-not reachable} (yours: ${mine:-?})"
        fi
        v="$(cw --gui run sh -c 'echo verify-secret | timeout 20 secret-tool store --label=cwrap-verify cwrap-verify 1 && timeout 20 secret-tool lookup cwrap-verify 1' 2>/dev/null)"
        [ "${v}" = verify-secret ] && ok "sandbox keyring stores and returns a secret without asking" || warn "sandbox keyring did not answer (secret-tool missing, or keyring off?)"
        rl="$(cw --gui run sh -c 'ls -A /run/cwrap' 2>/dev/null | tr '\n' ' ')"
        case " ${rl}" in
            *" instance.json "*|*" instance.log "*|*" client.log "*|*" active.lock "*)
                bad "the instance sees cwrap's host-side state: ${rl}" ;;
            *" xpra.sock "*) ok "the instance sees only its shared run files (${rl% })" ;;
            *) bad "unexpected /run/cwrap in the instance: ${rl}" ;;
        esac
        clog="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/client.log"
        if grep -qi "mmap" "${clog}" 2>/dev/null && grep -i "mmap" "${clog}" | grep -qi "error\|fail"; then
            warn "xpra's mmap transfer failed (slower windows), see ${clog}"
        else
            ok "xpra client log has no mmap errors"
        fi
        if command -v bindfs >/dev/null; then
            out="$(cd "${T}/live2" && cw --gui run sh -c 'pwd; cat hello' 2>/dev/null)"
            [ "${out}" = "$(printf '%s\nlive bind 2' "${T}/live2")" ] &&
                ok "a directory joins the running GUI instance at its own path" || bad "directory not at its own path in the GUI instance: ${out}"
        fi
        if cw stop >/dev/null 2>&1 && [ "$(systemctl --user is-active cwrap-verify.service)" != active ]; then
            ok "cwrap stop ends the GUI instance"
        else
            bad "cwrap stop did not end the GUI instance"
        fi
        [ -z "$(grep "cwrap/.wrk/verify/" /proc/self/mountinfo)" ] && ok "live binds removed when the GUI instance stopped" || bad "live binds left after stop"
    fi
fi

printf '\n%d OK, %d warnings, %d failed\n' "${n_ok}" "${n_warn}" "${n_fail}"
[ "${n_fail}" -eq 0 ]
