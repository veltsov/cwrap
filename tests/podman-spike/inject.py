"""Spike T6: bind a host directory into a running rootless container at DST, without bindfs and
without mount propagation (kernel >= 5.2 mount API, the technique LXC uses for mount injection).

Run as `podman unshare python3 -I inject.py [--ro] PID SRC DST`, i.e. as root of podman's rootless user
namespace, which owns the container's user namespace and so may mount in its mount namespace:
  1. open_tree(SRC, OPEN_TREE_CLONE | AT_RECURSIVE): a detached copy of SRC, taken in the rootless
     mount namespace, where SRC (a host path) is visible
  2. setns() into the container's mount namespace (root and cwd become the container's)
  3. walk DST with O_NOFOLLOW, creating missing directories (as nsbind.py does)
  4. move_mount(detached tree -> DST); with --ro the tree is first made read-only with
     mount_setattr(MOUNT_ATTR_RDONLY, AT_RECURSIVE) (kernel >= 5.12)
The mount exists only in the container's mount namespace: nothing is mounted on the host, and it
disappears with the container.
Prints one JSON line like nsbind.py.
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
O_PATH = getattr(os, "O_PATH", 0o10000000)

libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long


def err(what):
    e = ctypes.get_errno()
    print(json.dumps({"ok": False, "error": "%s: %s" % (what, os.strerror(e))}))
    sys.exit(1)


def open_dir_nofollow(path):
    fd = os.open("/", O_PATH | os.O_DIRECTORY)
    for comp in [c for c in path.split("/") if c]:
        if comp in (".", ".."):
            raise OSError("'%s' in %s" % (comp, path))
        try:
            nfd = os.open(comp, O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            try:
                os.mkdir(comp, 0o755, dir_fd=fd)
            except OSError:
                # O_PATH fds are not accepted by mkdirat on old kernels; no /proc of ours here,
                # so reopen the directory itself for reading
                rfd = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
                try:
                    os.mkdir(comp, 0o755, dir_fd=rfd)
                finally:
                    os.close(rfd)
            nfd = os.open(comp, O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        os.close(fd)
        fd = nfd
    return fd


def main():
    args = sys.argv[1:]
    ro = args[:1] == ["--ro"]
    if ro:
        args = args[1:]
    pid, src, dst = int(args[0]), args[1], args[2]
    tree = libc.syscall(SYS_open_tree, AT_FDCWD, src.encode(),
                        OPEN_TREE_CLONE | OPEN_TREE_CLOEXEC | AT_RECURSIVE)
    if tree < 0:
        err("open_tree %s" % src)
    if ro:
        attr = (ctypes.c_uint64 * 4)(MOUNT_ATTR_RDONLY, 0, 0, 0)   # struct mount_attr
        if libc.syscall(SYS_mount_setattr, tree, b"", AT_EMPTY_PATH | AT_RECURSIVE,
                        ctypes.byref(attr), ctypes.sizeof(attr)) != 0:
            err("mount_setattr rdonly")
    ns = os.open("/proc/%d/ns/mnt" % pid, os.O_RDONLY)
    if libc.setns(ns, CLONE_NEWNS) != 0:
        err("setns")
    os.chdir("/")
    try:
        dfd = open_dir_nofollow(dst)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": "target %s: %s" % (dst, exc)}))
        sys.exit(1)
    if libc.syscall(SYS_move_mount, tree, b"", dfd, b"",
                    MOVE_MOUNT_F_EMPTY_PATH | MOVE_MOUNT_T_EMPTY_PATH) != 0:
        err("move_mount -> %s" % dst)
    print(json.dumps({"ok": True}))


if __name__ == "__main__":
    main()
