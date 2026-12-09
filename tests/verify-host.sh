#!/bin/bash
# cwrap end-to-end check on a real computer: does the sandbox isolate what it should, and do the
# pieces work together? Run it after installing cwrap on a new machine or OS release.
#
#   tests/verify-host.sh [--gui] [--keep] [--scratch DIR] [--allow-nfs]
#                         [--storage-tmpfs] [--set SECTION.KEY=VALUE]...
#
#   --gui        also start a GUI instance (needs a graphical session: an xpra tray icon appears
#                for a few seconds; no app windows open)
#   --keep       keep the scratch directory (for debugging)
#   --scratch DIR  make the scratch directory in DIR (default: ~/.cache, or with ~/.cache on a
#                network filesystem the first usable [sandbox] local_candidates disk)
#   --allow-nfs  run on a network filesystem when no local disk is found (slow; podman may time out)
#   --storage-tmpfs  podman's storage on the runtime tmpfs ($XDG_RUNTIME_DIR), not in the scratch
#                directory (as on a diskless computer: e.g. --scratch /nfs/dir --allow-nfs --storage-tmpfs)
#   --set SECTION.KEY=VALUE  a setting of the throwaway profile, e.g. --set podman.userns=single
#
# Nothing of yours is used or changed: the checks run in a throwaway profile "verify" with its own
# config dir, a fake home, its own sandbox base and podman's own storage (not yours: its own
# storage.conf points into the scratch directory), all in one scratch directory that is removed at
# the end. The sandbox keyring password goes to a file there, not to your keyring.
# Exit status: 0 when no check failed (warnings are allowed).
#
# Each run leaves one text file ~/cwrap-verify-HOST-DATE.log: the output, then the details needed
# to look into a failure (versions, filesystems, podman's storage, configuration, the logs of the
# sandbox and the GUI instance). It contains no secrets of yours; send it to the maintainer.

set -u
gui=no
keep=no
scratch=""
allow_nfs=no
storage_tmpfs=no
sets=()
orig_args=("$@")
while [ $# -gt 0 ]; do
    case "$1" in
        --gui) gui=yes ;;
        --keep) keep=yes ;;
        --scratch) scratch="${2:-}"; shift; [ -n "${scratch}" ] || { echo "--scratch DIR" >&2; exit 2; } ;;
        --allow-nfs) allow_nfs=yes ;;
        --storage-tmpfs) storage_tmpfs=yes ;;
        --set) case "${2:-}" in *.*=*) sets+=("$2") ;; *) echo "--set SECTION.KEY=VALUE" >&2; exit 2 ;; esac; shift ;;
        -h|--help) sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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
is_netfs() {
    case "$(stat -f -c %T "$1" 2>/dev/null)" in
        nfs*|cifs|smb*|fuse.sshfs|afs|lustre|gpfs|ceph|9p) return 0 ;;
    esac
    return 1
}
if [ -n "${scratch}" ]; then
    mkdir -p "${scratch}" || exit 2
    parent="$(readlink -f "${scratch}")"
    if is_netfs "${parent}" && [ "${allow_nfs}" != yes ]; then
        echo "--scratch ${scratch} is on a network filesystem: use a local disk, or add --allow-nfs" >&2
        exit 2
    fi
else
    parent="${real_home}/.cache"
    mkdir -p "${parent}" || exit 2
    if is_netfs "${parent}"; then
        # as cwrap does for the sandboxes: the first usable local disk of [sandbox] local_candidates
        found=""
        while IFS= read -r c; do
            [ -n "${c}" ] || continue
            if mkdir -p "${c}" 2>/dev/null && [ -w "${c}" ] && ! is_netfs "${c}"; then found="${c}"; break; fi
        done < <("${cwrap}" _local_candidates 2>/dev/null)
        if [ -n "${found}" ]; then
            parent="$(readlink -f "${found}")"
        elif [ "${allow_nfs}" != yes ]; then
            echo "~/.cache is on a network filesystem and no [sandbox] local_candidates disk is usable" >&2
            echo "($("${cwrap}" _local_candidates 2>/dev/null | tr '\n' ' ')): give a local directory with" >&2
            echo "--scratch DIR, or run on the network filesystem with --allow-nfs" >&2
            exit 2
        fi
    fi
