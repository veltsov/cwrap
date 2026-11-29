# claude-wrap: lightweight bwrap sandbox for Claude Desktop / Claude Code / VS Code

> **Historical (bwrap era, 2026-11).** This note describes the original bwrap design and its
> development. The default runtime is now podman: the current design is in
> [SECURITY.md](SECURITY.md) and [ADMIN.md](ADMIN.md), and the podman feasibility tests are in
> [tests/podman-spike/README.md](../tests/podman-spike/README.md). Kept for the reasoning behind
> the parts both runtimes share.

## Context

`claude-cont` (csbx) works, but it is too heavy. Each user loads a podman image of about 4 GB, a start takes about 6.5 s, and roughly a third of its commits fight podman's own problems (storage on NFS, fuse-overlayfs, subuids, single-id mode). `~/bin/agrun` is light but leaky. It shares the network, PID, IPC namespaces and the whole environment. It has no `--new-session` and no `--die-with-parent`. It exposes the host X socket and leaves stale sockets in its on-disk `/run/user`. `claude-desktop-hardened-linux` contributes two useful ideas:
- take Claude Desktop from the official apt `.deb` (version plus SHA256 come from the apt `Packages` index, then `dpkg-deb -x`);
- bind the directory that the `resolv.conf` symlink points into.

Its isolation is weak (whole `$HOME`, the host session bus, the host X socket), so it is not a model for that part.

**Goal:** a new tool in `~/agentfs/home/wrk/claude-wrap`.
- It runs on bwrap with the host `/usr` and `/etc` read-only. There is no OS image.
- It gives separate home, `/tmp` and `/run`, a private D-Bus and an auto-unlocked gnome-keyring.
- GUI apps run on a private xpra display.
- Claude Desktop, VS Code, Firefox (fallback) and xpra (fallback) run straight from the install dir: the network share, or a local copy on a laptop.
- It has a simple installer, group and user config files, and one command.
- `~/agentfs` is used as a sandbox base (storage) through config only.

The repo is `claude-wrap`. The command is **`cwrap`**, a provisional name that can be renamed with one constant plus the install link.

## Decisions (from your answers)

- **Network:** default `host`. `none` (`--unshare-net`) is included now because it is trivial. `isolated` (slirp4netns/pasta) comes later.
  - Known gap in `host` mode: the host X server listens on the abstract socket `@/tmp/.X11-unix/X0` and allows `SI:localuser:ve`. A sandboxed process can therefore reach the real display without a cookie.
  - Bwrap cannot close this on kernel 6.8. `doctor` warns about it and the docs state it. `none`/`isolated` close it.
- **Browser:** order is `host` then `bundled`.
  - Host `/usr/bin/firefox` runs *inside* the sandbox, with its own profile in the sandbox home.
  - A snap or flatpak wrapper is detected and skipped, because those can't run in bwrap. Ubuntu's default Firefox is a snap.
  - The fallback is Mozilla's official tarball in `apps/firefox`.
- **xpra:** the distro package is 3.1 on jammy. That is very old, with weaker seamless mode and clipboard. Require xpra ≥ 5, configurable as `gui.xpra_min`.
  - Order: host xpra if new enough, otherwise xpra.org's own `.deb`s for the host codename extracted into `apps/xpra/<codename>/<ver>/`.
  - These are built against exactly that distro's Python, so extraction gives the same result as compiling and is reproducible. Compiling from source is kept as a documented fallback for distros xpra.org doesn't package.
  - The host still needs xpra's Python dependencies (python3-gi, GTK3 typelibs, cairo, PIL). `doctor` checks them.

## Architecture

### Repo layout (`~/agentfs/home/wrk/claude-wrap`)
```
bin/cwrap                  Python 3 stdlib launcher (single file, csbx style)
lib/sandbox/               scripts run inside the sandbox (bound ro at /run/cwrap/lib)
  instance-init.sh         starts dbus-daemon, keyring, xpra server; waits
  keyring-unlock.sh        from claude-cont, unchanged logic
  desktop-launch.sh  code-launch.sh  browser-launch.sh   (--no-sandbox probe from claude-cont)
  init-home.sh  profile.sh  bashrc-cwrap.sh  bin/xdg-open (shim -> browser / claude:// -> Desktop)
config/group.ini.example  config/cwrap.ini.example  config/agentfs.ini.example
install.sh
apps/   (git-ignored, filled by `cwrap admin fetch`)
  claude-desktop/<ver>/ + current     vscode/<ver>/ + current
  firefox/<ver>/ + current            xpra/<codename>/<ver>/ + current
README.md (users, repo root)  docs/ADMIN.md  docs/SECURITY.md  docs/build-pdf.sh
tests/test_cwrap.py (fake host, argv snapshot tests)  tests/verify-host.sh (e2e)
```
- `current` is a text file, not a symlink, because the CIFS share has no symlinks.
- Fetching extracts to `<ver>.partial`, then renames.
- A running instance keeps the version it started with. `admin prune` keeps the last 3.

