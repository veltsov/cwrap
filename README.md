> **Disclaimer:** cwrap is an independent project. It is not affiliated with, endorsed by or
> supported by Anthropic. Claude, Claude Code and Claude Desktop are products of Anthropic; cwrap
> only runs them in a sandbox.

# cwrap: Claude Desktop, Claude Code and VS Code in a sandbox

cwrap runs Claude Desktop, Claude Code, VS Code, Firefox and any command-line tool in a
lightweight sandbox on Linux (Ubuntu 22.04 to 26.04, RHEL 9 and its clones). Programs in the
sandbox see their own home directory, not yours, and only the project directories you give them. Their windows appear
on your desktop as usual, with a magenta frame and `[cwrap]` in the title.

It is built on rootless [podman](https://podman.io) and [xpra](https://xpra.org) (for the
windows). There is no container image for the apps: the sandbox uses your computer's own system,
read-only, so it starts quickly and needs no extra disk space beyond the sandbox's home. (cwrap 0.2
also had a runtime built on [bubblewrap](https://github.com/containers/bubblewrap); it ended there.)

This guide is for users. Maintainers of the shared installation read [docs/ADMIN.md](docs/ADMIN.md);
what the sandbox protects and what it does not is in [docs/SECURITY.md](docs/SECURITY.md).

## What the sandbox does

- **Its own home.** The sandbox home (by default `~/cwrap/default/home`) appears at your home's
  path, so programs find `~/.claude`, `~/.config` and so on as usual, but your real home with its
  SSH keys, browser profiles, mail and documents is not there.
- **Your project, and nothing else.** The directory you start cwrap in is available at its own
  path, read-write. More directories can be added in the configuration, or live with
  `cwrap bind`.
- **The system is read-only.** `/usr` and `/etc` come from your computer; nothing in the sandbox
  can change them. `/tmp` is the sandbox's own.
- **Separate processes, environment and session bus.** Sandboxed programs cannot see or signal
  your other programs, get none of your environment variables (SSH agent, tokens), and talk to
  their own D-Bus, not to your desktop's.
- **Its own display.** Graphical programs draw on a private display inside the sandbox; xpra
  shows their windows on your desktop. They cannot read your screen or your keystrokes in other
  windows. The clipboard is shared (configurable).
- **Sign-ins stay inside.** Claude Desktop and VS Code keep their logins in a keyring inside the
  sandbox, unlocked automatically.

- **Its own network.** Programs reach the internet, but not services that listen only on your
  computer (`localhost` ports, such as a Jupyter server or a database).

See [docs/SECURITY.md](docs/SECURITY.md) for the details and the limits.

## Install

You need a graphical session (Ubuntu, or RHEL 9 and its clones) and the cwrap installation,
either on the group's network share or as a copy on your laptop.

**On a computer with the share mounted** (here: `/net/group/software/cwrap`):

```bash
/net/group/software/cwrap/install.sh
```

The installer

1. checks the system packages cwrap needs (podman, passt or slirp4netns, catatonit, squashfuse,
   dbus, gnome-keyring, ...) and offers to install missing ones. This works without root rights if you
   are the computer's primary user; otherwise ask IT to install the listed packages. Your
   computer needs no xpra: it comes with the installation.
2. checks that the sandbox can run (rootless podman; the message says what is missing). When your
   home is on NFS and podman has no configuration of yours yet, it moves podman's storage to the
   local disk (`~/.config/containers/storage.conf`),
3. links the `cwrap` command into `~/.local/bin` (or `~/bin`),
4. writes where your sandboxes are stored to your configuration file (`~/cwrap`, or a local disk
   such as `/var/tmp/$USER/cwrap` when your home is on NFS; `--cwrap-base` to choose), so they stay there,
5. runs `cwrap init`: creates the sandbox home, generates an SSH key for the sandbox and installs
   Claude Code into the sandbox home,
6. adds **Claude (cwrap)**, **VS Code (cwrap)** and **Firefox (cwrap)** to your application menu.

Options (all can be changed later with `cwrap config set`, see [Configuration](#configuration)):

| option | meaning |
|---|-----|
| `--cwrap-base DIR` | where cwrap stores the sandboxes, instead of `~/cwrap` (or a local disk when your home is on NFS) |
| `--default-home DIR` | the sandbox home of the default profile, e.g. one you already have |
| `--clipboard MODE` | `both` (default), `to-sandbox`, `from-sandbox` or `off` |
| `--no-menu` | no application menu entries |
| `--no-packages` | only report missing packages |

**On a laptop** (a local copy that you update yourself; the share must be reachable through a
server you can `ssh` to):

```bash
rsync SERVER:/net/group/software/cwrap/install.sh /tmp/
bash /tmp/install.sh --local --from SERVER:/net/group/software/cwrap
```

This copies cwrap and the current app versions (about 1.3 GB) to `~/.local/opt/claude-wrap` and
installs from there. Update it later with `cwrap self-update`.

The apps come as squashfs images, mounted with squashfuse: much faster on a network share. On a
laptop's local disk the unpacked directories may start a little faster. If the share has them too
(the admin fetched with `--format both`), choose them before the copy:

```bash
mkdir -p ~/.config/cwrap && printf '[apps]\nprefer = dir\n' >> ~/.config/cwrap/cwrap.ini
```

`[apps] prefer` is `auto` (the image when squashfuse is installed, else the directory), `squashfs`
or `dir`. cwrap warns when the form you prefer is missing and it uses the other one.

Afterwards check that everything is in place:

```bash
cwrap doctor
```

Each line is `OK`, `WARN` (works, but read it) or `FAIL` (must be fixed).

## First steps

**Claude Code** (command line), in a project directory:

```bash
cd ~/projects/thesis
cwrap claude
```

**Claude Desktop**: start *Claude (cwrap)* from the application menu, or `cwrap desktop`. The
first start takes a few seconds longer: cwrap starts the profile's *GUI instance* (the private
display, session bus and keyring) and an xpra icon appears in your system tray.

To sign in, Claude Desktop opens the sandbox's own Firefox. Sign in there; the final
"Open Claude" link takes you back to Claude Desktop. You can also open the browser yourself:

```bash
cwrap browser https://claude.ai
cwrap browser --clipboard        # open the web address you copied
```

**VS Code**, for a project:

```bash
cwrap code ~/projects/thesis
```

**A shell** in the sandbox, to look around or to run tools:

```bash
cwrap shell
```

The prompt starts with `[cwrap]` (`[cwrap:NAME]` in other profiles), and so does the terminal
window's title, so you always know where you are.

## Everyday use

### Commands

| command | what it does |
|---|---|
| `cwrap claude [ARGS]` | Claude Code |
| `cwrap desktop` | Claude Desktop |
| `cwrap code [PATH...]` | VS Code |
| `cwrap browser [URL]` | the sandbox's Firefox (`--clipboard`: the address you copied) |
| `cwrap shell [ARGS]` | interactive login shell; ARGS go to the shell: `cwrap shell -c 'CMD'` runs one command line |
| `cwrap run CMD [ARGS]` | run a program |
| `cwrap status` | what runs (each sandbox with its directories and live binds), memory use |
| `cwrap stop` | quit the GUI instance (apps may ask to save) |
| `cwrap stop NAME` | end one shell or other sandbox, named as in `cwrap status` (e.g. a shell whose terminal you lost) |
| `cwrap bind DIR` | make a directory visible in a running sandbox |
| `cwrap doctor` | check the computer and the sandbox |
| `cwrap config show` | the effective configuration |
| `cwrap help` | all commands and options |

Options go before the command, e.g. `cwrap --profile lab shell`, `cwrap --gpu run nvidia-smi`,
`cwrap --net none run python3 analyse.py`. Everything after `shell`, `run`, `claude`, `desktop` and
`code` goes to the program: in `cwrap desktop --gpu`, `--gpu` is an argument of Claude Desktop.
cwrap warns when such an argument looks like one of its own options.

### Your directories

- The directory you start a command in is mounted read-write at its own path (`--cwd-ro` for
  read-only, `--no-cwd` for none). Your home itself and the directories that hold credentials
  (`~/.ssh`, `~/.gnupg`, `~/.config`, ...) are never mounted; started from there, cwrap uses the
  sandbox's own directory of that name.
- More directories, always available: `[mounts]` or `[bind]` in the configuration (see below),
  or for one command `--ro PATH`, `--rw PATH`, `-v SRC:DST:ro`.
- Group directories such as `/net/group/programs` are usually already configured by the group
  (`cwrap config show` lists them).

### Adding a directory to a running sandbox

A running sandbox cannot get ordinary new mounts, so cwrap adds them *live*, into one running
sandbox. `cwrap code DIR` and `cwrap --gui shell` do this by themselves for the GUI instance when
the directory is not visible there yet. By hand:

```bash
cwrap bind ~/projects/other               # add to the GUI instance
cwrap bind --to shell-1a2b3c ~/data --ro  # add to another running sandbox, read-only
cwrap bind                                # list, per sandbox
cwrap unbind                              # take the latest one off again
cwrap bind -p ~/projects/thesis           # add now, and to [bind] for later sandboxes
cwrap bind --sync                         # running sandboxes follow changes of [bind]
```

- **Where it appears:** at its own path. System directories such as `/tmp` or `/opt` appear as
  `/wrk/<their full path>` instead; `cwrap bind DIR NAME` makes it `/wrk/NAME`. `--ro` makes it
  read-only. Nothing is mounted on your computer itself.
- **Which sandbox:** the GUI instance, or the one `--to` names. `cwrap status` shows the names of
  the running sandboxes (`shell-1a2b3c`, `run-...`, `gui-...`). Sandboxes started later do not get
  it; one started in that directory has it anyway.
- **How long:** until `cwrap unbind` or the end of that sandbox (`cwrap stop` for the GUI
  instance).
- **Keeping it:** the `[bind]` entries of the configuration are binds made at the start of every
  sandbox of the profile: `cwrap bind` lists them (marked `config`) and `cwrap unbind` takes them
  off like any other. `-p` (`--persistent`) writes a bind into `[bind]` of the profile file
  (`~/.config/cwrap/profiles/PROFILE.ini`; `default.ini` is created if needed): `cwrap bind -p DIR`
  adds `DIR = rw` (or `ro`), `cwrap bind -p DIR NAME` adds `NAME = DIR`. With no GUI instance
  running it only writes the file. `cwrap unbind -p ...` takes the bind off and removes its line
  from the profile file, with a warning if it is not there (lines in `cwrap.ini` or `group.ini`
  stay as they are). After editing `[bind]` by hand, `cwrap bind --sync` brings the running
  sandboxes in line (`--to` for one of them): it unbinds what is no longer configured and binds
  what is new. Live binds of your own stay.
- **Stacked:** each bind lies on top of what is there, also on earlier binds. A parent directory
  bound by mistake over `~/projects/thesis/task1` is undone with `cwrap unbind`, and the earlier
  bind is visible again unchanged. `cwrap bind` numbers the binds of each sandbox;
  `cwrap unbind N` (or `DIR`, `NAME`) takes out a particular one, and `--all` all of them.
- **Read-only stays read-only unless you agree.** Binding a directory read-write over read-only
  ones (configured `[mounts]` or earlier `--ro` binds) asks first, because they become writable in
  that sandbox. Without a terminal (a menu launch, a script) it is refused; `cwrap --cover-ro bind
  ...` allows it. Binding read-only over writable directories gives a warning.

### The GUI instance

Claude Desktop, VS Code and the browser of one profile run together in its *GUI instance*. It
starts with the first of them and keeps running in the background; the xpra tray icon shows it.

- **Stopping:** `cwrap stop`. The apps are asked to close, as if you closed their windows, so
  they can ask whether to save. If windows stay open, a dialog offers to wait, quit anyway or
  cancel. `cwrap stop --force` ends everything at once (when something is broken; unsaved work
  is lost).
- **Disconnect in the tray menu** does not stop the sandbox: the windows come back at once and
  a dialog asks whether to quit the sandbox (*Keep running* is the default).
- **Idle stop:** when no app or shell of the profile has run for 15 minutes, the instance ends
  by itself (`[gui] idle_stop`). Background jobs (`nohup ...`) count as running.
- Shells and commands join it with `--gui`: `cwrap --gui shell` runs in the same environment as
  the apps (display, keyring, `/tmp`). Without `--gui`, `shell`, `run` and `claude` start a
  separate, short-lived sandbox with the same home.
- **Options of the start:** `--gpu`, `--net` and the mount options (`--ro`, `--rw`, `-v`,
  `--cwd-ro`) take effect only when the instance starts. An app or `--gui` shell started while it
  runs joins it as it is, and cwrap warns that such options may have no effect. To change them:
  `cwrap stop`, then start again; to add a directory at once: `cwrap bind DIR`. The same goes
  for GPU device files missing at the instance's start (e.g. `/dev/nvidia-uvm` right after a
  reboot, see docs/ADMIN.md): they are not available in it until `cwrap stop` and a new start.
- **Ending one shell:** `cwrap status` lists every running sandbox of the profile by name
  (`shell-1a2b3c`), with the time it started; `--gui` sessions are listed under the GUI instance.
  `cwrap stop shell-1a2b3c` (or just `cwrap stop 1a2b3c`) ends that one: its program gets SIGHUP,
  as when its terminal window closes, and is killed if it still runs after 10 seconds
  (`--force`: at once). The GUI instance and the other sandboxes keep running.
- Behind the scenes the instance is three containers: the desktop sandbox where the apps run, a
  GUI helper with the private display and the xpra server, and the xpra client, which alone can
  reach your display. `cwrap status` shows the instance as one.

### Reaching a server on your computer (an MCP server, say)

The sandbox has its own network, so `localhost` inside it is the sandbox's own: a server you run on
your computer (an MCP server, Jupyter, a database) is not reachable from it. List the ports it may
reach in `[forward]`:

```ini
[forward]
8765 = 8765                    ; localhost:8765 in the sandbox -> localhost:8765 on your computer
3000 = 127.0.0.1:3001          ; another port number on your computer
9000 = server.example.org:443  ; another computer
```

Inside, the server then has the same address as outside, so Claude Code in the sandbox is set up
with the same command, e.g. `claude mcp add --transport http NAME http://localhost:8765/mcp`.

- Only the listed ports are reachable; everything else on your computer's `localhost` stays closed.
  Anything in the sandbox can use these servers (and their tools).
- Sandboxes started after a change get it; the GUI instance at its next start (`cwrap stop`).
- `cwrap doctor` lists the forwards and says whether something answers there; it works with
  `--net none` too.
- Not needed with `[network] mode = host`, where `localhost` is your computer's anyway.

### Clipboard

By default copy and paste work in both directions. `cwrap config set gui.clipboard to-sandbox`
lets text only into the sandbox (`from-sandbox`, `off` likewise); it takes effect at the next
start of the GUI instance.

## Profiles

A *profile* is a separate sandbox: its own home, `/tmp`, GUI instance, keyring and live binds.
Without `--profile`, cwrap uses the profile `default`.

```bash
cwrap --profile lab shell
export CWRAP_PROFILE=lab                 # for this terminal
cwrap config set general.profile lab     # your default
```

A profile other than `default` needs a file `~/.config/cwrap/profiles/NAME.ini` (it may be
empty). Several profiles can run at the same time; each GUI instance has its own tray icon and
its windows say `[cwrap:NAME]`. `cwrap --profile lab menu install` adds menu entries for it.

## Configuration

Settings come in layers, later ones win:

1. built-in defaults,
2. the group's `group.ini` in the installation,
3. `~/.config/cwrap/cwrap.ini`: yours, for all profiles,
4. `~/.config/cwrap/profiles/NAME.ini`: one profile,
5. command-line options.

`cwrap config show` prints the result and where each value comes from. Change a value with an
editor, or with

```bash
cwrap config set SECTION.KEY VALUE                  # in cwrap.ini
cwrap --profile NAME config set SECTION.KEY VALUE   # in the profile's file
```

Frequently used settings (the comments in `~/.config/cwrap/cwrap.ini` describe more):

```ini
[sandbox]
base = auto             ; where sandboxes are stored: auto = ~/cwrap (local disk if home is on NFS)
home = home             ; the profile's sandbox home: relative to <base>/<profile>, or absolute

[mounts]
~/projects/thesis = rw  ; always visible: DST = [SRC] ro|rw
/data = /net/group/data/2026 ro

[bind]
papers = ~/Documents/papers ro   ; bound at every start, as /wrk/papers: NAME = DIR [ro]
~/projects/other = rw            ; at its own path, as cwrap bind DIR puts it: DIR = rw|ro

[links]
/group = /net/group   ; a symlink inside the sandbox

[copy_from_host]
items = .config/mc .vimrc .tmux.conf   ; copied once from your real home (again: cwrap sync-config)

[env]
EDITOR = vim            ; variables inside the sandbox (empty value: pass yours through)

[gui]
clipboard = both        ; both | to-sandbox | from-sandbox | off
idle_stop = 15m         ; 30m, 2h, never

[gpu]
mode = off              ; on: NVIDIA and DRI devices in the sandbox (or cwrap --gpu)

[general]
option_warnings = yes   ; no: no warnings about cwrap options after the command or without effect

[network]
mode = auto             ; isolated (podman default) | host: also localhost ports | none (or cwrap --net none)

[forward]
8765 = 8765             ; the sandbox's localhost:8765 reaches your computer's localhost:8765

[systemd]
MemoryMax = 8G          ; limits for everything of the profile together
```

Your shell settings: the sandbox home has its own `~/.bashrc` (and `~/.zshrc` if you use zsh);
put what you need there, or list the files in `[copy_from_host]`. Files in `~/.bashrc.d/` and
`~/.zshrc.d/` of the sandbox home are read as well.

## Where things are

| what | where |
|---|----|
| your configuration | `~/.config/cwrap/cwrap.ini`, `~/.config/cwrap/profiles/NAME.ini` |
| sandbox home, /tmp | `~/cwrap/PROFILE/home`, `~/cwrap/PROFILE/tmp` (or on local disk, see `cwrap doctor`) |
| logs of the GUI instance | `$XDG_RUNTIME_DIR/cwrap/PROFILE/instance.log`, `client.log` (xpra client), `xpra.log` (xpra server; cleared at the next start) |
| logs of the apps | `~/.cache/cwrap/{desktop,code,browser}.log` in the sandbox home |
| the GUI instance as a service | `systemctl --user status cwrap-PROFILE` |

The sandbox's SSH key is `~/.ssh/id_ed25519.pub` in the sandbox home; register it where the
sandbox needs access (GitHub, GitLab), and only there.

## Troubleshooting

Start with `cwrap doctor` (with `--profile` for other profiles) and `cwrap status`.

- **podman does not start** (`cwrap doctor`): podman, passt or slirp4netns, and catatonit must be
  installed. The apps come as squashfs images and need `squashfuse`. Without subordinate ids (`/etc/subuid`, often missing for directory-service accounts)
  cwrap uses podman's single-id mode, which works too.
- **`podman ps` shows containers named `cwrap-PROFILE-...`**: they belong to cwrap. After a crash,
  `cwrap stop --force` removes them; the next start does as well.
- **No window appears, but the app runs, or windows flicker** (`cwrap status` shows it): look for
  errors in `client.log` and `xpra.log` (see above). `cwrap stop`, then start the app again.
  "Authorization required" in `client.log`, or cwrap saying your display refuses its GUI helper:
  cwrap takes your display's cookie from `$XAUTHORITY` (`xauth list` shows it); start cwrap from a
  terminal of your desktop session.
- **On a Wayland desktop** (the default of Ubuntu's GNOME) xpra shows the apps as a Wayland client. Note that there is no xpra tray icon in this mode,
  and xpra's Wayland support is work-in-progress. If keys or windows
  misbehave, log in to an X11 session ("Ubuntu on Xorg", from the gear icon at the login screen).
- **Something hangs or the tray icon is gone:** `cwrap stop --force`, then start again.
- **cwrap says your desktop keyring cannot be used:** it keeps the sandbox keyring's password
  there. Cancel shows how to fix the desktop keyring (unlock it, or make its password your login
  password); or let cwrap keep the password in a file (`[desktop] keyring = file` does that without
  asking), which a copy of your home folder exposes.
- **Claude Desktop asks to sign in every time, or the keyring asks for a password:**
  `cwrap keyring status`; `cwrap keyring reset` starts a new, empty keyring (sign in again).
- **A directory is missing in the sandbox:** `cwrap config show` (`[mounts]`), `cwrap bind`,
  or start from that directory.
- **Settings seem ignored:** `cwrap config show` tells which file a value comes from; warnings
  about unknown keys point to typos. GUI settings take effect at the next start of the GUI
  instance (`cwrap stop`).
- **`--dry-run`** shows what a command would do without doing it (for `shell`/`run`/`claude`:
  the full podman command line).

## License and other software

cwrap itself is released under the [MIT License](LICENSE). It contains no code of the programs
below; it downloads them at installation or `cwrap admin fetch` time, from their publishers, and
runs them. Each comes under its own license:

| software | license | where it comes from |
|---|---|---|
| [Debian](https://www.debian.org) (trixie) | mostly free software licenses (DFSG), per package | base of the GUI tree (`image/gui/Containerfile`): xpra and its X server are installed into it with apt |
| [xpra](https://xpra.org) | GPL-2.0-or-later | GUI tree (server) and the host's xpra client, from xpra.org's packages |
| Xorg server and its dummy video driver | MIT/X11 | GUI tree, from Debian and xpra.org |
| [podman](https://podman.io), passt/slirp4netns, catatonit | Apache-2.0, GPL-2.0-or-later | the host's own packages |
| [squashfuse](https://github.com/vasi/squashfuse), squashfs-tools | BSD-2-Clause, GPL-2.0-or-later | the host's own packages |
| Claude Desktop, Claude Code | proprietary (Anthropic's terms) | Anthropic's download servers |
| Visual Studio Code | proprietary (Microsoft's license for the binary build) | Microsoft's update server |
| Firefox | MPL-2.0 (with Mozilla's trademark terms) | Mozilla's release server |

The GUI trees and app versions that `cwrap admin fetch` puts into an installation contain this
software. Passing the trees or images of installed applications on to others is not needed for
running this software and best avoided. Otherwise, such distribution must follow those licenses (for
xpra and the Debian packages under the GPL, that includes offering their source code; Claude Desktop
and VS Code may not be redistributed at all without their publishers' permission).