fi
T="$(mktemp -d "${parent}/cwrap-verify.XXXXXX")" || exit 2
case "${T}" in
    "${parent}"/cwrap-verify.??????) ;;
    *) echo "unexpected scratch directory ${T}" >&2; exit 2 ;;
esac
T_made="${T}"
T="$(readlink -f "${T}")"          # cwrap works with real paths (~/.cache may be a symlink)
B="${T}/base"

# podman: its own storage in the scratch directory, never yours. The fake config directory has a
# storage.conf of its own (podman reads it from there, with its storage path), the run root and
# podman's temporary directory are on the runtime tmpfs (short paths; its own pause process).
P_made=""
if command -v podman >/dev/null; then
    P_made="$(mktemp -d "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap-verify.XXXXXX")" || exit 2
    case "${P_made}" in
        */cwrap-verify.??????) ;;
        *) echo "unexpected scratch directory ${P_made}" >&2; exit 2 ;;
    esac
    S="${T}/storage"
    [ "${storage_tmpfs}" = yes ] && S="${P_made}/storage"
    mkdir -p "${T}/config/containers" "${S}"
    # vfs: works everywhere, and cwrap's containers have no image layers to copy (--rootfs)
    printf '[storage]\ndriver = "vfs"\ngraphroot = "%s"\nrunroot = "%s"\n' "${S}" "${P_made}/run" \
        > "${T}/config/containers/storage.conf"
    printf '[engine]\ntmp_dir = "%s"\n' "${P_made}/tmp" > "${T}/config/containers/containers.conf"
fi
unset CONTAINERS_CONF CONTAINERS_STORAGE_CONF CONTAINERS_REGISTRIES_CONF REGISTRIES_CONFIG_PATH \
      CONTAINER_HOST CONTAINER_CONNECTION
export XDG_CONFIG_HOME="${T}/config"
export HOME="${T}/home"
export XDG_DATA_HOME="${HOME}/.local/share"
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
for kv in ${sets[@]+"${sets[@]}"}; do
    "${cwrap}" --profile verify config set "${kv%%=*}" "${kv#*=}" >/dev/null || { echo "--set ${kv}: refused" >&2; exit 2; }
done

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
    for d in "${real_home}" "${T}" "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"; do
        printf '%-12s %s\n' "$(stat -f -c %T "${d}" 2>/dev/null)" "${d}"
    done
    sec "podman"
    podman version 2>&1 | head -12
    echo "(the scratch storage of these checks, not yours)"
    timeout 60 podman info --format 'graphroot {{.Store.GraphRoot}} ({{.Store.GraphDriverName}})
