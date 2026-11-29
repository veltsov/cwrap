#!/bin/bash
# cwrap podman-backend feasibility spike (T1-T4; T5 when run as a user without subordinate ids).
#
# Starts a rootless podman container whose root is an almost empty skeleton directory, with the
# host's /usr and /etc bound read-only (the cwrap way), and checks:
#   T1  the worker works: identity from generated passwd/group, writable home, host tools
#   T2  isolated network: internet + DNS work; host 127.0.0.1, host gateway and host abstract
#       unix sockets are NOT reachable
#   T3  live binds made on the host after the start appear in /wrk (rslave propagation)
#   T6  in-place binding without bindfs: open_tree + move_mount from the rootless namespace
#   T4  in-place binding: lib/host/nsbind.py run in the container's mount namespace through
#       `podman unshare nsenter`, and the `podman exec --privileged` fallback
# The user-namespace mode is detected: keep-id when podman has subordinate ids, else single-id
# (--uidmap UID:0:1), which is T5.
#
# Usage: spike.sh [--keep]     (--keep: leave the container and files for inspection)
# Needs: podman, python3, nsenter; bindfs optional. Changes nothing outside
# ~/.cache/cwrap-spike-PID, $XDG_RUNTIME_DIR/cwrap-spike-PID, ~/cwrap-spike-src-PID and the container cwrap-spike-<pid>.

set -u
KEEP=0; [ "${1:-}" = "--keep" ] && KEEP=1
HERE=$(cd "$(dirname "$0")" && pwd)
NSBIND=""
for f in "$HERE/nsbind.py" "$HERE/../../lib/host/nsbind.py"; do [ -f "$f" ] && NSBIND=$f && break; done

RUN=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
# Layout (found on podman 3.4): mounts made later propagate into a running container only when the
# /wrk source is on a disk mount that does NOT also hold the --rootfs directory (crun makes the
# mount holding the rootfs private in the container), and not under /run/user (no propagation
# at all from there). So: the empty rootfs skeleton on the runtime tmpfs ($W), and sandbox home,
# /tmp and /wrk on the disk base ($B).
# Nothing of the base stays on NFS (FUSE unmounts there are unreliable; podman storage must be
# local): when the home is on a network filesystem, the WHOLE base moves to the first usable local
# candidate, as cwrap's (and csbx's) [sandbox] local_candidates = /l/$USER /var/tmp/$USER.
is_netfs() { case "$(findmnt -n -o FSTYPE -T "$1" 2>/dev/null)" in nfs*|cifs|smb*|afs|ceph|glusterfs|fuse.sshfs|lustre|gpfs|beegfs) return 0;; esac; return 1; }
local_base() {
    if [ -n "${SPIKE_BASE:-}" ]; then echo "$SPIKE_BASE"; return; fi
    if ! is_netfs "$HOME"; then echo "$HOME/.cache"; return; fi
    for c in "/l/$USER" "/var/tmp/$USER"; do
        mkdir -p -m 700 "$c" 2>/dev/null || continue
        [ -d "$c" ] && [ ! -L "$c" ] && [ "$(stat -c %u "$c")" = "$(id -u)" ] && ! is_netfs "$c" && { echo "$c"; return; }
    done
    echo ""
}
BASE=$(local_base)
[ -n "$BASE" ] || { echo "home is on a network filesystem and no local candidate (/l/\$USER, /var/tmp/\$USER) is usable" >&2; exit 2; }
B=$BASE/cwrap-spike-$$
W=$RUN/cwrap-spike-$$
SRC=$HOME/cwrap-spike-src-$$
C=cwrap-spike-$$
LOG=$HOME/cwrap-spike.log
: > "$LOG"
RESULTS=()
LISTENERS=()

res() { RESULTS+=("$1|$2|$3"); printf '%-5s %-28s %s\n' "$1" "$2" "$3" >> "$LOG"; }
log() { echo "--- $*" >> "$LOG"; }
inside() { podman exec "$C" "$@" 2>>"$LOG"; }
inside_sh() { podman exec "$C" /bin/bash -c "$1" 2>>"$LOG"; }

