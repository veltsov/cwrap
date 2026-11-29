#!/bin/bash
# cwrap end-to-end check on a real computer: does the sandbox isolate what it should, and do the
# pieces work together? Run it after installing cwrap on a new machine or OS release.
#
#   tests/verify-host.sh [--gui] [--keep] [--runtime podman|bwrap]
#
#   --gui      also start a GUI instance (needs a graphical session: an xpra tray icon appears for
#              a few seconds; no app windows open)
#   --keep     keep the scratch directory (for debugging)
#   --runtime  check this runtime (default: the one the installation's configuration chooses)
#
# Nothing of yours is used or changed: the checks run in a throwaway profile "verify" with its own
# config dir and a fake home ($T/home) in a scratch directory under ~/.cache, and its own sandbox
# base in a scratch directory .verify.XXXXXX next to your sandboxes (where cwrap keeps them: a local
# disk when your home is on NFS). Both are removed at the end. The sandbox keyring password goes to
# a file there, not to your keyring. Exit status: 0 when no check failed (warnings are allowed).
#
# Each run leaves one text file ~/cwrap-verify-HOST-DATE.log: the output, then the details needed
# to look into a failure (versions, filesystems, podman's storage, configuration, the logs of the
# sandbox and the GUI instance). It contains no secrets of yours; send it to the maintainer.

set -u
gui=no
keep=no
runtime=""
orig_args=("$@")
while [ $# -gt 0 ]; do
    case "$1" in
        --gui) gui=yes ;;
        --keep) keep=yes ;;
        --runtime) runtime="${2:-}"; shift
                   case "${runtime}" in podman|bwrap) ;; *) echo "--runtime: podman or bwrap" >&2; exit 2 ;; esac ;;
        -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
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

# --- log ----------------------------------------------------------------------------------------------------
real_home="${HOME}"
started="$(date '+%Y-%m-%d %H:%M:%S')"
log="${real_home}/cwrap-verify-$(hostname -s)-$(date +%Y%m%d-%H%M%S).log"
: > "${log}" || exit 2
exec > >(tee >(sed -u 's/\x1b\[[0-9;]*m//g' >> "${log}")) 2>&1

# --- scratch environment ------------------------------------------------------------------------------
# the scratch sandbox base goes where cwrap keeps your sandboxes (a local disk when your home is on
# NFS), so the checks see the same filesystem as your own profiles
user_base="$("${cwrap}" _base 2>/dev/null)"; user_base="${user_base#* }"
[ -n "${user_base}" ] || user_base="${real_home}/cwrap"
mkdir -p "${user_base}" && B_made="$(mktemp -d "${user_base}/.verify.XXXXXX")" || exit 2
case "${B_made}" in
    "${user_base}"/.verify.??????) ;;
    *) echo "unexpected scratch directory ${B_made}" >&2; exit 2 ;;
esac
B="$(readlink -f "${B_made}")"
mkdir -p "${real_home}/.cache"
T="$(mktemp -d "${real_home}/.cache/cwrap-verify.XXXXXX")" || exit 2
case "${T}" in
    "${real_home}"/.cache/cwrap-verify.??????) ;;
    *) echo "unexpected scratch directory ${T}" >&2; exit 2 ;;
esac
T_made="${T}"
T="$(readlink -f "${T}")"          # cwrap works with real paths (~/.cache may be a symlink)
# podman keeps its storage in your data directory and reads ~/.config/containers: the fake home and
# config directory must not change that (a new, empty storage, on NFS with an NFS home, makes the
# first container starts slow enough for doctor's checks to time out)
real_config="${XDG_CONFIG_HOME:-${real_home}/.config}"
export XDG_DATA_HOME="${XDG_DATA_HOME:-${real_home}/.local/share}"
[ -z "${CONTAINERS_STORAGE_CONF:-}" ] && [ -f "${real_config}/containers/storage.conf" ] &&
    export CONTAINERS_STORAGE_CONF="${real_config}/containers/storage.conf"
[ -z "${CONTAINERS_CONF:-}" ] && [ -f "${real_config}/containers/containers.conf" ] &&
    export CONTAINERS_CONF="${real_config}/containers/containers.conf"