runroot {{.Store.RunRoot}}
oci runtime {{.Host.OCIRuntime.Name}} {{.Host.OCIRuntime.Version}}
cgroup manager {{.Host.CgroupManager}}' 2>&1
    echo "cgroup filesystem: $(stat -f -c %T /sys/fs/cgroup)"
    echo "podman's uid map: $(podman unshare cat /proc/self/uid_map 2>&1 | tr -s ' ' | tr '\n' ';')"
    g="$(timeout 60 podman info --format '{{.Store.GraphRoot}}' 2>/dev/null)"
    [ -n "${g}" ] && echo "graphroot filesystem: $(stat -f -c %T "${g}" 2>/dev/null)"
    podman ps -a --format '{{.Names}} {{.Status}} {{.Labels}}' 2>&1 | grep -i cwrap | head -20
    show "${T}/podman-init.log"
    sec "cwrap config"
    cw config show 2>&1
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
    systemctl --user stop cwrap-verify-forward.service >/dev/null 2>&1
    # the mounts of this install's app images: they are in the user's own podman namespace
    "${cwrap}" _apps release >/dev/null 2>&1
    [ -n "${listeners}" ] && kill ${listeners} 2>/dev/null
    diagnostics "${orig_args[@]+"${orig_args[@]}"}" 2>&1 | sed 's/\x1b\[[0-9;]*m//g' >> "${log}"
    echo "log: ${log}"
    if [ "${keep}" = yes ]; then
        echo "scratch directory kept: ${T} ${P_made}"
        return
    fi
    if [ -n "${P_made}" ]; then
        # files the sandboxes made under subordinate ids (and podman's storage) need podman's
        # namespace to remove; then end the scratch storage's own pause process
        podman unshare rm -rf "${T_made}/" 2>/dev/null
        pp="$(cat "${P_made}/tmp/pause.pid" 2>/dev/null)"
        [ -n "${pp}" ] && kill "${pp}" 2>/dev/null
        podman unshare rm -rf "${P_made}/" 2>/dev/null
        rm -rf "${P_made}/" 2>/dev/null
    fi
    rm -rf "${T_made}/"
}
trap cleanup EXIT

echo "cwrap: $("${cwrap}" version 2>/dev/null)   scratch: ${T} ($(stat -f -c %T "${T}"))"

# --- setup ------------------------------------------------------------------------------------------------
section "setup"
# podman sets up the scratch storage at its first command; do it here, timed, and make sure it
# is the scratch one before any check runs a container
t0=$(date +%s)
if timeout 300 podman info >"${T}/podman-init.log" 2>&1 && timeout 120 podman unshare true >>"${T}/podman-init.log" 2>&1; then
    g="$(podman info --format '{{.Store.GraphRoot}}' 2>/dev/null)"
    r="$(podman info --format '{{.Store.RunRoot}}' 2>/dev/null)"
    case "${g}|${r}" in
        "${S}|${P_made}/run") ok "podman's scratch storage set up ($(( $(date +%s) - t0 ))s; $(podman info --format '{{.Store.GraphDriverName}}' 2>/dev/null))" ;;
        *) bad "podman would use other storage (${g}, ${r}), not the scratch one: stopping"; exit 1 ;;
    esac
else
    bad "podman could not set up the scratch storage:"; tail -5 "${T}/podman-init.log" | sed 's/^/        /'
    exit 1
fi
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
# the session's own root (on the runtime tmpfs): nothing of the host's /run
check "/run is the session's own (no host system bus, no host user runtime dir)" \
    inside sh -c '! test -e /run/dbus/system_bus_socket && ! test -e /run/user/$(id -u)/bus && ! test -e /run/user/$(id -u)/systemd'
n="$(inside sh -c 'ls -d /proc/[0-9]* | wc -l')"
[ -n "${n}" ] && [ "${n}" -lt 20 ] && ok "own PID namespace (${n} processes visible)" || bad "host processes visible (${n:-?})"
check "[links] symlink exists inside" inside test -L /cwrap-verify-link
check "cwrap's host-side run directory is not visible (/run/cwrap holds only lib, apps)" \
    inside sh -c '[ -z "$(ls -A /run/cwrap | grep -vx "lib\|apps")" ] && ! ls -A "/run/user/$(id -u)" | grep -qx cwrap'

# --- app images (APP/VERSION.sqfs, mounted with squashfuse in podman's namespace) -----------------------
inst="$(dirname "$(dirname "${cwrap}")")"
images=()
for a in claude-desktop vscode firefox gui; do
    v="$(cat "${inst}/apps/${a}/current" 2>/dev/null)"
    [ -n "${v}" ] && [ -f "${inst}/apps/${a}/${v}.sqfs" ] && images+=("${a}")
