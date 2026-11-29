#!/bin/bash
# cwrap: run gnome-keyring-daemon with the given arguments.
#
# Some distributions (RHEL and its clones) give the binary a file capability (cap_ipc_lock=ep, to
# lock its memory). Sandboxes run with no_new_privs, and the kernel refuses to execute a binary
# whose file capabilities it may not grant (EPERM). Such a binary is started through the dynamic
# loader instead, which maps it without executing it: the daemon then runs without the capability,
# as it does everywhere else (it only warns that it cannot lock memory).

bin="$(command -v gnome-keyring-daemon)" || exit 127
if python3 -I -c 'import os, sys; os.getxattr(sys.argv[1], "security.capability")' "${bin}" 2>/dev/null; then
    for ld in /lib64/ld-linux-x86-64.so.2 /lib/ld-linux-aarch64.so.1 /lib64/ld64.so.2 /lib/ld64.so.1; do
        [ -x "${ld}" ] && exec "${ld}" "${bin}" "$@"
    done
fi
exec "${bin}" "$@"
