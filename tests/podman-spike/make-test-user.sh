#!/bin/bash
# Create a throwaway user WITHOUT subordinate uids/gids, for the single-id test (t5-single-id.sh).
#
#   sudo tests/podman-spike/make-test-user.sh [USER]       (default user: cwraptest)
#
# - useradd normally hands out /etc/subuid and /etc/subgid ranges; they are removed again, so
#   rootless podman for this user has only the user's own id (its real fallback, not a simulation)
# - the invoking user's ~/.ssh/authorized_keys is copied, so `ssh USER@host` works with your key
#   (log in with ssh or `machinectl shell USER@`: podman needs the systemd user session and its
#   XDG_RUNTIME_DIR, which `su` and `sudo -iu` do not provide)
# - the spike kit (this directory plus lib/host/nsbind.py) is copied to ~USER/cwrap-spike-kit
# Remove afterwards with:  sudo userdel -r USER

set -eu
U=${1:-cwraptest}
HERE=$(cd "$(dirname "$0")" && pwd)

[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
if id "$U" >/dev/null 2>&1; then echo "user $U already exists" >&2; exit 1; fi

useradd -m -s /bin/bash "$U"
sed -i "/^$U:/d" /etc/subuid /etc/subgid
UH=$(getent passwd "$U" | cut -d: -f6)

if [ -n "${SUDO_USER:-}" ]; then
    KEYS=$(getent passwd "$SUDO_USER" | cut -d: -f6)/.ssh/authorized_keys
    if [ -f "$KEYS" ]; then
        install -d -m 700 -o "$U" -g "$(id -g "$U")" "$UH/.ssh"
        install -m 600 -o "$U" -g "$(id -g "$U")" "$KEYS" "$UH/.ssh/authorized_keys"
        echo "copied $KEYS"
    fi
fi

install -d -o "$U" -g "$(id -g "$U")" "$UH/cwrap-spike-kit"
for f in spike.sh inject.py t5-single-id.sh nsbind.py ../../lib/host/nsbind.py; do
    [ -f "$HERE/$f" ] && install -m 644 -o "$U" -g "$(id -g "$U")" "$HERE/$f" "$UH/cwrap-spike-kit/$(basename "$f")"
done

echo
echo "created $U; subordinate id entries:"
grep -H "^$U:" /etc/subuid /etc/subgid || echo "  none (as intended)"
echo
echo "run the test:   ssh $U@localhost bash cwrap-spike-kit/t5-single-id.sh"
echo "remove later:   sudo userdel -r $U"
