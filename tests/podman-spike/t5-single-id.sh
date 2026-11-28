#!/bin/bash
# T5: the podman spike in single-id mode, i.e. as a user without subordinate uids/gids
# (an IT-managed machine where /etc/subuid has no entry for you, or a user made with
# make-test-user.sh). Run as that user, unprivileged:
#
#   bash t5-single-id.sh [--keep]
#
# Needs spike.sh, inject.py and nsbind.py in the same directory (or this repository checkout).
# Refuses to run when podman has subordinate ids, since the result would then not be a
# single-id test.

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
me=$(id -un)

echo "user $me (uid $(id -u)), host $(hostname)"
for f in /etc/subuid /etc/subgid; do
    if grep -qE "^($me|$(id -u)):" "$f" 2>/dev/null; then
        echo "NOTE: $f has an entry for $me:" "$(grep -E "^($me|$(id -u)):" "$f")"
    fi
done

if ! command -v podman >/dev/null; then echo "podman is not installed" >&2; exit 2; fi
if [ -z "${XDG_RUNTIME_DIR:-}" ] || [ ! -d "$XDG_RUNTIME_DIR" ]; then
    echo "XDG_RUNTIME_DIR is not set: log in with ssh or 'machinectl shell $me@' (not su/sudo -iu)" >&2
    exit 2
fi

echo "podman's user namespace (podman unshare cat /proc/self/uid_map):"
map=$(podman unshare cat /proc/self/uid_map 2>&1)
echo "$map" | sed 's/^/    /'
if [ "$(echo "$map" | grep -cE '^ *[0-9]+ +[0-9]+ +[0-9]+')" -gt 1 ]; then
    echo "podman has subordinate ids for $me (from /etc/subuid or an SSSD/LDAP subid source):" >&2
    echo "this would not be a single-id test. Use a user without subordinate ids." >&2
    exit 2
fi
echo "single-id: OK"
echo

if [ -f "$HERE/spike.sh" ]; then
    exec bash "$HERE/spike.sh" "$@"
fi
echo "spike.sh not found next to this script" >&2
exit 2