done
if [ ${#images[@]} -gt 0 ]; then
    section "app images (${images[*]})"
    for a in "${images[@]}"; do
        [ "${a}" = gui ] && continue           # the GUI helper's (checked with --gui)
        check "${a}: its image is in the sandbox (/run/cwrap/apps/${a})" inside sh -c "[ -n \"\$(ls -A /run/cwrap/apps/${a})\" ]"
        check "${a}: read-only" inside sh -c "! touch /run/cwrap/apps/${a}/cwrap-verify 2>/dev/null"
    done
    check "the images are not mounted on the host" sh -c "! grep -q ' ${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/.apps/' /proc/self/mountinfo"
fi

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
else
    bad "host services reachable from the sandbox: ${reach:-?}"
fi
kill ${listeners} 2>/dev/null; listeners=""
t="$(cat /proc/sys/dev/tty/legacy_tiocsti 2>/dev/null)"
case "${t}" in
    0) ok "kernel blocks TIOCSTI terminal injection" ;;
    *)  # push "echo cwrap-injected" into the terminal from inside an interactive sandbox, then see
        # whether the shell around it (in a terminal of its own, made by script) reads it afterwards.
        # script's input stays open (sleep): an EOF from it would reach that shell before the text
        inj='import fcntl, termios
for c in "echo cwrap-injected\n": fcntl.ioctl(0, termios.TIOCSTI, c.encode())
print("pushed")'
        out="$(cd "${HOME}" && sleep 15 | timeout 120 script -qec "'${cwrap}' --profile verify --no-cwd run python3 -c '${inj}'; read -t 3 l; echo \"after:\${l}\"" /dev/null 2>&1 | tr -d '\r')"
        case "${out}" in
            *pushed*after:echo\ cwrap-injected*) bad "TIOCSTI: input pushed inside the sandbox reached your terminal" ;;
            *pushed*after:*) ok "kernel allows TIOCSTI, but input pushed inside the sandbox stays there (own terminal)" ;;
            *) warn "TIOCSTI check inconclusive: $(echo "${out}" | tail -2 | tr '\n' ' ')" ;;
        esac ;;
esac

# --- live binds -------------------------------------------------------------------------------------------
section "live binds"
# a directory added to one running sandbox (a worker), injected into it: nothing mounted on the
# host. It is at its own path unless that is in a system directory (e.g. a scratch dir under
# /var/tmp): then under /wrk
cw --no-cwd run sleep 600 >/dev/null 2>&1 &
keeper=$!
wk=""
for _ in $(seq 60); do
    wk="$(cw status 2>/dev/null | sed -n 's/^    \(run-[0-9a-f]*\)\(: none\)\{0,1\}$/\1/p' | head -1)"
    [ -n "${wk}" ] && break; sleep 0.5
done
ctr="cwrap-verify-${wk}"
pexec() { podman exec "${ctr}" sh -c "$1" >/dev/null 2>&1; }
topdst() {   # where bind number $1 of the worker is inside
    cw bind 2>/dev/null | awk -v n="#$1" '$1 == n { print ($2 == "read-only") ? $3 : $2 }'
}
mkdir -p "${T}/stack/a/task1"; echo task > "${T}/stack/a/task1/f"
if [ -z "${wk}" ]; then
    bad "no running sandbox to bind into (cwrap status shows none)"