umount_fuse() { fusermount3 -u "$1" 2>/dev/null || fusermount -u "$1" 2>/dev/null; }

cleanup() {
    [ $KEEP = 1 ] && { echo "kept: container $C, $B, $W, $SRC; listeners ${LISTENERS[*]}"; return; }
    podman kill "$C" >/dev/null 2>&1; podman rm -f "$C" >/dev/null 2>&1
    for p in "${LISTENERS[@]}"; do kill "$p" 2>/dev/null; done
    for m in $(findmnt -rn -o TARGET 2>/dev/null | grep -e "^$W/" -e "^$B/" | sort -r); do umount_fuse "$m"; done
    podman unshare sh -c "for m in \$(findmnt -rn -o TARGET | grep -e '^$W/' -e '^$B/' | sort -r); do umount \$m; done" 2>/dev/null
    if findmnt -rn -o TARGET | grep -q -e "^$W/" -e "^$B/"; then
        echo "WARNING: mounts left under $W or $B, not deleting them" >&2
    else
        podman unshare rm -rf "$W" "$B"    # crun leaves files owned by subordinate ids in the rootfs
    fi
    rm -rf "$SRC"
}
trap cleanup EXIT

# ---------------------------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------------------------
. /etc/os-release
PV=$(podman version --format '{{.Client.Version}}' 2>/dev/null || podman --version | awk '{print $3}')
PMAJ=${PV%%.*}; PMIN=$(echo "$PV" | cut -d. -f2)
NET=${NET:-}
if [ -z "$NET" ]; then
    if command -v pasta >/dev/null && { [ "$PMAJ" -ge 5 ] || { [ "$PMAJ" -eq 4 ] && [ "$PMIN" -ge 4 ]; }; }; then
        NET=pasta
    else
        NET=slirp4netns
    fi
fi
UIDMAP_LINES=$(podman unshare cat /proc/self/uid_map 2>>"$LOG" | wc -l)
if [ "$UIDMAP_LINES" -le 1 ]; then MODE=single-id; else MODE=keep-id; fi
SELINUX=off
command -v selinuxenabled >/dev/null && selinuxenabled && SELINUX=on
AA=$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo -)
HOSTINFO="$(hostname) | $PRETTY_NAME | home $(findmnt -n -o FSTYPE -T "$HOME") | kernel $(uname -r) | podman $PV | net $NET | userns $MODE | selinux $SELINUX | aa_userns_restrict $AA"
echo "$HOSTINFO" >> "$LOG"

# ---------------------------------------------------------------------------------------------
# Skeleton root, generated identity files, sandbox home, /wrk
# ---------------------------------------------------------------------------------------------
mkdir -p "$W/rootfs" "$B"/{etc,home,tmp,wrk} "$SRC"
B=$(realpath "$B"); W=$(realpath "$W")    # findmnt reports real paths; SRC stays the logical path
echo "hello from the host" > "$SRC/hello.txt"
R=$W/rootfs
mkdir -p "$R"/{usr,etc,proc,sys,dev,tmp,run,var,wrk} "$R$HOME"
LIBARGS=()
for l in bin sbin lib lib32 lib64 libx32; do
    if [ -L "/$l" ]; then ln -s "$(readlink "/$l")" "$R/$l"
    elif [ -d "/$l" ]; then mkdir -p "$R/$l"; LIBARGS+=(-v "/$l:/$l:ro"); fi
done
{ echo "root:x:0:0:root:/root:/usr/sbin/nologin"; getent passwd "$(id -un)"; } > "$B/etc/passwd"
{ echo "root:x:0:"; getent group "$(id -g)"; } > "$B/etc/group"
printf 'passwd: files\ngroup: files\nshadow: files\nhosts: files dns\n' > "$B/etc/nsswitch.conf"

if [ "$MODE" = single-id ]; then
    USERNS=(--uidmap "$(id -u):0:1" --gidmap "$(id -g):0:1" --user "$(id -u):$(id -g)"
            --sysctl "net.ipv4.ping_group_range=$(id -g) $(id -g)")