### Sandbox filesystem (bwrap argv builder)
- **Root:** a bwrap tmpfs. Read-only binds of `/usr` and `/etc`, the `/bin /lib* /sbin` symlinks, and the directory `/etc/resolv.conf` points into.
- **`[links]` config section:** extra top-level symlinks and directories, e.g. `/rota = /m/phys/rota` (becomes `--symlink`). These replace agrun's persistent `root/` tree.
- **Identity over `/etc` (AD/SSSD hosts).** The SSSD socket is not passed in. Instead, generated files are bound read-only over the host ones:
  - `/etc/passwd` and `/etc/group` contain:
    - local system accounts from the host's `/etc/passwd` and `/etc/group`;
    - the user (`getent passwd $USER`) and all of the user's groups (`id -G` → `getent group`).
  - There are no extra user or group lists. The unprivileged user namespace maps only the user's own ids, so other names could never be displayed (see "Spike findings").
  - `/etc/nsswitch.conf` is reduced to `files` (plus `dns` for hosts), so libc never waits on an absent sss socket.
  - The files are generated per user by `install.sh`/`cwrap init` into `<state>/etc/`. They are regenerated by `cwrap init --identity` and automatically at start when older than 7 days or when `id -G` changed. `doctor` reports missing entries.
- **Mount order:** the argv builder emits mounts sorted parent-before-child. A bind placed before `--tmpfs /run` is hidden; this bug broke DNS in the spike.
- `--proc`, `--dev`, read-only `/sys`.
- **GPU run mode** (`cwrap --gpu …`, or `gpu = on|auto|off` in a profile; default off):
  - `--dev-bind` `/dev/dri`, `/dev/nvidia*`, `/dev/nvidia-caps` and `/dev/nvidia-uvm*`;
  - the driver libs and CUDA under `/usr` and `/usr/local` are already visible through the `/usr` bind, so the csbx ldconfig-injection code is not needed (`parse_ldconfig` is kept only for `doctor`);
  - `[gpu] mounts =` adds toolkits from elsewhere (e.g. `/opt/cuda`, or a share path);
  - `doctor --gpu` runs `nvidia-smi` and a CUDA device query inside;
  - in an instance, `gpu` is fixed when the instance starts, and `status` shows it. A GPU CLI run with no GPU instance running starts as a standalone sandbox.
- **`$HOME`** = `<base>/<home>`, mounted at the same path as the real home (as both csbx and agrun do).
- **`/tmp`** = `<base>/<tmp>/<profile>`, on disk and persistent, as in agrun. The only change at instance start is that stale Electron, VS Code and X lock files and sockets (`Singleton*`, `vscode-*.sock`, `.X*-lock`, `.X11-unix/*`) are removed. `tmp = tmpfs` and `tmp_clean = never|stale|all` are options.
- **`/run`** = tmpfs (see "On persistent /tmp and /run" below), with these inside:
  - `/run/user/$UID` (XDG_RUNTIME_DIR, tmpfs);
  - `/run/cwrap`, bound from host `$XDG_RUNTIME_DIR/cwrap/<profile>/`. It holds the xpra socket, keyring password file and instance metadata;
  - `/run/cwrap/lib` and `/run/cwrap/apps`, read-only from the install dir;
  - `/run/systemd/resolve`, read-only.
- **`/var`:** tmpfs, or a persistent `<base>/var` (config).
- **`--clearenv`**, then an explicit environment (reuse csbx `session_env`: TZ, LANG, TERM, git identity, `[env]`). Plus `--die-with-parent` where it applies.
- **TIOCSTI:** `--new-session` is used for GUI and non-tty runs. For interactive CLI runs, `doctor` checks `dev.tty.legacy_tiocsti`, and the docs describe the remaining risk. A seccomp filter is a later item.
- **Mounts:** `[mounts]` accepts `DST = [SRC] ro|rw [live]`. The mount safety checks are reused from csbx: `FORBIDDEN_TARGETS`, `SENSITIVE_HOME_PATHS`, the cwd rules, `CWRAP_START_DIR`.

### On persistent /tmp and /run (agrun's design)
- **A persistent `/tmp` is a reasonable choice and is kept.** Large scratch data stays off RAM, and Claude Code's temp files survive a restart. Its only real problem is stale lock and socket files: Electron's `SingletonLock`/`SingletonSocket` and VS Code's IPC sockets make a fresh start think an instance is running, or connect to a dead socket. The targeted `stale` cleanup above handles that.
- **`/run/user/$UID` is different.** By definition it holds sockets and PID files of *live* processes (D-Bus bus, keyring control, VS Code IPC, ssh-askpass). That is exactly the leftover clutter in `agentfs/root/run/user/1346792`. Persisting it brings no benefit and causes stale-socket bugs, so it is a tmpfs. Nothing in it is user data.