else
    cw bind --to "${wk}" "${T}/live" </dev/null >/dev/null 2>&1
    P="$(topdst 1)"; own=no; [ "${P}" = "${T}/live" ] && own=yes
    if [ -n "${P}" ] && pexec "cat '${P}/hello'"; then
        ok "cwrap bind: a directory appears in a running sandbox ($([ "${own}" = yes ] && echo "at its own path" || echo "as ${P}: ${T} is in a system directory"))"
    else
        bad "cwrap bind: the directory did not appear in the running sandbox (${P:-not listed})"
    fi
    grep -q "${T}/live" /proc/self/mountinfo && bad "a live bind is mounted on the host" || ok "nothing mounted on the host for live binds"
    cw status 2>/dev/null | grep -A5 "^    ${wk}\$" | grep -q "#1 .*${T}/live" && ok "cwrap status lists it under that sandbox" ||
        bad "cwrap status: $(cw status 2>&1 | grep -A5 "${wk}")"
    check "another sandbox does not get it" inside sh -c "! test -e '${P}/hello'"
    cw bind --to "${wk}" --ro "${T}/live2" </dev/null >/dev/null 2>&1
    P2="$(topdst 2)"
    check "a --ro live bind is read-only" pexec "test -e '${P2}/hello' && ! touch '${P2}/x'"
    check "/wrk is read-only inside" pexec '! touch /wrk/x'
    # stacking: a read-write parent over a read-only bind, then taken off again
    cw bind --to "${wk}" --ro "${T}/stack/a/task1" </dev/null >/dev/null 2>&1
    T1="$(topdst 3)"
    out="$(cw bind --to "${wk}" "${T}/stack/a" </dev/null 2>&1)"
    case "${out}" in *--cover-ro*) ok "read-write over a read-only bind is refused without a terminal" ;;
                     *) bad "read-write over read-only, no terminal: ${out}" ;; esac
    cw --cover-ro bind --to "${wk}" "${T}/stack/a" </dev/null >/dev/null 2>&1
    check "with --cover-ro the parent is stacked on top (task1 writable)" pexec "touch '${T1}/w1'"
    cw unbind --to "${wk}" </dev/null >/dev/null 2>&1
    check "cwrap unbind takes the latest off (task1 read-only again)" pexec "test -e '${T1}/f' && ! touch '${T1}/w2'"
    cw --cover-ro bind --to "${wk}" "${T}/stack/a" </dev/null >/dev/null 2>&1
    cw unbind --to "${wk}" 3 </dev/null >/dev/null 2>&1
    if pexec "touch '${T1}/w3'" && [ "$(topdst 3)" = "$(dirname "${T1}")" ]; then
        ok "unbinding a lower bind keeps the later one over it (#4 became #3)"
    else
        bad "after unbinding #3: $(cw bind 2>&1 | tr '\n' ' ')"
    fi
    cw unbind --to "${wk}" --all </dev/null >/dev/null 2>&1
    [ -z "$(cw bind 2>/dev/null | grep '#')" ] && ! pexec "test -e '${P}/hello'" &&
        ok "cwrap unbind --all" || bad "binds left after unbind --all: $(cw bind 2>&1 | tr '\n' ' ')"
    out="$(cw wrkbind --to "${wk}" "${T}/live" </dev/null 2>&1; cw wrkunbind --to "${wk}" </dev/null 2>&1)"
    [ -z "$(cw bind 2>/dev/null | grep '#')" ] && ok "the old names wrkbind and wrkunbind still work" || bad "wrkbind/wrkunbind: ${out}"
fi
podman kill "${ctr}" >/dev/null 2>&1; wait "${keeper}" 2>/dev/null