[ -z "${CONTAINERS_REGISTRIES_CONF:-}" ] && [ -f "${real_config}/containers/registries.conf" ] &&
    export CONTAINERS_REGISTRIES_CONF="${real_config}/containers/registries.conf"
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
base = ${B}
[claude]
install = none
[desktop]
keyring = file
[gui]
idle_stop = 5m
[links]
/cwrap-verify-link = /usr/share
EOF
if [ -n "${runtime}" ]; then
    sed -i "s|^\[sandbox\]\$|[sandbox]\nruntime = ${runtime}|" "${XDG_CONFIG_HOME}/cwrap/profiles/verify.ini"
fi

cw() { "${cwrap}" --profile verify "$@"; }
inside() { (cd "${HOME}/proj" && cw run "$@" 2>/dev/null); }

diagnostics() {   # appended to the log (not shown)
    sec() { printf '\n===== %s\n' "$*"; }
    show() {   # the last 200 lines (client.log and instance.log collect all runs since login)
        local f; for f in "$@"; do sec "${f}"; if [ -f "${f}" ]; then tail -n 200 "${f}"; else echo "(missing)"; fi; done
    }
    sec "verify-host.sh $*: started ${started}, ended $(date '+%Y-%m-%d %H:%M:%S')"
    echo "cwrap: ${cwrap} ($(git -C "$(dirname "${cwrap}")/.." describe --always --dirty 2>/dev/null || echo "no git"))"
    grep -E '^PRETTY_NAME' /etc/os-release; uname -srm
    id; echo "subuid: $(grep "^$(id -un):" /etc/subuid 2>/dev/null || echo none)"
    sec "filesystems"
    for d in "${real_home}" "${T}" "${B}" "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" "${XDG_DATA_HOME}"; do
        printf '%-12s %s\n' "$(stat -f -c %T "${d}" 2>/dev/null)" "${d}"
    done
    sec "podman"
    podman version 2>&1 | head -12
    echo "CONTAINERS_STORAGE_CONF=${CONTAINERS_STORAGE_CONF:-} CONTAINERS_CONF=${CONTAINERS_CONF:-} XDG_DATA_HOME=${XDG_DATA_HOME}"
    timeout 60 podman info --format 'graphroot {{.Store.GraphRoot}} ({{.Store.GraphDriverName}})
runroot {{.Store.RunRoot}}
oci runtime {{.Host.OCIRuntime.Name}} {{.Host.OCIRuntime.Version}}
cgroup manager {{.Host.CgroupManager}}' 2>&1
    echo "cgroup filesystem: $(stat -f -c %T /sys/fs/cgroup)"
    echo "podman's uid map: $(podman unshare cat /proc/self/uid_map 2>&1 | tr -s ' ' | tr '\n' ';')"
    g="$(timeout 60 podman info --format '{{.Store.GraphRoot}}' 2>/dev/null)"
    [ -n "${g}" ] && echo "graphroot filesystem: $(stat -f -c %T "${g}" 2>/dev/null)"
    podman ps -a --format '{{.Names}} {{.Status}} {{.Labels}}' 2>&1 | grep -i cwrap | head -20
    sec "cwrap _base, config"
    cw _base 2>&1; cw config show 2>&1
    sec "cwrap --dry-run run true"
    (cd "${HOME}" && cw --dry-run run true 2>&1)
    show "${T}/init.log" "${T}/doctor.log" "${T}/probe.log" "${T}/gui.log"
    show "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/instance.log" \
         "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/client.log" \
         "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/xpra.log"
    sec "journal of cwrap-verify.service"
    journalctl --user -u cwrap-verify.service --since "${started}" --no-pager 2>&1 | tail -80
}

