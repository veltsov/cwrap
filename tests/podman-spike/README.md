# podman-backend feasibility spike

These throwaway checks decide whether cwrap can run its sandboxes as rootless podman containers whose root is the host system. The setup:

- an empty skeleton `--rootfs`;
- host `/usr` and `/etc` bound read-only;
- generated passwd/group files;
- an isolated network (pasta, or slirp4netns on podman 3.x);
- live and in-place binds, as cwrap does with bwrap.

Nothing here is used by cwrap itself.

| File | What |
|---|---|
| `spike.sh` | Tests T1–T4 and T6, with T5 auto-detected; prints a PASS/FAIL table. Log in `~/cwrap-spike.log`. |
| `inject.py` | T6 helper: bind a host directory into a running container with `open_tree` + `move_mount` (no bindfs). |
| `t5-single-id.sh` | Runs `spike.sh` as a user **without subordinate ids**. It first checks that podman really has a single-id mapping. |
| `make-test-user.sh` | `sudo` helper: creates a throwaway user `cwraptest` without subuid/subgid entries, with your ssh key and the kit. |

## Running on another machine

Copy the kit from the repository root:

```bash
ssh HOST mkdir -p cwrap-spike-kit
```

```bash
scp tests/podman-spike/{spike.sh,inject.py,t5-single-id.sh} lib/host/nsbind.py HOST:cwrap-spike-kit/
```

Then run the spike there as a normal user:

```bash
ssh HOST bash cwrap-spike-kit/spike.sh
```

As a user without subordinate ids (for example on an IT-managed machine), run the single-id variant instead:

```bash
bash cwrap-spike-kit/t5-single-id.sh
```

To get a throwaway test user on a machine where you have sudo:

```bash
sudo tests/podman-spike/make-test-user.sh
```

```bash
ssh cwraptest@localhost bash cwrap-spike-kit/t5-single-id.sh
```

```bash
sudo userdel -r cwraptest
```

## Tests

- **T1. Worker.** The container starts from the skeleton root. `id` and `getent` come from the generated passwd. The home and `/tmp` are writable, `/usr` is read-only, and host tools work.
- **T2. Network.** DNS works, HTTPS to api.anthropic.com works, and these are not reachable:
  - the host's 127.0.0.1;
  - the gateway and `host.containers.internal`;
  - host abstract unix sockets, including X11's `@/tmp/.X11-unix/X0`.
- **T3. Propagation.** bindfs under `<base>/wrk` on the host, after the start, appears in `/wrk` inside (`rslave`).
- **T4. In-place bind.** `lib/host/nsbind.py` runs unchanged through `podman unshare nsenter -t PID -m -p`. It binds `/wrk/<path>` at the real path, and read, write and unbind are checked. The `podman exec --privileged --user 0` fallback is also tried.
- **T5. Single-id.** The same tests as a user without subordinate ids. Run it with `t5-single-id.sh`.
- **T6. Injection without bindfs.** A host directory is mounted at its own path inside the running container with `open_tree(OPEN_TREE_CLONE)`, `setns` and `move_mount`, run as root of podman's rootless user namespace. The test also checks:
  - that the host shows no mount;
  - an unbind while a process has its working directory there;
  - a read-only variant (`inject.py --ro`).

## Layout lesson (found on podman 3.4, kept everywhere)

A mount made after the start reaches a running container only when two things hold:

- the `/wrk` source is on a **disk** mount, not under `/run/user`;
- that mount is **not the one holding the `--rootfs` directory**. crun makes the rootfs's mount private inside the container.

So the empty skeleton root lives on the runtime tmpfs. The sandbox home, `/tmp` and `/wrk` live on the storage base on disk.

## No FUSE mounts on NFS

Unmounting a FUSE mount whose mount point is on NFS is unreliable, and podman's storage must be local. So, as in csbx, nothing of the base stays on NFS. When the home is on a network filesystem, the **whole base** moves to the first usable local candidate, taken from cwrap's `[sandbox] local_candidates` (normally set in `group.ini`):

- `/l/$USER`, then `/var/tmp/$USER`;
- the directory must be mode 0700, owned by you, and not a symlink;
- `SPIKE_BASE=DIR` overrides the choice.

T6 avoids the problem entirely:

- the injected mount exists only in the container's mount namespace, so nothing is ever mounted on the host;
- it is detached lazily, even while in use, and disappears with the container;
- `--ro` makes it read-only with `mount_setattr`.