# --- port forwarding ([forward]) --------------------------------------------------------------
fwd=no
section "port forwarding"
fetch='import sys, urllib.request
try: print(urllib.request.urlopen(sys.argv[1], timeout=8).read().decode().strip())
except Exception as e: print("error: %s" % e)'
serve() {   # serve ADDRESS PORT TEXT: a throwaway web server on the host
    mkdir -p "${T}/www-$2"; echo "$3" > "${T}/www-$2/index.html"
    python3 -m http.server --bind "$1" --directory "${T}/www-$2" "$2" >/dev/null 2>&1 &
    listeners="${listeners} $!"
}
pl=$((20000 + RANDOM % 10000)); pl2=$((pl + 1)); px=$((pl + 2)); pr=$((pl + 3)); pv=$((pl + 4))
lan="$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p')"
serve 127.0.0.1 "${pl}" forwarded-local          # on both loopback addresses: pasta can take it
python3 -m http.server --bind ::1 --directory "${T}/www-${pl}" "${pl}" >/dev/null 2>&1 &
listeners="${listeners} $!"
serve 127.0.0.1 "${pv}" forwarded-v4only         # 127.0.0.1 only: cwrap's relay
serve 127.0.0.1 "${px}" not-forwarded
[ -n "${lan}" ] && serve "${lan}" "${pr}" forwarded-remote
sleep 0.5
{
    echo "[forward]"
    echo "${pl} = ${pl}"
    echo "${pl2} = 127.0.0.1:${pl}"
    echo "${pv} = 127.0.0.1:${pv}"
    [ -n "${lan}" ] && echo "${pr} = ${lan}:${pr}"
} >> "${XDG_CONFIG_HOME}/cwrap/profiles/verify.ini"
fwd=yes
dry="$(cw --dry-run run true 2>/dev/null)"
how="$(grep -q -- "-T,${pl}:${pl}" <<<"${dry}" && echo "pasta -T" || echo "cwrap's relay")"
howv="$(grep -q -- "-T,${pv}:${pv}" <<<"${dry}" && echo "pasta -T" || echo "cwrap's relay")"
out="$(inside python3 -c "${fetch}" "http://127.0.0.1:${pl}/")"
[ "${out}" = forwarded-local ] && ok "a host 127.0.0.1 port reaches the sandbox (${how})" || bad "forwarded 127.0.0.1:${pl}: ${out}"
out="$(inside python3 -c "${fetch}" "http://localhost:${pl2}/")"
[ "${out}" = forwarded-local ] && ok "under another port number, by the name localhost" || bad "forwarded localhost:${pl2} -> ${pl}: ${out}"
out="$(inside python3 -c "${fetch}" "http://localhost:${pv}/")"
[ "${out}" = forwarded-v4only ] && ok "a service on 127.0.0.1 only, by the name localhost (${howv})" || bad "forwarded localhost:${pv} (127.0.0.1 only): ${out}"
out="$(inside python3 -c "${fetch}" "http://127.0.0.1:${px}/")"
case "${out}" in error:*) ok "a host port that is not listed stays unreachable" ;; *) bad "unlisted host port ${px} is reachable: ${out}" ;; esac
if [ -n "${lan}" ]; then
    out="$(inside python3 -c "${fetch}" "http://127.0.0.1:${pr}/")"
    [ "${out}" = forwarded-remote ] && ok "another address (${lan}:${pr}) through cwrap's relay" || bad "forwarded ${lan}:${pr}: ${out}"
else
    warn "no non-loopback address here: forwarding to another address not checked"
fi
out="$(cd "${HOME}/proj" && cw --net none run python3 -c "${fetch}" "http://127.0.0.1:${pl}/" 2>/dev/null)"
[ "${out}" = forwarded-local ] && ok "--net none: the forwarded port still works (relay), nothing else" || bad "--net none forward: ${out}"
systemctl --user is-active cwrap-verify-forward.service >/dev/null 2>&1 && ok "the relay runs as cwrap-verify-forward.service" ||
    bad "the relay service cwrap-verify-forward.service is not running"
