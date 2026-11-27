#!/usr/bin/python3
"""cwrap: run the xpra server without its false "DPI Issue" notification (run inside the sandbox).

    xpra-server.py /path/to/bin/xpra start ...

After resizing the virtual screen to the client's size, xpra checks the DPI before Xvfb has updated
the screen's physical size, and pops up "DPI set to 49 x 34 (wanted 96 x 96)" on the user's desktop
although the DPI is right (xdpyinfo in the sandbox shows the wanted value). The check still goes to
instance.log; only the desktop notification is dropped. Everything else is plain xpra.
"""
import sys


def quiet_dpi_notification():
    try:
        from xpra.x11.subsystem import display
    except Exception:                       # another xpra version: leave it alone
        return
    for cls in vars(display).values():
        if isinstance(cls, type) and "notify_dpi_warning" in vars(cls):
            cls.notify_dpi_warning = lambda self, body: None
            print("cwrap: xpra's DPI desktop notification is off (the check stays in this log)",
                  file=sys.stderr)


def main(argv):
    if len(argv) < 2:
        print("usage: xpra-server.py XPRA_SCRIPT ARGS...", file=sys.stderr)
        return 2
    import xpra                               # noqa: F401 (fails like bin/xpra when missing)
    from xpra.platform import init, set_default_name
    set_default_name("Xpra")
    init()
    quiet_dpi_notification()
    from xpra.scripts.main import main as xpra_main
    return xpra_main(argv[1], argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
