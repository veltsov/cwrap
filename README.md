# cwrap: Claude Desktop, Claude Code and VS Code in a sandbox

cwrap runs Claude Desktop, Claude Code, VS Code, Firefox and any command-line tool in a
lightweight sandbox on Linux (Ubuntu 22.04 and 24.04). Programs in the sandbox see their own
home directory, not yours, and only the project directories you give them. Their windows appear
on your desktop as usual, with a magenta frame and `[cwrap]` in the title.

It is built on [bubblewrap](https://github.com/containers/bubblewrap) (the sandbox of Flatpak)
and [xpra](https://xpra.org) (for the windows). There is no container image: the sandbox uses
your computer's own system, read-only, so it starts quickly and needs no extra disk
space beyond the sandbox's home.

This guide is for users. Maintainers of the shared installation read [docs/ADMIN.md](docs/ADMIN.md);
what the sandbox protects and what it does not is in [docs/SECURITY.md](docs/SECURITY.md).

## What the sandbox does

- **Its own home.** The sandbox home (by default `~/cwrap/default/home`) appears at your home's
  path, so programs find `~/.claude`, `~/.config` and so on as usual, but your real home with its
  SSH keys, browser profiles, mail and documents is not there.
- **Your project, and nothing else.** The directory you start cwrap in is available at its own
  path, read-write. More directories can be added in the configuration, or live with
  `cwrap wrkbind`.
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

The network is shared with your computer (programs need the internet). See
[docs/SECURITY.md](docs/SECURITY.md) for the details and the limits.

## Install

You need a graphical Ubuntu session and the cwrap installation, either on the group's network
share or as a copy on your laptop.

**On a computer with the share mounted** (here: `/m/phys/rota/software/cwrap`):

```bash
/m/phys/rota/software/cwrap/install.sh
```

The installer

1. checks the system packages cwrap needs (bubblewrap, Xvfb, xpra's libraries, gnome-keyring,
   ...) and offers to install missing ones. This works without root rights if you are the
   computer's primary user; otherwise ask IT to install the listed packages.
2. checks that the sandbox can run (on Ubuntu 24.04 AppArmor may forbid it; the message says
   what IT has to allow),
3. links the `cwrap` command into `~/.local/bin` (or `~/bin`),
4. runs `cwrap init`: creates your configuration file and the sandbox home, generates an SSH key
   for the sandbox and installs Claude Code into the sandbox home,
5. adds **Claude (cwrap)**, **VS Code (cwrap)** and **Firefox (cwrap)** to your application menu.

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
rsync SERVER:/m/phys/rota/software/cwrap/install.sh /tmp/
bash /tmp/install.sh --local --from SERVER:/m/phys/rota/software/cwrap
```

This copies cwrap and the current app versions (about 2 GB) to `~/.local/opt/claude-wrap` and
installs from there. Update it later with `cwrap self-update`.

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
| `cwrap shell` | interactive shell; `cwrap shell -c 'CMD'` runs one command line |
| `cwrap run CMD [ARGS]` | run a program |
| `cwrap status` | what runs, memory use, live binds |
| `cwrap stop` | quit the GUI instance (apps may ask to save) |
| `cwrap wrkbind DIR` | make a directory visible in running sandboxes |
| `cwrap doctor` | check the computer and the sandbox |
| `cwrap config show` | the effective configuration |
| `cwrap help` | all commands and options |

Options go before the command, e.g. `cwrap --profile lab shell`, `cwrap --gpu run nvidia-smi`,
`cwrap --net none run python3 analyse.py`.

### Your directories

- The directory you start a command in is mounted read-write at its own path (`--cwd-ro` for
  read-only, `--no-cwd` for none). Your home itself and the directories that hold credentials
  (`~/.ssh`, `~/.gnupg`, `~/.config`, ...) are never mounted; started from there, cwrap uses the
  sandbox's own directory of that name.
- More directories, always available: `[mounts]` in the configuration, or for one command
  `--ro PATH`, `--rw PATH`, `-v SRC:DST:ro`.
- Group directories such as `/m/phys/rota/programs` are usually already configured by the group
  (`cwrap config show` lists them).

### Adding a directory to a running sandbox

A running sandbox cannot get ordinary new mounts, so cwrap adds them *live*. `cwrap code DIR` and
`cwrap shell --gui` do this by themselves when the directory is not visible yet; by hand:

```bash
cwrap wrkbind ~/projects/other          # add
cwrap wrkbind                           # list
cwrap wrkunbind ~/projects/other        # remove
```

The directory then appears

- at its **own path** in the GUI instance (Claude Desktop, VS Code, `--gui` shells), and
- as **`/wrk/<its full path>`** in all sandboxes of the profile, e.g.
  `/wrk/home/you/projects/other` (standalone shells already running see it only there).

The list marks each one `[own+wrk]` or `[wrk]`. System directories such as `/tmp` or `/opt`
only get the `/wrk` path. `cwrap wrkbind DIR NAME` makes it `/wrk/NAME` instead; `--ro` makes it
read-only.

Live binds are removed when the GUI instance stops. Binds made while no GUI instance runs stay
until `cwrap wrkunbind`, the end of the next GUI instance, or logout.

With `[sandbox] runtime = podman` (experimental), live binds work without bindfs, and nothing is
mounted on your computer. `cwrap wrkbind` mounts the directory directly inside each running sandbox
of the profile, at its own path (`[own+wrk]`) and under `/wrk`. Sandboxes started later get it from
the start. A sandbox that runs in the directory itself keeps its own mount, even after
`cwrap wrkunbind`. These binds stay until `cwrap wrkunbind` or logout.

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
- With `[sandbox] runtime = podman` (experimental), the instance runs as two containers: a GUI
  helper with xpra and nothing else, which alone can reach your display, and the desktop sandbox
  where the apps run, with the isolated network. Your computer needs no xpra. Your admin builds the
  helper once with `cwrap admin fetch gui`. Everything above works the same way.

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
/data = /m/phys/rota/data/2026 ro

[links]
/rota = /m/phys/rota    ; a symlink inside the sandbox

[copy_from_host]
items = .config/mc .vimrc .tmux.conf   ; copied once from your real home (again: cwrap sync-config)

[env]
EDITOR = vim            ; variables inside the sandbox (empty value: pass yours through)

[gui]
clipboard = both        ; both | to-sandbox | from-sandbox | off
idle_stop = 15m         ; 30m, 2h, never

[gpu]
mode = off              ; on: NVIDIA and DRI devices in the sandbox (or cwrap --gpu)

[network]
mode = host             ; none: no network at all (or cwrap --net none)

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
| logs of the GUI instance | `$XDG_RUNTIME_DIR/cwrap/PROFILE/instance.log`, `client.log` |
| logs of the apps | `~/.cache/cwrap/{desktop,code,browser}.log` in the sandbox home |
| the GUI instance as a service | `systemctl --user status cwrap-PROFILE` |

The sandbox's SSH key is `~/.ssh/id_ed25519.pub` in the sandbox home; register it where the
sandbox needs access (GitHub, GitLab), and only there.

## Troubleshooting

Start with `cwrap doctor` (with `--profile` for other profiles) and `cwrap status`.

- **`bwrap cannot create a user namespace`** (Ubuntu 24.04): AppArmor restricts user namespaces;
  IT must allow them for `/usr/bin/bwrap`. The installer and `cwrap doctor` say so.
- **No window appears, but the app runs** (`cwrap status` shows it): look for errors in
  `client.log` (see above). `cwrap stop`, then start the app again.
- **Something hangs or the tray icon is gone:** `cwrap stop --force`, then start again.
- **Claude Desktop asks to sign in every time, or the keyring asks for a password:**
  `cwrap keyring status`; `cwrap keyring reset` starts a new, empty keyring (sign in again).
- **A directory is missing in the sandbox:** `cwrap config show` (`[mounts]`), `cwrap wrkbind`,
  or start from that directory.
- **Settings seem ignored:** `cwrap config show` tells which file a value comes from; warnings
  about unknown keys point to typos. GUI settings take effect at the next start of the GUI
  instance (`cwrap stop`).
- **`--dry-run`** shows what a command would do without doing it (for `shell`/`run`/`claude`:
  the full bwrap command line).