grep -q "forward: sandbox port ${pl} " <(cw doctor 2>&1) && ok "cwrap doctor lists the forwards" || bad "cwrap doctor does not list the forwards"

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
        if [ "${fwd}" = yes ]; then
            out="$(cw --gui run python3 -c "${fetch}" "http://127.0.0.1:${pl}/" 2>/dev/null)"
            [ "${out}" = forwarded-local ] && ok "apps in the GUI instance reach the forwarded port" || bad "GUI instance forward: ${out}"
            out="$(cw --gui run python3 -c "${fetch}" "http://localhost:${pl2}/" 2>/dev/null)"
            [ "${out}" = forwarded-local ] && ok "and the second one (a second app: the listener is shared)" || bad "GUI instance forward ${pl2}: ${out}"
        fi
        busid='busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus GetId'
        mine="$(${busid} 2>/dev/null)"
        theirs="$(cw --gui run sh -c "${busid}" 2>/dev/null)"
        if [ -n "${theirs}" ] && [ "${theirs}" != "${mine}" ]; then
            ok "private session bus (not yours)"
        else
            bad "session bus: ${theirs:-not reachable} (yours: ${mine:-?})"
        fi
        # no desktop portal: Electron would use it for its file dialogs, and it does not work there
        v="$(cw --gui run sh -c 'timeout 10 busctl --user call org.freedesktop.portal.Desktop /org/freedesktop/portal/desktop org.freedesktop.DBus.Peer Ping 2>&1 || echo no-portal' 2>/dev/null)"
        case "${v}" in
            *no-portal*) ok "no desktop portal on the private bus (apps use their own file dialog)" ;;
            *) bad "a desktop portal answers on the private bus: ${v}" ;;
        esac
        v="$(cw --gui run sh -c 'echo verify-secret | timeout 20 secret-tool store --label=cwrap-verify cwrap-verify 1 && timeout 20 secret-tool lookup cwrap-verify 1' 2>/dev/null)"
        [ "${v}" = verify-secret ] && ok "sandbox keyring stores and returns a secret without asking" || warn "sandbox keyring did not answer (secret-tool missing, or keyring off?)"
        rl="$(cw --gui run sh -c 'ls -A /run/cwrap' 2>/dev/null | tr '\n' ' ')"
        case " ${rl}" in
            *" instance.json "*|*" instance.log "*|*" client.log "*|*" active.lock "*|*" xpra.log "*|*" host.xauth "*)
                bad "the instance sees cwrap's host-side state: ${rl}" ;;
            *" xpra.sock "*) bad "the xpra socket is in the desktop sandbox: ${rl}" ;;
            *" ready "*) ok "the instance sees only its shared run files (${rl% })" ;;
            *) bad "unexpected /run/cwrap in the instance: ${rl}" ;;
        esac
        clog="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/client.log"
        last_attach() {   # the latest client session in client.log (the file keeps earlier ones)
            awk '/^=== /{buf=""} {buf=buf $0 "\n"} END{printf "%s", buf}' "${clog}" 2>/dev/null
        }
        for _ in $(seq 40); do     # the client sets up mmap a moment after it attaches
            last_attach | tail -n +2 | grep -qi "mmap\|desktop size" && break
            sleep 0.5
        done
        if last_attach | grep -qi "failed to initialize Gtk\|Authorization required\|Invalid MIT-MAGIC-COOKIE\|cannot open display"; then
            bad "the xpra client cannot open your display ${DISPLAY}: $(last_attach | grep -v "^===" | grep -i -m1 "Authorization\|MIT-MAGIC\|display")"
        elif last_attach | tail -n +2 | grep -qi "mmap\|desktop size"; then
            ok "xpra client attached to your display ${DISPLAY}"
        else
            bad "the xpra client did not attach, see ${clog}"
        fi
        # a Wayland desktop: xpra as a Wayland client (it then handles the keyboard layouts)
        wsock="${WAYLAND_DISPLAY:-}"
        [ -n "${wsock}" ] && [ "${wsock#/}" = "${wsock}" ] && wsock="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/${wsock}"
        if [ -n "${wsock}" ] && [ -S "${wsock}" ]; then
            if last_attach | grep -q "GTK3 Wayland client"; then ok "xpra client runs as a Wayland client (Wayland desktop)"
            else bad "Wayland desktop, but the xpra client is not a Wayland client, see ${clog}"; fi
        elif last_attach | grep -q "GTK3 X11 client"; then
            ok "xpra client runs as an X11 client"
        else
            bad "the xpra client is not an X11 client, see ${clog}"
        fi
        if last_attach | tail -n +2 | grep -i "mmap" | grep -qi "error\|fail\|not in an allowed"; then
            warn "xpra's mmap transfer failed (slower windows), see ${clog}"
        else
            ok "xpra client log has no mmap errors"
        fi
        # the mmap area is a file on the runtime tmpfs: one larger than its free space ends the
        # xpra server with SIGBUS once xpra has written that much (xpra's own minimum: 2GB)
        msize="$(last_attach | head -1 | grep -o "XPRA_MMAP_MAX_SIZE=[0-9]*" | cut -d= -f2)"
        tsize="$(df -B1 --output=size "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" 2>/dev/null | tail -1 | tr -d ' ')"
        if last_attach | head -1 | grep -q -- "--mmap=no"; then
            warn "no room for xpra's mmap area on the runtime tmpfs ($((tsize >> 20))MB): slower windows"
        elif [ -z "${msize}" ]; then
            bad "the xpra client has xpra's own mmap size (2GB), not one fitting the runtime tmpfs ($((tsize >> 20))MB)"
        elif [ $((msize * 4)) -gt "${tsize}" ]; then
            bad "xpra's mmap area ($((msize >> 20))MB) is more than a quarter of the runtime tmpfs ($((tsize >> 20))MB)"
        else
            ok "xpra's mmap area ($((msize >> 20))MB) fits the runtime tmpfs ($((tsize >> 20))MB)"
        fi
        xlog="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/cwrap/verify/xpra.log"
        hsize="$(xdpyinfo 2>/dev/null | sed -n 's/^ *dimensions: *\([0-9]*x[0-9]*\) pixels.*/\1/p' | head -1)"
        if [ ! -s "${xlog}" ]; then
            bad "no GUI helper log ${xlog}"
        elif [ -n "${hsize}" ] && ! grep -qE " ${hsize} [0-9.]+Hz|display now set to ${hsize}" "${xlog}"; then
            bad "the sandbox display was not resized to your screen (${hsize}), see ${xlog}"
        elif grep -q "DPI Issue" "${xlog}" 2>/dev/null; then
            bad "xpra reported a DPI issue after resizing to your screen, see ${xlog}"
        elif grep -q "no Xorg dummy driver" "${xlog}" 2>/dev/null; then
            warn "the GUI tree has no Xorg dummy driver: its display is Xvfb (admin: cwrap admin fetch gui)"
        else
            ok "the sandbox display is Xdummy, and xpra reports no DPI issue"
        fi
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
        if [ "${own:-yes}" = no ]; then
            warn "not checked: a directory joining the GUI instance at its own path (${T} is in a system directory)"
        else
            out="$(cd "${T}/live2" && cw --gui run sh -c 'pwd; cat hello' 2>/dev/null)"
            [ "${out}" = "$(printf '%s\nlive bind 2' "${T}/live2")" ] &&
                ok "a directory joins the running GUI instance at its own path" || bad "directory not at its own path in the GUI instance: ${out}"
            # (earlier --gui runs of this script bound their own current directory before it)
            cw bind 2>/dev/null | grep -A9 '^gui-' | grep -q "#[0-9]* .*${T}/live2  (--gui run)" &&
                ok "it is a live bind of the GUI instance's sandbox" || bad "GUI binds: $(cw bind 2>&1 | tr '\n' ' ')"
            cw unbind </dev/null >/dev/null 2>&1
            ! cw bind 2>/dev/null | grep -q "${T}/live2" && ok "cwrap unbind (no --to): the GUI instance's latest bind" ||
                bad "GUI binds after unbind: $(cw bind 2>&1 | tr '\n' ' ')"
        fi
        if cw stop >/dev/null 2>&1 && [ "$(systemctl --user is-active cwrap-verify.service)" != active ]; then
            ok "cwrap stop ends the GUI instance"
        else
            bad "cwrap stop did not end the GUI instance"
        fi
        sleep 1
        left="$(podman ps -a --filter label=cwrap.instance=verify --format '{{.Names}}'; podman ps -a --filter label=cwrap.profile=verify --format '{{.Names}}')"
        [ -z "${left}" ] && ok "no containers left after stop" || bad "containers left after stop: ${left}"
    fi
fi

printf '\n%d OK, %d warnings, %d failed\n' "${n_ok}" "${n_warn}" "${n_fail}"
[ "${n_fail}" -eq 0 ]
