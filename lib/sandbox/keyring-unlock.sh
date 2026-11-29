#!/bin/bash
# cwrap: start the sandbox's GNOME keyring (secrets only) on the current D-Bus session bus and
# create/unlock its "login" keyring with the password the launcher mounted. Called by
# instance-init.sh on the instance's private bus.
#
# The first run creates ~/.local/share/keyrings/login.keyring (the default collection), so Claude
# Desktop never needs to ask for a new keyring. If the password does not fit (the host keyring
# entry was replaced), the keyring stays locked and gnome-keyring shows its unlock dialog: that is
# intended as a visible sign that something is wrong. `cwrap keyring password` (on the host) prints
# the password for that dialog; `cwrap keyring reset` starts a new keyring.

pwfile="${1:-/run/cwrap/keyring-password}"

if ! "$(dirname "$0")/keyring-daemon.sh" --unlock --components=secrets < "${pwfile}" >/dev/null; then
    echo "cwrap: warning: could not start gnome-keyring-daemon" >&2
    exit 1
fi

# The daemon claims org.freedesktop.secrets shortly after --unlock returns. Wait for it without
# asking the service itself: that would make D-Bus activate a second, redundant daemon.
for _ in $(seq 50); do
    dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
        org.freedesktop.DBus.NameHasOwner string:org.freedesktop.secrets 2>/dev/null | grep -q true && break
    sleep 0.1
done

locked="$(dbus-send --session --print-reply --dest=org.freedesktop.secrets \
    /org/freedesktop/secrets/collection/login org.freedesktop.DBus.Properties.Get \
    string:org.freedesktop.Secret.Collection string:Locked 2>/dev/null | awk '/boolean/ {print $3}')"
case "${locked}" in
    false) echo "cwrap: sandbox keyring unlocked" ;;
    *)
        echo "cwrap: warning: the sandbox keyring did not unlock with the password from your host keyring." >&2
        echo "cwrap: if a dialog asks for the keyring password, get it on the host with:  cwrap keyring password" >&2
        echo "cwrap: or start over (Claude Desktop must then be signed in again):  cwrap keyring reset" >&2
        ;;
esac