### Live binds: directories added to running sandboxes (revised 2026-11-27)
- **Why it needs a mechanism:** a running sandbox's mounts are fixed. A new host mount reaches it only by propagation, into a sandbox mount that is a bind of a host directory set up to receive it.
- **`/wrk`:** the host directory `$XDG_RUNTIME_DIR/cwrap/.wrk/<PROFILE>/` is bound **read-only** as `/wrk` in every sandbox of the profile. It is outside the run dir (`/run/cwrap` is writable inside): a symlink planted there could redirect cwrap's mounts on the host. bindfs mounts below it propagate into running sandboxes (systemd mounts `/run/user/UID` shared).
- **Naming:** a bind gets its source's full path below `/wrk` (`/wrk/m/phys/rota/x` for `/m/phys/rota/x`): stable, unique, no state. `cwrap wrkbind DIR NAME` and `[wrkbind] NAME = DIR ro|rw` give `/wrk/NAME`; a name that would put mount points inside another bind is refused.
- **At the own path, in the GUI instance:** after the bindfs mount, cwrap enters the instance's mount namespace through its outer user namespace (which owns it: mounting is allowed there and only there) and binds `/wrk/<path>` at the real path (`lib/host/nsbind.py`, passed with `python3 -I -c`). This works on the tmpfs root, under the sandbox home and over existing directories in read-only mounts; nothing changes on the host except an empty mount point directory inside the sandbox. The target is opened component by component with `O_NOFOLLOW` and the mount is made on `/proc/self/fd/N`, so a symlink planted by a sandbox program is refused, not followed. Spiked 2026-11-27 (also a directory root on `/run/user`, which works too but needs host-side mount points; the namespace bind needs none).
- **Not at the own path** (only `/wrk/...`): system directories (`/tmp`, `/var`, `/opt`, ...), paths under the sandbox storage or `/wrk`, binds by name, and when the namespace bind fails (message says why).
- **Who does it:** `cwrap code DIR`, `cwrap shell|run --gui` (current directory) through `make_visible`; `cwrap wrkbind DIR` by hand. A message says where the directory is whenever its inside path differs from the host path. Binds made before the GUI instance starts get their own path when it starts. Standalone sandboxes mount their current directory at its own path themselves.
- **Removed** when the GUI instance ends (stop, `stop --force`, Quit sandbox, idle stop): the namespace binds go with the namespace, the bindfs mounts are unmounted (nested first) and their empty mount point directories removed. Kept while standalone sandboxes of the profile still run. Binds made with `cwrap wrkbind` while no GUI instance runs are only under `/wrk` (also for standalone sandboxes) and stay until `wrkunbind`, the end of the next GUI instance, or logout; the listing says so. `cwrap wrkbind` (list) and `cwrap status` mark each bind `[own+wrk]` (also at its own path in the GUI instance) or `[wrk]`. `cwrap wrkunbind NAME|/wrk/PATH|HOSTDIR|--all` removes one earlier (the namespace bind first, else the bindfs stays in use).

### Runtime model
- **Instance per profile.** `cwrap desktop|code|browser` makes sure an instance is running.
  - The instance is `bwrap --unshare-pid --unshare-ipc --unshare-uts --info-fd`, run by a supervisor (`cwrap _instance`) that is the main process of the transient user service `cwrap-NAME.service`. The sandbox PID is recorded in `/run/cwrap/instance.json`.
  - `instance-init.sh` starts a private `dbus-daemon --session` on `/run/user/$UID/bus`, then `keyring-unlock.sh`, then `xpra start :100 --bind=/run/cwrap/xpra.sock`. The server flags come from claude-cont's `xpra-helper.sh`.
  - Xvfb and the apps share the IPC namespace, so the MIT-SHM `BadAccess` crash is solved structurally.
- **Host GUI client.** A supervised `xpra attach socket://$XDG_RUNTIME_DIR/cwrap/<profile>/xpra.sock` with the border, title, clipboard direction, `--opengl=no` and re-attach loop from csbx.
  - It is the only process that touches the host X server.
  - No `xauth_wildcard` trick is needed for the socket.
- **Joining.** Later commands enter the instance with `nsenter -t PID -U -m -p -i -u --preserve-credentials -r -w` plus the sandbox environment (`profile.sh`). This replaces `podman exec`. It is how `browser` reaches Desktop, how `code` joins, and how `claude://` callbacks reach the running app.
- **CLI.** `cwrap claude|shell|run` joins the profile's instance if one is running, so `/tmp`, D-Bus and `DISPLAY` are shared. Otherwise it runs a standalone ephemeral bwrap with the same mounts and no GUI, which is the agrun replacement.
- **D-Bus.** Private bus only. The host session and system buses are never bound. xpra forwards notifications.
  - Optional later: `xdg-dbus-proxy` for host notifications or portals.