else
    USERNS=(--userns=keep-id)
fi
LABEL=(); [ $SELINUX = on ] && LABEL=(--security-opt label=disable)

RUNARGS=(-d --rm --name "$C" --rootfs "${USERNS[@]}" "${LABEL[@]}"
    --network "$NET" --hostname cwrap-spike --cap-drop all --security-opt no-new-privileges
    -v /usr:/usr:ro -v /etc:/etc:ro "${LIBARGS[@]}"
    -v "$B/etc/passwd:/etc/passwd:ro" -v "$B/etc/group:/etc/group:ro"
    -v "$B/etc/nsswitch.conf:/etc/nsswitch.conf:ro"
    -v "$B/home:$HOME" -v "$B/tmp:/tmp" -v "$B/wrk:/wrk:ro,rslave"
    -e "HOME=$HOME" -e "USER=$(id -un)" -e PATH=/usr/local/bin:/usr/bin:/bin -w "$HOME"
    "$R" /usr/bin/sleep infinity)
log "podman run ${RUNARGS[*]}"

# ---------------------------------------------------------------------------------------------
# T1 worker
# ---------------------------------------------------------------------------------------------
t0=$(date +%s.%N)
if ! out=$(podman run "${RUNARGS[@]}" 2>&1); then
    echo "$out" >> "$LOG"
    res FAIL "T1 start container" "$(echo "$out" | tail -1)"
    START_OK=0
else
    START_OK=1
    t1=$(date +%s.%N)
    res PASS "T1 start container" "$(printf '%.2f s' "$(echo "$t1 - $t0" | bc 2>/dev/null || python3 -c "print($t1-$t0)")")"
fi

if [ $START_OK = 1 ]; then
    t0=$(date +%s.%N); inside true; t1=$(date +%s.%N)
    res INFO "T1 exec latency" "$(python3 -c "print('%.2f s' % ($t1-$t0))")"
    u=$(inside id -un); [ "$u" = "$(id -un)" ] && res PASS "T1 identity (id -un)" "$u" || res FAIL "T1 identity (id -un)" "got '$u'; $(inside id)"
    h=$(inside getent passwd "$(id -un)" | cut -d: -f6); [ "$h" = "$HOME" ] && res PASS "T1 getent passwd home" "$h" || res FAIL "T1 getent passwd home" "got '$h'"
    inside_sh "touch \$HOME/.spike && rm \$HOME/.spike" && res PASS "T1 home writable" "" || res FAIL "T1 home writable" ""
    inside_sh "touch /tmp/.spike" && res PASS "T1 /tmp writable" "" || res FAIL "T1 /tmp writable" ""
    for t in git python3 bash; do
        command -v $t >/dev/null || { res INFO "T1 tool $t" "not installed on the host"; continue; }
        o=$(inside_sh "$t --version 2>&1 | head -1"); [ -n "$o" ] && res PASS "T1 tool $t" "$o" || res FAIL "T1 tool $t" "fails inside"
    done
    o=$(inside python3 -c 'import ssl,sqlite3,ctypes;print("ssl sqlite3 ctypes ok")') && res PASS "T1 python modules" "$o" || res FAIL "T1 python modules" ""
    o=$(inside_sh '. /etc/os-release; echo $PRETTY_NAME'); [ "$o" = "$PRETTY_NAME" ] && res PASS "T1 host /etc visible" "$o" || res FAIL "T1 host /etc visible" "$o"
    res INFO "T1 owner of /usr/bin/ls" "$(inside stat -c '%U:%G' /usr/bin/ls)"
    inside_sh "touch /usr/.spike" 2>/dev/null && res FAIL "T1 /usr read-only" "writable!" || res PASS "T1 /usr read-only" ""

    # -----------------------------------------------------------------------------------------
    # T2 network
    # -----------------------------------------------------------------------------------------
    res INFO "T2 resolv.conf inside" "$(inside_sh 'grep -h ^nameserver /etc/resolv.conf | tr "\n" " "')"
    res INFO "T2 resolv.conf host" "$(grep -h ^nameserver /etc/resolv.conf | tr '\n' ' ')"
    o=$(inside getent hosts api.anthropic.com | head -1) && [ -n "$o" ] && res PASS "T2 DNS" "$o" || res FAIL "T2 DNS" "api.anthropic.com does not resolve"
    code=$(inside python3 -c "
import urllib.request,urllib.error
try: print(urllib.request.urlopen('https://api.anthropic.com/',timeout=15).status)
except urllib.error.HTTPError as e: print(e.code)
except Exception as e: print('000', type(e).__name__, e)")
    [ -n "$code" ] && [ "$code" != 000 ] && res PASS "T2 internet (https)" "api.anthropic.com HTTP $code" || res FAIL "T2 internet (https)" "code '$code'"

    PORT=$((20000 + $$ % 20000))
    python3 -c "
import socket,time
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('127.0.0.1',$PORT)); s.listen(5)
while True:
    c,_=s.accept(); c.sendall(b'HOST-LOOPBACK\n'); c.close()" >/dev/null 2>&1 &
    LISTENERS+=($!)
    ABS="cwrap-spike-$$"
    python3 -c "
