#!/bin/bash
# Spike: start a cwrap-like instance with an xpra server inside bwrap.
# usage: spike/instance.sh STATE_DIR [extra bwrap args...] -- CMD...
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
ST=$1; shift
X=$ROOT/apps/xpra/jammy/$(cat "$ROOT/apps/xpra/jammy/current")
RUN=$XDG_RUNTIME_DIR/cwrap-spike
mkdir -p "$ST/home" "$ST/tmp" "$RUN"
extra=()
while [ $# -gt 0 ] && [ "$1" != -- ]; do extra+=("$1"); shift; done
[ "${1:-}" = -- ] && shift
resolv=$(dirname "$(readlink -f /etc/resolv.conf)")
exec bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --hostname cwrap \
  ${SPIKE_DWP:+--die-with-parent} --new-session --info-fd 3 \
  --tmpfs / --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
  --symlink usr/lib64 /lib64 --symlink usr/sbin /sbin \
  --ro-bind /etc /etc\
  --proc /proc --dev /dev --ro-bind /sys /sys \
  --tmpfs /run --ro-bind "$resolv" "$resolv" --dir /run/user/$UID --chmod 0700 /run/user/$UID \
  --bind "$RUN" /run/cwrap --ro-bind "$ROOT/apps" /run/cwrap/apps --ro-bind "$ROOT/spike" /run/cwrap/lib \
  --bind "$ST/home" "$HOME" --bind "$ST/tmp" /tmp --dir /tmp/.X11-unix --chmod 1777 /tmp/.X11-unix \
  --clearenv --setenv HOME "$HOME" --setenv USER "$USER" --setenv LOGNAME "$USER" \
  --setenv PATH "/run/cwrap/apps/xpra/jammy/$(basename "$X")/usr/bin:/usr/bin:/bin" \
  --setenv PYTHONPATH "/run/cwrap/apps/xpra/jammy/$(basename "$X")/usr/lib/python3/dist-packages" \
  --setenv XDG_CONFIG_DIRS "/etc/xdg:/run/cwrap/apps/xpra/jammy/$(basename "$X")/etc" \
  --setenv XPRA_INSTALL_PREFIX "/run/cwrap/apps/xpra/jammy/$(basename "$X")/usr" \
  --setenv XDG_RUNTIME_DIR /run/user/$UID --setenv LANG "${LANG:-C.UTF-8}" \
  "${extra[@]}" "$@"
