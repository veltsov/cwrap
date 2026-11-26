#!/bin/bash
# Spike: host-side xpra client for a cwrap instance (flags from claude-cont xpra-helper.sh).
X=$(cd "$(dirname "$0")/.." && pwd)/apps/xpra/jammy/$(cat "$(dirname "$0")/../apps/xpra/jammy/current")
export PYTHONPATH=$X/usr/lib/python3/dist-packages XDG_CONFIG_DIRS=/etc/xdg:$X/etc XPRA_INSTALL_PREFIX=$X/usr
exec python3 $X/usr/bin/xpra attach "socket://$XDG_RUNTIME_DIR/cwrap-spike/xpra.sock" \
  --opengl=no --splash=no --tray=yes --title="@title@ [cwrap]" --border=magenta,2 \
  --clipboard=yes --clipboard-direction=both --notifications=no --pulseaudio=no --speaker=off --microphone=off --webcam=no "$@"