- **Keyring.** Port claude-cont unchanged in logic: `sandbox_keyring_password` (password in the host keyring through `secret-tool`, with a 0600 file fallback), the password file in `/run/cwrap`, `keyring-unlock.sh`, `cmd_keyring password|reset`, the prompter kept as a failure signal, and `--password-store=gnome-libsecret`.
- **claude:// and xdg-open.**
  - `init-home.sh` registers `x-scheme-handler/claude` to a sandbox `.desktop` that runs `desktop-launch.sh`, which forwards the URL to the running Desktop.
  - The `xdg-open` shim on PATH sends http(s) URLs to the chosen browser inside the same instance.

### Apps from the install dir (`cwrap admin fetch [app|all]`, usable by an admin on the share or by a laptop user)
- **claude-desktop:** read `downloads.claude.ai/claude-desktop/apt/.../Packages`, verify SHA256, then `dpkg-deb -x`, or `ar` plus `tar` as a fallback.
- **vscode:** the `update.code.visualstudio.com` API (version plus sha256), then extract the tarball.
  - Updates are disabled (`update.mode: none` in the sandbox settings, plus `--disable-updates`).
  - The extensions dir stays in the sandbox home.
- **firefox:** Mozilla tarball checked against SHA256SUMS. A `distribution/policies.json` with `DisableAppUpdate` is written at fetch time.
- **xpra:** the xpra.org `Packages` index for each codename (jammy, noble). Extract xpra plus its split packages. A wrapper sets `PATH`, `PYTHONPATH` and `LD_LIBRARY_PATH`.
- **Claude Code CLI:** per-user native self-updating install in the sandbox home (as now in agentfs and csbx `init-home.sh`). A shared pinned copy is a later option.
- **Electron sandbox:** use the `unshare -Ur true` probe, else `--no-sandbox`. A setuid `chrome-sandbox` isn't possible on the share.

### Profiles and configuration (decided 2026-11-26, replaces the earlier layering)
**A profile is a sandbox.** One profile has one home, one `/tmp`, one `/var`, at most one GUI instance, one keyring password entry and its own live binds. Profiles never share directories.

- **Selecting the profile**, first match wins: `--profile NAME`, the environment variable `CWRAP_PROFILE`, `[general] profile` in `cwrap.ini`, then `default`.
- **Profile files**: `~/.config/cwrap/profiles/NAME.ini`, for every profile including `default`. A missing file is fine for `default` (built-in values apply). For any other name it is an error, since that is probably a typo.
- **Layering** (later layers win; `cwrap config show` gives the origin of each value):
  1. built-in defaults;
  2. `<install>/group.ini`;
  3. `~/.config/cwrap/cwrap.ini`, shared by all profiles; left out when the profile sets `[profile] include_user_config = no`;
  4. `profiles/NAME.ini`;
  5. command line options.
- **Directories:**
  - The default base (`[sandbox] base`, where cwrap stores the sandboxes) is `~/cwrap`, or `/l/$USER/cwrap` when the home is on NFS.
  - Profile dir is `<base>/<NAME>/`, holding `home/`, `tmp/` and `var/` when var is not tmpfs. The default profile is in `~/cwrap/default/`.
  - `[sandbox] home`, `tmp` and `var` can be relative to the profile dir, absolute, or (for tmp and var) `tmpfs`.
