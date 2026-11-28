#!/usr/bin/python3
"""cwrap (runtime podman): run a program and wait for everything it starts.

    reap.py PROGRAM ARGS...

Apps are started in the desktop sandbox with `podman exec`, which ends when its process does. Many
launchers start the app in the background and exit (VS Code's `code`), and the app would then belong
to the container's init, invisible to cwrap. As a child subreaper this process becomes the parent of
such orphans and waits for them all, so its `podman exec` (in a scope of the profile's slice) lasts
as long as the app: cwrap sees that an app runs ([gui] idle_stop). Exit status: the program's.
"""
import ctypes
import os
import signal
import sys

PR_SET_CHILD_SUBREAPER = 36


def main(argv):
    if not argv:
        print("usage: reap.py PROGRAM ARGS...", file=sys.stderr)
        return 2
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    pid = os.fork()
    if pid == 0:
        try:
            os.execvp(argv[0], argv)
        except OSError as exc:
            print("reap.py: %s: %s" % (argv[0], exc), file=sys.stderr)
        os._exit(127)
    # signals for the app (podman forwards none, but `kill` inside may): pass them on
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda s, f: os.kill(pid, s))
    status = 0
    while True:
        try:
            p, st = os.wait()
        except ChildProcessError:
            break
        except InterruptedError:
            continue
        if p == pid:
            status = os.waitstatus_to_exitcode(st) if hasattr(os, "waitstatus_to_exitcode") else (st >> 8)
    return status if status >= 0 else 128 - status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
