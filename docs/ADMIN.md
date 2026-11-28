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
    xpra/CODENAME/VERSION/   current       (one per Ubuntu release: jammy, noble)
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

`admin fetch` downloads about 450 MB (2 GB unpacked). Every download is checked against the
publisher's SHA-256 checksum:

| app | source |
|---|--------|
| Claude Desktop | Anthropic's apt repository (`downloads.claude.ai`), checksum from its package index |
| VS Code | Microsoft's update service (`update.code.visualstudio.com`); updates inside are switched off |
| Firefox ESR | Mozilla (`ftp.mozilla.org`), checked against `SHA256SUMS`; a policy file switches off its own updates. Only used when the computer has no usable Firefox (Ubuntu's is a snap, which cannot run inside the sandbox) |
| xpra | xpra.org's package repository, for each Ubuntu release in `[admin] xpra_codenames`. Only used when the computer's own xpra is missing or older than 5 (Ubuntu 22.04 has 3.1) |

Claude Code is not part of the installation: it installs itself into each sandbox home and
updates itself there.

Files are written readable for everybody (umask 022) and owned by the person who fetched them.

## Updating

```bash
cd /m/phys/rota/software/cwrap && git pull                   # cwrap itself
/m/phys/rota/software/cwrap/bin/cwrap admin fetch --check    # what is newer
/m/phys/rota/software/cwrap/bin/cwrap admin fetch all        # get it
```

`admin fetch APP...` updates single apps (`claude-desktop`, `vscode`, `firefox`, `xpra`). A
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
local_candidates = /l/$USER /var/tmp/$USER   ; local disks for sandboxes when homes are on NFS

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
xpra_codenames = jammy noble                 ; Ubuntu releases to fetch xpra for
keep = 3
```

- **`[mounts]`**: `DST = [SRC] ro|rw`. Do not mount whole homes or directories with
  credentials; cwrap refuses the usual ones (`~/.ssh`, `~/.gnupg`, ...).
- **`[systemd]`**: resource limits (`Memory*`, `Tasks*`, `CPU*`, `IO*`) apply to everything of
  one user's profile together. On Ubuntu 22.04 the user's systemd only controls memory and the
  number of tasks; CPU and IO limits need delegation by the administrator (`cwrap doctor` warns).
- **`[admin] xpra_codenames`**: without it, `admin fetch` gets xpra only for the release of the
  computer it runs on. `cwrap admin` shows which releases are covered and where the setting comes
  from.

## Host requirements

`install.sh` checks these and offers to install the missing ones with `aptdcon` or `pkcon`
(on Aalto computers the primary user may do this without root):

| package | needed for |
|------|------|
| bubblewrap | the sandbox |
| xvfb, xauth | the sandbox's private display |
| dbus | the sandbox's private session bus |
| gnome-keyring, libsecret-tools | the sandbox keyring (Claude Desktop's sign-in) |
| python3-gi, gir1.2-gtk-3.0, python3-gi-cairo, python3-cairo, python3-pil | xpra's windows and cwrap's dialogs |
| bindfs (recommended) | live binds (`cwrap wrkbind`, `cwrap code DIR`) |
| rsync (recommended) | laptop copies and `cwrap self-update` |
| xclip (recommended) | `cwrap browser --clipboard` |

The computer must run systemd with a user session (every Ubuntu desktop does): each GUI instance
is a user service `cwrap-PROFILE.service`.

### Ubuntu 24.04: user namespaces

Ubuntu 24.04 restricts unprivileged user namespaces with AppArmor
(`kernel.apparmor_restrict_unprivileged_userns = 1`); bubblewrap then fails with
"setting up uid map: Permission denied". The fix is an AppArmor profile that allows them for
bubblewrap only, installed by an administrator as `/etc/apparmor.d/bwrap`:

```
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
```

and loaded with `sudo apparmor_parser -r /etc/apparmor.d/bwrap`. (This has not been tried on a
24.04 machine of the group yet; `install.sh` and `cwrap doctor` detect the restriction.)

## Laptops

A laptop gets its own copy, made and updated with rsync over ssh from a computer that has the
share mounted:

```bash
rsync SERVER:/m/phys/rota/software/cwrap/install.sh /tmp/
bash /tmp/install.sh --local --from SERVER:/m/phys/rota/software/cwrap
```

- The copy goes to `~/.local/opt/claude-wrap` (`--local DIR` for another place). Only the
  current app versions are copied (about 2 GB), and xpra only for the laptop's Ubuntu release.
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
cwrap doctor                     # host packages, xpra, apps, sandbox start, DNS, identity
tests/verify-host.sh             # end-to-end isolation checks in a throwaway profile
tests/verify-host.sh --gui       # also the GUI instance (an xpra tray icon appears briefly)
```

`verify-host.sh` uses a scratch profile with a fake home under `~/.cache`; it does not touch the
user's profiles or keyring and removes everything at the end. Run it on each new Ubuntu release
and after larger cwrap changes. The unit tests (`python3 -m unittest tests/test_cwrap.py`) need
no sandbox at all.

## When users report problems

- `cwrap doctor` and `cwrap status` on their computer, with their `--profile`.
- Logs: `$XDG_RUNTIME_DIR/cwrap/PROFILE/instance.log` (sandbox and xpra server) and `client.log`
  (the window client on the desktop); the apps log to `~/.cache/cwrap/` in the sandbox home.
- `systemctl --user status cwrap-PROFILE.service` shows whether the GUI instance runs.
- A stuck instance: `cwrap stop --force`.
- Accounts from AD/SSSD: inside the sandbox, `/etc/passwd` and `/etc/group` are generated files
  with the user and their groups (the SSSD socket is not available inside). They are refreshed
  when the user's groups change, at the latest after 7 days; `cwrap init --identity` refreshes
  them at once.
