"""cwrap: start the host xpra client (`xpra attach ...`) in the client container.

Run as `python3 -I xpra-attach.py ARGS...` with the GUI tree's python3; ARGS are xpra's (attach
...). It adds keyboard options when the host display is Xwayland (CWRAP_XWAYLAND=1, set by cwrap
from WAYLAND_DISPLAY or XDG_SESSION_TYPE), then becomes xpra.

Why: Xwayland names its keymap "us" (its _XKB_RULES_NAMES are its defaults) whatever the desktop's
layout is, and its keymap holds all of the desktop's layouts as XKB groups (GNOME: us(euro),
fi(nodeadkeys), ...: the active one is chosen with the group). xpra then sets layout "us" on the
sandbox display and copies the client's keymap into it, which mixes up the groups: AltGr keys
(@ { [ ] on a Finnish keyboard) come out wrong. Instead: xpra's raw keyboard mode (the client's
keycodes as they are: both servers use evdev keycodes) with the layouts and variants of the host
keymap's groups, in the same order, so that the group of each key event (the layout the user
switched to) names the same layout on the sandbox display.

The layouts come from the name of the host keymap's symbols, e.g. for GNOME's
"pc+us(euro)+fi(nodeadkeys):2+us:3+inet(evdev)" the name "pc_us(euro)_fi(nodeadkeys)_2_us_3_inet(evdev)".
Keyboard options given in [gui] client_args win; nothing is added when the name cannot be read.
"""
import os
import re
import subprocess
import sys

KEYBOARD_ARGS = ("--keyboard-layout", "--keyboard-layouts", "--keyboard-variant", "--keyboard-raw")


def symbols_name(display):
    """The name of the display's XKB symbols ("" when unknown)."""
    try:
        out = subprocess.run(["xkbcomp", display, "-"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, universal_newlines=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r'^\s*xkb_symbols\s+"([^"]*)"', out, re.M)
    return m.group(1) if m else ""


def groups(name):
    """[(layout, variant)] per XKB group of a symbols name, or [] when it does not parse."""
    toks = re.findall(r"[^_()]+(?:\([^)]*\))?", name)
    if not toks:
        return []
    first = 1 if toks[0] == "pc" and len(toks) > 1 else 0
    res = {1: toks[first]}
    for i in range(first + 1, len(toks) - 1):
        if toks[i + 1].isdigit() and not toks[i].isdigit():
            res[int(toks[i + 1])] = toks[i]
    if sorted(res) != list(range(1, len(res) + 1)) or len(res) > 4:
        return []
    out = []
    for g in sorted(res):
        m = re.match(r"^([A-Za-z0-9-]+)(?:\(([^)]*)\))?$", res[g])
        if not m:
            return []
        out.append((m.group(1), m.group(2) or ""))
    return out


def keyboard_args(display):
    grp = groups(symbols_name(display))
    if not grp:
        print("cwrap: could not read the keyboard layouts of %s; xpra chooses" % display, file=sys.stderr)
        return []
    args = ["--keyboard-raw=yes", "--keyboard-layout=" + ",".join(g[0] for g in grp)]
    if any(g[1] for g in grp):
        args.append("--keyboard-variant=" + ",".join(g[1] for g in grp))
    print("cwrap: keyboard of %s (Xwayland): %s" % (display, " ".join(args)), file=sys.stderr)
    return args


def main():
    args = sys.argv[1:]
    if os.environ.get("CWRAP_XWAYLAND") == "1" and not any(a.split("=")[0] in KEYBOARD_ARGS for a in args):
        args += keyboard_args(os.environ.get("DISPLAY", ""))
    sys.stderr.flush()
    os.execvp("xpra", ["xpra"] + args)


if __name__ == "__main__":
    main()
