# cwrap: what the sandbox protects, and what it does not

cwrap is meant to contain AI assistants and the tools they run: Claude Code and Claude Desktop
execute commands, install packages and read files on your behalf, and they can be misled by what
they read (prompt injection in a web page, a README, an issue). The sandbox limits what such a
program can see and change to the project you give it, its own home and the network. It is not a
virtual machine: the programs run on your computer's kernel, as your user.

## The model in one paragraph

Everything in one profile's sandbox is one trust domain: the apps, the shells, the sandbox home
with its logins (Claude, GitHub through the sandbox's SSH key, VS Code extensions), and the
directories mounted into it. A program in the sandbox can read and change all of that, and can
send it anywhere over the network. What it should not reach is everything else: the rest of your
home (SSH keys, browser profiles, mail, other projects), your other programs and desktop session,
other profiles' sandboxes, and the system.

## What is separated

| area | inside the sandbox |
|---|------------|
| files | a private root; `/usr`, `/etc`, `/sys` from the host read-only; `/proc` of the sandbox's own processes; a minimal `/dev`; the profile's own home, `/tmp` and (optionally) `/var`; `/run` private. Of your files only: the current directory, configured `[mounts]`, live binds |
| credentials | your real `~/.ssh`, `~/.gnupg`, `~/.config`, `~/.local`, `~/.mozilla`, `~/.aws`, `~/.kube`, `~/.netrc`, ... are never mounted (cwrap refuses unless `--force`), and `[copy_from_host]` never copies them |
| identity | generated `/etc/passwd`, `/etc/group` with the system accounts, you and your groups; no access to SSSD/LDAP sockets |
| processes | own PID, IPC, UTS and cgroup namespaces: host processes are invisible and cannot be signalled or traced |
| environment | cleared; only a fixed list (locale, time zone, terminal type, git name/email) and `[env]` are passed. No `SSH_AUTH_SOCK`, no tokens, no `DBUS_SESSION_BUS_ADDRESS` of yours |
| session bus | a private D-Bus; the host's session and system buses are not reachable (no desktop services, no secret service of yours) |
| display | GUI programs draw on a private X server (Xvfb) inside; xpra shows their windows on your desktop. They cannot read the contents of your other windows, take screenshots of your desktop or see your keystrokes in other windows (but see the X11 gap below) |
| keyring | a gnome-keyring inside the sandbox, unlocked automatically, holds the apps' logins |
| system | no privileges are gained: cwrap uses unprivileged user namespaces, the sandbox user has no capabilities over its mounts (it cannot unmount or remount the read-only parts) |

GUI apps run with the GPU devices only with `--gpu` / `[gpu] mode = on`.

## What is shared on purpose

- **Your project directories**, read-write unless you choose `--cwd-ro` / `ro` mounts. A
  program in the sandbox can change or delete anything there. Use version control.
- **The network** (`[network] mode = host`, the default). Programs can reach the internet and
  every service on your computer and local network that does not ask for a password:
  `localhost` ports (a Jupyter server, a database, a development web server), printers, other
  machines. With `--net none` the sandbox has only its own loopback interface.
- **The clipboard**, in both directions by default. Programs in the sandbox can read what you copy
  in other windows (including passwords from a password manager) while clipboard sharing into the
  sandbox is on. `[gui] clipboard = from-sandbox` or `off` stops that.
- **Desktop notifications** from the sandbox are shown on your desktop.
- **Configured group directories** (`group.ini` `[mounts]`), usually read-only.

## Things to keep in mind

- **Files written by the sandbox and used outside it.** The sandbox cannot run anything outside
  itself, but it can write files that *you* later run outside: scripts and Makefiles in the
  project, `.git/hooks`, `.vscode/tasks.json`, `.envrc`, Python packages in a project venv. If
  you work on the same project outside the sandbox, review such changes like any other
  contribution. Keeping both git hooks and builds inside the sandbox avoids the issue.
- **The sandbox home persists.** If a program in the sandbox was misled into changing
  `~/.bashrc` or installing something there, it stays changed for later sessions of that profile
  (it still cannot leave the sandbox). Use separate profiles for unrelated work; a profile's home
  can be deleted and recreated (`cwrap init`).
- **Logins in the sandbox are exposed to everything in it.** Give the sandbox its own
  credentials with limited rights: register its own SSH key (`~/.ssh/id_ed25519.pub` in the
  sandbox home) only where it is needed, use tokens with narrow scopes.
- **The keyring password.** It is generated at the first GUI start and kept in your own desktop
  keyring (entry "cwrap sandbox keyring"), or in a 0600 file if you have none, and handed to the
  sandbox to unlock its keyring. Programs in the sandbox can read it; it protects only against
  someone copying the sandbox home elsewhere. On shared computers,
  `[profile] ask_keyring_password = yes` stores nothing and asks at each start.
- **Electron's own sandbox.** Claude Desktop and VS Code keep Chromium's inner sandbox when the
  kernel allows nested user namespaces; otherwise they run with `--no-sandbox` inside cwrap
  (`[desktop] no_sandbox`, shown by `cwrap doctor`).

## Known gaps

- **X11 in network mode `host`.** Your desktop's X server also listens on an *abstract* Unix
  socket (`@/tmp/.X11-unix/X0`), and abstract sockets belong to the network namespace, which the
  sandbox shares in `host` mode. X servers usually admit any process of your user without a
  password (`xhost +SI:localuser:...`). So a program in the sandbox *can* connect to your real
  display if it tries deliberately: read the screen, log keystrokes, inject input. The private
  display only protects against programs that use the display they are given. `cwrap doctor`
  warns when this applies; `--net none` closes it. A network mode with its own namespace and
  internet access (`isolated`) is planned. Wayland sessions do not have this gap for Wayland
  programs, but XWayland behaves like X11.
- **Other abstract sockets** of programs on your computer are reachable in `host` mode for the
  same reason (few programs use them).
- **TIOCSTI.** An interactive sandbox shell shares your terminal. On kernels that still allow the
  `TIOCSTI` ioctl (`dev.tty.legacy_tiocsti = 1`, or kernels before 6.2), a program in the sandbox
  could push characters into your terminal's input that run after the sandbox exits.
  Non-interactive runs and GUI apps use a new session and are not affected. `cwrap doctor` and
  `tests/verify-host.sh` report the setting; on recent Ubuntu kernels it is usually off.
- **Ubuntu 24.04's user namespace restriction.** cwrap needs user namespaces, and on Ubuntu 24.04
  they need cwrap's AppArmor profile ([ADMIN.md](ADMIN.md)). It allows user namespaces to
  everything started through cwrap, so a program can get them by running `cwrap run ...`, just as
  through `flatpak run`. The restriction mainly makes kernel bugs reachable through user
  namespaces harder to use, which is the next point.
- **The kernel.** User namespaces give the sandbox access to kernel interfaces that are normally
  reserved for root inside the namespace; kernel bugs there are a known route out of such
  sandboxes. Keep the system updated. This is the main difference to a virtual machine.
- **Resource use.** The `[systemd]` limits can cap memory and the number of processes per
  profile; without them a program in the sandbox can use all of your computer's CPU and memory.

## How cwrap on the host avoids acting through the sandbox

cwrap runs on the host with all of your rights, and it also creates and changes files in places
that programs in the sandbox can write: the sandbox home, the profile's `/tmp`, and the files the
GUI instance shares with the host. A program in the sandbox could put a symbolic link there, for
example `~/.vimrc` pointing to `/home/you/.bashrc`. Inside the sandbox that name means the
sandbox's own file; on the host it means your real one. cwrap therefore never follows such
links when it works in these places:

- **Run directory.** cwrap's own state of a profile (`instance.json`, logs, locks) lives in
  `$XDG_RUNTIME_DIR/cwrap/PROFILE`, which is not mounted into any sandbox. Only its subdirectory
  `shared/` is mounted, and only in the GUI instance, as `/run/cwrap`. It holds the xpra socket,
  the ready flag, xpra's mmap file and, for a moment at the start, the keyring password.
  Standalone sandboxes (`cwrap shell`, `run`, `claude`) get an empty `/run/cwrap`. Before an
  instance starts, `shared/` is emptied (no sandbox can use it then). cwrap then creates the
  password file with `O_EXCL|O_NOFOLLOW`, and xpra's client creates its mmap file under a random
  name. cwrap also opens its own state files without following links.
- **Sandbox home.** `[copy_from_host]` and `cwrap sync-config` walk the destination one
  directory at a time without following links. A link in the way stops the copy of that item
  with a warning. A link at the file itself is replaced, not written through. Moving the sandbox
  keyring aside (`cwrap keyring reset`) works the same way.
- **`/tmp` cleanup.** At the first start, cwrap removes stale lock files and sockets of earlier
  sandboxes (`.X11-unix/*`, ...) from the profile's `/tmp`. It skips them when their directory is
  a link (to the host's `/tmp/.X11-unix`, say).

GUI instances started by a cwrap version before this change still have the old layout until
they stop.

## How live binds stay safe

`cwrap wrkbind` and `cwrap code DIR` add directories to running sandboxes. The design avoids
giving the sandbox influence over where things are mounted on the host:

- On the host, the directory is mounted with bindfs below `$XDG_RUNTIME_DIR/cwrap/.wrk/PROFILE`,
  which is outside the sandbox-writable run directory and appears **read-only** as `/wrk`, so no
  program in the sandbox can plant links there.
- For the GUI instance, cwrap enters the sandbox's mount namespace through the sandbox's own
  (outer) user namespace. The rights to mount that this gives apply to that namespace only:
  nothing on the host changes. The small helper (`lib/host/nsbind.py`) is passed from the
  installation as program text; it walks the target path one component at a time without
  following symbolic links (a planted link is refused, not followed) and mounts on the opened
  directory itself, so the path cannot be swapped in between.
- All live binds are removed when the GUI instance ends.

## Reporting

Security problems: contact the maintainer of the installation (see the group's pages) rather than
opening a public issue.