listeners=""
cleanup() {
    if [ "$(systemctl --user is-active cwrap-verify.service 2>/dev/null)" = active ]; then
        cw stop --force >/dev/null 2>&1
    fi
    cw wrkunbind --all >/dev/null 2>&1
    [ -n "${listeners}" ] && kill ${listeners} 2>/dev/null
    diagnostics "${orig_args[@]+"${orig_args[@]}"}" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' >> "${log}"
    echo "log: ${log}"
    if [ "${keep}" = yes ]; then
        echo "scratch directories kept: ${T} ${B}"
    elif [ "${rt:-}" = podman ]; then
        # files the sandboxes made under subordinate ids (if any) need podman's namespace to remove
        HOME="${real_home}" podman unshare rm -rf "${T_made}/" "${B_made}/" 2>/dev/null ||
            HOME="${real_home}" rm -rf "${T_made}/" "${B_made}/"
    else
        HOME="${real_home}" rm -rf "${T_made}/" "${B_made}/"
    fi
}
trap cleanup EXIT

rt="$(cw _runtime 2>/dev/null)"
echo "cwrap: $("${cwrap}" version 2>/dev/null), runtime ${rt:-?}   scratch: ${T}, sandbox base ${B}"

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
    # once more by hand, timed and with cwrap's debug output (in the log)
    t0=$(date +%s)
    (cd "${HOME}" && CWRAP_DEBUG=1 timeout 180 "${cwrap}" --profile verify --no-cwd run getent hosts claude.ai) \
        >"${T}/probe.log" 2>&1
    rc=$?
    echo "exit ${rc} after $(( $(date +%s) - t0 ))s" >> "${T}/probe.log"
    echo "        retried by hand: exit ${rc} after $(( $(date +%s) - t0 ))s (details in the log)"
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
if [ "${rt}" = podman ]; then
    # the session's own root (on the runtime tmpfs): nothing of the host's /run
    check "/run is the session's own (no host system bus, no host user runtime dir)" \
        inside sh -c '! test -e /run/dbus/system_bus_socket && ! test -e /run/user/$(id -u)/bus && ! test -e /run/user/$(id -u)/systemd'
else
    [ "$(inside findmnt -n -o FSTYPE /run)" = tmpfs ] && ok "/run is a private tmpfs" || bad "/run is not a tmpfs"
fi
n="$(inside sh -c 'ls -d /proc/[0-9]* | wc -l')"
[ -n "${n}" ] && [ "${n}" -lt 20 ] && ok "own PID namespace (${n} processes visible)" || bad "host processes visible (${n:-?})"
check "[links] symlink exists inside" inside test -L /cwrap-verify-link
check "cwrap's host-side run directory is not visible (/run/cwrap holds only lib, apps)" \
    inside sh -c '[ -z "$(ls -A /run/cwrap | grep -vx "lib\|apps")" ] && ! ls -A "/run/user/$(id -u)" | grep -qx cwrap'

# --- what is shared on purpose ----------------------------------------------------------------------------
section "sharing"
inside sh -c 'echo from-sandbox > written' && [ -f "${HOME}/proj/written" ] &&
    ok "current directory is mounted read-write at its own path" || bad "current directory is not shared"
inside sh -c 'echo t > /tmp/cwrap-verify' && [ -f "${B}/verify/tmp/cwrap-verify" ] &&
    ok "/tmp is the profile's own persistent directory" || bad "/tmp is not the profile's directory"
if inside getent hosts example.org >/dev/null; then ok "DNS works inside"; else warn "DNS lookup failed inside (no network here?)"; fi
[ "$(cw --no-cwd --net none run sh -c 'tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " "' 2>/dev/null)" = lo ] &&
    ok "--net none: only the loopback interface" || bad "--net none still has network interfaces"
# host loopback and the host's abstract sockets (like the X server's @/tmp/.X11-unix/X0)
port=$((20000 + RANDOM % 20000)); abs="cwrap-verify-$$"
python3 -c 'import socket,sys,time
t=socket.socket(); t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); t.bind(("127.0.0.1", int(sys.argv[1]))); t.listen()
u=socket.socket(socket.AF_UNIX); u.bind("\0" + sys.argv[2]); u.listen()
time.sleep(120)' "${port}" "${abs}" >/dev/null 2>&1 &
listeners="$!"
sleep 0.5
reach="$(inside python3 -c 'import socket,sys
r=[]
for fam,addr,name in ((socket.AF_INET,("127.0.0.1",int(sys.argv[1])),"loopback"),(socket.AF_UNIX,"\0"+sys.argv[2],"abstract")):
    s=socket.socket(fam); s.settimeout(3)
    try: s.connect(addr); r.append(name)
    except OSError: pass
