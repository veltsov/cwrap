"""cwrap (runtime podman): add or remove live binds in running sandbox containers.

Run by cwrap as `podman unshare /usr/bin/python3 -I nsmount.py`, i.e. as root of podman's rootless
user namespace. That namespace owns the containers' user namespaces, so this may mount in their
mount namespaces, and nowhere on the host. Reads one JSON object from stdin:

    {"jobs": [{"op": "bind", "pid": PID, "src": HOSTDIR, "dst": PATH, "ro": false},
              {"op": "unbind", "pid": PID, "dst": PATH}, ...]}

and prints one JSON line: a list with {"ok": true} or {"ok": false, "error": "..."} per job.

bind (kernel >= 5.2; read-only needs >= 5.12):
  1. open_tree(SRC, OPEN_TREE_CLONE | AT_RECURSIVE): a detached copy of SRC and the mounts below it,
     taken here, in podman's mount namespace, where host paths are visible. All copies are taken
     before entering any container.
  2. ro: mount_setattr(MOUNT_ATTR_RDONLY, AT_RECURSIVE) on the copy
  3. setns() into the container's mount namespace (root and cwd become the container's)
  4. DST is walked one component at a time without following symbolic links (directories inside
     sandboxes are writable by sandbox programs, which could plant a link), missing directories are
     created, and the copy is attached with move_mount() to the opened directory.
The mount exists only in that container: nothing is mounted on the host, and it ends with the
container.

unbind: umount2(DST, MNT_DETACH | UMOUNT_NOFOLLOW) in the container (lazy: works while in use).
"""
import ctypes
import json
import os
import sys

SYS_open_tree, SYS_move_mount, SYS_mount_setattr = 428, 429, 442   # same on all architectures
OPEN_TREE_CLONE, OPEN_TREE_CLOEXEC, AT_RECURSIVE = 1, 0o2000000, 0x8000
MOVE_MOUNT_F_EMPTY_PATH, MOVE_MOUNT_T_EMPTY_PATH = 0x4, 0x40
AT_FDCWD, AT_EMPTY_PATH = -100, 0x1000
MOUNT_ATTR_RDONLY = 0x1
CLONE_NEWNS = 0x20000
MNT_DETACH, UMOUNT_NOFOLLOW = 2, 8
O_PATH = getattr(os, "O_PATH", 0o10000000)

libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long


class Fail(Exception):
    pass


def check(rc, what):
    if rc < 0:
        raise Fail("%s: %s" % (what, os.strerror(ctypes.get_errno())))
    return rc


def open_dir_nofollow(path):
    """O_PATH fd of directory `path` in the current mount namespace, created if missing, refusing
    symbolic links at every component."""
    fd = os.open("/", O_PATH | os.O_DIRECTORY)
    try:
        for comp in [c for c in path.split("/") if c]:
            if comp in (".", ".."):
                raise Fail("'%s' in %s" % (comp, path))
            try:
                nfd = os.open(comp, O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                rfd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                try:
                    os.mkdir(comp, 0o755, dir_fd=rfd)
                except FileExistsError:
                    pass
                finally:
                    os.close(rfd)
                nfd = os.open(comp, O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise Fail("%s: %s" % (path, "a symbolic link or not a directory" if exc.errno in (20, 40)
                                       else exc.strerror))
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def clone_tree(src, ro):
    fd = libc.syscall(SYS_open_tree, AT_FDCWD, src.encode(), OPEN_TREE_CLONE | OPEN_TREE_CLOEXEC | AT_RECURSIVE)
    check(fd, "open_tree %s" % src)
    if ro:
        attr = (ctypes.c_uint64 * 4)(MOUNT_ATTR_RDONLY, 0, 0, 0)   # struct mount_attr
        if libc.syscall(SYS_mount_setattr, fd, b"", AT_EMPTY_PATH | AT_RECURSIVE,
                        ctypes.byref(attr), ctypes.sizeof(attr)) != 0:
            e = ctypes.get_errno()
            os.close(fd)
            raise Fail("making %s read-only: %s" % (src, os.strerror(e)))
    return fd


def enter(ns, pid):
    if libc.setns(ns, CLONE_NEWNS) != 0:
        raise Fail("entering the container (pid %d): %s" % (pid, os.strerror(ctypes.get_errno())))
    os.chdir("/")


def main():
    jobs = json.load(sys.stdin).get("jobs", [])
    results = [None] * len(jobs)
    trees, nsfds = {}, {}
    # everything that needs podman's own view first: the copies of host directories, and the
    # containers' namespaces (/proc/PID inside a container is the container's own)
    for i, job in enumerate(jobs):
        try:
            pid = int(job["pid"])
            if pid not in nsfds:
                nsfds[pid] = os.open("/proc/%d/ns/mnt" % pid, os.O_RDONLY | os.O_CLOEXEC)
            if job.get("op") == "bind":
                trees[i] = clone_tree(job["src"], bool(job.get("ro")))
        except (Fail, OSError, KeyError, ValueError) as exc:
            results[i] = {"ok": False, "error": str(exc)}
    for i, job in enumerate(jobs):
        if results[i] is not None:
            continue
        try:
            enter(nsfds[int(job["pid"])], int(job["pid"]))
            if job["op"] == "bind":
                dfd = open_dir_nofollow(job["dst"])
                try:
                    if libc.syscall(SYS_move_mount, trees[i], b"", dfd, b"",
                                    MOVE_MOUNT_F_EMPTY_PATH | MOVE_MOUNT_T_EMPTY_PATH) != 0:
                        raise Fail("mount on %s: %s" % (job["dst"], os.strerror(ctypes.get_errno())))
                finally:
                    os.close(dfd)
            elif job["op"] == "unbind":
                if libc.umount2(job["dst"].encode(), MNT_DETACH | UMOUNT_NOFOLLOW) != 0:
                    raise Fail("umount %s: %s" % (job["dst"], os.strerror(ctypes.get_errno())))
            else:
                raise Fail("unknown op %r" % job.get("op"))
            results[i] = {"ok": True}
        except (Fail, OSError, KeyError, ValueError) as exc:
            results[i] = {"ok": False, "error": str(exc)}
    print(json.dumps(results))


if __name__ == "__main__":
    main()
