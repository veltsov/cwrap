#!/bin/bash
# Spike: run inside the instance: private session bus -> unlocked keyring -> Claude Desktop.
exec dbus-run-session -- bash -c '
  /run/cwrap/lib/keyring-unlock.sh /run/cwrap/keyring-password
  cd; exec /run/cwrap/apps/claude-desktop/$(cat /run/cwrap/apps/claude-desktop/current)/usr/lib/claude-desktop/claude-desktop "$@"' desktop "$@"
