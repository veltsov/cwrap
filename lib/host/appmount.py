"""cwrap: mount the install's app images (squashfs) for the sandboxes.

Run by cwrap as `podman unshare /usr/bin/python3 -I appmount.py`, i.e. as root of podman's rootless
user namespace, in podman's mount namespace: the mounts exist there (where podman takes the
containers' mounts from) and nowhere on the host. Reads one JSON object from stdin:

    {"root": DIR, "squashfuse": PROGRAM,
     "mounts": [{"image": FILE.sqfs, "dir": DIR/NAME}, ...],
     "keep": [DIR/NAME, ...], "detach": [DIR/NAME, ...]}

and prints one JSON line: a list with {"ok": true} or {"ok": false, "error": "..."} per mount.

- An image already mounted at its dir is left alone; a dead mount there (its squashfuse ended) is
  detached and mounted again.
- squashfuse runs as a daemon (FUSE: a userspace filesystem; mounting one is allowed to the root of a
  user namespace), with allow_other: for every process of this user namespace and of the
  containers' namespaces below it, and for no one else. The images are read-only files on the share; the mount points are in the user's
  runtime directory (a local tmpfs), never on a network filesystem.
- With "keep": mounts directly under root that are not in it (versions no longer current) are
  detached lazily; "detach" names mounts to detach in any case (`cwrap _apps release`). Detached
  lazily: running containers keep their own copy of the mount, and the daemon ends by itself when
  the last of them ends.
"""
import ctypes
import json
import os
import re
import subprocess
import sys

MNT_DETACH, UMOUNT_NOFOLLOW = 2, 8
libc = ctypes.CDLL(None, use_errno=True)


def mount_table():
    """[(mount point, super options)] of this mount namespace."""
    res = []
    with open("/proc/self/mountinfo") as fh:
        for line in fh:
            f = line.split()
            if len(f) > 4 and "-" in f:
                res.append((re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[4]),
                            f[-1].split(",")))
    return res


def mountpoints():
    return [p for p, _ in mount_table()]


def usable(path):
    """A live mount of ours at path: its squashfuse runs, and other ids may use it (an older cwrap
    mounted without allow_other)."""
    opts = [o for p, o in mount_table() if p == path]
    return bool(opts) and "allow_other" in opts[-1] and alive(path)


def detach(path):
    if libc.umount2(path.encode(), MNT_DETACH | UMOUNT_NOFOLLOW) != 0:
        return os.strerror(ctypes.get_errno())
    return None


def alive(path):
    try:
        os.listdir(path)
        return True
    except OSError:
        return False


def mount(prog, image, d):
    for _ in range(8):                      # also stacked leftovers
        if d not in mountpoints():
            break
        err = detach(d)
        if err:
            return "cannot detach the dead mount %s: %s" % (d, err)
    os.makedirs(d, 0o755, exist_ok=True)
    try:
        # squashfuse forks into the background once the mount is ready (and then has no stdio).
        # allow_other: also the containers' own user ids (keep-id: the container's root is a
        # subordinate id); the kernel lets only processes of this user namespace and the ones
        # below it (the user's containers) in.
        p = subprocess.run([prog, "-o", "allow_other", image, d], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "%s: %s" % (prog, exc)
    if p.returncode != 0 or d not in mountpoints():
        return "%s %s: %s" % (os.path.basename(prog), image,
                              (p.stdout.strip() or "exit %d" % p.returncode).splitlines()[-1])
    return None


def main():
    req = json.load(sys.stdin)
    root = req["root"].rstrip("/")
    keep = set(req["keep"]) if "keep" in req else None
    os.makedirs(root, 0o700, exist_ok=True)
    res = []
    mps = mountpoints()
    for m in req.get("mounts", []):
        d = m["dir"]
        if os.path.dirname(d) != root:
            res.append({"ok": False, "error": "%s is not in %s" % (d, root)})
            continue
        if d in mps and usable(d):
            res.append({"ok": True})
            continue
        err = mount(req["squashfuse"], m["image"], d)
        res.append({"ok": True} if err is None else {"ok": False, "error": err})
    # versions no longer current: lazily, running containers keep theirs
    for p in set(mountpoints()):
        if os.path.dirname(p) == root and ((keep is not None and p not in keep) or p in req.get("detach", [])):
            while p in mountpoints() and detach(p) is None:
                pass
    # (the empty mount points stay: removing one would also detach a mount there in another mount
    # namespace, e.g. of a second podman instance of the user; they are gone at logout)
    print(json.dumps(res))


if __name__ == "__main__":
    main()
