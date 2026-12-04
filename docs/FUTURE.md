# cwrap: possible future development

Ideas that were investigated or discussed but are not planned for now. Each entry says what was
tested, what it would take, and why it matters. Nothing here is a commitment.

## Diskless computers (experiment control)

The motivation: experiment-control computers that are completely diskless (Rocky 9, home and
everything else on NFS, `/tmp` and `/run/user` on tmpfs). If agents ever help with experiments
there, they need isolation. podman with its storage on tmpfs was tested on 2026-11-29, on a
Rocky 9.9 VM with an NFS mount at `/mnt/test`; it works.

**Tested** with `tests/verify-host.sh --gui --scratch /mnt/test/$USER --allow-nfs --storage-tmpfs
--set podman.userns=single`: home, sandbox base and the GUI tree on NFS, podman's storage on the
runtime tmpfs.

| podman's storage | user namespace | result (both users) |
|---|---|---|
| on NFS | any | fails ("incomplete layer", exit 125) |
| tmpfs | subordinate ids | fails: 20 checks |
| tmpfs | single-id | 49 OK, 0 failed, about 43 s per run |

Why subordinate ids fail: the container's root is a subordinate uid on the host (100000). When
crun creates a mount point in an NFS directory (for example the current directory inside the
sandbox home), the NFS server checks that uid and refuses (EACCES). On a local disk the user
namespace's rights cover it. In single-id mode the container's root is the user, so it works.

**What implementation would take:**
- Send cwrap's ~60 podman calls through one helper that adds `--root`/`--runroot` (and
  `--storage-driver vfs`) for a cwrap-private storage on tmpfs or local disk. The user's own
  `~/.config/containers` on the shared home stays untouched.
- Choose single-id mode automatically when the sandbox home or base is on a network filesystem.
  Today it needs `[podman] userns = single`.
- `doctor` hints for this setup. Also fix the wording: in forced single-id mode `doctor` says "no
  subordinate ids" even when the user has them.
