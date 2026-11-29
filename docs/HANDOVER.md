# claude-wrap — handover (2026-11-26)

> **Historical (bwrap era, 2026-11).** This note describes the original bwrap design and its
> development. The default runtime is now podman: the current design is in
> [SECURITY.md](SECURITY.md) and [ADMIN.md](ADMIN.md), and the podman feasibility tests are in
> [tests/podman-spike/README.md](../tests/podman-spike/README.md). Kept for the reasoning behind
> the parts both runtimes share.

Start here when continuing in a new session. The full design is in `docs/PLAN.md`. This note covers context that is not in the plan.

## Status
- Phase 0 is done on this host (Ubuntu 22.04). The 24.04 and AD/SSSD checks are still open.
- **Phase 1 (core launcher) is done**, in `bin/cwrap`: one stdlib-only Python file of about 1.2k lines.
  - Commands: `shell [-c]`, `run`, `claude`, `wrkbind`/`wrkunbind`, `init [--identity]`, `doctor`, `config show|path`.
  - Global options: `--profile`, `--gpu`/`--no-gpu`, `--net host|none`, `--ro`/`--rw`/`-v`, `--no-cwd`, `--cwd-ro`, `--env`, `--config`, `--force`, `--dry-run`.
  - Mounts are emitted parent-before-child: `order_ops` sorts by depth after resolving `[links]`, and `hidden_ops` is the invariant the tests check.
  - Identity files (`passwd`, `group`, and `nsswitch.conf` without sss/winbind/ldap; `hosts` only if `[sandbox] hostname` is set) live in `<base>/.cwrap/etc`. They are regenerated when the inputs change or after 7 days.
  - `/tmp` is persistent. On start, stale entries are removed only when no other sandbox of the profile holds `active.lock`, a shared flock inherited by bwrap.
  - In-sandbox scripts are in `lib/sandbox/`: `entry.sh`, `profile.sh`, `init-home.sh`, `bashrc-cwrap.sh`.
  - Config examples: `config/{cwrap,group,agentfs}.ini.example`. The `[mounts]` format is `DST = [SRC] ro|rw|off`.
- **Tested on this host**:
  - in a throwaway root: DNS, identity, `/rota` link, cwd rules, `wrkbind` (read-only enforced, cwd mapped, `~/.ssh` refused), `doctor` and `--gpu` (Quadro P2000 visible);
  - with the agentfs layout (`config/agentfs.ini.example` plus `--env CWRAP_SKIP_INIT=1`, so `~/agentfs/home` was not modified): existing `~/.claude`, VS Code extensions and Claude Code 2.1.316 are visible, and the read-only mounts are read-only.
  - Unit tests: `python3 -m unittest discover -s tests` (30 tests, all pass).