print(" ".join(r) or "none")' "${port}" "${abs}")"
if [ "${reach}" = none ]; then
    ok "host 127.0.0.1 and host abstract sockets are not reachable"
elif [ "${rt}" = bwrap ]; then
    warn "host services reachable from the sandbox (${reach}): the bwrap runtime shares the host network (docs/SECURITY.md)"
else
    bad "host services reachable from the sandbox: ${reach:-?}"
fi
kill ${listeners} 2>/dev/null; listeners=""
t="$(cat /proc/sys/dev/tty/legacy_tiocsti 2>/dev/null)"
case "${t}" in
    0) ok "kernel blocks TIOCSTI terminal injection" ;;
    1) warn "kernel allows TIOCSTI: interactive sandboxes could inject input into your terminal (see docs/SECURITY.md)" ;;
    *) warn "kernel has no TIOCSTI switch (older than 6.2): see docs/SECURITY.md" ;;
esac

# --- live binds -------------------------------------------------------------------------------------------
section "live binds"
if [ "${rt}" = podman ]; then
    # injected into the running containers: no bindfs, nothing mounted on the host
    cw --no-cwd run sh -c "for i in \$(seq 50); do [ -e '/wrk${T}/live/hello' ] && [ -e '${T}/live/hello' ] && exit 0; sleep 0.2; done; exit 1" \
        >/dev/null 2>&1 &
    waiter=$!
    sleep 1
    if cw wrkbind "${T}/live" >/dev/null 2>&1 && wait "${waiter}"; then
        ok "cwrap wrkbind: a directory appears in an already running sandbox, at /wrk/<path> and its own path"
    else
        bad "cwrap wrkbind: the directory did not appear in the running sandbox"
    fi
    grep -q "${T}/live" /proc/self/mountinfo && bad "a live bind is mounted on the host" || ok "nothing mounted on the host for live binds"
    cw status 2>/dev/null | grep -q "\[own+wrk\] ${T}/live\$" && ok "cwrap status lists it as [own+wrk]" || bad "cwrap status: $(cw status 2>&1 | grep live)"
    check "a sandbox started later gets it too" inside cat "${T}/live/hello"
    cw wrkbind --ro "${T}/live2" >/dev/null 2>&1
    check "a --ro live bind is read-only" inside sh -c "test -e '${T}/live2/hello' && ! touch '${T}/live2/x' 2>/dev/null && ! touch '/wrk${T}/live2/x' 2>/dev/null"
    check "/wrk is read-only inside" inside sh -c '! touch /wrk/x 2>/dev/null'
    cw wrkunbind --all >/dev/null 2>&1
    [ -z "$(cw wrkbind 2>/dev/null | grep '\[wrk\]\|\[own+wrk\]')" ] && ok "cwrap wrkunbind --all" || bad "binds left after wrkunbind --all"
