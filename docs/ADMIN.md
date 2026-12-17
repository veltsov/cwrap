# cwrap: maintaining the installation

This guide is for whoever maintains the group's cwrap installation on the network share, and for
anyone who keeps a copy on a laptop. Users read the [README](../README.md); the security model is
in [SECURITY.md](SECURITY.md).

## How the installation is organised

One installation serves everybody. It is a git checkout of the cwrap repository plus the
downloaded applications:

```
/net/group/software/cwrap/          the installation (here: the group share)
  bin/cwrap                         the command (Python 3, standard library only)
  lib/                              scripts used on the host and inside the sandbox
  install.sh                        per-user installer
  group.ini                         the group's settings (not in git)
  apps/                             downloaded applications (not in git)
    claude-desktop/VERSION.sqfs  current
    vscode/VERSION.sqfs          current
    firefox/VERSION.sqfs         current
    gui/VERSION.sqfs             current   (the GUI tree: Debian with xpra and Xdummy)
```

- `current` is a small text file naming the version in use (the share has no symlinks).
- Each version is one squashfs image `VERSION.sqfs` (with `VERSION.sqfs.json`: the tree's
  top-level links and the menu icons). On the computers, cwrap mounts the current images with
  squashfuse, once per user and computer for all profiles, inside podman's own mount namespace:
  nothing is mounted on the host, and the mount points are in the user's runtime directory, not
  on NFS. Reading one big file from a network share is much faster than thousands of small ones:
  on an NFS client a cold `cwrap code` (GUI instance and VS Code) took 13-16 s from unpacked
  directories and 9 s from images. Every computer needs the package `squashfuse` (`install.sh`
  asks for it).
- Versions unpacked into a directory `VERSION/` (installations from before cwrap 1.0, or
  `[admin] format = dir`) still work. With both forms of a version (`[admin] format = both`, or
  `cwrap admin fetch --format both`), each user takes the one of their `[apps] prefer`: `auto` (the
  image when squashfuse is installed, else the directory), `squashfs` or `dir`. cwrap warns only
  when the preferred form is missing and it uses the other one.
- Each user's sandboxes, configuration and runtime files live in the user's own home or on the
  local disk; nothing per-user is written to the installation.
- A running GUI instance keeps the app versions it started with; new versions are used from the
  next start. So updating while people work is safe.
- Users run `install.sh` once; it links `~/.local/bin/cwrap` to the installation, so updates of
  the share reach everybody without any action.

## Setting up the share

On a computer where the share is writable (ideally the file server, where it is a local disk):

```bash
git clone /path/to/claude-wrap /net/group/software/cwrap
cp /net/group/software/cwrap/config/group.ini.example /net/group/software/cwrap/group.ini
```

