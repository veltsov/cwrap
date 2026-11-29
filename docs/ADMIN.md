# cwrap: maintaining the installation

This guide is for whoever maintains the group's cwrap installation on the network share, and for
anyone who keeps a copy on a laptop. Users read the [README](../README.md); the security model is
in [SECURITY.md](SECURITY.md).

## How the installation is organised

One installation serves everybody. It is a git checkout of the cwrap repository plus the
downloaded applications:

```
/m/phys/rota/software/cwrap/        the installation (here: the group share)
  bin/cwrap                         the command (Python 3, standard library only)
  lib/                              scripts used on the host and inside the sandbox
  install.sh                        per-user installer
  group.ini                         the group's settings (not in git)
  apps/                             downloaded applications (not in git)
    claude-desktop/VERSION/  current
    vscode/VERSION/          current
    firefox/VERSION/         current
    gui/VERSION/             current       (the GUI tree: Debian with Xvfb and xpra; runtime podman)
    xpra/CODENAME/VERSION/   current       (runtime bwrap only: one per Ubuntu release)
```

- `current` is a small text file naming the version in use (the share has no symlinks).
- Each user's sandboxes, configuration and runtime files live in the user's own home or on the
  local disk; nothing per-user is written to the installation.
- A running GUI instance keeps the app versions it started with; new versions are used from the
  next start. So updating while people work is safe.
- Users run `install.sh` once; it links `~/.local/bin/cwrap` to the installation, so updates of
  the share reach everybody without any action.

## Setting up the share

On a computer where the share is writable (for the rota share: rota3, where it is a local disk):

```bash
git clone /path/to/claude-wrap /m/phys/rota/software/cwrap
cp /m/phys/rota/software/cwrap/config/group.ini.example /m/phys/rota/software/cwrap/group.ini
```

