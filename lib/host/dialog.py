#!/usr/bin/python3
"""cwrap: a question on the host desktop (run by the GUI instance's manager, outside the sandbox).

    dialog.py [--error|--info] TITLE TEXT BUTTON [BUTTON...]

Prints the label of the chosen button. The first button is the default (Enter) and is also the
answer when the dialog is closed, so make it the safe choice. Uses the host's python3-gi GTK 3
(which xpra needs anyway), else zenity.
"""
import os
import subprocess
import sys


def gtk_dialog(title, text, buttons, kind=None):
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk
    if not Gtk.init_check(None)[0]:
        raise SystemExit("dialog.py: cannot open the display")
    mtype = {"error": Gtk.MessageType.ERROR, "info": Gtk.MessageType.INFO}.get(kind, Gtk.MessageType.QUESTION)
    dlg = Gtk.MessageDialog(message_type=mtype,
                            buttons=Gtk.ButtonsType.NONE,
                            text=title)
    dlg.format_secondary_text(text)
    dlg.set_title(title)
    for i, label in enumerate(buttons):
        dlg.add_button(label, i)
    dlg.set_default_response(0)
    dlg.set_keep_above(True)
    dlg.set_position(Gtk.WindowPosition.CENTER)
    dlg.set_urgency_hint(True)
    resp = dlg.run()
    dlg.destroy()
    return buttons[resp] if 0 <= resp < len(buttons) else buttons[0]


def zenity_dialog(title, text, buttons, kind=None):
    # zenity: closing the window gives the same answer as the cancel button, so the first (safe)
    # button is the cancel button, the second the OK button, the rest extra buttons
    if kind:
        subprocess.run(["zenity", "--" + kind, "--no-wrap", "--title=" + title, "--text=" + text])
        return buttons[0]
    argv = ["zenity", "--question", "--no-wrap", "--title=" + title, "--text=" + text,
            "--cancel-label=" + buttons[0]]
    if len(buttons) > 1:
        argv.append("--ok-label=" + buttons[1])
    for b in buttons[2:]:
        argv += ["--extra-button", b]
    r = subprocess.run(argv, stdout=subprocess.PIPE, text=True)
    if r.returncode == 0 and len(buttons) > 1:
        return buttons[1]
    out = r.stdout.strip()
    return out if out in buttons[2:] else buttons[0]


def main(argv):
    kind = argv[1][2:] if len(argv) > 1 and argv[1] in ("--error", "--info") else None
    if kind:
        argv = argv[1:]
    if len(argv) < 4:
        print("usage: dialog.py [--error|--info] TITLE TEXT BUTTON [BUTTON...]", file=sys.stderr)
        return 2
    title, text, buttons = argv[1], argv[2], argv[3:]
    try:
        answer = gtk_dialog(title, text, buttons, kind)
    except (ImportError, ValueError):
        if not any(os.access(os.path.join(d, "zenity"), os.X_OK)
                   for d in os.environ.get("PATH", "/usr/bin").split(":")):
            print("dialog.py: neither python3-gi (GTK 3) nor zenity is available", file=sys.stderr)
            return 1
        answer = zenity_dialog(title, text, buttons, kind)
    print(answer)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
