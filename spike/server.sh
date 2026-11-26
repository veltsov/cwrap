#!/bin/bash
# Spike: xpra server command run inside the instance (flags from claude-cont xpra-helper.sh).
exec xpra start "${CWRAP_DISPLAY:-:100}" --daemon=no --bind=/run/cwrap/xpra.sock \
  --xvfb="Xvfb -screen 0 8192x4096x24 +extension GLX +extension RANDR +extension RENDER +extension Composite -extension DOUBLE-BUFFER -nolisten tcp -nolisten local -noreset -auth \$XAUTHORITY" \
  --mdns=no --pulseaudio=no --speaker=off --microphone=off --webcam=no --printing=no \
  --file-transfer=no --open-files=no --open-url=no --html=off --systemd-run=no \
  --start-via-proxy=no --dbus-launch= --notifications=no --exit-with-children=no \
  --dpi=96 --ssh-upgrade=no "$@"