Edit `group.ini` (see [group.ini](#groupini) below), then download the applications and check:

```bash
/m/phys/rota/software/cwrap/bin/cwrap admin fetch all
/m/phys/rota/software/cwrap/bin/cwrap admin
/m/phys/rota/software/cwrap/bin/cwrap doctor
```

`admin fetch` downloads about 450 MB (2 GB unpacked), and builds the GUI tree (480 MB, see
[the podman runtime](#the-podman-runtime)). Every download is checked against the publisher's
SHA-256 checksum:

| app | source |
|---|--------|
| Claude Desktop | Anthropic's apt repository (`downloads.claude.ai`), checksum from its package index |
| VS Code | Microsoft's update service (`update.code.visualstudio.com`); updates inside are switched off |
| Firefox ESR | Mozilla (`ftp.mozilla.org`), checked against `SHA256SUMS`; a policy file switches off its own updates. Only used when the computer has no usable Firefox (Ubuntu's is a snap, which cannot run inside the sandbox) |
| GUI tree | built locally with podman from `image/gui/Containerfile`: Debian's `trixie-slim` image and packages, and xpra from xpra.org's repository (apt checks its packages with xpra.org's signing key, fetched over HTTPS) |
| xpra | runtime bwrap only: xpra.org's package repository, for each Ubuntu release in `[admin] xpra_codenames`. Only used when the computer's own xpra is missing or older than 5 (Ubuntu 22.04 has 3.1) |

Claude Code is not part of the installation: it installs itself into each sandbox home and
updates itself there.

Files are written readable for everybody (umask 022) and owned by the person who fetched them.

## Updating

```bash
cd /m/phys/rota/software/cwrap && git pull                   # cwrap itself
/m/phys/rota/software/cwrap/bin/cwrap admin fetch --check    # what is newer
/m/phys/rota/software/cwrap/bin/cwrap admin fetch all        # get it
```

`admin fetch APP...` updates single apps (`claude-desktop`, `vscode`, `firefox`, `gui`, `xpra`). A
fetch unpacks into `VERSION.partial`, renames it when complete and only then switches `current`,
so an interrupted fetch never breaks the installation. Only one fetch or prune runs at a time; a
second one stops with a message.

Old versions stay until you remove them:

```bash
/m/phys/rota/software/cwrap/bin/cwrap admin prune            # keep the newest 3 ([admin] keep)
/m/phys/rota/software/cwrap/bin/cwrap admin prune --keep 2
```

Prune never removes the current version or the versions used by *your own* running instances.
It cannot see other users' instances: someone who has not restarted Claude Desktop since two
updates ago still uses an older version. Keep at least 2 and prune some days after an update.

After `git pull`, users' running GUI instances keep the old code until they stop
(`cwrap stop`, logout or the idle stop). Mention it when an update changes something visible.

## group.ini

`group.ini` holds the group's defaults. Users override every value in their own
`~/.config/cwrap/cwrap.ini`; `cwrap config show` tells them which file a value comes from. All
settings and their meaning are listed with comments in `config/cwrap.ini.example` and in
`cwrap config show`. The ones a group typically sets:

```ini
[sandbox]
local_candidates = /l/$USER /var/tmp/$USER   ; local disks for the sandbox base when homes are on NFS

[links]
/rota = /m/phys/rota                         ; symlinks inside every sandbox

[mounts]
/m/phys/rota/programs = ro                   ; group directories visible in every sandbox
/m/phys/rota/software = ro
/m/scicomp            = ro

[copy_from_host]
items = .config/mc .vimrc .tmux.conf .inputrc   ; copied once into each new sandbox home

[systemd]
MemoryMax = 75%                              ; limits per user and profile, e.g. on shared computers
TasksMax = 4000

[admin]
xpra_codenames = jammy noble                 ; runtime bwrap: Ubuntu releases to fetch xpra for
keep = 3
```

`[sandbox] runtime` is `podman` unless set. A group that stays on the earlier runtime sets
`runtime = bwrap` here.

- **`[mounts]`**: `DST = [SRC] ro|rw`. Do not mount whole homes or directories with
  credentials; cwrap refuses the usual ones (`~/.ssh`, `~/.gnupg`, ...).
- **`[systemd]`**: resource limits (`Memory*`, `Tasks*`, `CPU*`, `IO*`) apply to everything of
  one user's profile together. On Ubuntu 22.04 the user's systemd only controls memory and the
  number of tasks; CPU and IO limits need delegation by the administrator (`cwrap doctor` warns).
- **`[admin] xpra_codenames`** (runtime bwrap): without it, `admin fetch` gets xpra only for the
  release of the computer it runs on. `cwrap admin` shows which releases are covered and where the setting comes
  from.

## Host requirements

`install.sh` checks the packages of the runtime in use and offers to install the missing ones with
`aptdcon` or `pkcon` (on Aalto computers the primary user may do this without root). On RHEL and
its clones it uses their package names and suggests `dnf`.

| package (Ubuntu) | runtime | needed for |
|------|------|------|
| podman | podman | the sandbox |
| passt, or slirp4netns (podman before 4.4) | podman | the isolated network |
| catatonit (recommended) | podman | an init process in each container (reaps orphans) |
| bubblewrap | bwrap | the sandbox |
| xvfb, xauth | bwrap | the sandbox's private display (podman: in the GUI tree) |
| python3-gi-cairo, python3-cairo, python3-pil | bwrap | xpra's windows (podman: in the GUI tree) |
| bindfs (recommended) | bwrap | live binds (`cwrap wrkbind`, `cwrap code DIR`) |
| xpra (RHEL only, from EPEL) | bwrap | sandbox windows on your desktop (Ubuntu: `cwrap admin fetch xpra`) |
| dbus | both | the sandbox's private session bus |
| gnome-keyring, libsecret-tools | both | the sandbox keyring (Claude Desktop's sign-in) |
| python3-gi, gir1.2-gtk-3.0 | both | cwrap's dialogs |
| rsync (recommended) | both | laptop copies and `cwrap self-update` |
| xclip (recommended) | both | `cwrap browser --clipboard` |
| curl (recommended) | both | Claude Code installs itself into each sandbox home with it |

The computer must run systemd with a user session (every Ubuntu and RHEL desktop does): each GUI
instance is a user service `cwrap-PROFILE.service`.

### The podman runtime

`[sandbox] runtime = podman`, the default, runs sessions as rootless podman containers:

- **No image.** The container's root is an empty skeleton directory made for each session under
  `$XDG_RUNTIME_DIR/cwrap/PROFILE/sessions/`. The host's `/usr` and `/etc` and the same mounts as
  with bwrap are bound into it.
- **Isolated network by default** (`[network] mode = auto`), through pasta (podman 4.4 or newer) or
  slirp4netns. The host's 127.0.0.1 and its abstract sockets, including the X display, are not
  reachable. Services on the host's LAN addresses still are.
- **No AppArmor profile needed.** Ubuntu's own podman profiles allow its user namespaces.
- **SELinux:** sandboxes run with `label=disable`, as toolbox does.
- **No subordinate ids:** without `/etc/subuid` and `/etc/subgid` entries, sandboxes run in
  single-id mode (`[podman] userns`), where only the user's own uid and gid exist.

- **Live binds without bindfs.** `cwrap wrkbind` uses `lib/host/nsmount.py`, run through
  `podman unshare`. It copies the host directory with `open_tree`, enters each running container's
  mount namespace, and attaches the copy with `move_mount`. Read-only binds use `mount_setattr`.
  Nothing is mounted on the host, so there is no FUSE mount to get stuck on NFS. Unbinding is a lazy
  detach inside the containers. The binds are listed in `$XDG_RUNTIME_DIR/cwrap/PROFILE/binds.json`.
  Needs kernel 5.2 or newer, and 5.12 or newer for read-only binds.

- **GUI apps** (`desktop`, `code`, `browser`, `--gui`) need no xpra, Xvfb or xauth on the host.
  Each GUI instance is three containers, all from the same profile:
  - **The GUI helper** runs Xvfb and the xpra server. It has no network, no sandbox home and no
    way to the host display. Its root is the **GUI tree** `apps/gui/VERSION`: Debian with
    xpra.org's xpra, the same on every host distribution.
  - **The xpra client** runs from the same tree in a container of its own, restarted after the
    tray's Disconnect. It sees only the host display's socket, a copy of its cookie and the
    helper's xpra socket. It is in the host's IPC namespace: GTK uses MIT-SHM with the host X
    server, which looks the shared-memory segments up by number in the host's namespace (from any
    other namespace the numbers name other programs' segments, and the client crashes). It has no
    network, except with a TCP display such as `ssh -X`, which needs the host network.
  - **The desktop sandbox** is an ordinary sandbox running the session bus and the keyring. Apps
    are started in it with `podman exec`. It gets the helper's X socket and cookie read-only, shares
    its IPC namespace for MIT-SHM, and has the isolated network. The host display is not reachable
    from it.
- **Build the GUI tree:** `cwrap admin fetch gui` builds the image `localhost/cwrap-gui` from
  `image/gui/Containerfile` in the admin's podman storage, which takes about 2 minutes. It is tagged
  with its version and `latest`, and kept there. Its files, about 480 MB, are unpacked into
  `apps/gui/VERSION`. Using the tree needs no podman image storage, so users' NFS homes are fine.
  - `cwrap admin fetch gui --no-build` unpacks the image already built on this computer, for
    example into another install.
  - Building needs podman, subordinate ids and a podman storage on local disk on the admin's
    computer.
  - `cwrap admin fetch all` skips the GUI tree where podman is missing.
  - Old images stay until removed with `podman rmi localhost/cwrap-gui:TAG`.
- **Capabilities:** sandbox containers get `CAP_SYS_CHROOT`. Podman's seccomp filter allows
  `chroot` only with it, and the browsers' own sandboxes (Chromium/Electron, Firefox) need `chroot`
  in a user namespace of their own. The programs in the sandbox start without it: podman would
  hand it to the user as an ambient capability, and cwrap clears that with `setpriv`. With it,
  programs using libcap-ng saw a partial capability set and aborted (gnome-keyring on RHEL).
  `no-new-privileges` blocks set-id programs and file capabilities.
- **gnome-keyring on RHEL:** RHEL gives `gnome-keyring-daemon` a file capability
  (`cap_ipc_lock=ep`), and the kernel refuses to execute such a binary under `no-new-privileges`.
  cwrap starts it through the dynamic loader then (`lib/sandbox/keyring-daemon.sh`); it runs
  without locking its memory, as on Ubuntu.

- **Port forwarding (`[forward]`)**, for an MCP server on the host, say. Two mechanisms, chosen per
  port when a sandbox starts:
  - **pasta `-T`** (podman 4.4 or newer with pasta): for targets on the host's loopback whose
    service answers on both `127.0.0.1` and `::1`. pasta passes the sandbox's `127.0.0.1` to the
    host's `127.0.0.1` and `::1` to `::1`; with a service on one of them only, a client that tries
    `::1` first (`localhost` on RHEL) would get a reset connection.
  - **cwrap's relay** for everything else (podman 3.4 with slirp4netns, `--net none`, other
    addresses, single-family services): the user service `cwrap-PROFILE-forward.service`
    (`lib/host/forward.py`) listens on Unix sockets in `$XDG_RUNTIME_DIR/cwrap/PROFILE/forward/`,
    mounted read-only into the sandboxes at `/run/cwrap-forward`, and connects to the configured
    targets only. In each container `lib/sandbox/forward.py`, started by `entry.sh` with the host's
    `python3`, listens on `127.0.0.1` and `::1`. The service ends a minute after the profile's last
    sandbox.
  - `cwrap doctor` lists each port with its mechanism and whether its target answers;
    `journalctl --user -u cwrap-PROFILE-forward` shows the relay's connections that failed.
- **`--gpu`** gives the sandboxes the NVIDIA devices and `/dev/dri` (`--device`), with the
  driver libraries from the host's `/usr`, as with bwrap. CUDA works with and without
  subordinate ids. GUI apps still draw in software on the virtual display.

Checked with `tests/verify-host.sh --gui` on Ubuntu 22.04 (podman 3.4), 24.04, 26.04 and Rocky 9,
with and without subordinate ids, and on an IT-managed Ubuntu 22.04 workstation. `cwrap doctor`
shows what the computer offers.

**Choosing the runtime:** podman is the default. bwrap, the earlier runtime, stays available as a
fallback:
- for a whole installation: `[sandbox] runtime = bwrap` in `group.ini`;
- for one user: `cwrap config set sandbox.runtime bwrap`;
- at installation: `install.sh --runtime bwrap`.

The bwrap runtime needs its own packages (see above), and xpra from the host or from
`cwrap admin fetch xpra` (RHEL: EPEL's package, see "Runtime bwrap: RHEL 9"). It shares the
host's network.

### IT-managed computers

- **Packages to ask IT for:** `podman`, `slirp4netns` (Ubuntu 22.04: its podman 3.4 has no pasta)
  or `passt`, and `catatonit`; `install.sh` lists what is missing.
- **Directory-service accounts** (AD/SSSD) usually have no subordinate ids. cwrap then uses
  podman's single-id mode; nothing needs to be configured.
- **Homes on NFS:** the whole sandbox base moves to the first usable local directory of
  `[sandbox] local_candidates` (`/l/$USER /var/tmp/$USER` by default). Live binds mount nothing on
  the host, so nothing gets stuck on NFS.
- **No root, no AppArmor profile, no setuid helper** is needed beyond the packages.

**Trying it next to the main installation:** a second checkout of the branch on the share, with
its own `group.ini` and `apps/`, leaves everybody else on the main one. Testers run that checkout's
`install.sh`, which links their `~/.local/bin/cwrap` to it. Running the main one's `install.sh`
switches them back.

### Runtime bwrap: Ubuntu 24.04 user namespaces

This and the next section apply to the bwrap runtime only. Podman needs nothing of this: Ubuntu's
own AppArmor profiles for podman and crun allow their user namespaces.


Ubuntu 24.04 restricts unprivileged user namespaces with AppArmor
(`kernel.apparmor_restrict_unprivileged_userns = 1`). A program may create them only if an AppArmor
profile for its executable allows it, and Ubuntu ships such profiles for Flatpak, Chrome, VS Code
and others. Without one, bubblewrap fails with "setting up uid map: Permission denied".
`install.sh` and `cwrap doctor` detect this and print the commands below.

cwrap brings its own profile, `config/apparmor/cwrap`. It confines nothing and only allows user
namespaces, like Ubuntu's profile for Flatpak. It attaches to the path of the cwrap *script*;
bwrap and the sandbox inherit it from there. An administrator installs it once per computer:

```bash
sudo cp /m/phys/rota/software/cwrap/config/apparmor/cwrap /etc/apparmor.d/cwrap
sudo apparmor_parser -r /etc/apparmor.d/cwrap
```

- **The paths.** The profile lists the share (`/m/phys/rota/software/cwrap/bin/cwrap`) and laptop
  copies (`/home/*/.local/opt/claude-wrap/bin/cwrap`). If cwrap is installed elsewhere, adjust the
  attachment line. AppArmor compares the real path after symlinks, so `~/.local/bin/cwrap` (a link)
  is fine. `cwrap doctor` shows the profile in use, or the path that must match.
- **The inherited profile.** Everything started from cwrap runs under the profile `cwrap`:
  bwrap, the sandbox, and the apps in it (`cat /proc/self/attr/current` inside shows
  `cwrap (unconfined)`). That is also why Claude Desktop and VS Code keep Chromium's own sandbox:
  it needs nested user namespaces.
- **What it opens.** Whoever can change a listed file can create user namespaces through it (on a
  laptop: the user's own copy), and any program can do so by running `cwrap run ...`. This is the
  same as what Flatpak's profile allows through `flatpak run`.
- **Do not use Ubuntu's `bwrap-userns-restrict`** (package `apparmor-profiles`). It attaches to
  `/usr/bin/bwrap` itself, which takes over Flatpak's sandboxes. Ubuntu enabled it in a 24.04
  update in July 2024 and reverted it because Flatpak apps could not save files (LP #2072811).
  Tested on 24.04.4 (2026-11-28): with it loaded, saving through O_TMPFILE + linkat fails inside
  Flatpak with the same denial. It also takes capabilities away from the sandbox's programs, which
  switches off Chromium's own sandbox.
- **Not recommended either:** a profile with `userns` for `/usr/bin/bwrap` (opens the restriction to
  every program, through bwrap), or switching the restriction off (`sysctl`).

Tested on Ubuntu 24.04.4 with cwrap's profile: all of `tests/verify-host.sh --gui`, Claude
Desktop with Chromium's sandbox, and Flatpak unaffected.

### Runtime bwrap: Ubuntu 26.04

Ubuntu 26.04 enables `bwrap-userns-restrict` by default. The profile is now shipped in the
`apparmor` package, with the `mediate_deleted` flag aimed at the 2024 Flatpak breakage. bwrap
works out of the box, and **no profile needs to be installed** for cwrap. cwrap's own profile
would not apply here anyway: bwrap's profile takes over when cwrap starts bwrap.

- Programs inside run under `bwrap//&unpriv_bwrap`, which allows no capabilities. They cannot
  create user namespaces of their own. So Claude Desktop and VS Code run with `--no-sandbox`
  (cwrap detects this; `cwrap doctor` says so).
- Apps that join the GUI instance run unconfined, and the instance's session bus runs under bwrap's
  profile. cwrap therefore starts that bus without dbus's AppArmor checks
  (`lib/sandbox/dbus-session.conf`).
- util-linux 2.41 changed how `nsenter` joins namespaces, and cwrap now enters the instance in two
  steps (see `enter_outer_argv`).
- `fusermount3` has an AppArmor profile that logs `capable` denials (`setuid`, `dac_override`).
  Live binds work nevertheless.

Tested on Ubuntu 26.04.1 (2026-11-28): all of `tests/verify-host.sh --gui`, Claude Desktop.

### Runtime bwrap: RHEL 9 and its clones

bwrap needs nothing special: unprivileged user namespaces are allowed, and SELinux does not
confine bwrap started by a user. The RHEL-specific pieces:
- **xpra comes from the host package.** `cwrap admin fetch xpra` fetches Debian/Ubuntu packages only,
  so install EPEL's `xpra` (5.0 in EPEL 9; `install.sh --runtime bwrap` asks for it). It is
  older than the 7.0 that cwrap uses elsewhere, with these limits:
  - no mmap transfer: xpra 5 does not take a directory for `--mmap`, so windows are copied over the
    socket (slower; `verify-host.sh` warns about it);
  - no h264 decoding in EPEL's FFmpeg build, so xpra uses other picture encodings.
  The podman runtime does not have these limits, as it brings its own xpra 7 (the GUI tree).
- `/etc/nsswitch.conf` is a symlink to `/etc/authselect/nsswitch.conf`. cwrap binds its own
  version over the link's target.
- `gnome-keyring-daemon` has a file capability, so cwrap starts it through the dynamic loader
  (as with podman).

Tested on Rocky 9.9 (2026-11-29) as a user with and without subordinate ids: all of
`tests/verify-host.sh --gui` (warnings: mmap, TIOCSTI), and a GTK window through xpra.

## Laptops

A laptop gets its own copy, made and updated with rsync over ssh from a computer that has the
share mounted:

```bash
rsync SERVER:/m/phys/rota/software/cwrap/install.sh /tmp/
bash /tmp/install.sh --local --from SERVER:/m/phys/rota/software/cwrap
```

- The copy goes to `~/.local/opt/claude-wrap` (`--local DIR` for another place). Only the
  current app versions are copied (about 2.5 GB with the GUI tree), and xpra (runtime bwrap) only
  for the laptop's Ubuntu release.
- `cwrap self-update` later fetches the new code and the new current versions from the same
  source (it is recorded in `.cwrap-install.json`). Unchanged files are hard-linked, not copied
  again; the switch to new versions happens only after everything has arrived. Two versions of
  each app are kept.
- `self-update` refuses to run in a git checkout (the share itself, or a developer's copy):
  those are updated with `git pull` and `cwrap admin fetch`.
- Without the share, a laptop can also be a full installation of its own: clone the repository
  and run `cwrap admin fetch all` there.

## Menu entries

`install.sh` runs `cwrap menu install`, which writes `.desktop` files for Claude Desktop, VS Code
and Firefox of the profile into `~/.local/share/applications` (only for installed apps).
They call `cwrap` in the installation, so they keep working across updates. Errors of a menu
launch are shown in a dialog. `cwrap --profile NAME menu install|remove` manages them per
profile.

## Checking a computer

```bash
cwrap doctor                     # host packages, podman or xpra, apps, sandbox start, DNS, identity
tests/verify-host.sh             # end-to-end isolation checks in a throwaway profile
tests/verify-host.sh --gui       # also the GUI instance (an xpra tray icon appears briefly)
tests/verify-host.sh --runtime bwrap   # the other runtime than the configured one
```

`verify-host.sh` uses a scratch profile with a fake home, its own sandbox base and podman's own
storage, all in one scratch directory under `~/.cache` that is removed at the end. It does not
touch the user's profiles, keyring or podman storage.
- **Home on NFS:** the scratch directory goes to the first usable `[sandbox] local_candidates`
  disk. If none is usable, it stops: give a local directory with `--scratch DIR`, or accept NFS
  with `--allow-nfs`.
- **Podman:** before the checks it sets up the scratch storage (timed) and stops unless podman
  really uses it.
- **Log:** each run leaves `~/cwrap-verify-HOST-DATE.log` with the output and the details for a
  failure (versions, filesystems, podman, configuration, the GUI instance's logs).

Under podman it also checks the isolated network, live binds without host mounts, and the three GUI
containers (what each one can reach, and that a lost xpra client is restarted). Run it on each new
distribution release and after larger cwrap changes. The unit tests (`python3 -m unittest tests/test_cwrap.py`) need
no sandbox at all.

## When users report problems

- `cwrap doctor` and `cwrap status` on their computer, with their `--profile`.
- Logs in `$XDG_RUNTIME_DIR/cwrap/PROFILE/`: `instance.log` (the instance's manager and its
  sandbox), `client.log` (the xpra client on the desktop, appended at each reconnect) and, under
  podman, `xpra.log` (Xvfb and the xpra server, cleared at the next start). They stay until logout.
  The apps log to `~/.cache/cwrap/` in the sandbox home. `journalctl --user -u cwrap-PROFILE`
  shows the service and podman's container events.
- Containers: `podman ps --filter label=cwrap.instance=PROFILE` (helper and client) and
  `--filter label=cwrap.profile=PROFILE` (sandboxes).
- `systemctl --user status cwrap-PROFILE.service` shows whether the GUI instance runs.
- A stuck instance: `cwrap stop --force`.
- Accounts from AD/SSSD: inside the sandbox, `/etc/passwd` and `/etc/group` are generated files
  with the user and their groups (the SSSD socket is not available inside). They are refreshed
  when the user's groups change, at the latest after 7 days; `cwrap init --identity` refreshes
  them at once.
