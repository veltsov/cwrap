"""cwrap: bind a live bind (/wrk/<path>) at its real path inside the GUI instance, or remove it.

Run by the launcher inside the instance's mount and PID namespaces, joined through the instance's
outer user namespace (which owns them: mounting is allowed there, and only there; nothing on the
host changes). The launcher passes this file's text with `python3 -I -c`, so nothing from the
sandbox's own files is executed except the interpreter from the read-only /usr.

    nsbind bind SRC DST      SRC: a directory under /wrk; DST: absolute path, created if missing
    nsbind unbind DST

Directories inside the sandbox are writable by sandbox programs, which could swap a directory for
a symlink. So DST is walked component by component with O_NOFOLLOW (a symlink is refused), and the
mount is made on the opened directory (/proc/self/fd/N), never on a path that is resolved again.

Prints one JSON line: {"ok": true, "created": [...]} or {"ok": false, "error": "..."}.
"""
import ctypes
import json
import os
import sys

MS_BIND = 4096
MS_REC = 16384
MNT_DETACH = 2
UMOUNT_NOFOLLOW = 8
O_PATH = getattr(os, "O_PATH", 0o10000000)

libc = ctypes.CDLL(None, use_errno=True)


def fail(msg):
    print(json.dumps({"ok": False, "error": msg}))
    return 1


def open_dir_nofollow(path, create):
    """fd (O_PATH) of directory `path`, every component opened without following symlinks.
    Returns (fd, created dirs)."""
    created = []
    fd = os.open("/", O_PATH | os.O_DIRECTORY)
    cur = ""
    for comp in [c for c in path.split("/") if c]:
        if comp in (".", ".."):
            os.close(fd)
            raise OSError("'%s' in %s" % (comp, path))
        cur += "/" + comp
        try:
            nfd = os.open(comp, O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            if not create:
                os.close(fd)
                raise
            try:
                os.mkdir(comp, 0o755, dir_fd=fd)
                created.append(cur)
            except FileExistsError:
                pass
            except OSError:
                # O_PATH fds cannot be used for mkdirat on old kernels: use a real directory fd
                rfd = os.open("/proc/self/fd/%d" % fd, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.mkdir(comp, 0o755, dir_fd=rfd)
                    created.append(cur)
                finally:
                    os.close(rfd)
            nfd = os.open(comp, O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        except OSError as exc:
            os.close(fd)
            raise OSError("%s: %s" % (cur, "a symlink or not a directory" if exc.errno in (20, 40)
                                      else exc.strerror))
        os.close(fd)
        fd = nfd
    return fd, created


def bind(src, dst):
    if not src.startswith("/wrk/"):
        return fail("source %s is not under /wrk" % src)
    try:
        sfd, _ = open_dir_nofollow(src, create=False)
    except OSError as exc:
        return fail("source %s" % exc)
    try:
        dfd, created = open_dir_nofollow(dst, create=True)
    except OSError as exc:
        os.close(sfd)
        return fail("cannot create %s in the sandbox (%s)" % (dst, exc))
    rc = libc.mount(("/proc/self/fd/%d" % sfd).encode(), ("/proc/self/fd/%d" % dfd).encode(), None,
                    MS_BIND | MS_REC, None)
    err = ctypes.get_errno()
    os.close(sfd)
    os.close(dfd)
    if rc != 0:
        for d in reversed(created):
            try:
                os.rmdir(d)
            except OSError:
                pass
        return fail("mount on %s: %s" % (dst, os.strerror(err)))
    print(json.dumps({"ok": True, "created": created}))
    return 0


def unbind(dst):
    if libc.umount2(dst.encode(), MNT_DETACH | UMOUNT_NOFOLLOW) != 0:
        return fail("umount %s: %s" % (dst, os.strerror(ctypes.get_errno())))
    print(json.dumps({"ok": True}))
    return 0


def main(argv):
    if len(argv) == 4 and argv[1] == "bind":
        return bind(argv[2], argv[3])
    if len(argv) == 3 and argv[1] == "unbind":
        return unbind(argv[2])
    return fail("usage: nsbind bind SRC DST | unbind DST")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
