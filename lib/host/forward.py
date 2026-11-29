"""cwrap: the host side of [forward] (the relay), one service per profile (cwrap-PROFILE-forward).

    python3 -I forward.py RUNDIR ACTIVE_LOCK

RUNDIR/spec.json lists [{"port": P, "host": H, "hport": HP}, ...]. For each entry this listens on the
Unix socket RUNDIR/P.sock (RUNDIR is bound read-only into the profile's sandboxes as
/run/cwrap-forward) and connects every connection to H:HP, then copies data both ways. It connects
only to the configured targets: the sandbox chooses nothing but which socket to use.

Ends when no sandbox of the profile has run for a while (ACTIVE_LOCK, a shared flock every sandbox of
the profile holds, is free) and no connection is open. The next sandbox starts it again.
"""
import asyncio
import fcntl
import json
import os
import socket
import sys

IDLE_CHECKS = 4          # x 15 s without sandboxes and connections
open_conns = 0


async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except (OSError, RuntimeError):
            pass


def handler(host, hport):
    async def handle(creader, cwriter):
        global open_conns
        open_conns += 1
        try:
            try:
                treader, twriter = await asyncio.wait_for(asyncio.open_connection(host, hport), 15)
            except (OSError, asyncio.TimeoutError) as exc:
                print("forward to %s:%d: %s" % (host, hport, exc), file=sys.stderr, flush=True)
                return
            await asyncio.gather(pipe(creader, twriter), pipe(treader, cwriter))
            twriter.close()
        finally:
            cwriter.close()
            open_conns -= 1
    return handle


def lock_free(path):
    """True if no sandbox of the profile holds its lock (shared flocks)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


async def main(rundir, lockpath):
    with open(os.path.join(rundir, "spec.json")) as fh:
        spec = json.load(fh)
    servers = []
    for f in spec:
        path = os.path.join(rundir, "%d.sock" % f["port"])
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        old = os.umask(0o077)                 # the user's own sandboxes only
        try:
            servers.append(await asyncio.start_unix_server(handler(f["host"], int(f["hport"])), path=path))
        finally:
            os.umask(old)
        print("sandbox port %d -> %s:%d" % (f["port"], f["host"], f["hport"]), flush=True)
    idle = 0
    while True:
        await asyncio.sleep(15)
        idle = idle + 1 if (open_conns == 0 and lock_free(lockpath)) else 0
        if idle >= IDLE_CHECKS:
            break
    for srv in servers:
        srv.close()
    for f in spec:
        try:
            os.unlink(os.path.join(rundir, "%d.sock" % f["port"]))
        except OSError:
            pass
    print("no sandbox of the profile runs: ending", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: forward.py RUNDIR ACTIVE_LOCK")
    socket.setdefaulttimeout(None)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