Edit `group.ini` (see [group.ini](#groupini) below), then download the applications and check:

```bash
/net/group/software/cwrap/bin/cwrap admin fetch all
/net/group/software/cwrap/bin/cwrap admin
/net/group/software/cwrap/bin/cwrap doctor
```

`admin fetch` downloads about 450 MB and builds the GUI tree (see
[the podman runtime](#the-podman-runtime)); the four images take about 1.3 GB (lz4). Making the
images needs `mksquashfs` (package `squashfs-tools`) on the computer that fetches. Every download is checked against the publisher's
SHA-256 checksum:

| app | source |
|---|--------|
| Claude Desktop | Anthropic's apt repository (`downloads.claude.ai`), checksum from its package index |
| VS Code | Microsoft's update service (`update.code.visualstudio.com`); updates inside are switched off |
| Firefox ESR | Mozilla (`ftp.mozilla.org`), checked against `SHA256SUMS`; a policy file switches off its own updates. Only used when the computer has no usable Firefox (Ubuntu's is a snap, which cannot run inside the sandbox) |
| GUI tree | built locally with podman from `image/gui/Containerfile`: Debian's `trixie-slim` image and packages, and xpra from xpra.org's repository (apt checks its packages with xpra.org's signing key, fetched over HTTPS) |

Claude Code is not part of the installation: it installs itself into each sandbox home and
updates itself there.

Files are written readable for everybody (umask 022) and owned by the person who fetched them.

## Updating

```bash
cd /net/group/software/cwrap && git pull                     # cwrap itself
/net/group/software/cwrap/bin/cwrap admin fetch --check      # what is newer
/net/group/software/cwrap/bin/cwrap admin fetch all          # get it
```

`admin fetch APP...` updates single apps (`claude-desktop`, `vscode`, `firefox`, `gui`). A
fetch unpacks on the local disk, checks the tree, writes `VERSION.sqfs.partial`, renames it when
complete and only then switches `current`, so an interrupted fetch never breaks the installation.
Only one fetch, squash or prune runs at a time; a second one stops with a message.

`--format squashfs|dir|both` overrides `[admin] format` for one fetch. With `both`, a version
that is there in one form gets the other one made from it (nothing is downloaded again).

An installation with unpacked versions is converted in place:

```bash
/net/group/software/cwrap/bin/cwrap admin squash all        # images of the current versions
```

The directories stay until `cwrap admin prune` removes them: running instances may use them, and
computers without squashfuse use them meanwhile (with a warning). So: squash, let the users run
`install.sh` again (it asks for squashfuse) or ask IT for the package, and prune only then.

Old versions stay until you remove them:

```bash
/net/group/software/cwrap/bin/cwrap admin prune              # keep the newest 3 ([admin] keep)
/net/group/software/cwrap/bin/cwrap admin prune --keep 2
```

Prune never removes the current version or the versions used by *your own* running sandboxes;
with `[admin] format = squashfs` it also removes the directories of versions that are images too
(with `both` it keeps them). It cannot see other users'
sandboxes: someone who has not restarted Claude Desktop since two updates ago still uses an older
version, and once its file is gone from the share, that computer can no longer read from it (an
NFS client keeps only its own open files alive). Keep at least 2 and prune some days after an
update.

After `git pull`, users' running GUI instances keep the old code until they stop
(`cwrap stop`, logout or the idle stop). Mention it when an update changes something visible.

## group.ini

`group.ini` holds the group's defaults. Users override every value in their own
`~/.config/cwrap/cwrap.ini`; `cwrap config show` tells them which file a value comes from. All
settings and their meaning are listed with comments in `config/cwrap.ini.example` and in
`cwrap config show`. The ones a group typically sets:

```ini
[sandbox]
local_candidates = /local/$USER /var/tmp/$USER  ; local disks for the sandbox base (NFS homes)

[links]
/group = /net/group                             ; symlinks inside every sandbox

[mounts]
/net/group/programs   = ro                      ; group directories visible in every sandbox
/net/group/software   = ro
/net/apps             = ro

[copy_from_host]
items = .config/mc .vimrc .tmux.conf .inputrc   ; copied once into each new sandbox home

[systemd]
MemoryMax = 75%                              ; limits per user and profile, e.g. on shared computers
TasksMax = 4000

[admin]
keep = 3                                     ; versions of each app kept by cwrap admin prune
format = squashfs                            ; new versions as images (or: dir, unpacked; both)
compression = lz4                            ; of the images: lz4 (fastest to read), zstd, gzip, xz
```

- **`[mounts]`**: `DST = [SRC] ro|rw`. Do not mount whole homes or directories with
  credentials; cwrap refuses the usual ones (`~/.ssh`, `~/.gnupg`, ...).
- **`[systemd]`**: resource limits (`Memory*`, `Tasks*`, `CPU*`, `IO*`) apply to everything of
  one user's profile together. On Ubuntu 22.04 the user's systemd only controls memory and the
  number of tasks; CPU and IO limits need delegation by the administrator (`cwrap doctor` warns).
- **cwrap 0.2's bwrap settings** (`[admin] xpra_codenames`, `[gui] xpra`, `xpra_min`) are ignored
  now; `cwrap doctor` notes them. `[sandbox] runtime = bwrap` stops cwrap with a message pointing
  to v0.2.

## Host requirements

`install.sh` checks the packages cwrap needs and offers to install the missing ones with
`aptdcon` or `pkcon` (where the system allows it, the primary user may do this without root). On RHEL and
its clones it uses their package names and suggests `dnf`. Before podman is installed, it takes
podman's version from the release in `/etc/os-release` (Ubuntu 22.04 and its derivatives: 3.4,
so slirp4netns and, on NFS homes, fuse-overlayfs).

| package (Ubuntu) | needed for |
|------|------|
| podman | the sandbox |
| passt, or slirp4netns (podman before 4.4) | the isolated network |
| catatonit (recommended) | an init process in each container (reaps orphans) |
| squashfuse | mounts the app images (Claude Desktop, VS Code, Firefox, GUI tree); RHEL: from EPEL |
| dbus | the sandbox's private session bus |
| gnome-keyring, libsecret-tools | the sandbox keyring (Claude Desktop's sign-in) |
| python3-gi, gir1.2-gtk-3.0 | cwrap's dialogs |
| rsync (recommended) | laptop copies and `cwrap self-update` |
| xclip (recommended) | `cwrap browser --clipboard` |
| curl (recommended) | Claude Code installs itself into each sandbox home with it |

xpra and its X server are not needed on the computer: they come with the GUI tree. The computer
that fetches the apps also needs `squashfs-tools` (`mksquashfs`). Ubuntu 22.04 has squashfuse 0.1.103
(no `squashfuse_ll`, the faster variant of newer versions); it works.

The computer must run systemd with a user session (every Ubuntu and RHEL desktop does): each GUI
instance is a user service `cwrap-PROFILE.service`.

### The podman runtime

cwrap runs sessions as rootless podman containers (cwrap 0.2 also had a bwrap runtime; it ended
there):

- **No image.** The container's root is an empty skeleton directory made for each session under
  `$XDG_RUNTIME_DIR/cwrap/PROFILE/sessions/`. The host's `/usr` and `/etc`, the sandbox home and
  the configured directories are bound into it.
- **Isolated network by default** (`[network] mode = auto`), through pasta (podman 4.4 or newer) or
  slirp4netns. The host's 127.0.0.1 and its abstract sockets, including the X display, are not
  reachable. Services on the host's LAN addresses still are.
- **No AppArmor profile needed.** Ubuntu's own podman profiles allow its user namespaces.
- **SELinux:** sandboxes run with `label=disable`, as toolbox does.
- **No subordinate ids:** without `/etc/subuid` and `/etc/subgid` entries, sandboxes run in
  single-id mode (`[podman] userns`), where only the user's own uid and gid exist.

- **Live binds without host mounts.** `cwrap bind` uses `lib/host/nsmount.py`, run through
  `podman unshare`. It copies the host directory with `open_tree`, enters the mount namespace of
  one running container, and attaches the copy with `move_mount` on top of what is there.
  Read-only binds use `mount_setattr`. Nothing is mounted on the host, so there is no FUSE mount to
  get stuck on NFS. Unbinding is a lazy detach inside the container. Each container's binds are
  listed in its record, `$XDG_RUNTIME_DIR/cwrap/PROFILE/sessions/NAME.json`, and end with it.
  Needs kernel 5.2 or newer, and 5.12 or newer for read-only binds.

- **GUI apps** (`desktop`, `code`, `browser`, `--gui`) need no xpra, X server or xauth on the host.
  Each GUI instance is three containers, all from the same profile:
  - **The GUI helper** runs the sandbox display (Xorg with xpra.org's dummy driver, "Xdummy") and
    the xpra server. It has no network, no sandbox home and no way to the host display. Its root
    is the **GUI tree** `apps/gui/VERSION.sqfs`: Debian with xpra.org's xpra, the same on every
    host distribution. The display follows the desktop's monitors (layout and size in mm). GUI
    trees from before Xdummy fall back to Xvfb, which can show a false "DPI Issue" notification:
    `cwrap admin fetch gui` makes a new one.
  - **The xpra client** runs from the same tree in a container of its own, restarted after the
    tray's Disconnect. It sees only the host display's socket, a copy of its cookie and the
    helper's xpra socket, and on a Wayland desktop the desktop's Wayland socket: xpra then runs as
    a Wayland client, which handles the keyboard layouts (through Xwayland xpra sees only "us"),
    but has no tray icon. It is in the host's IPC namespace: GTK uses MIT-SHM with the host X
    server, which looks the shared-memory segments up by number in the host's namespace (from any
    other namespace the numbers name other programs' segments, and the client crashes). It has no
    network, except with a TCP display such as `ssh -X`, which needs the host network.
  - **The desktop sandbox** is an ordinary sandbox running the session bus and the keyring. Apps
    are started in it with `podman exec`. It gets the helper's X socket and cookie read-only, shares
    its IPC namespace for MIT-SHM, and has the isolated network. The host display is not reachable
    from it.
- **Build the GUI tree:** `cwrap admin fetch gui` builds the image `localhost/cwrap-gui` from
  `image/gui/Containerfile` in the admin's podman storage, which takes about 2 minutes. It is tagged
  with its version and `latest`, and kept there. Its files, about 480 MB, become the image
  `apps/gui/VERSION.sqfs` (230 MB). Using the tree needs no podman images (but podman's storage
  must still be on a local disk, see "Homes on NFS").
  - `cwrap admin fetch gui --no-build` uses the image already built on this computer, for
    example for another install.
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
  driver libraries from the host's `/usr`. CUDA works with and without
  subordinate ids. GUI apps still draw in software on the virtual display.
  - **Device files after a reboot:** a sandbox gets only the NVIDIA device files that exist when
    it starts. Some setups make `/dev/nvidia-uvm` (CUDA), and on computers whose display is not
    on the NVIDIA card also `/dev/nvidia0` and `/dev/nvidiactl`, only when a CUDA program first
    runs on the host. That program calls the setuid `nvidia-modprobe`, which cannot work inside a
    rootless sandbox. With `--gpu`, cwrap checks for these files before the start and, when some
    are missing, runs `nvidia-modprobe` itself (`-c=N` for the GPUs, `-u -c=0` for uvm) if it
    is installed. Without `nvidia-modprobe` it warns, and `cwrap doctor` says what is missing.
    Ubuntu's `nvidia-utils` packages load `nvidia-uvm` at boot through udev (`71-nvidia.rules`),
    so the files are there anyway. Elsewhere (the `.run` installer, RHEL/Rocky), either install
    the `nvidia-modprobe` package, or make the files at boot, e.g. with a oneshot systemd unit
    that runs `nvidia-modprobe -u -c=0` (or `modprobe nvidia-uvm` where udev makes the file).
  - **The GUI instance** keeps the device files it had at its first start: files made later,
    say by a CUDA program run on the host, reach it only after it ends completely (`cwrap stop`,
    then start again). An app or `--gui` shell that joins a running instance does not add them.

Checked with `tests/verify-host.sh --gui` on Ubuntu 22.04 (podman 3.4), 24.04, 26.04 and Rocky 9,
with and without subordinate ids, and on an IT-managed Ubuntu 22.04 workstation. `cwrap doctor`
shows what the computer offers.

### IT-managed computers

- **Packages to ask IT for:** `podman`, `slirp4netns` (Ubuntu 22.04: its podman 3.4 has no pasta)
  or `passt`, and `catatonit`; `install.sh` lists what is missing.
- **Directory-service accounts** (AD/SSSD) usually have no subordinate ids. cwrap then uses
  podman's single-id mode; nothing needs to be configured.
- **Homes on NFS:**
  - The whole sandbox base moves to the first usable local directory of `[sandbox]
    local_candidates` (`/var/tmp/$USER` by default). Live binds mount nothing on the host,
    so nothing gets stuck on NFS.
  - **podman's own storage** must not be on NFS either: podman sets it up for every command, even
    without images, and fails there. By default it is in `~/.local/share/containers`. When a user
    has no `~/.config/containers/storage.conf` and that place is on a network filesystem,
    `install.sh` writes one with `graphroot = <first usable local_candidates>/containers/storage`
    (e.g. `/var/tmp/$USER/containers/storage`).
  - With podman older than 4 (Ubuntu 22.04's 3.4), or where the kernel does not let normal users
    make overlay mounts on that disk (tried with `podman unshare`; without podman, kernels before
    5.13), the file also sets `mount_program = fuse-overlayfs`, and `install.sh` asks for the
    package `fuse-overlayfs`.
  - An existing `storage.conf` is never changed. If it puts the storage on NFS, `install.sh` and
    `cwrap doctor` say so; the user (or IT) sets `graphroot` to a local disk.
  - The file is in the shared home, so it applies on every computer: each needs that local
    directory (or one it can create). `cwrap doctor` shows where the storage is.
- **No root, no AppArmor profile, no setuid helper** is needed beyond the packages.

**Trying it next to the main installation:** a second checkout of the branch on the share, with
its own `group.ini` and `apps/`, leaves everybody else on the main one. Testers run that checkout's
`install.sh`, which links their `~/.local/bin/cwrap` to it. Running the main one's `install.sh`
switches them back.

## Laptops

A laptop gets its own copy, made and updated with rsync over ssh from a computer that has the
share mounted:

```bash
rsync SERVER:/net/group/software/cwrap/install.sh /tmp/
bash /tmp/install.sh --local --from SERVER:/net/group/software/cwrap
```

- The copy goes to `~/.local/opt/claude-wrap` (`--local DIR` for another place). Only the
  current app versions are copied (about 1.3 GB as images). A user with `[apps] prefer = dir`
  gets the unpacked directories (about 2.5 GB) when the share has them: fetch with
  `--format both` (or `[admin] format = both`) to offer that. Unpacked apps on a laptop's local
  disk may start faster than through squashfuse.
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
cwrap doctor                     # host packages, podman, GUI tree, apps, sandbox start, DNS, identity
tests/verify-host.sh             # end-to-end isolation checks in a throwaway profile
tests/verify-host.sh --gui       # also the GUI instance (an xpra tray icon appears briefly)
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
  podman, `xpra.log` (the GUI helper: the X server and xpra, cleared at the next start). They stay until logout.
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