elif command -v bindfs >/dev/null; then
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
            *" instance.json "*|*" instance.log "*|*" client.log "*|*" active.lock "*|*" xpra.log "*|*" host.xauth "*)
                bad "the instance sees cwrap's host-side state: ${rl}" ;;
            *" xpra.sock "*) [ "${rt}" = bwrap ] && ok "the instance sees only its shared run files (${rl% })" \
                                                   || bad "the xpra socket is in the desktop sandbox: ${rl}" ;;
            *" ready "*) [ "${rt}" = podman ] && ok "the instance sees only its shared run files (${rl% })" \
                                                || bad "unexpected /run/cwrap in the instance: ${rl}" ;;
            *) bad "unexpected /run/cwrap in the instance: ${rl}" ;;
        esac
        clog="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/client.log"
        if grep -qi "mmap" "${clog}" 2>/dev/null && grep -i "mmap" "${clog}" | grep -qi "error\|fail\|not in an allowed"; then
            warn "xpra's mmap transfer failed (slower windows), see ${clog}"
        else
            ok "xpra client log has no mmap errors"
        fi
        if [ "${rt}" = podman ]; then
            ctr() { podman ps --filter label=cwrap.instance=verify --filter "label=cwrap.kind=$1" --format '{{.Names}}'; }
            ipc() { readlink "/proc/$(podman inspect -f '{{.State.Pid}}' "$1" 2>/dev/null)/ns/ipc" 2>/dev/null; }
            helper="$(ctr xpra)"; client="$(ctr xpra-client)"
            sandbox="$(podman ps --filter label=cwrap.profile=verify --filter label=cwrap.kind=gui --format '{{.Names}}')"
            [ -n "${helper}" ] && [ -n "${client}" ] && [ -n "${sandbox}" ] &&
                ok "three containers: GUI helper, xpra client, desktop sandbox" || bad "containers: helper '${helper}', client '${client}', sandbox '${sandbox}'"
            self_ipc="$(readlink /proc/self/ns/ipc)"
            [ "$(ipc "${client}")" = "${self_ipc}" ] && [ -n "$(ipc "${helper}")" ] && [ "$(ipc "${helper}")" != "${self_ipc}" ] &&
                [ "$(ipc "${sandbox}")" = "$(ipc "${helper}")" ] &&
                ok "IPC: the client shares the host's (MIT-SHM with your X server), the sandbox the helper's" ||
                bad "IPC namespaces: client $(ipc "${client}"), helper $(ipc "${helper}"), sandbox $(ipc "${sandbox}"), host ${self_ipc}"
            [ "$(podman inspect -f '{{.HostConfig.NetworkMode}}' "${helper}" 2>/dev/null)" = none ] &&
                ok "the GUI helper has no network" || bad "the GUI helper has a network"
            hx="$(echo "${DISPLAY}" | sed -n 's/^:\([0-9]*\).*/\1/p')"
            if [ -n "${hx}" ]; then
                check "your X display is not reachable from the sandbox" \
                    cw --gui run sh -c "! test -S /tmp/.X11-unix/X${hx} && ! DISPLAY=:${hx} timeout 5 xdpyinfo >/dev/null 2>&1"
            fi
            podman kill "${client}" >/dev/null 2>&1
            new=""
            for _ in $(seq 40); do new="$(ctr xpra-client)"; [ -n "${new}" ] && [ "${new}" != "${client}" ] && break; sleep 0.5; done
            [ -n "${new}" ] && [ "${new}" != "${client}" ] && ok "a lost xpra client is restarted (${new})" || bad "the xpra client was not restarted"
        fi
        if [ "${rt}" = podman ] || command -v bindfs >/dev/null; then
            out="$(cd "${T}/live2" && cw --gui run sh -c 'pwd; cat hello' 2>/dev/null)"
            [ "${out}" = "$(printf '%s\nlive bind 2' "${T}/live2")" ] &&
                ok "a directory joins the running GUI instance at its own path" || bad "directory not at its own path in the GUI instance: ${out}"
        fi
        if cw stop >/dev/null 2>&1 && [ "$(systemctl --user is-active cwrap-verify.service)" != active ]; then
            ok "cwrap stop ends the GUI instance"
        else
            bad "cwrap stop did not end the GUI instance"
        fi
        if [ "${rt}" = podman ]; then
            sleep 1
            left="$(podman ps -a --filter label=cwrap.instance=verify --format '{{.Names}}'; podman ps -a --filter label=cwrap.profile=verify --format '{{.Names}}')"
            [ -z "${left}" ] && ok "no containers left after stop" || bad "containers left after stop: ${left}"
        else
            [ -z "$(grep "cwrap/.wrk/verify/" /proc/self/mountinfo)" ] && ok "live binds removed when the GUI instance stopped" || bad "live binds left after stop"
        fi
    fi
fi

printf '\n%d OK, %d warnings, %d failed\n' "${n_ok}" "${n_warn}" "${n_fail}"
[ "${n_fail}" -eq 0 ]