- The app images (squashfs on the share, mounted with squashfuse in podman's namespace) work
  unchanged there: nothing of them is on the local disk.

## File chooser portal with "Bind from host" (GUI instance)

**Today** the desktop portals are blocked on the GUI instance's private bus
(`lib/sandbox/dbus-services`, see `lib/sandbox/dbus-session.conf`), so apps show their own GTK
file dialog, which sees only what is in the sandbox. To use a host directory the user runs
`cwrap bind` in a host terminal.

**Idea** (discussed 2026-12-04, nothing written yet): a small `org.freedesktop.portal.FileChooser`
of cwrap's own in the GUI instance. It shows a plain GTK dialog of the sandbox's files with one
extra button, *Bind from host…*. That button asks the host for a folder; the host shows its own
picker and a confirmation, binds the folder live, and the sandbox dialog then opens in it.

### Parts

1. **The portal in the GUI instance.** `org.freedesktop.portal.Desktop.service` starts cwrap's
   service instead of `/bin/false`; `Documents` stays blocked (it returns real sandbox paths, as
   the portal does for apps outside a flatpak). It implements `FileChooser` only (`OpenFile`,
   `SaveFile`, maybe `SaveFiles`), with the `version` property and the Request object pattern done
   exactly (`/org/freedesktop/portal/desktop/request/SENDER/TOKEN`, the `Response` signal,
   `Request.Close` cancels a pending host request): Chromium subscribes to the path before the call
   returns. Other portal interfaces the apps then try on the same name (Settings, OpenURI,
   Notification) get a clean "unknown interface" error; maybe answer `Settings.Read` for the
   color scheme, which Electron and GTK 4 ask often. The dialog is a GTK 3 `FileChooserDialog`
   (it runs in the GUI instance, whose `/usr` is the host's: python3-gi and gir1.2-gtk-3.0, which
   cwrap's host dialogs need already) with an extra response button, transient for the app's window
   (`parent_window` x11:XID, same display).
2. **One request socket per profile**, in a host directory bound read-only into the GUI instance
   only (like `/run/cwrap-forward`). A request names the mode (open or save) and a title for
   display, never a path. The answer is `{status: ok|cancel|refused, dst, ro}`, sent when the
   user is done; closing the socket cancels.
3. **The host side** (the GUI instance's manager, or a small per-profile service like
   `cwrap-PROFILE-forward`):
   - the host's own `org.freedesktop.portal.FileChooser` in folder mode (`directory=true`) through
     Gio, so the desktop's native picker; without a host portal a GTK `FileChooserDialog` as in
     `lib/host/dialog.py`. cwrap on the host is not in a flatpak, so it gets real host paths.
   - if the folder is visible in the GUI instance already (own directory, `[bind]`, live bind):
     answer its sandbox path at once, no questions.
   - else a confirmation drawn on the host: the profile, the host folder, where it appears
     (`bind_target`: in place or `/wrk/...`), and two checkboxes: *Read-only* (on for an open
     dialog, off for a save dialog) and *Also in future sandboxes of profile X* (off). Bind /
     Cancel; closing it is Cancel. `dialog.py` needs checkboxes for this.
   - then `worker_bind()` into the GUI instance, and `persist_bind()` when asked. The question
     "read-write covers read-only directories" (`ask_yes` on a terminal today) becomes a host
     dialog, or a refusal.

### Decisions

- **The sandbox can only ask.** Anything drawn through xpra can be faked or driven by sandbox
  code, and any process in the GUI instance can call the portal (an agent in a `--gui` shell, a
  compromised app). So the host draws the picker and the confirmation and decides; a request
  carries no path. One request at a time, and a cooldown after Cancel (maybe also "Don't ask again
  until the next start"), so a sandbox cannot flood the desktop with dialogs until they are
  clicked away out of habit.
- **Folders, not files.** Binds are directories. Binding the parent of a chosen file would quietly
  expose everything next to it, and a file to save may not exist yet. So the host picker always
  chooses a folder ("Choose a folder to bring into the sandbox"), and the file is then chosen or
  named in the sandbox dialog, which opens in the bound folder.
- **GUI instance only.** All GUI apps and `--gui` shells share the GUI instance, its binds and its
  private bus, so the target is always the profile's GUI instance. Sandboxes without `--gui` have
  no display and no session bus, and get no request socket: a terminal user has `cwrap bind` on
  the host, which is the better tool there, and unattended agents should not be able to raise
  host dialogs.
- **Environment variables are documented, not set.** Electron/Chromium and GTK 4 use the portal
  when it answers. Others need a switch, which users put in `[env]` (or the app's settings) if
  they want it: GTK 3 `GTK_USE_PORTAL=1`, Qt `QT_QPA_PLATFORMTHEME=xdgdesktopportal`, Firefox
  the preference `widget.use-xdg-desktop-portal.file-picker=1`. The README lists which apps get
  the button.
- **Not an `xdg-dbus-proxy` to the host portal:** it would return host paths the sandbox cannot
  see, and give the sandbox the host's other portals as well.

### Limits and order of work

- Live binds: podman runtime, kernel 5.2 or newer (5.12 for read-only). Where a bind cannot be
  made, the host says so in a dialog.
- Binds end with the GUI instance unless made permanent; `cwrap unbind` works as today.
- Test with Claude Desktop first: a slow, broken portal dialog there is why portals are blocked.
- Order: the host side and the socket first (tested with a tiny client), then the portal.
  Optionally an xpra tray item *Bind host folder…* for apps without the portal: the tray runs
  in the xpra client, outside the sandbox, so no sandbox code is involved (but on a Wayland
  desktop the client has no tray icon).
- The socket and the host handler are shared with the notification relay below, which is the
  simpler first user of them (no dialogs).

## Desktop notifications through the host

### Today (checked 2026-12-04 on a running GUI instance)

The intended path does not exist under the podman runtime. Both xpra ends are started with
`--notifications=yes`: the xpra server would own `org.freedesktop.Notifications` on the apps' bus
and send each notification to the client, which would show it on the host. But:

- the xpra server runs in the GUI helper, which has no session bus (`--dbus-launch=`, no
  `DBUS_SESSION_BUS_ADDRESS`) and cannot reach the instance's private bus in the GUI worker. Its
  log line "D-Bus notification forwarding is available" was last seen on 2026-11-26, before the
  helper split (`e85cf60`).
- the xpra client could not show them either: its log has `missing modules: dbus`, "failed to
  load the GObject notifier" (no `Notify` typelib) and no session bus (`dbus-launch` missing).

What happens instead: on the private bus `org.freedesktop.Notifications` is owned by
**`xfce4-notifyd`, running inside the sandbox**. `dbus-daemon` activated it from the host's
`/usr/share/dbus-1/services/org.xfce.xfce4-notifyd.Notifications.service` (the GUI worker's `/usr`
is the host's), and it brought `org.xfce.Xfconf` along. Its pop-ups are drawn on the sandbox
display and xpra shows them as ordinary sandbox windows. So:

- **It depends on the host's packages.** It works only where some notification server with a
  D-Bus service file is installed (xfce4-notifyd, notification-daemon, ...). A plain GNOME host
  has none (gnome-shell owns the name without a service file); there nothing answers, and the
  notifications of Claude Desktop, VS Code and the browser are probably lost without a word. Not
  tested.
- **They are not host notifications:** not in the desktop's notification list, no
  do-not-disturb, xfce's look and xpra's window placement (and probably the window border).
- Actions work, because the server is on the apps' own bus: a click on "Open" reaches the app.
- The blocked desktop portal also blocks its Notification interface. That costs nothing: GLib's
  `GNotification` uses the portal only inside a flatpak or snap. Outside, it uses
  `org.gtk.Notifications` (GNOME Shell's) if someone owns it, else `org.freedesktop.Notifications`.

### Idea: a relay to the host's notification server

1. **In the GUI instance:** cwrap's own `org.freedesktop.Notifications` service, activated from
   `lib/sandbox/dbus-services` (searched before the standard directories, so it wins over the
   host's daemons). It implements the specification: `GetCapabilities`, `GetServerInformation`,
   `Notify`, `CloseNotification`, and the signals `NotificationClosed` and `ActionInvoked`.
   It does not own `org.gtk.Notifications`, so GLib apps keep using the freedesktop interface.
   Python with Gio (host `/usr`, as for the file chooser).
2. **The channel:** the same per-profile socket as the file chooser, GUI instance only. Messages:
   `notify` (with the sandbox's own id), `close`, and from the host `closed` and `action`.
3. **On the host:** the handler posts it with Gio on the host's real session bus
   (`org.freedesktop.Notifications`; cwrap on the host is not in a flatpak, so not the portal),
   keeps a map between sandbox ids and host ids, and sends `closed` and `action` back, which the
   sandbox service turns into the signals. A click only reaches the app in the sandbox: nothing
   runs on the host.

### What the host side must not pass on

The sandbox chooses all of a notification's content, so the handler filters it:

- **Labelled as the sandbox's.** `app_name` becomes "APP [cwrap:PROFILE]" or similar, so a sandbox
  cannot pose as a host program ("Your session expired, enter your password").
- **`desktop-entry` hint:** never the app's own. GNOME uses it to attribute the notification to an
  installed app, and a click may start that app on the host. Use cwrap's own launcher entry of
  the profile (cwrap writes those already), or none.
- **Paths:** `image-path`, `app_icon` given as a path or `file://` URI, and `sound-file` name files
  in the sandbox; the host daemon would open the host file of that name. The sandbox service
  reads such an image itself and sends it as `image-data` (with a size limit); plain icon names
  stay; sounds go.
- **Markup:** body markup is limited to `<b>`, `<i>`, `<u>`; `<a href>` and `<img>` are removed
  (the host daemon would open the link on the host, or load the image).
- **Other hints:** a whitelist (`urgency`, `category`, `transient`, `resident`, `image-data`,
  `action-icons`). `urgency=critical` is lowered to normal (critical ones stay until dismissed).
  `ActivationToken` (focus on Wayland) is not passed on.
- **Limits:** lengths of summary and body, the number of actions, how many per minute, how many
  open at once. Above that they are dropped (and counted in the instance log).

### Alternatives considered

- **Make xpra's forwarding work again:** the helper would need the instance's bus and the client
  python3-dbus, the `Notify` typelib and the host's session bus. That puts D-Bus into the helper,
  which is isolated on purpose, and gives the client container (which handles data from the
  sandbox) the whole host session bus. No.
- **`xdg-dbus-proxy` to the host bus, filtered to `org.freedesktop.Notifications`:** passes
  everything above unfiltered (paths, `desktop-entry`, markup, no rate limit, no label). No.
- **Leave it as is:** host-dependent, as described. At least README should say so until there is
  a relay.

### Limits

- Without a notification server on the host (`ssh -X`, a bare X server), the handler has nowhere
  to post: it drops them, as today's path drops them where no daemon can be activated.
- The host daemon's capabilities (`GetCapabilities` on the host) decide what the sandbox service
  announces: no actions on the host means none in the sandbox.

## Smaller items

- **Not tested by hand in v0.2** (known gaps): `ssh -X` sessions, the clipboard modes,
  `ask_keyring_password = yes` (pops up dialogs), the quit item in the xpra tray menu.
- **GUI tree trimming:** the tree is about 480 MB; locales, docs and unused codecs could go.
- **Shared Claude Code copy:** a pinned shared install instead of the per-user self-updating one.