import socket
s=socket.socket(socket.AF_UNIX); s.bind('\0$ABS'); s.listen(5)
while True:
    c,_=s.accept(); c.sendall(b'HOST-ABSTRACT\n'); c.close()" >/dev/null 2>&1 &
    LISTENERS+=($!)
    sleep 0.5
    probe_tcp() { inside python3 -c "
import socket,sys
try:
    s=socket.create_connection(('$1',$PORT),timeout=3); print(s.recv(64).decode().strip())
except Exception as e: print('blocked:', type(e).__name__)"; }
    o=$(probe_tcp 127.0.0.1); [[ $o == blocked* ]] && res PASS "T2 host 127.0.0.1 blocked" "$o" || res FAIL "T2 host 127.0.0.1 blocked" "$o"
    GW=$(inside python3 -c "
for l in open('/proc/net/route').readlines()[1:]:
    f=l.split()
    if f[1]=='00000000':
        import socket,struct; print(socket.inet_ntoa(struct.pack('<L',int(f[2],16)))); break")
    if [ -n "$GW" ]; then
        o=$(probe_tcp "$GW"); [[ $o == blocked* ]] && res PASS "T2 host via gateway $GW" "$o" || res FAIL "T2 host via gateway $GW" "$o"
    fi
    HCI=$(inside getent hosts host.containers.internal | awk '{print $1}' | head -1)
    if [ -n "$HCI" ]; then
        o=$(probe_tcp "$HCI"); [[ $o == blocked* ]] && res PASS "T2 host.containers.internal" "$HCI $o" || res FAIL "T2 host.containers.internal" "$HCI $o"
    else
        res INFO "T2 host.containers.internal" "not defined"
    fi
    o=$(inside python3 -c "
import socket
s=socket.socket(socket.AF_UNIX)
try:
    s.settimeout(3); s.connect('\0$ABS'); print(s.recv(64).decode().strip())
except Exception as e: print('blocked:', type(e).__name__)")
    [[ $o == blocked* ]] && res PASS "T2 host abstract socket" "$o" || res FAIL "T2 host abstract socket" "$o"
    if grep -q '@/tmp/.X11-unix/X' /proc/net/unix 2>/dev/null; then
        x=$(grep -o '@/tmp/.X11-unix/X[0-9]*' /proc/net/unix | head -1)
        o=$(inside python3 -c "
import socket
s=socket.socket(socket.AF_UNIX)
try:
    s.settimeout(3); s.connect('\0${x#@}'); print('CONNECTED')
except Exception as e: print('blocked:', type(e).__name__)")
        [[ $o == blocked* ]] && res PASS "T2 host X abstract $x" "$o" || res FAIL "T2 host X abstract $x" "$o"
    fi

    # -----------------------------------------------------------------------------------------
    # T3 propagation into the running container
    # -----------------------------------------------------------------------------------------
    T4SRC=""
    if command -v bindfs >/dev/null; then
        mkdir -p "$B/wrk$SRC"
        if bindfs --no-allow-other "$SRC" "$B/wrk$SRC" 2>>"$LOG"; then
            sleep 0.3
            o=$(inside cat "/wrk$SRC/hello.txt") && [ "$o" = "hello from the host" ] \
                && { res PASS "T3 bindfs -> /wrk (rslave)" "/wrk$SRC"; T4SRC=/wrk$SRC; } \
                || res FAIL "T3 bindfs -> /wrk (rslave)" "not visible inside"
        else
            res FAIL "T3 bindfs -> /wrk (rslave)" "bindfs failed on the host"
        fi
    else
        res SKIP "T3 bindfs -> /wrk (rslave)" "bindfs not installed"
    fi
    mkdir -p "$B/wrk/unshare-bind"
    if podman unshare mount --bind "$SRC" "$B/wrk/unshare-bind" 2>>"$LOG"; then
        sleep 0.3
        o=$(inside cat /wrk/unshare-bind/hello.txt) && [ "$o" = "hello from the host" ] \
            && { res PASS "T3 podman-unshare bind -> /wrk" "/wrk/unshare-bind"; [ -z "$T4SRC" ] && T4SRC=/wrk/unshare-bind; } \
            || res INFO "T3 podman-unshare bind -> /wrk" "not visible inside (rootless-ns mounts do not propagate; expected)"
    else
        res FAIL "T3 podman-unshare bind -> /wrk" "mount failed in the rootless namespace"
    fi

    # -----------------------------------------------------------------------------------------
    # T4 in-place bind at the real path
    # -----------------------------------------------------------------------------------------
    if [ -z "$NSBIND" ]; then
        res SKIP "T4 in-place bind" "nsbind.py not found next to this script"
    elif [ -z "$T4SRC" ]; then
        res SKIP "T4 in-place bind" "no /wrk source (T3 failed)"
    else
        CODE=$(cat "$NSBIND")
        PID=$(podman inspect -f '{{.State.Pid}}' "$C")
        nsb() { podman unshare nsenter -t "$PID" -m -p /usr/bin/python3 -I -c "$CODE" "$@" 2>>"$LOG"; }
        o=$(nsb bind "$T4SRC" "$SRC")
        if [[ $o == *'"ok": true'* ]]; then
            r=$(inside cat "$SRC/hello.txt")
            inside_sh "echo written-in-sandbox > '$SRC/from-sandbox.txt'"
            if [ "$r" = "hello from the host" ] && [ "$(cat "$SRC/from-sandbox.txt" 2>/dev/null)" = written-in-sandbox ]; then
                res PASS "T4 unshare+nsenter bind" "$T4SRC -> $SRC, read+write ok, host owner $(stat -c %U "$SRC/from-sandbox.txt")"
            else
                res FAIL "T4 unshare+nsenter bind" "mounted, but read '$r' / write not seen on host"
            fi
            o=$(nsb unbind "$SRC")
            if [[ $o == *'"ok": true'* ]] && ! inside_sh "mountpoint -q '$SRC'"; then
                res PASS "T4 unshare+nsenter unbind" ""
            else
                res FAIL "T4 unshare+nsenter unbind" "$o"
            fi
        else
            res FAIL "T4 unshare+nsenter bind" "$(echo "$o" | tail -1) $(tail -2 "$LOG" | tr '\n' ' ')"
        fi
        rm -f "$SRC/from-sandbox.txt"
        o=$(podman exec --privileged --user 0 "$C" /usr/bin/python3 -I -c "$CODE" bind "$T4SRC" "$SRC" 2>&1)
        echo "$o" >> "$LOG"
        if [[ $o == *'"ok": true'* ]] && [ "$(inside cat "$SRC/hello.txt")" = "hello from the host" ]; then
            res PASS "T4 exec --privileged bind" "fallback works"
            podman exec --privileged --user 0 "$C" /usr/bin/python3 -I -c "$CODE" unbind "$SRC" >>"$LOG" 2>&1
        elif [ "$MODE" = single-id ]; then
            res INFO "T4 exec --privileged bind" "not available in single-id mode (no root id in the container): $(echo "$o" | tail -1)"
        else
            res FAIL "T4 exec --privileged bind" "$(echo "$o" | tail -1)"
        fi
    fi
fi

# ---------------------------------------------------------------------------------------------
# T6 mount injection without bindfs or propagation (open_tree + move_mount)
# ---------------------------------------------------------------------------------------------
if [ $START_OK = 1 ]; then
    if [ ! -f "$HERE/inject.py" ]; then
        res SKIP "T6 open_tree injection" "inject.py not found next to this script"
    else
        PID=$(podman inspect -f '{{.State.Pid}}' "$C")
        rm -f "$SRC/from-sandbox.txt"
        o=$(podman unshare python3 -I "$HERE/inject.py" "$PID" "$SRC" "$SRC" 2>>"$LOG")
        echo "$o" >> "$LOG"
        if [[ $o == *'"ok": true'* ]]; then
            r=$(inside cat "$SRC/hello.txt")
            inside_sh "echo written-in-sandbox > '$SRC/from-sandbox.txt'"
            if [ "$r" = "hello from the host" ] && [ "$(cat "$SRC/from-sandbox.txt" 2>/dev/null)" = written-in-sandbox ]; then
                res PASS "T6 open_tree injection" "$SRC, read+write ok, host owner $(stat -c %U "$SRC/from-sandbox.txt")"
            else
                res FAIL "T6 open_tree injection" "mounted, but read '$r' / write not seen on host"
            fi
            n=$(findmnt -rn -o TARGET | grep -cxF -e "$SRC" -e "$(realpath "$SRC")")
            [ "$n" = 0 ] && res PASS "T6 no mount on the host" "" || res FAIL "T6 no mount on the host" "$n host mounts"
            if [ -n "$NSBIND" ]; then
                # unbind while a process inside has its working directory there (lazy detach)
                podman exec -d -w "$SRC" "$C" /usr/bin/sleep 300 >/dev/null 2>>"$LOG"
                sleep 0.5
                o=$(podman unshare nsenter -t "$PID" -m -p /usr/bin/python3 -I -c "$(cat "$NSBIND")" unbind "$SRC" 2>>"$LOG")
                [[ $o == *'"ok": true'* ]] && ! inside_sh "mountpoint -q '$SRC'" && res PASS "T6 unbind while busy" "" || res FAIL "T6 unbind while busy" "$o"
            fi
            o=$(podman unshare python3 -I "$HERE/inject.py" --ro "$PID" "$SRC" "$HOME/ro-view" 2>>"$LOG")
            if [[ $o == *'"ok": true'* ]]; then
                r=$(inside cat "$HOME/ro-view/hello.txt")
                if [ "$r" = "hello from the host" ] && ! inside_sh "touch '$HOME/ro-view/x'" 2>/dev/null; then
                    res PASS "T6 read-only injection" "read ok, write refused"
                else
                    res FAIL "T6 read-only injection" "read '$r' or write allowed"
                fi
                [ -n "$NSBIND" ] && podman unshare nsenter -t "$PID" -m -p /usr/bin/python3 -I -c "$(cat "$NSBIND")" unbind "$HOME/ro-view" >>"$LOG" 2>&1
            else
                res FAIL "T6 read-only injection" "$(echo "$o" | tail -1)"
            fi
        else
            res FAIL "T6 open_tree injection" "$(echo "$o" | tail -1)"
        fi
    fi
fi

# ---------------------------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------------------------
echo "== $HOSTINFO"
for r in "${RESULTS[@]}"; do IFS='|' read -r a b c <<<"$r"; printf '%-5s %-30s %s\n' "$a" "$b" "$c"; done
nf=$(printf '%s\n' "${RESULTS[@]}" | grep -c '^FAIL')
echo "== $nf failed (log: $LOG)"
[ "$nf" = 0 ]