- The user tried an interactive `cwrap shell` with the agentfs config, and it works. Phase 0 and 1 were committed as `435daf6`.
- **Phase 2 (GUI instance) works on this host, but is not committed yet.**
  - New commands: `desktop`, `code`, `browser [URL|--clipboard]`, `stop [--all]`, `status`, `keyring [status|password|reset]`, and the global `--gui` for shell/run/claude. The hidden `_instance` is the supervisor.
  - **Instance:** `ensure_instance` spawns `cwrap <global args> _instance` detached. That supervisor:
    - holds the profile lock;
    - runs bwrap with `--info-fd` and `--die-with-parent` (the supervisor is the parent and stays);
    - writes `instance.json` (pid, supervisor, mounts, gpu, …) to `$XDG_RUNTIME_DIR/cwrap/<profile>/`;
    - waits for `ready`, then runs the host xpra client in a re-attach loop.
    `cwrap stop` sends TERM to the supervisor, which TERMs every process in the instance's PID namespace, waits up to 8 s, then KILLs pid 1.
  - **Inside** (`lib/sandbox/instance-init.sh`):
    - removes stale Electron/Firefox locks;
    - starts one `dbus-daemon` on `unix:path=/run/user/$UID/bus`;
    - runs `keyring-unlock.sh` (the password file is deleted after use);
    - writes the `claude://` and http(s) handler desktop files (including one named `com.anthropic.Claude.desktop`, because Desktop registers that name and the host may have its own install);
    - creates an X cookie in `/run/user/$UID/Xauthority`, so the display refuses clients without it;
    - starts the xpra server with `-nolisten local` and `--mmap` via the instance's shared run dir (`PROFILE/shared`, also mounted at its host path).
  - **Join** (`join_argv`): `nsenter --user=<outer userns fd> -t PID -m -p -i -u [-n] --preserve-credentials -r -- nsenter -t 1 -U --preserve-credentials -- env -i … entry.sh`.
    - Don't use `--wd`: util-linux 2.37 opens that path before entering the mount namespace. `entry.sh` changes to `CWRAP_START_DIR` instead.
  - **Paths a running instance can't see** (`cwrap code PATH`, `--gui` from another cwd) are bound live into `/wrk/NAME` automatically (`make_visible`, which uses wrkbind).
  - **In-sandbox launchers:** `desktop-launch.sh`, `code-launch.sh`, `browser-launch.sh`, and `bin/xdg-open`, a shim that sends `claude://` to Desktop and http(s) to the sandbox browser. `profile.sh` puts `lib/bin` first in PATH and sets `BROWSER`.
  - **Config:**
    - `[gui] xpra=auto xpra_min=5 display=100 clipboard=both border=magenta,2 client_args server_args`. **The clipboard default `both` differs from csbx (`off`); confirm with the user.**
    - `[desktop] no_sandbox=auto keyring=auto|file|off`, `[code] password_store`, `[browser] order = host bundled`.
  - **Apps fetched by hand for testing** (admin fetch is phase 3): VS Code 1.148.0 (`apps/vscode/`, from update.code.visualstudio.com, sha256 checked) and Firefox 161.0 (`apps/firefox/`, Mozilla SHA256SUMS checked, plus `distribution/policies.json` with DisableAppUpdate).
  - **Tested live** with a throwaway config:
    - Desktop starts in about 3 s with the keyring unlocked and no D-Bus timeout;
    - VS Code opens the cwd, and a path the instance couldn't see becomes `/wrk/proj2`;
    - Firefox shows the claude.ai sign-in page;
    - `xdg-open claude://…` reaches the running Desktop, whose single instance forwards it;
    - `--gui run` sees the same bus, display and keyring;
    - stop and status work.
  - Unit tests: 40, all pass.
  - **Not done:**
    - a full Claude sign-in through the sandbox browser (needs the user);
    - committing phase 2;
    - trying it with the agentfs config.
