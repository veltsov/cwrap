# cwrap: possible future development

Ideas that were investigated or discussed but are not planned for now. Each entry says what was
tested, what it would take, and why it matters. Nothing here is a commitment.

## Diskless computers (experiment control)

The motivation: experiment-control computers that are completely diskless (Rocky 9, home and
everything else on NFS, `/tmp` and `/run/user` on tmpfs). If agents ever help with experiments
there, they need isolation. Two ways were tested on 2026-11-29, on a Rocky 9.9 VM with an NFS
mount at `/mnt/test`; both work.

### Option A: podman with its storage on tmpfs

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

**What implementation would take** (the smaller of the two options):
- Send cwrap's ~60 podman calls through one helper that adds `--root`/`--runroot` (and
  `--storage-driver vfs`) for a cwrap-private storage on tmpfs or local disk. The user's own
  `~/.config/containers` on the shared home stays untouched.
- Choose single-id mode automatically when the sandbox home or base is on a network filesystem.
  Today it needs `[podman] userns = single`.
- `doctor` hints for this setup. Also fix the wording: in forced single-id mode `doctor` says "no
  subordinate ids" even when the user has them.
- The app images (squashfs on the share, mounted with squashfuse in podman's namespace) work
  unchanged there: nothing of them is on the local disk.

### Option B: bwrap with the GUI tree (xpra 7 from podman's GUI tree)

The bwrap runtime of v0.2 needs xpra on the host. On RHEL 9 that is EPEL's xpra 5.0, which has no
mmap transfer and no h264 decoding (it works, but slower). xpra.org's el9 RPMs need python3.12 and
several extra packages, so bundling them like the Ubuntu .debs is awkward. Instead, bwrap can run
xpra from the same GUI tree (`apps/gui/VERSION`, Debian trixie with xpra 7.0) that the podman
runtime uses, as plain files, without podman.

**Spike** (scratch scripts, not in the repo): three bwrap sandboxes, as in the podman design:
- **helper:** Xvfb and the xpra server from the GUI tree; own IPC namespace, no network;
- **app sandbox:** the host's `/usr`, joined into the helper's IPC namespace so apps and Xvfb
  share memory (MIT-SHM);
- **client:** `xpra attach` from the GUI tree, host IPC, no network, to the host display.

**Result:** 11/11 checks on Ubuntu 22.04, 24.04, 26.04 and Rocky 9.9, both users, and on Rocky
with the GUI tree on NFS (helper start 0.8 s, 1.5 s from NFS):
- MIT-SHM round trip works in the joined namespace; a control with its own IPC namespace gets
  BadAccess, so the check is real;
- the host's SysV segments are not visible in the app sandbox;
- a GTK window from the app sandbox appears on the host display; the client is xpra 7.0 with mmap
  and no X errors.

**Key finding:** a plain `nsenter --ipc` into the helper is refused. bwrap nests two user
namespaces and the IPC namespace belongs to the outer one; `setns` to it needs CAP_SYS_ADMIN in
that owner and in the caller's own user namespace. The fix: open the helper's user namespace, get
its parent with the `NS_GET_PARENT` ioctl, `setns` into that outer user namespace, then into the
IPC namespace, then exec bwrap. cwrap 0.2 does this (`enter_outer_argv`) when joining a running
instance, so that code can be taken from v0.2. Consequence: the app sandbox's user namespace sits
inside the helper's, so the helper's processes (cwrap's own X server and xpra) have power over the app's
namespaces, not the other way round; apps get nothing over the helper or the host.

**What implementation would take** (the larger option): a bwrap version of the podman runtime's
helper/desktop/client logic. In return it removes `admin fetch xpra`, the host xpra settings
(`[admin] xpra_codenames`), the RHEL EPEL dependency and host packages (Xvfb, xauth, python3 cairo and
pillow, and xpra on RHEL).

### Open question

Which runtime should diskless computers use? bwrap is the natural lightweight tool there; podman
works too, with storage on tmpfs and single-id mode. Decide when there is a real use.

## Smaller items

- **Not tested by hand in v0.2** (known gaps): `ssh -X` sessions, the clipboard modes,
  `ask_keyring_password = yes` (pops up dialogs), the quit item in the xpra tray menu.
- **GUI tree trimming:** the tree is about 480 MB; locales, docs and unused codecs could go.
- **Host notifications/portals:** an optional `xdg-dbus-proxy`.
- **Shared Claude Code copy:** a pinned shared install instead of the per-user self-updating one.
- **The bwrap runtime:** v0.2 (master) is the last release with both runtimes. It was removed on
  the `podman-backend` branch (2026-11-30), before live binds became per sandbox. A future bwrap runtime would
  be rebuilt on the helper/worker model (option B above), not revived from v0.2.
  Its live binds would need injection instead of bindfs: enter the worker's outer user
  namespace, unshare a mount namespace (a copy of the host's, owned by it) to `open_tree` the host
  directory, then `move_mount` it into the worker. Untested.
