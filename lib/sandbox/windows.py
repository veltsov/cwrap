#!/usr/bin/python3
"""cwrap: list or politely close the app windows on the sandbox display (run inside the sandbox).

    windows.py list     print the windows
    windows.py close    ask every window that supports it to close (WM_DELETE_WINDOW, as the close
                        button does: apps may ask to save first), then print the windows

Output: one JSON line {"windows": [{"id": N, "title": "...", "closable": true|false}, ...]}.
Windows are the ones xpra manages (_NET_CLIENT_LIST of the root window). Windows that do not
support WM_DELETE_WINDOW are left alone ("closable": false): cwrap ends their apps with SIGTERM.
Only libX11 (ctypes) is needed: no python Xlib, xdotool or wmctrl.
"""
import ctypes
import ctypes.util
import json
import sys

CLIENT_MESSAGE = 33


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong),
                ("message_type", ctypes.c_ulong), ("format", ctypes.c_int),
                ("l", ctypes.c_long * 5)]


class XEvent(ctypes.Union):
    _fields_ = [("xclient", XClientMessageEvent), ("pad", ctypes.c_long * 24)]


ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def main(argv):
    action = argv[1] if len(argv) > 1 else "list"
    if action not in ("list", "close"):
        print("usage: windows.py list|close", file=sys.stderr)
        return 2
    x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x.XInternAtom.restype = ctypes.c_ulong
    x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x.XGetWindowProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long,
                                     ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
                                     ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
                                     ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                     ctypes.POINTER(ctypes.c_void_p)]
    x.XFree.argtypes = [ctypes.c_void_p]
    x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long,
                             ctypes.POINTER(XEvent)]
    x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x.XSetErrorHandler.argtypes = [ERROR_HANDLER]

    # a window may vanish while we look at it: ignore X errors instead of exiting
    handler = ERROR_HANDLER(lambda d, e: 0)
    x.XSetErrorHandler(handler)
    dpy = x.XOpenDisplay(None)
    if not dpy:
        print("windows.py: cannot open the display", file=sys.stderr)
        return 1
    atom = lambda name: x.XInternAtom(dpy, name.encode(), 0)

    def prop(win, name, kind="ulong"):
        typ, fmt, n, after = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong()
        data = ctypes.c_void_p()
        if x.XGetWindowProperty(dpy, win, atom(name), 0, 1 << 16, 0, 0, ctypes.byref(typ),
                                ctypes.byref(fmt), ctypes.byref(n), ctypes.byref(after),
                                ctypes.byref(data)) != 0 or not data.value:
            return None
        try:
            if kind == "ulong":
                if fmt.value != 32:
                    return []
                arr = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
                return [arr[i] for i in range(n.value)]
            return ctypes.string_at(data, n.value).decode("utf-8", "replace")
        finally:
            x.XFree(data)

    root = x.XDefaultRootWindow(dpy)
    wm_protocols, wm_delete = atom("WM_PROTOCOLS"), atom("WM_DELETE_WINDOW")
    wins = []
    for w in prop(root, "_NET_CLIENT_LIST") or []:
        title = prop(w, "_NET_WM_NAME", "str") or prop(w, "WM_NAME", "str") or ""
        closable = wm_delete in (prop(w, "WM_PROTOCOLS") or [])
        wins.append({"id": w, "title": title, "closable": closable})
        if action == "close" and closable:
            ev = XEvent()
            ev.xclient.type = CLIENT_MESSAGE
            ev.xclient.window = w
            ev.xclient.message_type = wm_protocols
            ev.xclient.format = 32
            ev.xclient.l[0] = wm_delete
            ev.xclient.l[1] = 0                   # CurrentTime
            x.XSendEvent(dpy, w, 0, 0, ctypes.byref(ev))
    x.XSync(dpy, 0)
    x.XCloseDisplay(dpy)
    print(json.dumps({"windows": wins}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