- **Incident (2026-11-26):** a `python3 - <<'EOF'` edit whose body contained a bare `EOF` line ended early, and zsh ran the rest *on the host*. It deleted and rewrote `~/.Xauthority` with a wrong cookie. The user restored it from the old csbx copy (`~/csbx/run/gui-host/host.xauth`). **Lesson: edit files with the editor tool, never with shell heredocs that contain shell code.** `instance-init.sh` now refuses an `XAUTHORITY` outside `/run/user`.
- **Second incident, the same day:** while reproducing a stop/start race with a throwaway `--config`, I left two GUI supervisors running. My test config and the user's agentfs config were both profile `default`, so they shared `$XDG_RUNTIME_DIR/cwrap/default/xpra.sock`. The orphaned clients kept kicking each other off, which made the tray icons flash. The user also asked for no further changes without agreement on the model; I had acted on a guess about a missing `$DISPLAY` that was in fact a wrong terminal. That resulted in:
  - **The profile model** (spec in `docs/PLAN.md`, "Profiles and configuration"): one profile is one sandbox.
    - Every profile, `default` included, has `profiles/NAME.ini`. `cwrap.ini` is shared by all profiles, and a profile can opt out with `[profile] include_user_config = no`.
    - The profile is selected by `--profile`, then `$CWRAP_PROFILE`, then `[general] profile` in cwrap.ini or group.ini, then `default`.
    - Directories are `<base>/<NAME>/{home,tmp}`. The run dir and **wrkbind** are `$XDG_RUNTIME_DIR/cwrap/<NAME>/`.
    - Collisions with other running profiles are refused (`check_running`, `dirs.json`, `active.lock`). One GUI instance per profile: since 2026-11-27 systemd enforces it (see below).
    - `--config FILE` together with `--config-layer profile|user|all` is a debugging option, refused while the same profile or the same directories run.
    - New option `[profile] ask_keyring_password` (default no), which starts gnome-keyring without a password so gcr-prompter asks.
  - **Race fixes:**
    - `cwrap stop` waits for the supervisor's cleanup;
    - the supervisor cleans up only if `instance.json` is still its own;
    - a stale `xpra.sock` is removed before each start.
  - **systemd move (2026-11-27, user's proposal):** the GUI instance is the transient user service `cwrap-NAME.service`, in the slice `cwrap-NAME.slice`, together with joined apps and standalone sessions (scopes). `instance.lock`, the supervisor-PID checks and the kill/wait logic are gone. A `[systemd]` profile section sets limits (slice) and service settings (option A of the discussion: `-p KEY=VALUE`, reserved keys refused). Spec: `docs/PLAN.md`, "systemd units". Live-tested with throwaway profiles t1/t2: start ~13 s with a fresh home, `MemoryMax`/`TasksMax`/`RuntimeMaxSec` applied, two simultaneous starts join one instance, collision refused, Firefox counted in the slice, stop 0.5 s with no leftovers.
  - **Quitting and idle stop (2026-11-27, user's proposals):** Disconnect in the xpra tray re-attaches at once and asks "Quit the cwrap sandbox NAME?"; quitting closes windows politely (apps may ask to save), asks Wait/Quit anyway/Cancel when windows stay open, then ends the rest. `cwrap stop` uses the same path (`--force` for systemd's stop, then SIGKILL). Shutdown Session and Run Command are disabled in the xpra server. Idle stop after `[gui] idle_stop` (15m) without processes in the slice's scopes. Spec: `docs/PLAN.md`, "Quitting and idle stop". Live-tested on a private Xvfb (`:57`) with xdotool: Shutdown rejected by the server; the quit shortcut (same exit code 0 as the menu item) shows the dialog with immediate re-attach; Keep running; `cwrap stop` closed an xterm politely, a window refusing to close led to the still-open dialog after 16 s; Cancel made `cwrap stop` exit 1; Disconnect > Quit sandbox > Quit anyway ended the service with no leftovers and no SIGKILL; a `nohup sleep 30` kept the instance alive, which ended 40 s after the job (idle_stop 40s in t1.ini). Not tested: the tray menu item itself (no system tray on Xvfb) and zenity fallback; Claude Desktop's and VS Code's reaction to a window close (Desktop may hide in its tray: then SIGTERM ends it).
  - **No DISPLAY lookup:** a missing `$DISPLAY` is an error when an instance has to start (decided 2026-11-27: no guessing via loginctl or X sockets, to avoid surprises such as windows opening on the office screen from an ssh login). Joining a running instance needs no host display.
  - **DPI warning:** `Xvfb -dpi 96` was not enough: at the first client connection xpra resizes the screen and checks the DPI too early (false "DPI set to 49 x 34"; xdpyinfo inside shows the right DPI). Fixed 2026-11-27 with `lib/sandbox/xpra-server.py`, which drops only the desktop notification. Verified on a private Xvfb and a private session bus with dbus-monitor: stock xpra sent one Notify "DPI Issue", the wrapper none.
  - **`--dry-run`** now covers `stop`, `wrkbind`, `wrkunbind`, `keyring reset` and `init` (2026-11-27, after I stopped the user's agentfs instance with `--dry-run stop`, which `stop` ignored).
  - **Live test** with `XDG_CONFIG_HOME` in the scratchpad: profile `t1` runs; a second supervisor exits with 3; profile `t2` with t1's home is refused; `--config` is refused while t1 runs; stop leaves no processes.
  - **Not tested live:** `ask_keyring_password = yes`, which would pop up dialogs on the user's screen.
  - **Test leftovers in the user's host keyring:** entries "cwrap sandbox keyring" for profiles `default` and `t1`, created by my tests.
- Command name is `cwrap` (provisional). Project dir: `~/agentfs/home/wrk/claude-wrap`, a git repo with `apps/` ignored.

## Sources examined
- **`~/agentfs/home/wrk/claude-cont`**: the old podman-based `csbx` (Python, `bin/csbx`, about 2.9k lines). The code to reuse is listed in the PLAN section "Code reused from claude-cont". The most valuable parts:
  - the keyring logic: `sandbox_keyring_password`, `image/rootfs/usr/local/lib/csbx/keyring-unlock.sh`;
  - the xpra flags in `xpra-helper.sh`;
  - `Config` layering;
  - the mount safety checks;
  - `cmd_browser`;
  - the VS Code argument translation;
  - `init-home.sh`.

  Its `docs/HANDOVER.md` and `docs/SECURITY.md` hold lessons learned: the MIT-SHM BadAccess crash, the Chromium `--no-sandbox` probe, and the keyring prompt problems.
- **`~/bin/agrun`**: the user's 29-line bwrap wrapper.
  - Sandbox root is `~/agentfs/root` (persistent), with home `~/agentfs/home`.
  - It binds rota, scicomp, matlab-R2022b and texmf.
  - Related tools: `~/bin/agfs-binddoc`, `agfs-bindrota` (bindfs into agentfs), and `agrun2` (MATLAB R2024b with slirp4netns, in `agentfs/home/wrk/matlab-startup`).
- **github.com/techtoboggan/claude-desktop-hardened-linux**: two ideas are reused.
  - Claude Desktop from the official apt `.deb`: read version and SHA256 from the `Packages` index at `downloads.claude.ai/claude-desktop/apt/stable/...`, then `dpkg-deb -x`.
  - Bind the directory that `/etc/resolv.conf` points into.

  Its isolation is weak, so it is not a model for that part.

## User decisions so far
- bwrap on the host's `/usr` and `/etc`, with no OS image.
- Separate home, `/tmp` and `/run`. xpra for GUI. A private D-Bus. A gnome-keyring unlocked automatically, with its password held in the host keyring.
- Install from the network share (`/m/phys/rota/programs/...`, CIFS, no symlinks) or from a local copy on a laptop. Apps run straight from the install dir.
- **Network:** `host` by default (isolated won't work for main use), plus `none`. slirp4netns comes later, not in round one.
- **Browser:** the host's Firefox (on local disk) runs inside the sandbox first. The bundled Firefox tarball is the fallback. This machine is the odd one out: its Firefox is a flatpak.
- **xpra:** distro 3.1 is too old. Use xpra.org builds, from the host package or extracted `.deb`s in the install dir.
- **`/tmp`:** persistent on disk is the user's deliberate choice and is kept, with only stale locks and sockets cleaned. `/run/user` becomes a tmpfs.
- **`/etc` on AD/SSSD hosts:** don't pass the sssd socket. Generate `passwd`, `group` and `nsswitch.conf` (files only), containing system accounts, the user and the user's groups. The extra user/group lists were dropped, for the reason below.
- **Config features:**
  - `[links]` for top-level symlinks such as `/rota`;
  - a `--gpu` run mode;
  - `cwrap wrkbind HOSTDIR [NAME] [--ro]` and `cwrap wrkunbind NAME`, which bindfs into `$XDG_RUNTIME_DIR/cwrap/wrkbind`, shown in the sandbox as `/wrk`;
  - `~/agentfs` reused via config (`config/agentfs.ini.example` in the PLAN).

## Spike results (this host: Ubuntu 22.04, kernel 6.8, bwrap 0.12 not setuid, local accounts)
1. **Joining a running instance**
   - Plain `nsenter -t PID -U -m -p -i -u` fails with EPERM on `ns/ipc`. Unprivileged bwrap creates an outer user namespace, which owns mnt/pid/ipc/uts, plus a nested inner user namespace.
   - A working join is in `spike/join.py`:
     - get the outer namespace with `ioctl(NS_GET_PARENT=0xb702)`;
     - run `nsenter --user=/proc/self/fd/N -t PID -m -p -i -u --preserve-credentials -r -w -- nsenter -t 1 -U --preserve-credentials -- CMD`;
     - the result has the same uid and CapEff 0.
   - Start the instance with `bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --info-fd 3 ...`. `child-pid` is in the info JSON.
   - Python here is 3.10, which has no `os.setns`.
2. **Live bindfs into a running sandbox**
   - `/run/user/$UID` is a shared mount.
   - A host `bindfs --no-allow-other SRC $XDG_RUNTIME_DIR/.../wrkbind/x` appears in a running sandbox's `/wrk/x`, writes go through, and `fusermount -u` removes it.
3. **Identity**
   - Generated files bound over `/etc/passwd`, `/etc/group` and `/etc/nsswitch.conf` work: `id`, `whoami` and `getent` are correct for the user.
   - Inside the user namespace, only the user's own uid and gid are mapped. All other owners show as `nobody`/`nogroup`, but access checks still use the real supplementary groups (`/var/log/syslog` via group `adm` was readable).
   - Why a user namespace at all: non-setuid bwrap needs one to make mounts. It is the mechanism, not a security choice.
   - The inner namespace does have a security effect: the payload has no caps over its mounts and cannot unmount the overlays.
   - The SSSD case is **not yet tested**: this host has no SSSD. Test it on an AD machine.
4. **Known gap with host network:** the host X server is reachable through the abstract socket `@/tmp/.X11-unix/X0`, and `xhost` shows `SI:localuser:ve`. So the sandbox can reach the real display without a cookie. `doctor` must warn about this.

5. **xpra 7.0 from xpra.org, extracted (no root)**
   - Packages for jammy: `xpra-common`, `-server`, `-client`, `-client-gtk3`, `-x11` and `-codecs`, version `7.0-r0-1`. They are listed in `https://xpra.org/dists/jammy/main/binary-amd64/Packages` and checked by SHA256.
   - Extracted with `dpkg-deb -x` into `apps/xpra/jammy/7.0-r0-1/` (26 MB). `apps/xpra/jammy/current` holds the version.
   - It runs on host python3.10 with these settings:
     - `PYTHONPATH=$X/usr/lib/python3/dist-packages`;
     - `XDG_CONFIG_DIRS=/etc/xdg:$X/etc`, which finds `$X/etc/xpra`;
     - `XPRA_INSTALL_PREFIX=$X/usr`.
   - `/etc/xpra` cannot be bound: bwrap can't create a mountpoint inside the read-only `/etc`.
   - Host deps all present except `libturbojpeg` and `libyuv0`. Those only disable the jpeg encoder and libyuv csc, which is harmless; `doctor` can list them as optional.
   - The xpra.org packages pin `python3 (>= 3.10, << 3.11)`, so one extracted tree is needed per distro codename.
6. **xpra server inside bwrap, client on the host: works.**
   - The scripts are `spike/instance.sh`, `spike/server.sh` and `spike/client.sh`.
   - The server listens on `/run/cwrap/xpra.sock`, which is the host's `$XDG_RUNTIME_DIR/cwrap-spike/xpra.sock`.
   - The client is `xpra attach socket://...` with border, title, clipboard and `--opengl=no`. The windows "xterm [cwrap]" and "Claude [cwrap]" appeared on the host display.
   - Xvfb needs `/tmp/.X11-unix` to exist (`--dir` plus `--chmod 1777`). Pass `-nolisten local` in `--xvfb=`; otherwise, with host network, its abstract socket would show up in the host network namespace and collide between profiles. Checked: only path sockets remain.
   - **Do not use `--die-with-parent` for the instance.** It kills the instance when the launching shell exits. Use a supervisor/holder design instead.
   - The xpra mmap fails: the client creates the file in the host `/run/user/$UID/xpra`, which the server can't see. **Fix in phase 2:** mount the host run dir at the *same path* inside the sandbox (`$XDG_RUNTIME_DIR/cwrap/<profile>`, in addition to `/run/cwrap`) and start the client with `--mmap=<that dir>/xpra.mmap`.
   - No MIT-SHM `BadAccess`: Xvfb and the apps share the IPC namespace.
7. **Claude Desktop 6.28899.6 from the official `.deb`, extracted: works.**
   - Source: `https://downloads.claude.ai/claude-desktop/apt/stable/dists/stable/main/binary-amd64/Packages`, SHA256 checked. It is 192 MB as a `.deb` and 655 MB extracted, in `apps/claude-desktop/6.28899.6/`.
   - Started as `dbus-run-session -- .../usr/lib/claude-desktop/claude-desktop` inside the instance with `DISPLAY=:100`. All of its library dependencies are on the host.
   - **The Chromium sandbox works without `--no-sandbox`.** `unshare -Ur true` works inside the sandbox on 22.04, and the renderers run in their own nested user namespace with `Seccomp: 2`. Keep the probe for 24.04, where AppArmor may block it.
   - Harmless log noise:
     - no system bus (`/run/dbus/system_bus_socket`);
     - the xdg-document-portal fuse mount fails, because there is no `/dev/fuse`;
     - no PipeWire and no RealtimeKit.
   - Without the planned private bus, the dbus autolaunch started gnome-keyring and ibus. Phase 2 must start its own dbus-daemon first and export `DBUS_SESSION_BUS_ADDRESS` to everything.
   - Not tested yet: sign-in and the `claude://` callback, and the keyring unlock.

8. **DNS bug found by the user, then fixed.**
   - `--ro-bind <resolv dir>` was placed *before* `--tmpfs /run`, so the tmpfs hid `/run/systemd/resolve`. `/etc/resolv.conf` then dangled and Desktop showed "Couldn't connect to Claude".
   - Fixed in `spike/instance.sh`. Afterwards `getent hosts claude.ai` and the HTTPS connection work inside.
   - **Rule for the argv builder:** emit binds in path order, parents before children (sort by depth). Any tmpfs or dir must come before binds below it.
   - Unit test: no bind target lies under a tmpfs or bind that comes later in argv.
   - E2E and `doctor`: `getent hosts claude.ai` inside the sandbox, run first, before any app test.
9. **Stopping an instance:** bwrap's PID 1 inside the sandbox ignores SIGTERM. SIGKILL on the `child-pid` tears down the whole PID namespace (`spike/stop.sh`). Never use `pkill -f` with a pattern that also appears in your own command line.

10. **The ~25 s blank window at Desktop start is D-Bus, not DNS.**
    - Lookups inside take 6–9 ms. The log showed `StartServiceByName for org.freedesktop.secrets: Timeout was reached`: Desktop asked for the Secret Service, D-Bus *activation* of gnome-keyring hung, and the default 25 s timeout applied.
    - Fix, verified: `spike/desktop.sh` runs `dbus-run-session`, then `spike/keyring-unlock.sh` (ported from claude-cont, password file `/run/cwrap/keyring-password`, 0600), then Desktop. The window appears 1.5 s after launch, and the `login` collection reports `Locked: false`. The user confirmed the sign-in screen now appears quickly.
    - **Phase 2 rules that follow:**
      - `instance-init.sh` starts exactly one `dbus-daemon --session --address=unix:path=/run/user/$UID/bus` **before** xpra and the keyring, and exports `DBUS_SESSION_BUS_ADDRESS` to everything. Without that, xpra's children autolaunch extra buses and keyrings: three stray buses were seen.
      - Never let a bus listen on an abstract socket. The `dbus-launch`/`dbus-run-session` defaults used `unix:abstract=/tmp/dbus-…`, which is visible in the host network namespace when the network is shared.
      - `doctor` and the E2E test check that nothing on the private bus is left in an "Activating" state for long, and time Desktop's startup.
    - Minor: `--hostname cwrap` doesn't resolve (it is not in the host's `/etc/hosts`). Either keep the host hostname or add an `/etc/hosts` overlay. Decide in phase 1.

## Spike state left on disk
- `apps/` (git-ignored): `.dl/` downloads, `xpra/jammy/…` and `claude-desktop/6.28899.6`.
- Spike home is `~/.cache/cwrap-spike`. Host run dir is `$XDG_RUNTIME_DIR/cwrap-spike`; it holds `info.json` (instance PID) and the logs.
- To stop the spike, run `spike/stop.sh`.
- The old podman csbx GUI container is also running on this host, with its own xpra `:100` in its own netns. It does not conflict.

## Next steps
1. Remaining phase 0 checks on other machines: one Ubuntu 24.04 machine (AppArmor userns restriction, Chromium sandbox probe, noble xpra `.deb`s) and one AD/SSSD machine (identity files).
2. Finish phase 2. The user is testing the agentfs profile (`~/.config/cwrap/profiles/agentfs.ini`). Then commit. The Claude sign-in will be tested by the user on a new machine, at deployment.
3. Phase 3 is implemented (2026-11-27; spec in `docs/PLAN.md`, "Install and distribution"): `admin fetch|prune|status`, `install.sh` (share and `--local`), `self-update` (rsync from a server with the share mounted, the user's decision), `menu install|remove`, error dialogs for menu launches, doctor checks for the GUI pieces. Live-tested here: `admin fetch --check` against all four sources; a real fetch of Firefox ESR 153.8.0esr (now current; 161.0 kept until a prune); `install.sh --local` into a test directory with a throwaway HOME and profile (7.5 s, only current versions copied, init and menu done); `self-update` from a second source with a new Firefox version (hard links, current switched, 2 versions kept). Still to test: `install.sh` on a fresh machine with missing packages (aptdcon/pkcon), the rsync path over ssh from a real server, the menu entries in a real desktop session, and xpra for noble on a 24.04 machine.
   - **First deployment test (2026-11-27, user):** share `/m/phys/rota/software/cwrap` (git clone), installed on an IT-managed 22.04 machine with NFS home; CLI and GUI apps start. Fixed after the user's report:
     - the GUI instance took the directory of the command that started it (the supervisor's `--working-directory` and the instance's cwd mount), so apps could end up in e.g. `~/.config/cwrap`. The instance now always starts in the sandbox home; apps get their directory per launch (`join_argv` start_dir, `make_visible`);
     - `[copy_from_host] items/overwrite` and `cwrap sync-config` ported from csbx (default `.config/mc`; credential paths refused, `COPY_REFUSED`);
     - the `[cwrap]` prompt: was bash-only and set once (`CWRAP_PS1_DONE`), so a zsh login shell or later startup files lost it, and no window title was set. Now `lib/sandbox/prompt.bash|zsh` (PROMPT_COMMAND / precmd hook, re-adds the tag before each prompt, sets the title), sourced by small `~/.bashrc.d/50-cwrap.sh` and `~/.zshrc.d/50-cwrap.zsh`; init-home re-adds the rc hooks at every start (INIT_VERSION 2 replaces the old snippet, kept as `.old`);
     - `install.sh --cwrap-base DIR --default-home DIR --clipboard MODE`, through the new `cwrap config set SECTION.KEY VALUE` (keeps comments; with `--profile` into the profile file);
     - `admin fetch`/`admin status` say which releases get xpra and where `[admin] xpra_codenames` came from. The user saw only jammy fetched although group.ini lists `jammy noble`; not reproduced here (`--check` lists noble), cause still open.
   - **Renamed 2026-11-28 (user's request):** the sandbox storage is `[sandbox] base` (was `root`, confusing with the sandbox's `/`), `install.sh --cwrap-base`. No compatibility for the old name (the user's agentfs.ini was the only user; renamed by the user).
   - **Live binds revised (2026-11-27, user's report and discussion):** the GUI path of a directory was `/wrk/<basename>` (order-dependent `-2` names, message only the first time, binds kept after stop). Now: `/wrk/<full path>`, plus a bind at the real path inside the GUI instance's mount namespace (`lib/host/nsbind.py`); released when the instance ends; mapping message every time. Also fixed a symlink-redirect risk: the `/wrk` host dir was writable inside (as `/wrk` and `/run/cwrap/wrkbind`); it moved to `$XDG_RUNTIME_DIR/cwrap/.wrk/PROFILE` and is read-only inside. Spec: `docs/PLAN.md`, "Live binds". Live-tested with t1: in place under the home, symlink trap refused (fallback to `/wrk/...`), `/wrk` read-only, `wrkunbind` removes the in-place bind, stop releases all. Spike only (not through cwrap): in place on the tmpfs root and over an existing directory in a read-only mount. Instances started by an older cwrap still have the old `/wrk`: restart them.
   - Known small leftover: the empty mount point directories that the in-place bind creates in the sandbox home stay there.
4. Phase 4 done 2026-11-28: `README.md` (users, in the repository root), `docs/ADMIN.md`, `docs/SECURITY.md`, `docs/build-pdf.sh` (pandoc + xelatex, DejaVu fonts, into `docs/pdf/`, git-ignored), `tests/verify-host.sh` (throwaway profile `verify` with a fake HOME under `~/.cache`, keyring in a file; `--gui` for the GUI checks). verify-host passed here: 19 checks, and 26 with `--gui` (private Xvfb and dbus-run-session).
   - **Fixed (2026-11-28): host-side writes into sandbox-writable places.** Found while writing SECURITY.md:
     - **Run dir.** The host wrote fixed names into the run dir, which the sandbox could write as `/run/cwrap` (and at its host path for the mmap): `launch.log`, `instance.json.new`, `dirs.json.new`, `quit-state`, systemd `append:` logs, `keyring-password`, and xpra's `xpra.mmap`. xpra 7's client opens an existing mmap path without O_NOFOLLOW and writes into it. Now `$XDG_RUNTIME_DIR/cwrap/PROFILE` is host-only. `PROFILE/shared/` is bound only in the GUI instance, at `/run/cwrap` and at its host path. It is emptied before each instance start (`reset_shared_dir`). The keyring password is written with O_EXCL|O_NOFOLLOW. The client gets `--mmap=<shared dir>`, so xpra uses mkstemp. Standalone sandboxes get an empty `/run/cwrap` dir. State files are opened through `open_state` / `write_state` (O_NOFOLLOW).
     - **Sandbox home.** `copy_from_host` used copytree/copy2 into the sandbox home, which follow planted links. An absolute link to `/home/USER/...` points at the real home on the host. Now `open_dir_nofollow` + `copy_into` (dir fds, O_NOFOLLOW, O_EXCL). `move_sandbox_keyring_aside` renames via the dir fd.
     - **`/tmp` cleanup.** `clean_tmp` globbed `.X11-unix/*` through a possible link to the host's `/tmp/.X11-unix`. Now it skips victims whose parent is a link.
     - **Tests.** `PlantedLinkTest`; `verify-host.sh` checks that `/run/cwrap` holds no host state, standalone and in the instance (29 checks with `--gui`).

Host tools present: bwrap 0.12, Xvfb, gnome-keyring-daemon, dbus-daemon, xdg-dbus-proxy, slirp4netns, secret-tool, nsenter (util-linux 2.37), xauth, bindfs, fusermount. Missing: xpra, pasta, and a host Firefox (it is a flatpak here).
   - **Ubuntu 24.04 (2026-11-28, tested on wrk4, 24.04.4, kernel 6.8).** `apparmor_restrict_unprivileged_userns=1` means plain bwrap fails. Flatpak works because `/etc/apparmor.d/flatpak` (unconfined + `userns`) is inherited by the bwrap it runs.
     - **Ubuntu's `bwrap-userns-restrict`** (package `apparmor-profiles`) was tried and **rejected**: it takes over Flatpak's bwrap, and O_TMPFILE+linkat saves fail in Flatpak (LP #2072811 reproduced). It also denies capabilities to the sandbox's children, so there are no nested userns and no Chromium sandbox.
     - **New: `config/apparmor/cwrap`.** Unconfined + `userns`, attached to the cwrap script paths (share and `~/.local/opt/claude-wrap`). Everything started from cwrap inherits it.
     - **Supporting changes.**
       - cwrap now runs itself as the script, not as `python3 SCRIPT` (systemd-run `_instance`, the self-update re-exec; `self_command`).
       - `install.sh` checks userns through the hidden `cwrap _userns`.
       - `doctor` shows the profile, or the install commands and the path to match. It also warns when curl is missing (Claude Code install).
     - **Results on wrk4 with the profile.** verify-host `--gui`: 29 OK. Claude Desktop starts without `--no-sandbox`. Flatpak shows `flatpak (unconfined)` again and its linkat save works.
   - **Ubuntu 26.04 (2026-11-28, VM 192.168.122.89, 26.04.1, kernel 7.0, apparmor 5.0.2, util-linux 2.41).**
     - `bwrap-userns-restrict` is enabled by default (package `apparmor`, unmodified conffile, `mediate_deleted` flag). Plain bwrap works. Sandbox children are `bwrap//&unpriv_bwrap`: no caps, no nested userns, so Electron runs with `--no-sandbox`. No profile needed for cwrap.
     - **Bug 1, join.** Joining the instance failed: nsenter 2.41 uses `setns(pidfd, CLONE_NEWNS...)` before the `--user=` file, so EPERM. Fixed by two nsenter stages (`enter_outer_argv`), used by `join_argv` and `run_nsbind`.
     - **Bug 2, session bus.** Joined apps (unconfined) could not use the instance's session bus: dbus-daemon (bwrap profile) queries AppArmor via the read-only `/sys`, gets "Failed to query AppArmor policy", and denies. Fixed with `lib/sandbox/dbus-session.conf` (`<apparmor mode="disabled"/>`).
     - **doctor.** Now probes the label and nested userns inside a test sandbox.
     - **Retested.** verify-host `--gui` 29/29 on 22.04, 24.04 (wrk4) and 26.04.
     - **Open.** Could cwrap's profile with an explicit `/usr/bin/bwrap ix` rule keep the Chromium sandbox on 26.04? Untested.

