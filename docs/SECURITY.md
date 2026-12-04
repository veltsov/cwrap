# cwrap: what the sandbox protects, and what it does not

cwrap is meant to contain AI assistants and the tools they run. Claude Code and Claude Desktop
execute commands, install packages and read files on your behalf, and what they read can mislead
them: prompt injection in a web page, a README or an issue. The sandbox limits what such a program
can see and change: the project you give it, its own home, and the network. It is not a virtual
machine. The programs run on your computer's kernel, as your user.

cwrap runs the sandboxes as rootless podman containers whose root is your computer's own system
(`/usr`, `/etc`), with no container image. Each container has its own network stack. (cwrap 0.2
also had a runtime built on bubblewrap; it ended there.)

## The model in one paragraph

Everything in one profile's sandbox is one trust domain:
- the apps and the shells;
- the sandbox home, with its logins (Claude, GitHub through the sandbox's SSH key, VS Code
  extensions);
- the directories mounted into it.

A program in the sandbox can read and change all of that, and it can send it anywhere over the
network. What it should not reach is everything else:
- the rest of your home: SSH keys, browser profiles, mail, other projects;
- your other programs and your desktop session;
- other profiles' sandboxes;
- the system.

## What is separated

| area | inside the sandbox |
|---|------------|
| files | A private root, with `/usr` and `/etc` from the host read-only. `/proc` shows only the sandbox's own processes, and `/dev` is minimal. The profile has its own home, `/tmp` and (optionally) `/var`, and `/run` is private. Of your files, only the current directory, the configured `[mounts]` and live binds are visible |
| credentials | Your real `~/.ssh`, `~/.gnupg`, `~/.config`, `~/.local`, `~/.mozilla`, `~/.aws`, `~/.kube`, `~/.netrc` and similar are never mounted (cwrap refuses unless `--force`), and `[copy_from_host]` never copies them |
| identity | Generated `/etc/passwd` and `/etc/group`, with the system accounts, you and your groups. No access to SSSD/LDAP sockets |
| processes | Own PID, IPC, UTS and cgroup namespaces: host processes are invisible and cannot be signalled or traced |
| network | Its own network stack (see [the network](#the-network)) |
| environment | Cleared. Only a fixed list (locale, time zone, terminal type, git name and email) and `[env]` are passed. No `SSH_AUTH_SOCK`, no tokens, and not your `DBUS_SESSION_BUS_ADDRESS` |
| session bus | A private D-Bus. The host's session and system buses are not reachable: no desktop services, no secret service of yours |
| display | GUI programs draw on a private X server (Xorg's dummy driver, no hardware), and xpra shows their windows on your desktop. They cannot read your other windows, take screenshots of your desktop, or see keystrokes in other windows. With `--net host`, see the X11 gap below |
| keyring | A gnome-keyring inside the sandbox, unlocked automatically, holds the apps' logins |
| system | No privileges are gained. cwrap uses unprivileged user namespaces, with `no_new_privs` set, so set-id programs and file capabilities do not apply. The sandbox user cannot unmount or remount the read-only parts |

GUI apps get the GPU devices only with `--gpu` or `[gpu] mode = on`.

### Details of the containers

- **Image:** none. The container's root is an empty skeleton that cwrap makes for each session on
  the runtime tmpfs. The host's `/usr` and `/etc` are bound into it read-only.
- **Users:** with subordinate ids (`/etc/subuid`), your uid is mapped to itself (`keep-id`).
  Without them, which is common for directory-service accounts on managed computers, podman maps
  only your uid ("single-id" mode); cwrap handles both.
- **Capabilities:** all are dropped, except `CAP_SYS_CHROOT`, which is kept on the container.
  Podman's seccomp filter allows `chroot` only when the container has it, and the browsers' own
  sandboxes (Chromium and Electron, Firefox) need `chroot` in a user namespace of their own.
  Programs in the sandbox start without it (podman would pass it on as an ambient capability), so
  they cannot `chroot` themselves.
- **seccomp:** podman's default filter applies, and `no-new-privileges` is set.
- **SELinux** (RHEL and its clones): the containers run with `label=disable`, because the host's
  `/usr` and your project directories cannot be relabelled for containers. toolbox and distrobox
  do the same. The isolation then comes from namespaces and seccomp.

## What is shared on purpose

- **Your project directories**, read-write unless you choose `--cwd-ro` or `ro` mounts. A program
  in the sandbox can change or delete anything there. Use version control.
- **The network.** See [the network](#the-network) below.
- **The clipboard**, in both directions by default. While clipboard sharing into the sandbox is
  on, programs in it can read what you copy in other windows, including passwords from a password
  manager. `[gui] clipboard = from-sandbox` or `off` stops that.
- **Forwarded ports** (`[forward]`): each listed port of the sandbox's `localhost` reaches one
  configured service outside, such as an MCP server on your computer. Everything in the sandbox
  can use that service, with whatever rights it gives (local MCP servers usually ask for no
  password). Only the listed ports are opened, each to its configured address; the sandbox
  chooses nothing else.
- **Desktop notifications** do not reach your desktop's notification service. If your system has
  a notification server with a D-Bus service file (xfce4-notifyd, for example), it is started
  from your `/usr` inside the GUI instance, on its private bus, and its pop-ups are sandbox windows
  that xpra shows like any other. Without one (a plain GNOME desktop), nothing shows the sandbox's
  notifications.
- **Configured group directories** (`[mounts]` in `group.ini`), usually read-only.

### The network

`[network] mode`:

- **isolated** (the default): the sandbox has its own network stack, through pasta
  (podman 4.4 and newer) or slirp4netns. It reaches the internet and other machines on your
  network. It does not reach:
  - services listening on your computer's `127.0.0.1`: a Jupyter server, a database, a
    development web server;
  - abstract Unix sockets, which includes your X server's.
- **host**: the sandbox shares your computer's network. It reaches
  everything above, including `localhost` ports, and abstract sockets (see the X11 gap).
- **none**: only its own loopback interface.

Machines on your local network (printers, other computers) are reachable in `isolated` and `host`
mode. Use `none` where that matters.

`[forward]` opens single ports of your computer's (or another computer's) services in `isolated`
and `none` mode. With pasta, pasta passes them on to your computer's loopback (only where the
service listens on both `127.0.0.1` and `::1`); otherwise cwrap's relay does: a service of the
profile on the host listens on Unix sockets in the host-only run directory, mounted read-only into
the sandboxes, and connects each connection to the configured address only.

## Things to keep in mind

- **Files written by the sandbox and used outside it.** The sandbox cannot run anything outside
  itself. It can, however, write files that *you* later run outside it: scripts and Makefiles in
  the project, `.git/hooks`, `.vscode/tasks.json`, `.envrc`, Python packages in a project venv.
  If you work on the same project outside the sandbox, review such changes like any other
  contribution. Keeping both git hooks and builds inside the sandbox avoids the issue.
- **The sandbox home persists.** If a program in the sandbox was misled into changing
  `~/.bashrc` or installing something there, it stays changed for later sessions of that profile,
  though it still cannot leave the sandbox. Use separate profiles for unrelated work. A profile's
  home can be deleted and recreated with `cwrap init`.
- **Logins in the sandbox are exposed to everything in it.** Give the sandbox its own credentials
  with limited rights. Register its own SSH key (`~/.ssh/id_ed25519.pub` in the sandbox home) only
  where it is needed, and use tokens with narrow scopes.
- **The keyring password.** It is generated at the first GUI start and kept in your own desktop
  keyring (entry "cwrap sandbox keyring"). If that keyring cannot be used, cwrap asks first and
  keeps it in a 0600 file only if you agree (or with `[desktop] keyring = file`). Unlike the desktop
  keyring, the file is not encrypted with your login password: a copy of your home folder (a
  backup, a stolen disk without encryption) is enough to use the sandbox's sign-ins. It is handed
  to the sandbox to unlock its keyring.
  - Programs in the sandbox can read it, so it protects only against someone copying the sandbox
    home elsewhere.
  - On shared computers, `[profile] ask_keyring_password = yes` stores nothing and asks at each
    start.
- **Electron's own sandbox.** Claude Desktop and VS Code keep Chromium's inner sandbox when the
  kernel allows nested user namespaces. Otherwise they run with `--no-sandbox` inside cwrap
  (`[desktop] no_sandbox`, shown by `cwrap doctor`).

## The GUI instance

Each profile has one GUI instance at a time. Its apps share a private X display, a session bus and
a keyring. It is three containers. Only the xpra client can reach your display.

| container | runs | sees |
|---|---|---|
| desktop sandbox | the apps, the session bus, the keyring | an ordinary sandbox of the profile, plus the X socket and cookie of the private display (read-only). It shares an IPC namespace with the helper (for MIT-SHM with the private display), not the host's |
| GUI helper | the private X server and the xpra server, from the GUI tree `apps/gui` (an image) | the tree, the private display's directory, its own socket directory. No network, no sandbox home, not your display |
| xpra client | the xpra client, from the same tree | your display's socket and a copy of its cookie, and the helper's socket directory. No network (with a TCP display such as `ssh -X`: the host's) |

- **The client container uses the host's IPC namespace.** GTK hands images to your X server in
  shared memory, and the X server looks the segments up by number in the host's namespace. From any
  other namespace those numbers name other programs' segments: the client crashes, or shows
  another program's image.
  - Like every program on your desktop, the client could therefore reach your other programs'
    shared memory.
  - It runs xpra's client from the GUI tree. No program of the sandbox runs in it, and the
    sandbox reaches it only through the xpra protocol.
- **The helper is the sandbox's only way to the client:** the sandbox shares an IPC namespace and
  the display with it.

## Known gaps

- **X11 in network mode `host`** (`--net host`). Your desktop's X server
  also listens on an *abstract* Unix socket (`@/tmp/.X11-unix/X0`). Abstract sockets belong to the
  network namespace, which the sandbox shares in `host` mode.
  - X servers usually admit any process of your user without a password
    (`xhost +SI:localuser:...`).
  - So a program in the sandbox *can* connect to your real display if it tries deliberately: read
    the screen, log keystrokes, inject input. The private display only protects against programs
    that use the display they are given.
  - `cwrap doctor` warns when this applies. `isolated` (the default) and `none` close it.
  - Wayland sessions do not have this gap for Wayland programs, but XWayland behaves like X11.
- **Other abstract sockets** of programs on your computer are reachable in `host` mode for the same
  reason (few programs use them).
- **TIOCSTI.** On kernels that still allow the `TIOCSTI` ioctl (`dev.tty.legacy_tiocsti = 1`, or
  kernels before 6.2, such as RHEL 9's 5.14), a program could push characters into a terminal's
  input. An interactive sandbox does not share your terminal: podman gives it a terminal of its
  own (`-t`) and relays it, so pushed characters reach only the sandbox's own programs.
  `tests/verify-host.sh` reports the kernel setting.
- **User namespace restrictions.** Rootless podman needs unprivileged user namespaces.
  - Ubuntu 24.04 and newer restrict them with AppArmor. Ubuntu's own profiles allow them for
    podman and crun.
  - Either way, a program can get user namespaces by running `podman` or `cwrap run ...`, as
    through `flatpak run`.
  - The restriction mainly makes kernel bugs reachable through user namespaces harder to use,
    which is the next point.
- **The kernel.** User namespaces give the sandbox access to kernel interfaces that are normally
  reserved for root inside the namespace. Kernel bugs there are a known way out of such sandboxes.
  Keep the system updated. This is the main difference from a virtual machine.
- **Resource use.** The `[systemd]` limits can cap memory and the number of processes per
  profile. Without them, a program in the sandbox can use all of your computer's CPU and memory.

## How cwrap on the host avoids acting through the sandbox

cwrap runs on the host with all of your rights. It also creates and changes files in places that
programs in the sandbox can write: the sandbox home, the profile's `/tmp`, and the files the GUI
instance shares with the host.
- A program in the sandbox could put a symbolic link there, for example `~/.vimrc` pointing to
  `/home/you/.bashrc`.
- Inside the sandbox that name means the sandbox's own file; on the host it means your real one.

cwrap therefore never follows such links when it works in these places:

- **Run directory.** cwrap's own state of a profile (`instance.json`, logs, locks, the list of live
  binds) lives in `$XDG_RUNTIME_DIR/cwrap/PROFILE`, which is not mounted into any sandbox.
  - Only its subdirectory `shared/` is mounted, and only in the GUI instance, as `/run/cwrap`. It
    holds the ready flag and, for a moment at the start, the keyring password.
  - The xpra socket and xpra's mmap file are not there: they are in the helper's own directory,
    which only the helper and the client see.
  - Standalone sandboxes (`cwrap shell`, `run`, `claude`) get an empty `/run/cwrap`.
  - Before an instance starts, `shared/` is emptied: no sandbox can use it then. cwrap then creates
    the password file with `O_EXCL|O_NOFOLLOW`.
  - cwrap opens its own state files without following links.
- **Session roots.** Each container's root skeleton is a new directory under
  `sessions/` in the run directory. cwrap makes it before the container starts and removes it
  when the container's lock is released.
- **Sandbox home.** `[copy_from_host]` and `cwrap sync-config` walk the destination one directory
  at a time without following links.
  - A link in the way stops the copy of that item with a warning.
  - A link at the file itself is replaced, not written through.
  - Moving the sandbox keyring aside (`cwrap keyring reset`) works the same way.
- **`/tmp` cleanup.** At the first start, cwrap removes stale lock files and sockets of earlier
  sandboxes (`.X11-unix/*`, ...) from the profile's `/tmp`. It skips them when their directory is a
  link (to the host's `/tmp/.X11-unix`, say).

## How live binds stay safe

`cwrap bind` and `cwrap code DIR` add directories to a running sandbox. The design avoids
giving the sandbox influence over where things are mounted on the host.

Nothing is mounted on the host.

- The bind is added to one running container: the GUI instance's, or the one named. Other
  sandboxes of the profile, running or started later, do not get it. (The `[bind]` entries of the
  configuration, also those written by `cwrap bind -p`, are ordinary podman mounts made at the
  start; only `cwrap unbind` and `cwrap bind --sync` go through the helper for them.) cwrap runs `lib/host/nsmount.py`
  through `podman unshare`, as root of podman's rootless user namespace. That namespace owns the
  containers' namespaces, so it may mount in them, and nowhere on the host.
- The helper takes a detached copy of the host directory with `open_tree` before it enters any
  container. Read-only binds are made read-only on the copy with `mount_setattr`.
- It then enters each container's mount namespace. There it walks the target path one component
  at a time without following symbolic links, so a planted link is refused. It attaches the copy
  with `move_mount` to the opened directory itself, so the path cannot be swapped in between.
- `/wrk` is read-only for the sandbox user.
- Each bind is mounted on top of what is there. A read-write bind over read-only directories of
  that sandbox (configured `[mounts]`, earlier read-only binds) needs a yes on the terminal or
  `--cover-ro`; it is never made silently.
- The binds are listed in the container's record in the host-only run directory. `cwrap unbind`
  detaches them inside the container, and they end with the container.

## The app images

Claude Desktop, VS Code, Firefox and the GUI tree come from the installation as squashfs images
(`apps/APP/VERSION.sqfs`), written by whoever maintains it, like the unpacked trees before them.

- cwrap mounts them with squashfuse through `podman unshare` (`lib/host/appmount.py`), in podman's
  mount namespace. Nothing is mounted on the host, and the mount points are in the user's runtime
  directory, which no sandbox sees.
- squashfuse runs as the user, in podman's user namespace, with `allow_other`. In a user namespace
  the kernel then lets in only processes of that namespace and of the ones below it: the user's
  own containers (with keep-id the container's root is a subordinate id, which needs it).
- Sandboxes get the current version of each app read-only at `/run/cwrap/apps/APP`; the GUI tree
  only the helper and the client. squashfs is read-only in itself.
- The images are parsed by squashfuse, a program in userspace, not by the kernel.

## Reporting

For security problems, contact the maintainer of the installation (see the group's pages) rather
than opening a public issue.