- **Host runtime dir**: `$XDG_RUNTIME_DIR/cwrap/<NAME>/`. It holds the instance state (`instance.json`, `xpra.sock`, logs), the locks, `dirs.json` (the profile's home, tmp and var), Live binds are per profile, in `$XDG_RUNTIME_DIR/cwrap/.wrk/<NAME>/` (`/wrk`).
- **Running checks** (at every start: shell, run, claude and the GUI instance):
  - Every running sandbox of a profile holds a shared lock on `active.lock` and records its directories in `dirs.json`.
  - Starting a profile whose home, tmp or var equals, contains, or lies inside those of *another running* profile is refused. The error names that profile.
  - Several sandboxes of the *same* profile may run at once, e.g. a few shells. **At most one GUI instance per profile**: it is the systemd user service `cwrap-NAME.service`, which systemd keeps unique (see "systemd units").
- **`--config FILE`** is for debugging only. `--config-layer profile|user|all` (default `profile`) chooses what FILE replaces:
  - `profile`: FILE replaces `profiles/NAME.ini`;
  - `user`: FILE replaces both `cwrap.ini` and `profiles/NAME.ini`;
  - `all`: only built-in defaults and FILE are used.

  With `--config`, cwrap refuses to run if *any* sandbox of the same profile, or with the same directories, is running.
- **`[profile] ask_keyring_password = no|yes`** (default `no`). With `yes`, no password is generated or stored, neither in the host keyring nor in a file. gnome-keyring in the sandbox asks with its own dialog, first to set a password and then at each GUI start. This is meant for shared experiment-control computers.
- `[general] profile` is honoured only in `group.ini` and `cwrap.ini`.

### systemd units (decided 2026-11-27, replaces the hand-made supervisor locking)
All target machines run systemd; there is no fallback.
- **GUI instance** = transient service `cwrap-NAME.service`, started with `systemd-run --user --unit=… --slice=… --collect` and `Type=notify`, `NotifyAccess=main`, `KillMode=mixed`, `TimeoutStartSec=90`, `TimeoutStopSec=30`, stdout/stderr appended to `instance.log`. No unit files are installed: cwrap passes its own path, so share, laptop copy and self-update need nothing extra.
  - The supervisor sends `READY=1` when `instance-init.sh` reports ready, so `systemd-run` returns only when the instance is usable (or failed).
  - The caller's environment (DISPLAY, XAUTHORITY, LANG, XDG_CONFIG_HOME, ...) goes through a 0600 file of that start (`instance-env.PID.json`, deleted by the supervisor), never the user manager's environment: with `ssh -X`, the windows go to the ssh display. A supervisor without that file refuses to run.
  - Uniqueness: systemd refuses a second unit of the same name. A cwrap that loses a start race waits until the unit is active and joins it.
  - systemd's stop (`cwrap stop --force`, logout, `RuntimeMaxSec`): `KillMode=mixed` sends TERM to the supervisor only, which sends the apps SIGTERM and ends the sandbox; after `TimeoutStopSec` systemd kills the rest. `cwrap stop` without `--force` quits gracefully instead (see "Quitting and idle stop").
- **Slice per profile** `cwrap-NAME.slice` (inside `cwrap.slice`; `-` in NAME is escaped as `\x2d`, because a dash means nesting). The service, every app joined to it (`systemd-run --user --scope`) and every standalone shell/run/claude run in it, so resource limits cover the whole profile. `cwrap status` shows its memory and task use.
- **`[systemd]` profile section**, layered like every other section; an empty value unsets a lower layer's value:
  - resource-control keys (`MemoryMax`, `MemoryHigh`, `TasksMax`, `CPUQuota`, `IOWeight`, ...) are set on the slice with `systemctl --user set-property --runtime`. Leftover settings from an earlier start are reverted while nothing of the profile runs;
  - other keys (`RuntimeMaxSec`, `Nice`, `OOMScoreAdjust`, ...) become `-p KEY=VALUE` of the service; systemd itself rejects unknown keys;
  - keys cwrap relies on (`Type`, `ExecStart*`, `KillMode`, `NotifyAccess`, `Environment*`, `Standard*`, `Slice`, `Restart`, `TimeoutStartSec`, ...) are refused.
  - On Ubuntu 22.04 the user manager has only the `memory` and `pids` controllers delegated: `CPU*`/`IO*` limits have no effect unless the admin delegates them. `doctor` warns.

### Quitting and idle stop (decided 2026-11-27)
The xpra tray is what users see of a running instance, so its menu must not mislead.
- **xpra server tightening:** `XPRA_CLIENT_CAN_SHUTDOWN=0` greys out "Server > Shutdown Session" (it ended the sandbox but killed the apps without letting them save) and rejects `xpra stop`; `--start-new-commands=no` removes "Run Command"/"Start" (programs started by the xpra server would be outside the scopes, invisible to the idle check).
- **Disconnect** (tray menu, or the client's quit shortcut; the client exits with 0, a lost connection exits otherwise): the supervisor re-attaches at once, so the windows come back, and shows a host dialog (`lib/host/dialog.py`, host python3-gi GTK 3, else zenity) "Quit the cwrap sandbox NAME?" with **Keep running** (default; also the answer when the dialog is closed) and **Quit sandbox**.
- **Graceful quit** (dialog's Quit sandbox, or `cwrap stop`, which sends SIGUSR1 to the supervisor via `systemctl --user kill --kill-who=main`), run by the supervisor itself, so systemd's stop timeout does not apply:
  1. `lib/sandbox/windows.py close` (libX11 via ctypes, run inside through a join) sends WM_DELETE_WINDOW to every window in `_NET_CLIENT_LIST` that supports it, as a close button does: apps may ask whether to save. Windows without WM_DELETE_WINDOW are left for SIGTERM (xpra's own close would force-kill them).
  2. It waits until those windows are gone. After 15 s it asks "Apps of the sandbox NAME are still open" (the window titles) with **Wait** (30 s more), **Quit anyway**, **Cancel quit**. Cancel writes `cancelled` to `$run/quit-state`; `cwrap stop` reports it and exits 1.
  3. Then the remaining processes (tray apps, background jobs) get SIGTERM, after 5 s for apps to exit on their own, and the sandbox ends.
  `cwrap stop` waits without a time limit; Ctrl-C leaves the quit running and points to `cwrap stop --force`.
- **`cwrap stop --force`** (for when something is broken): `systemctl --user stop` (apps get SIGTERM, no questions); if that fails or the unit hangs, `systemctl --user kill --signal=SIGKILL` and `reset-failed`. An instance started by an older cwrap (no `graceful_quit` in `instance.json`; SIGUSR1 would kill its manager) is always stopped this way.
- **xpra's DPI notification:** after resizing the virtual screen to the client's size, xpra checks the DPI before Xvfb has updated the physical size and pops up a false "DPI Issue" notification (the DPI inside is right). The server runs through `lib/sandbox/xpra-server.py`, which drops only that notification; the check stays in `instance.log`.
- **Idle stop** (`[gui] idle_stop`, default `15m`, `never` to disable): the instance is idle when no scope of the profile's slice has processes. Every joined app or shell, and everything they start (also with `setsid`/`nohup`), stays in its scope: cgroup membership is inherited, `/sys/fs/cgroup` is read-only inside, and the host's systemd is unreachable from the sandbox. The instance's own processes (bus, keyring, xpra, D-Bus-activated helpers such as portals and ibus) are in the service, not in a scope. Standalone sessions of the profile also count as busy. Checked every 5 s.

### agentfs mapping
- agentfs is a profile, `~/.config/cwrap/profiles/agentfs.ini` (from `config/agentfs.ini.example`). Use it as `cwrap --profile agentfs …`, or set `CWRAP_PROFILE=agentfs`, or `[general] profile = agentfs` in `cwrap.ini`. It needs no directory shuffling:
```ini
[sandbox]
base = ~/agentfs
home = ~/agentfs/home  ; -> $HOME (Claude Code, .claude, .config/Code, .vscode reused)
tmp  = ~/agentfs/tmp   ; new; agrun's root/tmp left untouched
[links]
/rota                 = /m/phys/rota
[mounts]
/m/phys/rota          = ~/agentfs/rota rw
/m/phys/rota/programs = ro
/m/phys/rota/software = ro
/m/scicomp            = ro
/opt/matlab-R2022b    = ro
/opt/OpenCode         = ~/agentfs/root/opt/OpenCode ro
/var/lib/texmf        = ro
~/texmf               = ro
~/.fonts              = ro
```
- Migration notes:
  - `agentfs/home/.vscode/argv.json` sets `password-store: basic`. cwrap passes `--password-store` explicitly (configurable as `code.password_store`). Switching means VS Code asks for its logins once more.
  - agrun keeps working in parallel, but don't run the same Electron app from both at once.

### Commands
`desktop`, `code [PATH…]`, `browser [URL|--clipboard]`, `claude [ARGS]`, `shell`, `run CMD…`, `stop [PROFILE|--all]`, `status`, `doctor [--gpu]`, `init [--identity]`, `keyring password|reset`, `wrkbind [HOSTDIR [NAME] [--ro]]`, `wrkunbind NAME`, `config show`, `admin fetch|prune`, `self-update`, plus global `--profile NAME` and `--gpu`.

### Install and distribution (implemented 2026-11-27, phase 3)
- **Apps: `cwrap admin fetch [APP...|all] [--check]`** (claude-desktop, vscode, firefox, xpra) downloads into `<install>/apps/APP/VERSION.partial` with the SHA-256 checked, extracts (`dpkg-deb -x` or `tar`), renames, then switches `apps/APP/current`. Sources: the Claude Desktop apt index, VS Code's update API, Firefox **ESR** (decided 2026-11-27) from product-details plus `SHA256SUMS`, with `distribution/policies.json` (no updates, no telemetry), and xpra.org's apt index per codename (the newest version that has all six packages). `[admin] xpra_codenames` (group.ini) lists the Ubuntu releases to fetch xpra for. An `.admin.lock` keeps one fetch at a time; umask 022 keeps the share readable.
- **`cwrap admin prune [--keep N]`** (default 3, `[admin] keep`): keeps the current version and the newest others, plus versions this user's running instances use; removes `.partial` directories older than an hour. `cwrap admin [status]` lists the versions.
- **`install.sh`** (share or local copy): checks host packages (bubblewrap, xvfb, dbus, xauth, gnome-keyring, libsecret-tools, python3-gi, gir1.2-gtk-3.0, python3-gi-cairo, python3-cairo, python3-pil; recommended rsync, bindfs, xclip) and offers to install them via aptdcon/pkcon; checks that bwrap can make a user namespace (explains the 24.04 AppArmor restriction); links `cwrap` into `~/.local/bin` (or `~/bin`); runs `cwrap init` and `cwrap menu install`.
- **Laptops (decided 2026-11-27): rsync from a server that has the share mounted.** `install.sh --local [DEST] [--from SERVER:/path/claude-wrap]` copies the code (no `.git`, `apps/`, `spike/`) to `~/.local/opt/claude-wrap`, then only the current app versions (xpra only for the laptop's codename), and runs the copy's `install.sh`. Bootstrap without the share: `rsync SERVER:/path/claude-wrap/install.sh /tmp/ && bash /tmp/install.sh --local --from SERVER:/path/claude-wrap`.
- **`cwrap self-update [--from SRC]`** (local copies only; a git checkout is refused): rsyncs the code from the source recorded in `<install>/.cwrap-install.json`, re-executes the new cwrap, which copies the source's current app versions (new versions hard-linked against the previous one with `--link-dest`), switches `current` only when every copy is complete, and prunes to 2 versions (sparing running instances).
- **`cwrap menu [install|remove]`**: `~/.local/share/applications/cwrap-PROFILE-{claude,code,browser}.desktop` for installed apps, icons copied to `~/.local/share/icons/cwrap/`. Their `Exec` sets `CWRAP_GUI_ERRORS=1`, so errors of a menu launch show in a dialog (`lib/host/dialog.py --error`).
- **`doctor`** also checks Xvfb, dbus-daemon, xauth, the keyring tools, which xpra is used and that its Python modules load, the installed apps and browser, and shows the install (share or local copy with its source).

## Code reused from `claude-cont` (copy, then strip podman)
- **From `bin/csbx`:**
  - `Config`, `load_config`, `apply_cli_overrides`, `KNOWN_KEYS`, `split_argv`;
  - `LinuxHost` (mountinfo, `is_network_fs`, `x_display`, timezone, git identity, `apparmor_userns_restricted`);
  - `resolve_sandbox_root` (now `resolve_sandbox_base`);
  - `parse_volume_spec`, `parse_config_mount`, `check_mount`, `cwd_mount`, `is_system_dir`, and the constants;
  - `sandbox_keyring_password`, `move_sandbox_keyring_aside`, `cmd_keyring`;
  - `cmd_browser`, `read_host_clipboard`, `browser_url`;
  - `translate_code_args`, `code_path_args`, `split_goto`;
  - `gpu_args` (manual path only), `session_env`, and the `cmd_doctor` structure.
- **From `image/rootfs/usr/local/lib/csbx/`:** `xpra-helper.sh` (split into server and client), `keyring-unlock.sh`, `desktop-launch.sh`, `code-launch.sh`, `init-home.sh`, `profile.sh`, `bashrc-csbx.sh`.
- **From the rest of the repo:** the symlink and PATH section of `install.sh`, and the fake-host test pattern of `tests/test_launcher.py`.
- **Dropped:** everything podman, image, storage and subid related (§7 of the exploration).

## Spike findings (2026-11-26, this 22.04 host, bwrap 0.12 non-setuid)
- **Joining an instance works, but not with plain `nsenter -t PID -U…`.** That fails with EPERM on `ns/ipc`.
  - Cause: unprivileged bwrap creates an outer user namespace that owns the mnt/pid/ipc/uts namespaces, plus a nested inner user namespace for the payload.
  - Fix: get the outer namespace with the `NS_GET_PARENT` ioctl (0xb702) on `/proc/PID/ns/user`. Then run `nsenter --user=/proc/self/fd/N -t PID -m -p -i -u --preserve-credentials -r -w -- nsenter -t 1 -U --preserve-credentials -- CMD`.
  - Result: the same uid, CapEff 0, and the sandbox's PID 1 is visible.
  - Python 3.10 has no `os.setns`, so the launcher uses `fcntl.ioctl` plus nsenter.
- **bindfs into a running sandbox works.** `/run/user/$UID` is a shared mount. A bindfs mount and unmount under `$XDG_RUNTIME_DIR/…/wrkbind/x` on the host appear in, and disappear from, a running sandbox's `/wrk/x`, and writes go through.
- **Identity files work, with an inherent limit.**
  - Unprivileged bwrap maps only the user's own uid and gid. Every other user and group shows as `nobody`/`nogroup` in `ls -l` and `id`.
  - Access checks still use the real credentials: a file readable through group `adm` is still readable.
  - So the generated `passwd`/`group` matter for the user's own entry (name, home, shell; no "I have no name!", git and ssh are happy) and for avoiding sss timeouts. The `[identity] users/groups` lists would only become visible with a multi-id mapping, which needs subuids that AD hosts lack.
  - Decision (user, 2026-11-26): generate only system accounts, the user and the user's groups. The `[identity]` lists are dropped.
  - Why a user namespace exists at all: Ubuntu's bwrap is not setuid, so an unprivileged user needs a user namespace to create mount namespaces and bind mounts. This is the mechanism, not a security option.
  - The nested inner namespace does have a security effect: the payload holds no capabilities over its mounts, so it cannot unmount the `/etc` overlays or remount `/usr` read-write.
  - This host uses local accounts (no SSSD), so the SSSD case still needs a check on an AD machine.

- **Phase 0 GUI results (later the same day):**
  - extracted xpra 7.0 works from the install dir;
  - server in bwrap plus client on the host works;
  - Claude Desktop from the extracted `.deb` runs, with the Chromium sandbox active (no `--no-sandbox`);
  - no MIT-SHM issue.

  Design changes:
  - the instance must not use `--die-with-parent`;
  - Xvfb needs `-nolisten local` and `/tmp/.X11-unix`;
  - xpra config comes through `XDG_CONFIG_DIRS` and `XPRA_INSTALL_PREFIX`, not an `/etc/xpra` bind;
  - the host run dir is also mounted at its host path, for xpra mmap.

  Details are in `docs/HANDOVER.md`.

## Phases
0. **Spike** (de-risk first):
   - confirm bwrap with `--info-fd` and that an unprivileged `nsenter` can join the instance on this 22.04 host;
   - run an xpra server inside bwrap with a host client over a unix socket;
   - start Claude Desktop from an extracted `.deb`;
   - check that a host bindfs mount under `$XDG_RUNTIME_DIR/cwrap/wrkbind` propagates into a running sandbox;
   - check that generated passwd/group/nsswitch files work on an SSSD host (`id`, `ls -l` on a group share, git);
   - test the Chromium sandbox probe;
   - repeat on one 24.04 machine (AppArmor).
1. **Core:** repo skeleton, config, bwrap argv builder, mounts, `[links]`, identity file generation, env, `--gpu`, `wrkbind`/`wrkunbind`, and standalone `shell`/`run`/`claude`. Your agentfs profile replaces agrun.
2. **Instance and GUI:** `instance-init.sh`, D-Bus, keyring, the xpra server and client, then `desktop`, `code`, `browser`, `stop`, `status`, and the claude:// and xdg-open plumbing.
3. **Apps and install:** `admin fetch/prune`, `install.sh` (share and `--local`), desktop entries, `doctor`, `self-update`.
4. **Docs and tests:** README, ADMIN and SECURITY docs (including the host-network X gap), unit tests and `verify-host.sh`.
5. **Later:** `isolated` network (slirp4netns, then pasta), an `xdg-dbus-proxy` notification option, a TIOCSTI seccomp filter, and a shared Claude Code copy.

## Verification
- **Unit tests:** `python3 -m unittest tests/test_cwrap.py`, including an argv-order check (no mount is hidden by a later tmpfs or bind on a parent path), with snapshot tests of the bwrap and nsenter argv for each command and profile, config layering, and mount safety.
- **E2E `tests/verify-host.sh`, on this machine:**
  - first: `getent hosts claude.ai` and an HTTPS request work inside (DNS via the resolv.conf target dir, bound *after* `--tmpfs /run`);
  - inside: the host `~/.ssh` and other secrets are absent;
  - `/tmp` is empty on a fresh instance and `/run` is a tmpfs;
  - `busctl --user list` shows only sandbox names;
  - `secret-tool store/lookup` works with no prompt;
  - `env` shows no leaked host variables;
  - `id`, `whoami` and `getent passwd $USER` resolve from the generated files, and `/etc/nsswitch.conf` has no `sss`;
  - `cwrap wrkbind ~/Documents/x` shows up as `/wrk/x` in an already running shell, and `wrkunbind` removes it;
  - `/rota` resolves through `[links]`;
  - `cwrap --gpu run nvidia-smi` works on a GPU machine;
  - `xpra info` on the socket works, and a test xterm appears with the magenta border;
  - `cwrap desktop` starts Desktop;
  - `cwrap browser https://claude.ai` opens Firefox in the same instance;
  - `xdg-open claude://…` reaches Desktop;
  - `cwrap code .` opens the cwd;
  - `cwrap claude --version`;
  - the agentfs profile sees the existing `~/.claude` and VS Code extensions.
- **Manual:** a full Claude sign-in through the sandbox browser.
- **Other machines:** one 24.04 desktop (AppArmor, host Firefox deb or snap fallback), one machine running from the share, and one laptop using `install.sh --local` while offline from the share.
