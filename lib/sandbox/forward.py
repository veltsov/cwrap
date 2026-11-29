"""cwrap: the sandbox side of [forward] (the relay), started by entry.sh in each container.

    python3 -I forward.py PORT...

Listens on 127.0.0.1:PORT and [::1]:PORT in the container's network namespace and passes each
connection to /run/cwrap-forward/PORT.sock (cwrap's relay on the host connects it to the target).
Returns once it listens and goes on in the background (it ends with the container). Ports already
in use (a GUI instance whose relay runs already) are skipped; with none left, it just exits.
"""
import asyncio
import errno
import os
import socket
import sys

SOCK_DIR = "/run/cwrap-forward"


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


def handler(port):
    async def handle(creader, cwriter):
        try:
            try:
                treader, twriter = await asyncio.open_unix_connection(os.path.join(SOCK_DIR, "%d.sock" % port))
            except OSError as exc:
                print("cwrap: forward of port %d: %s" % (port, exc), file=sys.stderr, flush=True)
                return
            await asyncio.gather(pipe(creader, twriter), pipe(treader, cwriter))
            twriter.close()
        finally:
            cwriter.close()
    return handle


def bind(port):
    """Listening sockets for 127.0.0.1 and ::1 (whichever this namespace has); [] if the port is taken."""
    socks = []
    for fam, addr in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            s = socket.socket(fam, socket.SOCK_STREAM)
        except OSError:
            continue
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if fam == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            s.bind((addr, port))
            s.listen(64)
            socks.append(s)
        except OSError as exc:
            s.close()
            if exc.errno == errno.EADDRINUSE:
                for o in socks:
                    o.close()
                return []
    return socks


async def serve(bound):
    for port, socks in bound:
        for s in socks:
            await asyncio.start_server(handler(port), sock=s)
    await asyncio.Event().wait()


def main(ports):
    bound = [(p, bind(p)) for p in ports]
    bound = [(p, s) for p, s in bound if s]
    if not bound:
        return 0
    if os.fork():
        return 0                      # listening: entry.sh goes on
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1):
        os.dup2(devnull, fd)
    asyncio.run(serve(bound))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main([int(a) for a in sys.argv[1:]]))
    except ValueError:
        sys.exit("usage: forward.py PORT...")
