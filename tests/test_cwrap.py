#!/usr/bin/env python3
"""Unit tests for bin/cwrap. Run:  python3 -m unittest discover -s tests

The host is faked (FakeHost) where it matters; system paths like /usr, /etc and /run/systemd are
taken from the machine running the tests (Linux only)."""

import contextlib
import fcntl
import grp
import importlib.machinery
import importlib.util
import io
import json
import os
import pwd
import shutil
import signal
import socket
import subprocess
import tempfile
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("cwrap", os.path.join(HERE, "..", "bin", "cwrap"))
_spec = importlib.util.spec_from_loader("cwrap", _loader)
cw = importlib.util.module_from_spec(_spec)
_loader.exec_module(cw)


class FakeHost(cw.LinuxHost):
    def __init__(self, root, cwd=None, files=None, groups=(500, 1234), mountinfo=""):
        self.root = root
        home = os.path.join(root, "realhome")
        os.makedirs(home, exist_ok=True)
        super().__init__(env={"HOME": home, "USER": "alice", "PATH": os.environ.get("PATH", ""),
                              "LANG": "en_US.UTF-8", "TERM": "xterm", "SSH_AUTH_SOCK": "/leak",
                              "XDG_RUNTIME_DIR": os.path.join(root, "xrd")})
        os.makedirs(self.env["XDG_RUNTIME_DIR"], exist_ok=True)
        self.user = "alice"
        self._cwd = cwd or home
        self._files = files or {}
        self._groups = list(groups)
        self._mountinfo = mountinfo

    def cwd(self):
        return os.path.realpath(self._cwd)

    def read_mountinfo(self):
        return self._mountinfo

    def read_file(self, path):
        if path in self._files:
            return self._files[path]
        return super().read_file(path)

    def passwd_entry(self):
        return pwd.struct_passwd(("alice", "x", self.uid, 500, "Alice", "/home/alice", "/bin/bash"))

    def group_ids(self):
        return self._groups

    def group_entry(self, gid):
        names = {500: "alice", 1234: "physics-lab"}
        return grp.struct_group((names[gid], "*", gid, [])) if gid in names else None

    def git_identity(self):
        return "Alice", "alice@example.org"

    def timezone(self):
        return "Europe/Helsinki"

    # systemd is never asked for real: calls are recorded; answers come from self.systemd
    systemd = {}

    def run(self, argv, timeout=60, input_text=None):
        if argv and argv[0] in ("systemctl", "systemd-run"):
            self.__dict__.setdefault("calls", []).append(list(argv))
            for key, answer in self.systemd.items():
                if key in " ".join(argv):
                    return answer
            return 0, "", ""
        return super().run(argv, timeout, input_text)


class Base(unittest.TestCase):
    # what `podman info` would report (podman_caps), so that no test runs podman
    CAPS = {"version": "4.9.3", "pasta": True, "slirp4netns": True, "init": True,
            "cgroup_manager": "systemd", "oci_runtime": "crun"}

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cwrap-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def ctx(self, argv=("--dry-run", "shell"), ini="", host=None, **hostkw):
        host = host or FakeHost(self.tmp, **hostkw)
        ini_path = os.path.join(self.tmp, "cwrap.ini")
        with open(ini_path, "w") as fh:
            fh.write("[sandbox]\nbase = %s\n" % os.path.join(self.tmp, "sbx") + ini)
        args = cw.parse_args(["--config", ini_path] + list(argv))
        cfg = cw.load_config(host, args)
        ctx = cw.Context(host, cfg, args)
        ctx._podman_caps = dict(self.CAPS)
        ctx.apps = os.path.join(self.tmp, "apps")   # not the install's apps/ (whatever is fetched there)
        return ctx

    def mkdir(self, *parts):
        p = os.path.join(self.tmp, *parts)
        os.makedirs(p, exist_ok=True)
        return p


class MountOrderTest(Base):
    """The rule from the phase 0 DNS bug: no mount may be hidden by a later one on a parent path."""

    def assert_nothing_hidden(self, ctx, prog=("true",)):
        ctx.sbx.ensure()
        argv, info = cw.build_podman_argv(ctx, "run", list(prog), interactive=False)
        hidden = cw.hidden_ops(info["ops"], info["links"])
        self.assertEqual(hidden, [], "mounts hidden by later ones: %r" % hidden)
        return argv, info

    def test_default_layout(self):
        argv, info = self.assert_nothing_hidden(self.ctx())
        kinds = [(op.kind, op.dst) for op in info["ops"]]
        self.assertIn(("tmpfs", "/run"), kinds)
        # the resolv.conf directory, if it lives under /run, comes after the /run tmpfs
        rdir = os.path.dirname(os.path.realpath("/etc/resolv.conf"))
        if rdir.startswith("/run/"):
            self.assertGreater(kinds.index(("ro-bind", rdir)), kinds.index(("tmpfs", "/run")))
        # identity overlays come after /etc
        self.assertGreater(kinds.index(("ro-bind", "/etc/passwd")), kinds.index(("ro-bind", "/etc")))

    def test_nested_mounts_links_and_cwd(self):
        rota = self.mkdir("rota")
        programs = self.mkdir("rota", "programs")
        proj = self.mkdir("realhome", "proj")
        ini = ("[links]\n/rota = %s\n[mounts]\n%s = rw\n%s = ro\n/rota/programs = %s ro\n"
               % (rota, programs, rota, programs))
        ctx = self.ctx(ini=ini, cwd=proj)
        self.assert_nothing_hidden(ctx)

    def test_order_ops_fixes_wrong_input_order(self):
        ops = [cw.Op("ro-bind", "/run/systemd/resolve", "/run/systemd/resolve"), cw.Op("tmpfs", "/run")]
        self.assertEqual(len(cw.hidden_ops(ops)), 1)
        self.assertEqual(cw.hidden_ops(cw.order_ops(ops)), [])

    def test_link_resolution_in_order(self):
        links = [("/group", "/net/group")]
        ops = [cw.Op("ro-bind", "/group/x", "/src/x"), cw.Op("bind", "/net/group", "/src")]
        self.assertEqual(len(cw.hidden_ops(ops, links)), 1)
        self.assertEqual(cw.hidden_ops(cw.order_ops(ops, links), links), [])


class ConfigTest(Base):
    def test_layering_and_unknown_keys(self):
        ctx = self.ctx(ini="[network]\nmode = none\nbogus = 1\n")
        self.assertEqual(ctx.network(), "none")
        self.assertTrue(any("bogus" in p for p in ctx.cfg.problems))

    def test_cli_overrides(self):
        ctx = self.ctx(argv=("--dry-run", "--gpu", "--net", "none", "--env", "A=b", "shell"))
        self.assertTrue(ctx.gpu())
        self.assertEqual(ctx.network(), "none")
        self.assertEqual(ctx.cfg.get("env", "A"), "b")

    def test_bwrap_runtime_is_gone(self):
        ctx = self.ctx(ini="runtime = bwrap\n")
        with self.assertRaises(cw.CwrapError) as cm:
            ctx.check_runtime()
        self.assertIn("v0.2", str(cm.exception))
        self.ctx().check_runtime()                                   # podman, the default
        self.ctx(ini="runtime = podman\n").check_runtime()

    def test_network_auto(self):
        self.assertEqual(self.ctx().network(), "isolated")
        self.assertEqual(self.ctx(ini="[network]\nmode = isolated\n").network(), "isolated")

    def test_retired_keys(self):
        ctx = self.ctx(ini="[gui]\nxpra = host\n[admin]\nxpra_codenames = jammy\n")
        self.assertEqual(sorted(p.split("] ")[1].split()[0] for p in ctx.cfg.problems if "no longer used" in p),
                         ["xpra", "xpra_codenames"])
        self.assertFalse(any("unknown" in p for p in ctx.cfg.problems))

    def test_relative_and_tmpfs_paths(self):
        ctx = self.ctx(ini="home = h\ntmp = tmpfs\nvar = /abs/var\n")
        self.assertEqual(ctx.sbx.home, os.path.join(self.tmp, "sbx", "default", "h"))
        self.assertIsNone(ctx.sbx.tmp)
        self.assertEqual(ctx.sbx.var, "/abs/var")

    def test_profile_dirs(self):
        ctx = self.ctx(argv=("--dry-run", "--profile", "lab", "shell"))
        self.assertEqual(ctx.sbx.home, os.path.join(self.tmp, "sbx", "lab", "home"))
        self.assertTrue(ctx.sbx.run.endswith("/cwrap/lab"))


class PodmanTest(Base):
    """The sandbox's op list as a podman command line plus a skeleton root."""

    def pctx(self, ini="", caps=None, **kw):
        ctx = self.ctx(ini="runtime = podman\n" + ini, **kw)
        ctx._podman_caps = dict(self.CAPS, **(caps or {}))
        ctx.sbx.ensure()                 # as prepare_session does (mount points need existing dirs)
        return ctx

    def build(self, ctx, prog=("true",)):
        argv, info = cw.build_podman_argv(ctx, "run", list(prog), interactive=False)
        return argv, info

    def opt_values(self, argv, opt):
        return [argv[i + 1] for i, a in enumerate(argv) if a == opt]

    def test_basic_argv(self):
        argv, info = self.build(self.pctx())
        self.assertEqual(argv[:4], ["podman", "run", "--rm", "-i"])
        self.assertNotIn("-t", argv)
        self.assertIn("--rootfs", argv)
        self.assertIn("--userns=keep-id", argv)            # FakeHost: no subuid file entry? see below
        self.assertEqual(self.opt_values(argv, "--network"), ["pasta"])
        self.assertEqual(self.opt_values(argv, "--cgroup-parent"), ["cwrap-default.slice"])
        self.assertEqual(self.opt_values(argv, "--group-add"), ["keep-groups"])
        self.assertIn("--init", argv)
        tail = argv[argv.index("-w"):]
        # the user's processes start without the container's ambient capability (setpriv)
        self.assertEqual(tail[2:], ["ROOTFS"] + cw.podman_drop_caps(None) + ["/bin/bash", cw.SANDBOX_LIB + "/entry.sh", "true"])
        mounts = " ".join(self.opt_values(argv, "--mount"))
        self.assertIn("source=/usr,destination=/usr,ro=true", mounts)
        self.assertIn("destination=/etc/passwd,ro=true", mounts)
        self.assertNotIn("destination=/sys", mounts)        # podman's own /proc, /dev, /sys, DNS
        self.assertNotIn("resolve", mounts)
        skel = info["skeleton"]
        uid = os.getuid()
        self.assertEqual(skel["dirs"]["/run"], 0o755)
        self.assertEqual(skel["dirs"]["/run/user/%d" % uid], 0o700)
        self.assertEqual(skel["dirs"]["/run/cwrap"], 0o700)
        self.assertIn("/run/cwrap/lib", skel["dirs"])       # mount point inside the skeleton /run
        tmpfs = self.opt_values(argv, "--tmpfs")
        self.assertIn("/var:rw,exec,nosuid,nodev,mode=0755", tmpfs)
        self.assertIn("/var/tmp:rw,exec,nosuid,nodev,mode=1777", tmpfs)
        for name in cw.USR_LINKS:
            if os.path.islink("/" + name):
                self.assertEqual(skel["links"]["/" + name], os.readlink("/" + name))

    def setUp(self):
        super().setUp()
        # FakeHost reads /etc/subuid through read_file: give alice subordinate ids by default
        self.subids = {"/etc/subuid": "alice:100000:65536\n", "/etc/subgid": "alice:100000:65536\n"}

    def ctx(self, *a, **kw):
        kw.setdefault("files", self.subids)
        return super().ctx(*a, **kw)

    def test_single_id(self):
        ctx = self.pctx(files={"/etc/subuid": "bob:100000:65536\n", "/etc/subgid": ""})
        argv, _ = self.build(ctx)
        uid, gid = os.getuid(), ctx.host.gid
        self.assertIn("%d:0:1" % uid, self.opt_values(argv, "--uidmap"))
        self.assertIn("net.ipv4.ping_group_range=%d %d" % (gid, gid), self.opt_values(argv, "--sysctl"))
        self.assertNotIn("--userns=keep-id", argv)
        forced = self.build(self.pctx(ini="[podman]\nuserns = keep-id\n", files={}))[0]
        self.assertIn("--userns=keep-id", forced)

    def test_network_modes(self):
        self.assertEqual(self.opt_values(self.build(self.pctx(caps={"version": "3.4.4"}))[0], "--network"),
                         ["slirp4netns:allow_host_loopback=false"])
        self.assertEqual(self.opt_values(self.build(self.pctx(caps={"pasta": False}))[0], "--network"),
                         ["slirp4netns:allow_host_loopback=false"])
        self.assertEqual(self.opt_values(self.build(self.pctx("[network]\nmode = none\n"))[0], "--network"),
                         ["none"])
        self.assertEqual(self.opt_values(self.build(self.pctx("[network]\nmode = host\n"))[0], "--network"),
                         ["host"])
        with self.assertRaises(cw.CwrapError):
            self.build(self.pctx("[podman]\nnetwork_backend = pasta\n", caps={"version": "3.4.4"}))
        with self.assertRaises(cw.CwrapError):
            self.build(self.pctx(caps={"pasta": False, "slirp4netns": False}))

    def test_links_and_mount_points(self):
        rota = self.mkdir("rota", "programs")
        ctx = self.pctx("[links]\n/rota = %s\n[mounts]\n%s = ro\n" % (os.path.dirname(rota), rota))
        argv, info = self.build(ctx)
        skel = info["skeleton"]
        self.assertEqual(skel["links"]["/rota"], os.path.dirname(rota))
        # the test's paths are below /tmp, i.e. inside the sandbox's own /tmp: the mount point is made
        # there on the host (outside any mount it would be a skeleton directory)
        self.assertIn((ctx.sbx.tmp, rota[len("/tmp/"):], True), skel["host"])
        self.assertIn("destination=%s,ro=true" % rota, " ".join(self.opt_values(argv, "--mount")))

    def test_cwd_mount_point_in_sandbox_home(self):
        proj = self.mkdir("realhome", "proj")
        ctx = self.pctx(cwd=proj)
        argv, info = self.build(ctx)
        self.assertIn((ctx.sbx.home, "proj", True), info["skeleton"]["host"])
        root = self.mkdir("root")
        cw.podman_make_skeleton(ctx, info["skeleton"], root)
        self.assertTrue(os.path.isdir(os.path.join(ctx.sbx.home, "proj")))
        self.assertEqual(os.stat(os.path.join(root, "run/cwrap")).st_mode & 0o777, 0o700)
        self.assertTrue(os.path.islink(os.path.join(root, "bin")) or not os.path.islink("/bin"))

    def test_host_mount_point_refuses_links(self):
        proj = self.mkdir("realhome", "a", "proj")
        ctx = self.pctx(cwd=proj)
        _, info = self.build(ctx)
        os.symlink("/etc", os.path.join(ctx.sbx.home, "a"))  # planted by a sandbox program
        with self.assertRaises(cw.CwrapError):
            cw.podman_make_skeleton(ctx, info["skeleton"], self.mkdir("root"))

    def test_csv_quoting(self):
        self.assertEqual(cw.csv_field("source=/a,b"), '"source=/a,b"')
        self.assertEqual(cw.csv_field('source=/a"b,'), '"source=/a""b,"')
        self.assertEqual(cw.csv_field("source=/plain"), "source=/plain")

    def test_link_inside_mount_refused(self):
        ops = [cw.Op("bind", "/data", "/tmp"), cw.Op("symlink", "/data/x", "/y")]
        with self.assertRaises(cw.CwrapError):
            cw.podman_mount_plan(self.pctx(), ops, [])

    def test_later_op_wins(self):
        a, b = self.mkdir("a"), self.mkdir("b")
        ops = [cw.Op("ro-bind", "/data", a), cw.Op("bind", "/data", b)]
        args, _ = cw.podman_mount_plan(self.pctx(), ops, [])
        self.assertEqual(args, ["--mount", "type=bind,source=%s,destination=/data" % b])

    def test_gui_dry_run_needs_instance(self):
        with self.assertRaisesRegex(cw.CwrapError, "not running"):
            cw.ensure_instance(self.pctx(argv=("--dry-run", "shell")))

    def test_chroot_capability(self):
        argv, _ = self.build(self.pctx())
        self.assertEqual(self.opt_values(argv, "--cap-drop"), ["all"])
        self.assertEqual(self.opt_values(argv, "--cap-add"), ["SYS_CHROOT"])


class ForwardTest(Base):
    """[forward]: pasta -T for the host's 127.0.0.1 where the network is pasta; cwrap's relay else."""

    CAPS, pctx, build, opt_values = PodmanTest.CAPS, PodmanTest.pctx, PodmanTest.build, PodmanTest.opt_values

    def setUp(self):
        super().setUp()
        self.dual = {3001, 8765, 9001}            # host ports answering on 127.0.0.1 and ::1
        p = unittest.mock.patch.object(cw, "loopback_dual_stack", lambda port: port in self.dual)
        p.start()
        self.addCleanup(p.stop)

    INI = "[forward]\n8765 = 8765\n3000 = 127.0.0.1:3001\n9000 = mcp.example.org:443\n9001 = [::1]:9001\n"

    def test_parse(self):
        fw = cw.parse_forwards(self.pctx(self.INI))
        self.assertEqual([(f["port"], f["host"], f["hport"], f["local"]) for f in fw],
                         [(3000, "127.0.0.1", 3001, True), (8765, "127.0.0.1", 8765, True),
                          (9000, "mcp.example.org", 443, False), (9001, "::1", 9001, True)])
        for bad in ("x = 1", "80 = host:", "80 = 0", "70000 = 1", "80 = a b:1"):
            with self.assertRaises(cw.CwrapError):
                cw.parse_forwards(self.pctx("[forward]\n%s\n" % bad))

    def test_pasta_takes_the_local_ones(self):
        ctx = self.pctx(self.INI)
        argv, info = self.build(ctx)
        self.assertEqual(self.opt_values(argv, "--network"), ["pasta:-T,3000:3001,-T,8765:8765,-T,9001:9001"])
        env = self.opt_values(argv, "-e")
        self.assertIn("CWRAP_FORWARD_PORTS=9000", env)               # another address: the relay
        mounts = " ".join(self.opt_values(argv, "--mount"))
        self.assertIn("source=%s,destination=/run/cwrap-forward,ro=true" % cw.forward_run_dir(ctx), mounts)

    def test_pasta_only_for_dual_stack_services(self):
        self.dual = {8765}            # 3001 answers on one family only (or not at all yet)
        argv, _ = self.build(self.pctx(self.INI))
        self.assertEqual(self.opt_values(argv, "--network"), ["pasta:-T,8765:8765"])
        self.assertIn("CWRAP_FORWARD_PORTS=3000 9000 9001", self.opt_values(argv, "-e"))

    def test_slirp4netns_relays_all(self):
        ctx = self.pctx(self.INI, caps={"version": "3.4.4", "pasta": False})
        argv, _ = self.build(ctx)
        self.assertEqual(self.opt_values(argv, "--network"), ["slirp4netns:allow_host_loopback=false"])
        self.assertIn("CWRAP_FORWARD_PORTS=3000 8765 9000 9001", self.opt_values(argv, "-e"))
        self.assertEqual(cw.forward_plan(ctx), ([], cw.parse_forwards(ctx)))

    def test_network_none_relays_all(self):
        ctx = self.pctx("[network]\nmode = none\n" + self.INI)
        argv, _ = self.build(ctx)
        self.assertEqual(self.opt_values(argv, "--network"), ["none"])
        self.assertIn("CWRAP_FORWARD_PORTS=3000 8765 9000 9001", self.opt_values(argv, "-e"))

    def test_network_host_needs_nothing(self):
        ctx = self.pctx("[network]\nmode = host\n" + self.INI)
        argv, _ = self.build(ctx)
        self.assertEqual(self.opt_values(argv, "--network"), ["host"])
        self.assertFalse(any(e.startswith("CWRAP_FORWARD_PORTS") for e in self.opt_values(argv, "-e")))
        self.assertNotIn("/run/cwrap-forward", " ".join(self.opt_values(argv, "--mount")))

    def test_without_forwards(self):
        argv, _ = self.build(self.pctx())
        self.assertEqual(self.opt_values(argv, "--network"), ["pasta"])
        self.assertFalse(any(e.startswith("CWRAP_FORWARD_PORTS") for e in self.opt_values(argv, "-e")))

    def test_relay_service_started_once(self):
        ctx = self.pctx(self.INI, caps={"version": "3.4.4", "pasta": False}, argv=("shell",))
        relay = cw.forward_plan(ctx)[1]
        d = cw.forward_run_dir(ctx)
        calls, state = [], {"active": False}

        def run(argv, timeout=60, input_text=None):
            calls.append(argv)
            if argv[0] == "systemd-run":          # the service makes its sockets
                state["active"] = True
                for f in relay:
                    open(os.path.join(d, "%d.sock" % f["port"]), "w").close()
                return 0, "", ""
            if argv[:3] == ["systemctl", "--user", "is-active"]:
                return 0, "active\n" if state["active"] else "inactive\n", ""
            return 0, "", ""
        ctx.host.run = run
        cw.ensure_forwarder(ctx, relay)
        run_argv = [c for c in calls if c[0] == "systemd-run"][0]
        self.assertIn("--unit=cwrap-default-forward.service", run_argv)
        self.assertIn("--slice=cwrap-default.slice", run_argv)
        self.assertEqual(run_argv[-2:], [d, os.path.join(ctx.sbx.run, "active.lock")])
        self.assertEqual(json.loads(open(os.path.join(d, "spec.json")).read())[0],
                         {"port": 3000, "host": "127.0.0.1", "hport": 3001})
        calls.clear()
        cw.ensure_forwarder(ctx, relay)            # running with the same forwards: nothing to do
        self.assertFalse(any(c[0] == "systemd-run" for c in calls))


class PodmanGuiTest(PodmanTest):
    """GUI with runtime podman: the xpra helper container and the desktop sandbox."""

    def tree(self):
        t = self.mkdir("apps", "gui", "7.0+abc")
        for d in ("usr/bin", "usr/lib", "etc"):
            os.makedirs(os.path.join(t, d), exist_ok=True)
        os.symlink("usr/bin", os.path.join(t, "bin"))
        os.symlink("usr/lib", os.path.join(t, "lib"))
        return cw.AppVersion("gui", "7.0+abc", t, False), t

    def test_host_x_display(self):
        self.assertEqual(cw.host_x_display({"DISPLAY": ":0.0"}),
                         {"display": ":0.0", "number": 0, "socket": "/tmp/.X11-unix/X0"})
        self.assertEqual(cw.host_x_display({"DISPLAY": "unix:3"})["socket"], "/tmp/.X11-unix/X3")
        tcp = cw.host_x_display({"DISPLAY": "localhost:10.0"})
        self.assertEqual((tcp["number"], tcp["socket"]), (10, None))
        for bad in ("", "nonsense", "/tmp/launch/org.x:0"):
            with self.assertRaises(cw.CwrapError):
                cw.host_x_display({"DISPLAY": bad})

    def xauth(self, fam, addr, num, cookie):
        f = lambda b: cw.struct.pack(">H", len(b)) + b          # noqa: E731
        return cw.struct.pack(">H", fam) + f(addr) + f(num) + f(b"MIT-MAGIC-COOKIE-1") + f(cookie)

    def test_xauth_wildcard(self):
        data = (self.xauth(256, b"otherhost", b"0", b"A" * 16) + self.xauth(256, b"myhost", b"0", b"B" * 16) +
                self.xauth(256, b"myhost", b"1", b"C" * 16))
        out = cw.xauth_wildcard(cw.xauth_entries(data), 0, "myhost")
        self.assertEqual(cw.xauth_entries(out), [(0xffff, b"", "0", "MIT-MAGIC-COOKIE-1", b"B" * 16)])
        self.assertEqual(cw.xauth_wildcard(cw.xauth_entries(data), 7, "myhost"), b"")
        self.assertEqual(cw.xauth_entries(data[:-3]), cw.xauth_entries(data)[:2])     # truncated file

    def test_xauth_without_display_number(self):
        # GNOME's Xwayland (mutter): FamilyLocal and FamilyWild entries without a display number
        data = self.xauth(256, b"myhost", b"", b"D" * 16) + self.xauth(0xffff, b"myhost", b"", b"D" * 16)
        out = cw.xauth_wildcard(cw.xauth_entries(data), 0, "myhost")
        self.assertEqual(cw.xauth_entries(out), [(0xffff, b"", "0", "MIT-MAGIC-COOKIE-1", b"D" * 16)])
        # an entry for exactly this display wins
        data += self.xauth(256, b"myhost", b"0", b"E" * 16)
        out = cw.xauth_wildcard(cw.xauth_entries(data), 0, "myhost")
        self.assertEqual(cw.xauth_entries(out)[0][4], b"E" * 16)

    def test_x_refusal(self):
        # a fake X server: refuses with a reason unless it gets the right cookie
        import threading
        d = tempfile.mkdtemp()
        path = os.path.join(d, "X9")
        srv = cw.socket.socket(cw.socket.AF_UNIX, cw.socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(4)
        got = []

        def serve(n):
            for _ in range(n):
                c, _ = srv.accept()
                req = c.recv(1024)
                nlen, dlen = cw.struct.unpack("<HH", req[6:10])
                cookie = req[12 + nlen + (-nlen % 4):][:dlen]
                got.append(cookie)
                if cookie == b"K" * 16:
                    c.sendall(b"\1" + b"\0" * 7)
                else:
                    why = b"Authorization required"
                    c.sendall(cw.struct.pack("<BBHHH", 0, len(why), 11, 0, 0) + why)
                c.close()
        t = threading.Thread(target=serve, args=(2,))
        t.start()
        good = cw.xauth_wildcard(cw.xauth_entries(self.xauth(256, b"h", b"", b"K" * 16)), 9, "h")
        self.assertIsNone(cw.x_refusal(path, good))
        self.assertEqual(cw.x_refusal(path, b""), "Authorization required")
        t.join()
        srv.close()
        self.assertEqual(got, [b"K" * 16, b""])
        self.assertIsNone(cw.x_refusal(os.path.join(d, "none"), good))     # no server: not our call

    def test_helper_argv(self):
        ctx = self.pctx(ini="[gui]\nclipboard = to-sandbox\n")
        tree = self.tree()
        for d in cw.gui_host_dirs(ctx).values():
            os.makedirs(d)                      # as reset_gui_dirs does before the start
        argv, skel = cw.build_helper_argv(ctx, tree, "h", "ROOT", 100)
        self.assertEqual(argv[:5], ["podman", "run", "-d", "--rm", "--name"])
        self.assertIn("cwrap.instance=default", self.opt_values(argv, "--label"))
        self.assertNotIn("cwrap.profile=default", self.opt_values(argv, "--label"))   # no live binds
        self.assertEqual(self.opt_values(argv, "--network"), ["none"])
        self.assertEqual(self.opt_values(argv, "--ipc"), ["shareable"])
        self.assertNotIn("--cap-add", argv)
        mounts = " ".join(self.opt_values(argv, "--mount"))
        self.assertIn("source=%s/usr,destination=/usr,ro=true" % tree[1], mounts)
        self.assertNotIn("/tmp/.X11-unix/X0", mounts)           # the host display is the client's
        dirs = cw.gui_host_dirs(ctx)
        self.assertIn("source=%s,destination=/run/cwrap-default" % dirs["priv"], mounts)
        self.assertIn("source=%s,destination=/tmp/.X11-unix" % dirs["x11"], mounts)
        self.assertEqual(skel["links"], {"/bin": "usr/bin", "/lib": "usr/lib"})
        self.assertIn("CWRAP_CLIPBOARD=to-sandbox", self.opt_values(argv, "-e"))
        self.assertIn("CWRAP_XPRA_PRIV=/run/cwrap-default", self.opt_values(argv, "-e"))
        self.assertEqual(argv[-3:], ["ROOT", "/bin/bash", cw.SANDBOX_LIB + "/xpra-helper.sh"])
        # podman 3.4: no "shareable" (its default IPC namespace can be joined)
        ctx = self.pctx(caps={"version": "3.4.4"})
        argv, skel = cw.build_helper_argv(ctx, tree, "h", "ROOT", 100)
        self.assertNotIn("--ipc", argv)
        self.assertEqual(self.opt_values(argv, "--network"), ["none"])

    def test_client_argv(self):
        """The host client: its own container in the host's IPC namespace (MIT-SHM with the host X
        server), with the helper's dir and the host X socket only."""
        ctx = self.pctx()
        tree = self.tree()
        for d in cw.gui_host_dirs(ctx).values():
            os.makedirs(d)
        hx = {"display": ":1.0", "number": 1, "socket": "/tmp/.X11-unix/X1"}
        argv, skel = cw.build_client_argv(ctx, tree, "c", "CROOT", hx)
        self.assertEqual(argv[:3], ["podman", "run", "--rm"])
        self.assertNotIn("-d", argv)                             # the supervisor waits for it
        self.assertEqual(self.opt_values(argv, "--ipc"), ["host"])
        self.assertEqual(self.opt_values(argv, "--network"), ["none"])
        self.assertIn("cwrap.instance=default", self.opt_values(argv, "--label"))
        mounts = " ".join(self.opt_values(argv, "--mount"))
        dirs = cw.gui_host_dirs(ctx)
        self.assertIn("source=/tmp/.X11-unix/X1,destination=/tmp/.X11-unix/X1", mounts)
        self.assertIn("source=%s,destination=/run/cwrap-default" % dirs["priv"], mounts)
        self.assertNotIn(dirs["x11"], mounts)                    # nothing of the sandbox display
        self.assertNotIn(dirs["auth"], mounts)
        self.assertNotIn(cw.SANDBOX_LIB, mounts)
        env = self.opt_values(argv, "-e")
        self.assertIn("DISPLAY=:1.0", env)
        self.assertIn("XAUTHORITY=/run/cwrap-default/host.xauth", env)
        self.assertIn("GDK_BACKEND=x11", env)          # not Wayland on Xwayland: only the X socket is there
        self.assertEqual(argv[-3:], ["attach", "socket:///run/cwrap-default/xpra.sock", "--mmap=/run/cwrap-default"])
        size = cw.mmap_size(dirs["priv"])
        self.assertIn("XPRA_MMAP_MIN_SIZE=%d" % size, env)  # not xpra's 2GB minimum
        self.assertIn("XPRA_MMAP_MAX_SIZE=%d" % size, env)
        self.assertFalse([e for e in env if e.startswith("WAYLAND_DISPLAY=")])
        # a Wayland desktop: xpra as a Wayland client, with the host's Wayland socket
        wsock = os.path.join(self.tmp, "run-user", "wayland-1")
        os.makedirs(os.path.dirname(wsock))
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(wsock)
        self.addCleanup(srv.close)
        ctx.host.env.update(WAYLAND_DISPLAY="wayland-1", XDG_RUNTIME_DIR=os.path.dirname(wsock))
        argv, _ = cw.build_client_argv(ctx, tree, "c", "CROOT", hx)
        env = self.opt_values(argv, "-e")
        self.assertIn("WAYLAND_DISPLAY=" + cw.CLIENT_WAYLAND, env)
        self.assertNotIn("GDK_BACKEND=x11", env)
        self.assertIn("source=%s,destination=%s" % (wsock, cw.CLIENT_WAYLAND), " ".join(self.opt_values(argv, "--mount")))
        ctx.host.env["WAYLAND_DISPLAY"] = "wayland-9"            # no such socket: Xwayland, as before
        argv, _ = cw.build_client_argv(ctx, tree, "c", "CROOT", hx)
        self.assertIn("GDK_BACKEND=x11", self.opt_values(argv, "-e"))
        self.assertNotIn(cw.CLIENT_WAYLAND, " ".join(argv))
        ctx.host.env["WAYLAND_DISPLAY"] = "wayland-1"
        # a TCP display (ssh -X): the host network, no socket
        argv, _ = cw.build_client_argv(ctx, tree, "c", "CROOT", {"display": "localhost:10", "number": 10,
                                                                 "socket": None})
        self.assertEqual(self.opt_values(argv, "--network"), ["host"])
        self.assertNotIn("X10", " ".join(self.opt_values(argv, "--mount")))
        self.assertNotIn(cw.CLIENT_WAYLAND, " ".join(argv))     # nor the local Wayland socket

    def test_mmap_size(self):
        """The xpra mmap area: at most a quarter of the tmpfs's free space, none below xpra's minimum."""
        def fs(free):
            return unittest.mock.patch.object(cw.os, "statvfs", return_value=unittest.mock.Mock(f_bavail=free // 4096, f_frsize=4096))
        with fs(16 << 30):
            self.assertEqual(cw.mmap_size("/x"), cw.MMAP_WANT)
        with fs(1900 << 20):                                     # 16GB of RAM: a 1.6-1.9GB tmpfs
            self.assertEqual(cw.mmap_size("/x"), 475 << 20)
        with fs((300 << 20) + 12345):
            self.assertEqual(cw.mmap_size("/x"), 75 << 20)
        with fs(200 << 20):
            self.assertEqual(cw.mmap_size("/x"), 0)
        with unittest.mock.patch.object(cw.os, "statvfs", side_effect=OSError(2, "gone")):
            self.assertEqual(cw.mmap_size("/x"), 0)
        ctx = self.pctx()
        for d in cw.gui_host_dirs(ctx).values():
            os.makedirs(d)
        hx = {"display": ":1.0", "number": 1, "socket": "/tmp/.X11-unix/X1"}
        with fs(100 << 20):                                      # no room: no mmap
            argv, _ = cw.build_client_argv(ctx, self.tree(), "c", "CROOT", hx)
        self.assertEqual(argv[-1], "--mmap=no")
        self.assertFalse([e for e in self.opt_values(argv, "-e") if e.startswith("XPRA_MMAP")])

    def test_helper_single_id_no_network(self):
        ctx = self.pctx(files={"/etc/subuid": "", "/etc/subgid": ""})
        argv, _ = cw.build_helper_argv(ctx, self.tree(), "h", "ROOT", 100)
        self.assertIn("--uidmap", argv)
        self.assertIn("--sysctl", argv)          # its own network namespace (none)

    def test_desktop_sandbox_argv(self):
        ctx = self.pctx()
        argv, info = cw.build_podman_argv(ctx, "gui", ["/bin/bash", "init"], interactive=False, use_cwd=False,
                                          extra_ops=cw.podman_instance_ops(ctx), ipc="helper")
        self.assertEqual(self.opt_values(argv, "--ipc"), ["container:helper"])
        self.assertNotIn("--shm-size", argv)
        mounts = " ".join(self.opt_values(argv, "--mount"))
        dirs = cw.gui_host_dirs(ctx)
        self.assertIn("source=%s,destination=/tmp/.X11-unix,ro=true" % dirs["x11"], mounts)
        self.assertIn("source=%s,destination=/run/cwrap-x11,ro=true" % dirs["auth"], mounts)
        self.assertIn("source=%s,destination=/run/cwrap" % ctx.sbx.shared, mounts)
        self.assertNotIn(dirs["priv"], mounts)               # the xpra socket stays in the helper
        # lib inside the shared run dir: its mount point is made there, not in the skeleton
        self.assertIn((ctx.sbx.shared, "lib", True), info["skeleton"]["host"])

    def test_session_has_no_run_dir(self):
        ctx = self.pctx()
        _, info = self.build(ctx)
        srcs = [op.src for op in info["ops"] if op.kind in ("bind", "ro-bind")]
        self.assertFalse([x for x in srcs if x and cw.is_under(x, ctx.sbx.run_base)])
        self.assertIn(("dir", "/run/cwrap"), [(op.kind, op.dst) for op in info["ops"]])

    def test_join_argv(self):
        ctx = self.pctx()
        inst = {"runtime": "podman", "container": "cwrap-default-gui-1", "pid": 1}
        argv = cw.join_argv(ctx, inst, ["prog", "x"], {"A": "1"}, reap=True)
        self.assertEqual(argv[:3], ["podman", "exec", "-i"])
        self.assertNotIn("-t", argv)
        self.assertIn("CWRAP_START_DIR=%s" % ctx.host.home, argv)
        i = argv.index("cwrap-default-gui-1")
        self.assertEqual(argv[i + 1:], cw.podman_drop_caps(ctx) + ["/usr/bin/python3", "-I", cw.SANDBOX_LIB + "/reap.py",
                                        "/bin/bash", cw.SANDBOX_LIB + "/entry.sh", "prog", "x"])
        argv = cw.join_argv(ctx, inst, [], {}, start_dir="/srv", tty=True)
        self.assertIn("-t", argv)
        self.assertNotIn(cw.SANDBOX_LIB + "/reap.py", argv)
        self.assertIn("CWRAP_START_DIR=/srv", argv)

    def test_join_env(self):
        env = cw.join_env(self.pctx())
        self.assertEqual(env["XAUTHORITY"], "/run/cwrap-x11/Xauthority")

    def test_visible_path_prefers_own_path(self):
        proj = self.mkdir("proj")
        ctx = self.pctx(argv=("shell",))
        os.makedirs(cw.podman_sessions_dir(ctx), exist_ok=True)
        cw.write_state(cw.worker_record_path(ctx, "c"), json.dumps({"binds": [
            {"src": proj, "dst": "/wrk/named", "ro": False}, {"src": proj, "dst": proj, "ro": False}]}))
        inst = {"runtime": "podman", "container": "c", "pid": 1, "mounts": []}
        mp = {"/wrk/named", proj}
        with unittest.mock.patch.object(cw, "container_mountpoints", lambda c, pid: mp):
            self.assertEqual(cw.visible_path(ctx, inst, os.path.join(proj, "f")), proj + "/f")
            mp.discard(proj)                    # its own path gone: the named one
            self.assertEqual(cw.visible_path(ctx, inst, proj), "/wrk/named")
            mp.clear()
            self.assertIsNone(cw.visible_path(ctx, inst, proj))
            self.assertEqual(cw.visible_path(ctx, inst, "/usr/bin/env"), "/usr/bin/env")

    def test_slice_app_pids_exclude(self):
        sl = self.mkdir("slice")
        for scope, pids in (("libpod-aaa.scope", "11\n"), ("libpod-conmon-aaa.scope", "12\n"),
                            ("run-r1.scope", "13\n14\n"), ("libpod-bbb.scope", "15\n")):
            os.makedirs(os.path.join(sl, scope))
            with open(os.path.join(sl, scope, "cgroup.procs"), "w") as fh:
                fh.write(pids)
        self.assertEqual(sorted(cw.slice_app_pids(sl)), [11, 12, 13, 14, 15])
        self.assertEqual(sorted(cw.slice_app_pids(sl, ["aaa"])), [13, 14, 15])

    def test_extract_rootfs_tar(self):
        import io
        import tarfile
        src = os.path.join(self.tmp, "rootfs.tar")
        with tarfile.open(src, "w") as tf:
            def add(name, kind=tarfile.REGTYPE, data=b"", mode=0o644, link=""):
                ti = tarfile.TarInfo(name)
                ti.type, ti.mode, ti.size, ti.linkname = kind, mode, len(data), link
                tf.addfile(ti, io.BytesIO(data) if data else None)
            add("usr", tarfile.DIRTYPE, mode=0o755)
            add("usr/bin", tarfile.DIRTYPE, mode=0o700)
            add("usr/bin/xpra", data=b"#!", mode=0o4750)
            add("bin", tarfile.SYMTYPE, link="usr/bin")
            add("etc", tarfile.DIRTYPE)
            add("etc/shadow", data=b"secret", mode=0o640)
            add("etc/private", data=b"x", mode=0o600)
            add("dev/null", tarfile.CHRTYPE)
            add("../escape", data=b"x")
            add("etc/x11", tarfile.SYMTYPE, link="/etc/X11")      # absolute: fine inside the container
        dest = os.path.join(self.tmp, "tree")
        cw.extract_rootfs_tar(src, dest)
        self.assertEqual(oct(os.stat(os.path.join(dest, "usr/bin")).st_mode & 0o7777), "0o755")
        self.assertEqual(oct(os.stat(os.path.join(dest, "usr/bin/xpra")).st_mode & 0o7777), "0o755")
        self.assertEqual(oct(os.stat(os.path.join(dest, "etc/private")).st_mode & 0o7777), "0o644")
        self.assertEqual(os.readlink(os.path.join(dest, "bin")), "usr/bin")
        self.assertFalse(os.path.lexists(os.path.join(dest, "etc/shadow")))
        self.assertFalse(os.path.lexists(os.path.join(dest, "dev/null")))
        self.assertFalse(os.path.lexists(os.path.join(self.tmp, "escape")))
        self.assertEqual(os.readlink(os.path.join(dest, "etc/x11")), "/etc/X11")

    def test_extract_refuses_writing_through_links(self):
        import io
        import tarfile
        outside = self.mkdir("outside")
        src = os.path.join(self.tmp, "evil.tar")
        with tarfile.open(src, "w") as tf:
            ti = tarfile.TarInfo("out")
            ti.type, ti.linkname = tarfile.SYMTYPE, outside
            tf.addfile(ti)
            ti = tarfile.TarInfo("out/planted")
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
        with self.assertRaises((cw.CwrapError, tarfile.TarError)):
            cw.extract_rootfs_tar(src, os.path.join(self.tmp, "tree2"))
        self.assertEqual(os.listdir(outside), [])

    def test_no_build_uses_local_image(self):
        ctx = self.pctx(argv=("admin", "fetch", "gui", "--no-build"))
        self.assertTrue(ctx.args.no_build)
        answers = {"inspect": (0, "7.0-r0-1+abcd1234 7.0-r0-1\n", "")}
        calls = []

        def run(argv, timeout=60, input_text=None):
            calls.append(argv)
            return answers.get(argv[2] if len(argv) > 2 else "", (1, "", "no such image"))
        ctx.host.run = run
        with unittest.mock.patch.object(ctx.host, "which", lambda n: "/usr/bin/" + n):
            ver, files = cw.latest_gui_local(ctx)
            self.assertEqual(ver, "7.0-r0-1+abcd1234")
            self.assertEqual(files[0][3], "image:7.0-r0-1")
            self.assertIn("localhost/cwrap-gui:latest", calls[0])
            answers.clear()
            with self.assertRaisesRegex(cw.CwrapError, "admin fetch gui"):
                cw.latest_gui_local(ctx)

    def test_latest_gui_version(self):
        with unittest.mock.patch.object(cw, "latest_xpra", lambda code: ("7.0-r0-1", [])):
            ver, files = cw.latest_gui()
        self.assertRegex(ver, r"^7\.0-r0-1\+[0-9a-f]{8}$")
        self.assertTrue(cw.SAFE_VERSION.match(ver))
        self.assertEqual(files[0][3], "build:7.0-r0-1")


class PodmanLiveBindTest(PodmanTest):
    """Live binds: a stack per worker (one running container), each bind one injected mount."""

    def setUp(self):
        super().setUp()
        # the test directories are below /tmp, a system directory, where binds at the own path are
        # refused; here it stands for an ordinary place
        orig = cw.SYSTEM_DIRS
        cw.SYSTEM_DIRS = tuple(d for d in orig if d != "/tmp")
        self.addCleanup(setattr, cw, "SYSTEM_DIRS", orig)
        for name, value in (("container_pid", lambda c, n: 4242), ("read_instance", lambda c, p=None: None)):
            patcher = unittest.mock.patch.object(cw, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def pctx(self, *a, **kw):
        kw.setdefault("argv", ("shell",))     # not --dry-run: the stack is really written
        ctx = super().pctx(*a, **kw)
        ctx.jobs = []

        def run(argv, timeout=60, input_text=None):
            if argv[:2] == ["podman", "unshare"]:
                jobs = json.loads(input_text)["jobs"]
                ctx.jobs.append(jobs)
                return 0, json.dumps([{"ok": True}] * len(jobs)), ""
            return 0, "", ""
        ctx.host.run = run
        return ctx

    def worker(self, ctx, dirs=(), name="cwrap-default-shell-abc123"):
        os.makedirs(cw.podman_sessions_dir(ctx), exist_ok=True)
        cw.write_state(cw.worker_record_path(ctx, name),
                       json.dumps({"kind": "shell", "dirs": [list(d) for d in dirs], "binds": []}))
        return (name, cw.read_worker(ctx, name))

    def stack(self, ctx, w):
        return [(b["dst"], b["src"], b["ro"]) for b in cw.worker_binds(cw.read_worker(ctx, w[0]))]

    def test_session_start_has_config_binds_only(self):
        data = self.mkdir("data")
        ctx = self.pctx(ini="[bind]\nd = %s ro\nbad/name = %s\n[wrkbind]\nold = %s\n" % (data, data, data))
        argv, info = self.build(ctx)
        mounts = " ".join(self.opt_values(argv, "--mount"))
        self.assertIn("source=%s,destination=/wrk/d,ro=true" % data, mounts)
        self.assertIn("source=%s,destination=/wrk/old" % data, mounts)    # the old section name
        self.assertNotIn("bad", mounts)
        self.assertIn("/wrk", info["skeleton"]["dirs"])
        self.assertIn("/wrk/d", [m.dst for m in info["own_mounts"]])

    def test_bind_targets_and_stack(self):
        a = self.mkdir("work", "a")
        task = self.mkdir("work", "a", "task1")
        ctx = self.pctx()
        w = self.worker(ctx)
        cw.worker_bind(ctx, w, task)
        cw.worker_bind(ctx, w, a)                                   # the parent: stacked on top
        cw.worker_bind(ctx, w, a, name="named", ro=True)
        cw.worker_bind(ctx, w, "/usr/share", ro=True)               # a system directory: under /wrk
        self.assertEqual(self.stack(ctx, w), [(task, task, False), (a, a, False), ("/wrk/named", a, True),
                                              ("/wrk/usr/share", "/usr/share", True)])
        self.assertEqual([j[0]["op"] for j in ctx.jobs], ["bind"] * 4)
        self.assertEqual(ctx.jobs[1], [{"op": "bind", "pid": 4242, "src": a, "dst": a, "ro": False}])
        self.assertIsNone(cw.worker_bind(ctx, w, a))                # the same again: nothing to do
        self.assertEqual(len(ctx.jobs), 4)
        with self.assertRaises(cw.CwrapError):
            cw.worker_bind(ctx, w, os.path.join(ctx.host.home, ".ssh"))
        with self.assertRaises(cw.CwrapError):
            cw.worker_bind(ctx, w, a, name="no/slash")

    def test_read_write_over_read_only_asks(self):
        a = self.mkdir("work", "a")
        ro_dir = self.mkdir("work", "a", "ro")
        ctx = self.pctx()
        w = self.worker(ctx, dirs=[(ro_dir, ro_dir, "ro", "[mounts] in cwrap.ini")])
        with unittest.mock.patch.object(cw, "ask_yes", lambda q: None):        # no terminal
            with self.assertRaisesRegex(cw.CwrapError, "--cover-ro"):
                cw.worker_bind(ctx, w, a)
        with unittest.mock.patch.object(cw, "ask_yes", lambda q: False):
            with self.assertRaisesRegex(cw.CwrapError, "not bound"):
                cw.worker_bind(ctx, w, a)
        self.assertEqual(ctx.jobs, [])
        cw.worker_bind(ctx, w, a, ro=True)                          # read-only over read-only: fine
        with unittest.mock.patch.object(cw, "ask_yes", lambda q: True):
            cw.worker_bind(ctx, w, a)                               # covers the own one and #1
        ctx.args.cover_ro = True
        b = self.mkdir("work", "b")
        cw.worker_bind(ctx, w, b, ro=True)
        cw.worker_bind(ctx, w, self.mkdir("work"))                  # over the read-only #3: allowed now
        self.assertEqual(len(self.stack(ctx, w)), 4)

    def test_unbind_plan(self):
        binds = [{"dst": d} for d in ("/a/b", "/c", "/a", "/a/b/x", "/d")]
        self.assertEqual(cw.unbind_plan(binds, 0), [0, 2, 3])       # /a covers it, /a/b/x is inside
        self.assertEqual(cw.unbind_plan(binds, 1), [1])
        self.assertEqual(cw.unbind_plan(binds, 2), [2, 3])
        self.assertEqual(cw.unbind_plan(binds, 4), [4])

    def test_unbind_takes_off_and_puts_back(self):
        a = self.mkdir("work", "a")
        b = self.mkdir("work", "a", "b")
        c = self.mkdir("work", "c")
        ctx = self.pctx()
        w = self.worker(ctx)
        for d in (b, c, a):
            cw.worker_bind(ctx, w, d)
        ctx.jobs.clear()
        self.assertTrue(cw.worker_unbind(ctx, w, [0]))              # b, under the later a
        self.assertEqual([(j["op"], j["dst"]) for j in ctx.jobs[0]], [("unbind", a), ("unbind", b), ("bind", a)])
        self.assertEqual(self.stack(ctx, w), [(c, c, False), (a, a, False)])
        ctx.jobs.clear()
        self.assertTrue(cw.worker_unbind(ctx, w, [0, 1]))           # --all
        self.assertEqual([(j["op"], j["dst"]) for j in ctx.jobs[0]], [("unbind", a), ("unbind", c)])
        self.assertEqual(self.stack(ctx, w), [])

    def run_cmd(self, ctx, *argv):
        ctx.args = cw.parse_args(list(argv))
        return cw.cmd_bind(ctx) if ctx.args.cmd == "bind" else cw.cmd_unbind(ctx)

    def fake_find_worker(self, holder):
        def find_worker(c, to=None):
            if not holder.get("w"):
                raise cw.CwrapError("no GUI instance")
            return holder["w"][0], cw.read_worker(c, holder["w"][0])
        patcher = unittest.mock.patch.object(cw, "find_worker", find_worker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_bind_entries(self):
        a = self.mkdir("realhome", "a")
        ctx = self.pctx()
        self.assertEqual(cw.parse_bind_entry(ctx, "n", "~/a ro"), (a, "/wrk/n", True))
        self.assertEqual(cw.parse_bind_entry(ctx, "n", "~/a"), (a, "/wrk/n", False))
        self.assertEqual(cw.parse_bind_entry(ctx, "~/a", "rw"), (a, a, False))
        self.assertEqual(cw.parse_bind_entry(ctx, a, "ro"), (a, a, True))
        self.assertEqual(cw.parse_bind_entry(ctx, "/usr/share", "ro"), ("/usr/share", "/wrk/usr/share", True))
        self.assertIsNone(cw.parse_bind_entry(ctx, "n", ""))
        for key, value in (("bad name", "/x"), ("~/a", "maybe"), ("n", "~/a ro x"), ("n", "~/missing"), ("/", "ro")):
            with self.assertRaises(cw.CwrapError, msg=key):
                cw.parse_bind_entry(ctx, key, value)

    def test_config_binds_are_recorded_as_binds(self):
        a = self.mkdir("work", "a")
        sub = self.mkdir("work", "a", "sub")
        d = self.mkdir("work", "d")
        ctx = self.pctx(ini="[bind]\nn = %s ro\n%s = rw\n[mounts]\n%s = rw\n/wrk/m = %s ro\n" % (d, a, sub, d))
        argv, info = self.build(ctx)
        mounts = " ".join(self.opt_values(argv, "--mount"))
        self.assertIn("source=%s,destination=/wrk/n,ro=true" % d, mounts)
        self.assertIn("source=%s,destination=/wrk/m,ro=true" % d, mounts)     # [mounts] /wrk/NAME
        self.assertIn("source=%s,destination=%s" % (a, a), mounts)
        os.makedirs(cw.podman_sessions_dir(ctx), exist_ok=True)
        cw.write_session_record(ctx, "cwrap-default-shell-abc123", "shell", info)
        rec = cw.read_worker(ctx, "cwrap-default-shell-abc123")
        self.assertEqual([(b["dst"], b["src"], b["ro"], b["by"]) for b in rec["binds"]],
                         [("/wrk/n", d, True, "config"), (a, a, False, "config")])     # in mount order
        self.assertEqual(sorted(x[1] for x in rec["dirs"]), sorted(["/wrk/m", sub]))
        # unbinding the config bind a takes its own mount sub along: it is put back
        w = ("cwrap-default-shell-abc123", rec)
        self.assertTrue(cw.worker_unbind(ctx, w, [1]))
        self.assertEqual([(j["op"], j["dst"]) for j in ctx.jobs[0]], [("unbind", a), ("bind", sub)])
        self.assertEqual(self.stack(ctx, w), [("/wrk/n", d, True)])
        # --sync binds it again: sub goes back on top of it (not covered: no question asked)
        ctx.jobs.clear()
        with unittest.mock.patch.object(cw, "ask_yes", lambda q: self.fail(q)):
            self.assertTrue(cw.sync_worker(ctx, w))
        self.assertEqual([(j["op"], j["dst"], j["ro"]) for j in ctx.jobs[0]], [("bind", a, False), ("bind", sub, False)])

    def test_persistent_bind_and_unbind(self):
        proj = self.mkdir("realhome", "proj")
        data = self.mkdir("work", "data")
        ctx = self.pctx()
        ctx.host.env["XDG_CONFIG_HOME"] = os.path.join(self.tmp, "xdg")
        path = cw.profile_config_path(ctx.host, "default")
        holder = {"w": self.worker(ctx)}
        w = holder["w"]
        self.fake_find_worker(holder)

        def text():
            with open(path) as fh:
                return fh.read()
        self.run_cmd(ctx, "bind", proj, "-p")                      # default.ini is created
        self.assertEqual(self.stack(ctx, w), [(proj, proj, False)])
        self.assertEqual(cw.worker_binds(cw.read_worker(ctx, w[0]))[0]["by"], "config")
        self.assertIn("# cwrap profile default", text())
        self.assertIn("[bind]\n~/proj = rw\n", text())
        self.run_cmd(ctx, "bind", proj, "--ro", "--persistent")    # the same place: replaced
        self.assertEqual(text().count("~/proj"), 1)
        self.assertIn("~/proj = ro\n", text())
        self.run_cmd(ctx, "bind", data, "d", "--ro", "-p")
        self.assertIn("d = %s ro\n" % data, text())
        self.assertEqual(self.stack(ctx, w)[-1], ("/wrk/d", data, True))
        self.run_cmd(ctx, "bind", "/usr/share", "-p", "--ro")      # a system directory: /wrk/usr/share
        self.assertIn("/usr/share = ro\n", text())
        ctx2 = cw.Context(ctx.host, cw.load_config(ctx.host, cw.parse_args(["shell"])), cw.parse_args(["shell"]))
        mounts = {m.dst: (m.src, m.mode) for m in cw.collect_mounts(ctx2, use_cwd=False)[0]}
        self.assertEqual(mounts[proj], (proj, "ro"))
        self.assertEqual(mounts["/wrk/d"], (data, "ro"))
        self.assertEqual(mounts["/wrk/usr/share"], ("/usr/share", "ro"))
        self.run_cmd(ctx, "unbind", "-p")                          # the latest: /usr/share
        self.run_cmd(ctx, "unbind", "d", "-p")
        self.assertNotIn("/usr/share =", text())
        self.assertNotIn("d = ", text())
        self.assertEqual(self.stack(ctx, w), [(proj, proj, False), (proj, proj, True)])
        holder["w"] = None                                         # nothing runs: only the file
        self.run_cmd(ctx, "bind", data, "d2", "-p")
        self.assertIn("d2 = %s\n" % data, text())
        self.run_cmd(ctx, "unbind", "/wrk/d2", "-p")
        self.run_cmd(ctx, "unbind", proj, "-p")
        self.assertNotIn("d2 =", text())
        self.assertNotIn("~/proj =", text())
        with unittest.mock.patch.object(cw, "warn") as warn:
            self.run_cmd(ctx, "unbind", "nothere", "-p")
        self.assertIn("not in [bind] of the profile file", warn.call_args[0][0])
        with self.assertRaises(cw.CwrapError):                     # without -p a sandbox is needed
            self.run_cmd(ctx, "bind", data)

    def test_sync(self):
        a = self.mkdir("work", "a")
        b = self.mkdir("work", "b")
        c = self.mkdir("work", "c")
        ctx = self.pctx(ini="[bind]\n%s = rw\nold = %s\n" % (a, b))
        argv, info = self.build(ctx)
        os.makedirs(cw.podman_sessions_dir(ctx), exist_ok=True)
        name = "cwrap-default-shell-abc123"
        cw.write_session_record(ctx, name, "shell", info)
        w = (name, cw.read_worker(ctx, name))
        cw.worker_bind(ctx, w, c)                                  # a live bind of its own: stays
        ctx.jobs.clear()
        with open(os.path.join(self.tmp, "cwrap.ini"), "a") as fh:     # the configuration changes
            fh.write("[bind]\nold =\nnew = %s ro\n" % b)
        ctx.cfg = cw.load_config(ctx.host, ctx.args)
        self.assertTrue(cw.sync_worker(ctx, w))
        self.assertEqual(self.stack(ctx, w), [(a, a, False), (c, c, False), ("/wrk/new", b, True)])
        self.assertEqual([[(j["op"], j["dst"]) for j in jobs] for jobs in ctx.jobs],
                         [[("unbind", "/wrk/old")], [("bind", "/wrk/new")]])
        ctx.jobs.clear()
        self.assertTrue(cw.sync_worker(ctx, w))                    # nothing to do now
        self.assertEqual(ctx.jobs, [])

    def test_ini_remove_text(self):
        t = "[mounts]\n# ~/x = rw\n~/x = ro\n~/X = rw\n[wrkbind]\nd = /a\n[env]\nd = 1\n"
        self.assertEqual(cw.ini_remove_text(t, "mounts", "~/x"),
                         ("[mounts]\n# ~/x = rw\n~/X = rw\n[wrkbind]\nd = /a\n[env]\nd = 1\n", 1))
        self.assertEqual(cw.ini_remove_text(t, "bind", "d")[0].count("d = "), 1)    # [env] d stays
        t = cw.ini_set_text("[env]\nEDITOR = vi\n", "env", "editor", "nano")      # case kept in [env]
        self.assertIn("EDITOR = vi\neditor = nano\n", t)

    def test_find_binds(self):
        a = self.mkdir("work", "a")
        binds = [{"src": a, "dst": a}, {"src": a, "dst": "/wrk/named"}, {"src": "/usr/share", "dst": "/wrk/usr/share"}]
        ctx = self.pctx()
        self.assertEqual(cw.find_binds(ctx, binds, "2"), 1)
        self.assertIsNone(cw.find_binds(ctx, binds, "4"))
        self.assertEqual(cw.find_binds(ctx, binds, "named"), 1)
        self.assertEqual(cw.find_binds(ctx, binds, "/wrk/usr/share"), 2)
        self.assertEqual(cw.find_binds(ctx, binds, "/usr/share"), 2)
        self.assertEqual(cw.find_binds(ctx, binds, a), 1)           # the latest that matches
        self.assertIsNone(cw.find_binds(ctx, binds, "/nowhere"))

    def test_make_visible(self):
        proj = self.mkdir("work", "proj")
        f = os.path.join(proj, "a.py")
        open(f, "w").close()
        ctx = self.pctx()
        w = self.worker(ctx, name="c")
        inst = {"runtime": "podman", "container": "c", "pid": 1, "mounts": []}
        with unittest.mock.patch.object(cw, "container_mountpoints", lambda c, pid: set()):
            self.assertEqual(cw.make_visible(ctx, inst, f), f)             # bound at its own path
            self.assertEqual(self.stack(ctx, w), [(proj, proj, False)])
            self.assertEqual(cw.worker_binds(cw.read_worker(ctx, "c"))[0]["by"], "code")
            with self.assertRaises(cw.CwrapError):
                cw.make_visible(ctx, inst, os.path.dirname(ctx.host.home))   # a parent of the home
        with unittest.mock.patch.object(cw, "container_mountpoints", lambda c, pid: {proj}):
            self.assertEqual(cw.make_visible(ctx, inst, f), f)           # visible: no new bind
        self.assertEqual(len(self.stack(ctx, w)), 1)

    def test_find_worker(self):
        ctx = self.pctx()
        self.worker(ctx, name="cwrap-default-shell-abc123")
        self.worker(ctx, name="cwrap-default-run-def456")
        with unittest.mock.patch.object(cw, "lock_held", lambda p: True):
            for to in ("shell-abc123", "cwrap-default-shell-abc123", "abc123"):
                self.assertEqual(cw.find_worker(ctx, to)[0], "cwrap-default-shell-abc123")
            with self.assertRaisesRegex(cw.CwrapError, "running: run-def456, shell-abc123"):
                cw.find_worker(ctx, "nope")
            with self.assertRaisesRegex(cw.CwrapError, "no GUI instance"):
                cw.find_worker(ctx)
        with unittest.mock.patch.object(cw, "read_instance", lambda c, p=None: {"container": "cwrap-default-gui-1"}):
            self.assertEqual(cw.find_worker(ctx)[0], "cwrap-default-gui-1")

    def test_format(self):
        binds = [{"src": "/p", "dst": "/p", "ro": False, "by": "code"},
                 {"src": "/usr/share", "dst": "/wrk/usr/share", "ro": True, "by": "bind"}]
        self.assertEqual([l.split() for l in cw.format_worker_binds(binds)],
                         [["#1", "/p", "(code)"], ["#2", "read-only", "/wrk/usr/share", "<-", "/usr/share", "(bind)"]])


class SessionRecordTest(Base):
    """`cwrap status` lists the running podman sessions with their own directories."""

    def test_running_sessions_and_format(self):
        import fcntl
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        rec = {"kind": "shell", "own": ["/p/GL"],
               "dirs": [["/p/GL", "/p/GL", "rw", "current directory"],
                        ["/a/data", "/data", "ro", "/home/u/.config/cwrap/profiles/x.ini"]]}
        for n in ("cwrap-x-shell-aaaaaa", "cwrap-x-shell-bbbbbb"):
            with open(os.path.join(d, n + ".json"), "w") as fh:
                json.dump(rec, fh)
            open(os.path.join(d, n + ".lock"), "w").close()
        fd = os.open(os.path.join(d, "cwrap-x-shell-aaaaaa.lock"), os.O_RDWR)
        self.addCleanup(os.close, fd)
        with unittest.mock.patch.object(cw, "lock_held", lambda p: p.endswith("aaaaaa.lock")):
            got = cw.running_sessions(d)
        self.assertEqual([n for n, _ in got], ["cwrap-x-shell-aaaaaa"])   # the other one ended
        lines = [l.rstrip() for l in cw.format_session_dirs(got[0][1])]
        self.assertEqual(lines[0].split(), ["/p/GL", "current", "directory"])
        self.assertIn("/data <- /a/data", lines[1])
        self.assertIn("read-only", lines[1])
        self.assertTrue(lines[1].endswith("[mounts] in x.ini"))


class LocalBaseTest(Base):
    """[sandbox] local_candidates: the whole sandbox base leaves an NFS home (as in csbx)."""

    class NfsHomeHost(FakeHost):
        def fs_type(self, path):
            return "nfs4" if os.path.realpath(path).startswith(self.home) else "ext4"

    def resolve(self, text):
        host = self.NfsHomeHost(self.tmp)
        cfg = cw.Config()
        cfg._merge_text(text, "group.ini")
        return cw.resolve_sandbox_base(cfg, host, "default"), cfg

    def test_local_candidates(self):
        local = self.mkdir("l")
        sbx, cfg = self.resolve("[sandbox]\nlocal_candidates = /nonexistent/x %s\n" % local)
        self.assertEqual(sbx.base, os.path.join(local, "cwrap"))
        self.assertEqual(cfg.problems, [])

    def test_no_usable_candidate_stays_in_home(self):
        sbx, _ = self.resolve("[sandbox]\nlocal_candidates = /nonexistent/x\n")
        self.assertTrue(sbx.base.startswith(os.path.join(self.tmp, "realhome")))
        self.assertIn("/nonexistent/x", sbx.reason)


class PodmanStorageTest(Base):
    """podman's own storage on an NFS home: install.sh moves it to a local disk."""

    class NfsHomeHost(FakeHost):
        def fs_type(self, path):
            return "nfs4" if os.path.realpath(path).startswith(self.home) else "ext4"

    def setUp(self):
        super().setUp()
        # a recent podman, whatever this computer has (podman 3 always takes fuse-overlayfs)
        patcher = unittest.mock.patch.object(cw, "expected_podman_version", lambda c: "4.9.3")
        patcher.start()
        self.addCleanup(patcher.stop)

    def sctx(self, ini="", env=None, files=None):
        host = self.NfsHomeHost(self.tmp, files=files)
        host.env.update(env or {})
        self.local = self.mkdir("l")
        return self.ctx(argv=("shell",), ini="local_candidates = /nonexistent/x %s\n" % self.local + ini, host=host)

    def conf(self, ctx, text):
        p = cw.storage_conf_path(ctx.host)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(text)

    def test_plans(self):
        ctx = self.sctx()
        plan = cw.podman_storage_plan(ctx)
        self.assertEqual((plan["state"], plan["graphroot"]), ("create", os.path.join(self.local, "containers", "storage")))
        self.assertIn("install.sh", cw.storage_problem(ctx))
        # the storage is elsewhere already: on a local disk by XDG_DATA_HOME or the system's setting
        self.assertEqual(cw.podman_storage_plan(self.sctx(env={"XDG_DATA_HOME": self.mkdir("data")}))["state"], "ok")
        ctx = self.sctx(files={"/etc/containers/storage.conf": 'rootless_storage_path = "/var/tmp/$USER/st"\n'})
        self.assertEqual(cw.podman_storage_plan(ctx)["graphroot"], "/var/tmp/alice/st")
        self.assertIsNone(cw.storage_problem(ctx))
        self.assertEqual(cw.podman_storage_plan(self.sctx(env={"CONTAINERS_STORAGE_CONF": "/x"}))["state"], "external")
        nolocal = self.ctx(ini="local_candidates = /nonexistent/x\n", host=self.NfsHomeHost(self.tmp))
        self.assertEqual(cw.podman_storage_plan(nolocal)["state"], "no-local")

    def test_existing_conf_is_never_changed(self):
        ctx = self.sctx()
        self.conf(ctx, '[storage]\ndriver = "overlay"\ngraphroot = "%s/st"\n' % ctx.host.home)
        self.assertEqual(cw.podman_storage_plan(ctx)["state"], "conf-nfs")
        ctx.args.rest = ["write"]
        self.assertEqual(cw.cmd_storage(ctx), 1)
        self.conf(ctx, '[storage]\ngraphroot = "%s"\n' % self.local)
        self.assertEqual(cw.podman_storage_plan(ctx)["state"], "ok")

    def test_fuse_decision_and_content(self):
        ctx = self.sctx()
        g = os.path.join(self.local, "containers", "storage")
        with unittest.mock.patch.object(cw, "native_overlay_works", lambda c, d: False):
            self.assertTrue(cw.storage_needs_fuse(ctx, g))
        with unittest.mock.patch.object(cw, "native_overlay_works", lambda c, d: True):
            self.assertFalse(cw.storage_needs_fuse(ctx, g))
        # podman 3 (Ubuntu 22.04): fuse-overlayfs, whatever the probe says
        with unittest.mock.patch.object(cw, "expected_podman_version", lambda c: "3.4.4"), \
                unittest.mock.patch.object(cw, "native_overlay_works", lambda c, d: True):
            self.assertTrue(cw.storage_needs_fuse(ctx, g))
        text = cw.storage_conf_content(g, "/usr/bin/fuse-overlayfs")
        self.assertEqual((cw.toml_value(text, "graphroot"), cw.toml_value(text, "mount_program")),
                         (g, "/usr/bin/fuse-overlayfs"))
        self.assertIsNone(cw.toml_value(cw.storage_conf_content(g), "mount_program"))

    def test_write(self):
        ctx = self.sctx(ini="", env={})
        ctx.args.rest = ["write"]
        g = os.path.join(self.local, "containers", "storage")
        ctx.host.run = lambda argv, timeout=60, input_text=None: (0, "%s overlay\n" % g, "")
        with unittest.mock.patch.object(cw, "native_overlay_works", lambda c, d: True):
            self.assertEqual(cw.cmd_storage(ctx), 0)
        with open(cw.storage_conf_path(ctx.host)) as fh:
            text = fh.read()
        self.assertTrue(text.startswith(cw.STORAGE_CONF_HEADER))
        self.assertTrue(os.path.isdir(g))
        self.assertEqual(cw.podman_storage_plan(ctx)["state"], "ok")
        ctx2 = self.sctx()
        os.unlink(cw.storage_conf_path(ctx2.host))
        ctx2.args.rest = ["write"]
        ctx2.host.which = lambda name: None
        with unittest.mock.patch.object(cw, "native_overlay_works", lambda c, d: False):
            with self.assertRaisesRegex(cw.CwrapError, "fuse-overlayfs"):
                cw.cmd_storage(ctx2)


class OsReleaseTest(Base):
    """Decisions made before podman is installed come from /etc/os-release."""

    RELEASES = {
        "jammy": ('NAME="Ubuntu"\nVERSION_ID="22.04"\nID=ubuntu\nID_LIKE=debian\nUBUNTU_CODENAME=jammy\n', "3.4.4"),
        "noble": ('NAME="Ubuntu"\nVERSION_ID="24.04"\nID=ubuntu\nID_LIKE=debian\nUBUNTU_CODENAME=noble\n', None),
        "mint21": ('NAME="Linux Mint"\nVERSION_ID="21.3"\nID=linuxmint\nID_LIKE="ubuntu debian"\n'
                   'UBUNTU_CODENAME=jammy\n', "3.4.4"),
        "debian12": ('NAME="Debian GNU/Linux"\nVERSION_ID="12"\nID=debian\n', "4.3.1"),
        "rocky9": ('NAME="Rocky Linux"\nVERSION_ID="9.5"\nID="rocky"\nID_LIKE="rhel centos fedora"\n', None),
        "empty": ("", None),
    }

    def test_podman_version_of_the_release(self):
        for name, (text, want) in self.RELEASES.items():
            host = FakeHost(self.tmp, files={"/etc/os-release": text})
            self.assertEqual(cw.os_podman_version(host), want, name)
            self.assertEqual(cw.os_rpm(host), name == "rocky9", name)

    def test_expected_version_prefers_the_installed_podman(self):
        ctx = self.ctx(files={"/etc/os-release": self.RELEASES["jammy"][0]})
        ctx.host.which = lambda name: None
        self.assertEqual(cw.expected_podman_version(ctx), "3.4.4")
        ctx.host.which = lambda name: "/usr/bin/" + name
        ctx.host.run = lambda argv, timeout=60, input_text=None: (0, "podman version 5.7.0\n", "")
        self.assertEqual(cw.expected_podman_version(ctx), "5.7.0")


class ProfileTest(Base):
    """Profile selection and layering without --config (the normal case)."""

    def setUp(self):
        super().setUp()
        self.host = FakeHost(self.tmp)
        self.host.env["CWRAP_GROUP_CONFIG"] = os.path.join(self.tmp, "group.ini")
        self.cdir = os.path.join(self.host.home, ".config", "cwrap")
        os.makedirs(os.path.join(self.cdir, "profiles"))

    def write(self, rel, text):
        path = os.path.join(self.tmp, rel) if rel == "group.ini" else os.path.join(self.cdir, rel)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def load(self, *argv):
        args = cw.parse_args(list(argv) + ["shell"])
        cfg = cw.load_config(self.host, args)
        return cfg, cw.Context(self.host, cfg, args)

    def test_selection_order(self):
        self.write("profiles/lab.ini", "")
        self.write("profiles/env.ini", "")
        self.write("profiles/cli.ini", "")
        self.assertEqual(self.load()[0].profile, "default")
        self.write("cwrap.ini", "[general]\nprofile = lab\n")
        self.assertEqual(self.load()[0].profile, "lab")
        self.host.env["CWRAP_PROFILE"] = "env"
        self.assertEqual(self.load()[0].profile, "env")
        self.assertEqual(self.load("--profile", "cli")[0].profile, "cli")

    def test_group_default_profile(self):
        self.write("profiles/lab.ini", "")
        self.write("group.ini", "[general]\nprofile = lab\n")
        self.assertEqual(self.load()[0].profile, "lab")

    def test_missing_profile_file(self):
        with self.assertRaises(cw.CwrapError):
            self.load("--profile", "typo")
        cfg, ctx = self.load()                       # default needs no file
        self.assertEqual(ctx.sbx.home, os.path.join(self.host.home, "cwrap", "default", "home"))

    def test_layers_and_opt_out(self):
        self.write("group.ini", "[gui]\nborder = red,1\nclipboard = off\n")
        self.write("cwrap.ini", "[gui]\nclipboard = to-sandbox\n[mounts]\n/data = ro\n")
        self.write("profiles/lab.ini", "[gui]\nborder = blue,3\n")
        cfg, _ = self.load("--profile", "lab")
        self.assertEqual((cfg.get("gui", "border"), cfg.get("gui", "clipboard")), ("blue,3", "to-sandbox"))
        self.assertEqual(cfg.get("mounts", "/data"), "ro")
        self.write("profiles/lab.ini", "[profile]\ninclude_user_config = no\n")
        cfg, _ = self.load("--profile", "lab")
        self.assertEqual(cfg.get("gui", "clipboard"), "off")         # from group.ini only
        self.assertEqual(cfg.get("mounts", "/data", None), None)

    def test_general_profile_in_profile_file_is_flagged(self):
        self.write("profiles/lab.ini", "[general]\nprofile = other\n")
        cfg, _ = self.load("--profile", "lab")
        self.assertTrue(any("only works in cwrap.ini" in p for p in cfg.problems))

    def test_config_layers(self):
        self.write("group.ini", "[gui]\nborder = red,1\n")
        self.write("cwrap.ini", "[gui]\nclipboard = off\n")
        dbg = self.write("profiles/dbg.ini", "[gui]\nidle_stop = 1h\n")
        cfg, _ = self.load("--config", dbg)
        self.assertEqual((cfg.get("gui", "border"), cfg.get("gui", "clipboard"), cfg.get("gui", "idle_stop")),
                         ("red,1", "off", "1h"))
        self.assertTrue(cfg.debug_config)
        cfg, _ = self.load("--config", dbg, "--config-layer", "user")
        self.assertEqual((cfg.get("gui", "border"), cfg.get("gui", "clipboard")), ("red,1", "both"))
        cfg, _ = self.load("--config", dbg, "--config-layer", "all")
        self.assertEqual((cfg.get("gui", "border"), cfg.get("gui", "clipboard")), ("magenta,2", "both"))

    def hold(self, ctx_or_dir, dirs):
        """Pretend a sandbox of that profile runs: hold its active.lock, write its dirs.json."""
        d = ctx_or_dir
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "dirs.json"), "w") as fh:
            import json
            json.dump(dirs, fh)
        fd = os.open(os.path.join(d, "active.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_SH)
        self.addCleanup(os.close, fd)

    def test_collision_with_other_running_profile(self):
        self.write("profiles/lab.ini", "")
        _, ctx = self.load()
        other = os.path.join(ctx.sbx.run_base, "lab")
        self.hold(other, {"home": os.path.join(self.tmp, "elsewhere", "home"), "tmp": None, "var": None})
        cw.check_running(ctx)                                    # different dirs: fine
        self.hold(other, {"home": os.path.dirname(ctx.sbx.home), "tmp": None, "var": None})
        with self.assertRaises(cw.CwrapError) as cm:             # their home contains ours
            cw.check_running(ctx)
        self.assertIn("profile lab is running", str(cm.exception))

    def test_same_profile_running(self):
        _, ctx = self.load()
        self.hold(ctx.sbx.run, ctx.sbx.dirs())
        cw.check_running(ctx)                                    # more sessions of one profile: fine
        dbg = self.write("profiles/dbg.ini", "")
        _, dctx = self.load("--config", dbg)
        with self.assertRaises(cw.CwrapError):                   # --config: refused
            cw.check_running(dctx)

    def test_take_profile_lock_records_dirs(self):
        _, ctx = self.load()
        ctx.sbx.ensure()
        fd = cw.take_profile_lock(ctx)
        self.addCleanup(os.close, fd)
        self.assertEqual([n for n, _ in cw.running_profiles(ctx)], ["default"])

    def test_ask_keyring_password(self):
        self.write("cwrap.ini", "[profile]\nask_keyring_password = yes\n")
        _, ctx = self.load()
        self.assertIsNone(cw.sandbox_keyring_password(ctx)[0])
        self.assertEqual(cw.gui_env(ctx)["CWRAP_KEYRING"], "ask")
        self.write("cwrap.ini", "")
        _, ctx = self.load()
        self.assertEqual(cw.gui_env(ctx)["CWRAP_KEYRING"], "password")


class MountParseTest(Base):
    def test_config_mount_forms(self):
        h = FakeHost(self.tmp)
        m = cw.parse_config_mount("/data", "ro", h, "t")
        self.assertEqual((m.src, m.dst, m.mode), ("/data", "/data", "ro"))
        m = cw.parse_config_mount("/data", "~/x rw", h, "t")
        self.assertEqual((m.src, m.dst, m.mode), (h.home + "/x", "/data", "rw"))
        m = cw.parse_config_mount("~/texmf", "", h, "t")
        self.assertEqual((m.src, m.mode), (h.home + "/texmf", "ro"))
        self.assertIsNone(cw.parse_config_mount("/data", "off", h, "t"))
        with self.assertRaises(cw.CwrapError):
            cw.parse_config_mount("/data", "/a /b rw", h, "t")
        with self.assertRaises(cw.CwrapError):
            cw.parse_config_mount("/data", "/a maybe", h, "t")

    def test_volume_spec(self):
        h = FakeHost(self.tmp)
        m = cw.parse_volume_spec("/a:/b:ro", h, "-v")
        self.assertEqual((m.src, m.dst, m.mode), ("/a", "/b", "ro"))
        m = cw.parse_volume_spec("/a", h, "--ro", "ro")
        self.assertEqual((m.src, m.dst, m.mode), ("/a", "/a", "ro"))

    def test_refusals(self):
        ctx = self.ctx()
        home = ctx.host.home
        ssh = self.mkdir("realhome", ".ssh")
        data = self.mkdir("data")
        bad = [cw.Mount(home, "/x", "ro", "t"),
               cw.Mount(ssh, "/x", "ro", "t"),
               cw.Mount(data, "/usr", "ro", "t"),
               cw.Mount(data, "/usr/does-not-exist-cwrap", "ro", "t"),
               cw.Mount(data, "/wrk", "ro", "t"),
               cw.Mount(data, "/wrk/x/y", "ro", "t"),
               cw.Mount(data, "/wrk/..", "ro", "t"),
               cw.Mount(data, "/run/cwrap/x", "ro", "t"),
               cw.Mount(data, home, "ro", "t"),
               cw.Mount(os.path.join(self.tmp, "missing"), "/x", "ro", "t"),
               cw.Mount(self.tmp, "/x", "ro", "t")]          # contains the sandbox root
        for m in bad:
            with self.assertRaises(cw.CwrapError, msg=repr(m)):
                cw.check_mount(m, ctx)
        cw.check_mount(cw.Mount(data, "/data", "rw", "t"), ctx)
        cw.check_mount(cw.Mount(data, "/usr/share", "ro", "t"), ctx)    # exists on the host
        cw.check_mount(cw.Mount(data, "/wrk/x", "ro", "t"), ctx)        # [mounts] /wrk/NAME = DIR


class CwdTest(Base):
    def plan(self, cwd, ini="", argv=("--dry-run", "shell")):
        ctx = self.ctx(argv=argv, ini=ini, cwd=cwd)
        mounts, chdir, start = cw.collect_mounts(ctx)
        cwdm = [m for m in mounts if m.origin == "current directory"]
        return (cwdm[0] if cwdm else None), chdir, start, ctx

    def test_project_dir_is_mounted(self):
        proj = self.mkdir("realhome", "proj")
        m, chdir, start, _ = self.plan(proj)
        self.assertEqual((m.src, m.dst, m.mode, chdir, start), (proj, proj, "rw", proj, None))

    def test_cwd_ro(self):
        proj = self.mkdir("realhome", "proj")
        m, _, _, _ = self.plan(proj, argv=("--dry-run", "--cwd-ro", "shell"))
        self.assertEqual(m.mode, "ro")

    def test_home_and_parent(self):
        m, chdir, start, ctx = self.plan(os.path.join(self.tmp, "realhome"))
        self.assertIsNone(m)
        self.assertEqual(chdir, ctx.host.home)
        m, chdir, start, ctx = self.plan(self.tmp)
        self.assertIsNone(m)
        self.assertEqual(start, self.tmp)

    def test_credentials_dir(self):
        ssh = self.mkdir("realhome", ".ssh")
        m, chdir, start, _ = self.plan(ssh)
        self.assertIsNone(m)
        self.assertEqual(start, ssh)

    def test_inside_sandbox_home(self):
        d = self.mkdir("sbx", "default", "home", "wrk", "x")
        m, chdir, start, ctx = self.plan(d)
        self.assertIsNone(m)
        self.assertEqual(start, ctx.host.home + "/wrk/x")

    def test_under_configured_rw_mount(self):
        data = self.mkdir("data")
        sub = self.mkdir("data", "sub")
        m, chdir, start, _ = self.plan(sub, ini="[mounts]\n/d = %s rw\n" % data)
        self.assertIsNone(m)
        self.assertEqual(start, "/d/sub")

    def test_under_configured_ro_mount_goes_rw_on_top(self):
        data = self.mkdir("data")
        sub = self.mkdir("data", "sub")
        m, chdir, start, _ = self.plan(sub, ini="[mounts]\n/d = %s ro\n" % data)
        self.assertEqual((m.src, m.dst, m.mode), (sub, "/d/sub", "rw"))

    def test_system_dir(self):
        m, chdir, start, _ = self.plan("/usr/share")
        self.assertIsNone(m)
        self.assertEqual(start, "/usr/share")

class IdentityTest(Base):
    def test_files(self):
        files = {
            "/etc/passwd": "root:x:0:0:root:/root:/bin/bash\nalice:x:999:999:old:/old:/bin/sh\n",
            "/etc/group": "root:x:0:\nalice:x:500:\n",
            "/etc/nsswitch.conf": ("# comment\npasswd:         files sss systemd\n"
                                   "group:          sss [NOTFOUND=return] files\n"
                                   "hosts:          files mdns4_minimal [NOTFOUND=return] dns\n"
                                   "sudoers:        sss\n"),
            "/etc/hosts": "127.0.0.1 localhost\n",
        }
        h = FakeHost(self.tmp, files=files)
        out = cw.identity_files(h, hostname="box")
        self.assertIn("root:x:0:0:root:/root:/bin/bash", out["passwd"])
        self.assertIn("alice:x:%d:500:Alice:%s:/bin/bash" % (h.uid, h.home), out["passwd"])
        self.assertNotIn("/old", out["passwd"])
        self.assertIn("alice:x:500:", out["group"])               # local group kept as is
        self.assertIn("physics-lab:x:1234:alice", out["group"])   # directory (AD) group added
        nss = out["nsswitch.conf"]
        self.assertIn("passwd:         files systemd", nss)
        self.assertIn("group:          files", nss)
        self.assertIn("hosts:          files mdns4_minimal [NOTFOUND=return] dns", nss)
        self.assertIn("sudoers:        files", nss)
        self.assertNotIn("sss", nss)
        self.assertTrue(out["hosts"].endswith("127.0.1.1 box\n"))
        self.assertNotIn("hosts", cw.identity_files(h, hostname=""))

    def test_etc_symlink_target(self):
        # RHEL: /etc/nsswitch.conf -> /etc/authselect/nsswitch.conf (a mount on a symlink fails)
        links = {"/etc/nsswitch.conf": "/etc/authselect/nsswitch.conf", "/etc/hosts": "/run/elsewhere/hosts"}
        with unittest.mock.patch.object(cw.os.path, "islink", lambda p: p in links), \
                unittest.mock.patch.object(cw.os.path, "realpath", lambda p: links.get(p, p)), \
                unittest.mock.patch.object(cw.os.path, "isfile", lambda p: True):
            self.assertEqual(cw.etc_file_target("/etc/nsswitch.conf"), "/etc/authselect/nsswitch.conf")
            self.assertEqual(cw.etc_file_target("/etc/passwd"), "/etc/passwd")
            self.assertEqual(cw.etc_file_target("/etc/hosts"), "/etc/hosts")      # outside /etc: as is

    def test_os_rpm_package_names(self):
        rocky = FakeHost(self.tmp, files={"/etc/os-release": 'ID="rocky"\nID_LIKE="rhel centos fedora"\n'})
        ubuntu = FakeHost(self.tmp, files={"/etc/os-release": "ID=ubuntu\nID_LIKE=debian\n"})
        self.assertTrue(cw.os_rpm(rocky))
        self.assertFalse(cw.os_rpm(ubuntu))
        self.assertEqual(cw.pkg_names(rocky, "libsecret-tools", "dbus", "libsecret-tools"), "libsecret dbus")
        self.assertEqual(cw.pkg_names(ubuntu, "libsecret-tools"), "libsecret-tools")

    def test_ensure_identity_writes_and_caches(self):
        ctx = self.ctx(argv=("shell",))
        d = cw.ensure_identity(ctx)
        with open(os.path.join(d, ".stamp")) as fh:
            stamp = fh.read()
        for f in ("passwd", "group", "nsswitch.conf"):
            self.assertTrue(os.path.exists(os.path.join(d, f)))
        os.utime(os.path.join(d, ".stamp"), (1, 1))     # very old -> rewritten
        cw.ensure_identity(ctx)
        with open(os.path.join(d, ".stamp")) as fh:
            self.assertEqual(fh.read(), stamp)
        self.assertGreater(os.stat(os.path.join(d, ".stamp")).st_mtime, 1)


class ArgvTest(Base):
    def build(self, ctx, kind="run", prog=("true",), interactive=False):
        ctx.sbx.ensure()
        argv, info = cw.build_podman_argv(ctx, kind, list(prog), interactive=interactive)
        env = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "-e")
        return argv, info, env

    def test_env_is_clean(self):
        _, _, env = self.build(self.ctx(), "shell", [], interactive=True)
        self.assertNotIn("SSH_AUTH_SOCK", env)
        self.assertEqual(env["HOME"], os.path.join(self.tmp, "realhome"))
        self.assertEqual(env["CWRAP_GIT_NAME"], "Alice")

    def test_env_passthrough(self):
        ctx = self.ctx(ini="[env]\nTERM =\nFOO = $USER-x\n")
        env = cw.session_env(ctx, "shell")
        self.assertEqual(env["TERM"], "xterm")
        self.assertEqual(env["FOO"], "alice-x")

    def test_network_none_and_hostname(self):
        argv, _, _ = self.build(self.ctx(ini="hostname = box\n[network]\nmode = none\n"))
        self.assertEqual(argv[argv.index("--network") + 1], "none")
        self.assertEqual(argv[argv.index("--hostname") + 1], "box")
        ctx = self.ctx()
        argv, _, _ = self.build(ctx)
        self.assertEqual(argv[argv.index("--hostname") + 1], ctx.host.hostname)      # the host's

    def test_gpu_devices(self):
        class GpuHost(FakeHost):
            def glob(self, pattern):
                return {"/dev/nvidia*": ["/dev/nvidia0", "/dev/nvidiactl"], "/dev/dri": ["/dev/dri"]}.get(pattern, [])
        ctx = self.ctx(argv=("--dry-run", "--gpu", "shell"), host=GpuHost(self.tmp))
        argv, info, _ = self.build(ctx)
        self.assertIn(["--device", "/dev/nvidia0:/dev/nvidia0"], [argv[i:i + 2] for i in range(len(argv))])
        self.assertEqual(cw.hidden_ops(info["ops"]), [])

    def gpu_host(self, devs, modprobe=None, driver=True, smi=True):
        """A host whose NVIDIA driver has GPU minors 0 and 1; devs: the /dev/nvidia* files, which
        a successful nvidia-modprobe call adds to. modprobe: its path, or None if not installed."""
        tmp = self.tmp

        class GpuHost(FakeHost):
            calls = []

            def glob(self, pattern):
                if pattern == "/proc/driver/nvidia":
                    return [pattern] if driver else []
                if pattern == "/proc/driver/nvidia/gpus/*/information":
                    return ["/proc/driver/nvidia/gpus/%s/information" % b for b in ("a", "b")] if driver else []
                return {"/dev/nvidia*": sorted(devs), "/dev/dri": ["/dev/dri"]}.get(pattern, [])

            def read_file(self, path):
                if path.startswith("/proc/driver/nvidia/gpus/"):
                    return "Model: X\nDevice Minor: \t %d\n" % "ab".index(path.split("/")[-2])
                return super().read_file(path)

            def which(self, name):
                return {"nvidia-modprobe": modprobe, "nvidia-smi": "/usr/bin/nvidia-smi" if smi else None}.get(
                    name, super().which(name))

            def run(self, argv, timeout=60, input_text=None):
                if argv[0] == modprobe:
                    self.calls.append(argv[1:])
                    for a in argv[1:]:
                        if a.startswith("-c="):
                            devs.update({"/dev/nvidiactl", "/dev/nvidia" + a[3:]})
                    if "-u" in argv:
                        devs.update({"/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"})
                    return 0, "", ""
                return super().run(argv, timeout, input_text)
        return GpuHost(tmp)

    def gpu_start(self, host, dry=False):
        ctx = self.ctx(argv=(("--dry-run",) if dry else ()) + ("--gpu", "shell"), host=host)
        err = io.StringIO()
        with unittest.mock.patch.object(cw, "_said", set()), contextlib.redirect_stderr(err):
            ops = cw.gpu_ops(ctx)
        return [op.dst for op in ops], err.getvalue()

    def test_gpu_all_present(self):
        devs = {"/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia1", "/dev/nvidia-uvm"}
        host = self.gpu_host(devs, modprobe="/usr/bin/nvidia-modprobe")
        dsts, err = self.gpu_start(host)
        self.assertIn("/dev/nvidia-uvm", dsts)
        self.assertEqual((host.calls, err), ([], ""))

    def test_gpu_uvm_made_with_nvidia_modprobe(self):
        host = self.gpu_host({"/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia1"}, modprobe="/usr/bin/nvidia-modprobe")
        dsts, err = self.gpu_start(host)
        self.assertEqual(host.calls, [["-u", "-c=0"]])
        self.assertIn("/dev/nvidia-uvm", dsts)
        self.assertIn("/dev/nvidia-uvm-tools", dsts)
        self.assertEqual(err, "")

    def test_gpu_all_made_after_boot(self):
        host = self.gpu_host(set(), modprobe="/usr/bin/nvidia-modprobe")
        dsts, err = self.gpu_start(host)
        self.assertEqual(host.calls, [["-c=0"], ["-c=1"], ["-u", "-c=0"]])
        self.assertTrue({"/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia1", "/dev/nvidia-uvm"} <= set(dsts))
        self.assertEqual(err, "")

    def test_gpu_dry_run_makes_nothing(self):
        host = self.gpu_host({"/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia1"}, modprobe="/usr/bin/nvidia-modprobe")
        dsts, err = self.gpu_start(host, dry=True)
        self.assertEqual(host.calls, [])
        self.assertNotIn("/dev/nvidia-uvm", dsts)
        self.assertIn("a real start makes them: nvidia-modprobe -u -c=0", err)

    def test_gpu_uvm_missing_without_nvidia_modprobe(self):
        host = self.gpu_host({"/dev/nvidiactl", "/dev/nvidia0", "/dev/nvidia1"})
        dsts, err = self.gpu_start(host)
        self.assertNotIn("/dev/nvidia-uvm", dsts)
        self.assertIn("/dev/nvidia-uvm missing on the host, so CUDA will not work", err)
        self.assertIn("nvidia-modprobe -u -c=0 (package nvidia-modprobe", err)
        self.assertIn("sudo modprobe nvidia-uvm", err)

    def test_gpu_modprobe_fails(self):
        host = self.gpu_host({"/dev/nvidiactl", "/dev/nvidia0"}, modprobe="/usr/bin/nvidia-modprobe")
        host.run = lambda argv, timeout=60, input_text=None: (1, "", "denied")
        dsts, err = self.gpu_start(host)
        self.assertIn("/dev/nvidia1, /dev/nvidia-uvm missing on the host, so the NVIDIA GPU will not work", err)
        self.assertIn("/usr/bin/nvidia-modprobe could not create them", err)

    def test_gpu_no_driver(self):
        dsts, err = self.gpu_start(self.gpu_host(set(), driver=False))
        self.assertEqual((dsts, err.count("kernel module is not loaded")), (["/dev/dri"], 1))
        dsts, err = self.gpu_start(self.gpu_host(set(), driver=False, smi=False))     # AMD/Intel only
        self.assertEqual((dsts, err), (["/dev/dri"], ""))

    def test_command_tail(self):
        argv, _, _ = self.build(self.ctx(), prog=("make", "-j4"))
        self.assertEqual(argv[-4:], ["/bin/bash", "/run/cwrap/lib/entry.sh", "make", "-j4"])


class GuiTest(Base):
    def apps(self, ctx):
        ctx.apps = self.mkdir("apps")
        return ctx.apps

    def put_app(self, apps, rel, ver, files):
        d = os.path.join(apps, *rel.split("/"))
        os.makedirs(os.path.join(d, ver), exist_ok=True)
        with open(os.path.join(d, "current"), "w") as fh:
            fh.write(ver + "\n")
        for f in files:
            p = os.path.join(d, ver, f)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(p, 0o755)

    def test_app_paths_inside(self):
        ctx = self.ctx()
        apps = self.apps(ctx)
        self.assertIsNone(cw.desktop_bin(ctx))
        self.put_app(apps, "claude-desktop", "6.1", ["usr/lib/claude-desktop/claude-desktop"])
        self.put_app(apps, "vscode", "1.2", ["VSCode-linux-x64/bin/code"])
        self.assertEqual(cw.desktop_bin(ctx), "/run/cwrap/apps/claude-desktop/usr/lib/claude-desktop/claude-desktop")
        self.assertEqual(cw.code_dir(ctx), "/run/cwrap/apps/vscode/VSCode-linux-x64")

    def test_firefox_detection(self):
        snapwrap = os.path.join(self.tmp, "ff-snap")
        with open(snapwrap, "w") as fh:
            fh.write("#!/bin/sh\nexec /snap/bin/firefox \"$@\"\n")
        real = os.path.join(self.tmp, "ff-real")
        with open(real, "wb") as fh:
            fh.write(b"\x7fELF....")
        self.assertFalse(cw.host_firefox_usable(snapwrap))
        self.assertTrue(cw.host_firefox_usable(real))
        self.assertFalse(cw.host_firefox_usable(os.path.join(self.tmp, "none")))
        ctx = self.ctx(ini="[browser]\norder = bundled\n")
        apps = self.apps(ctx)
        self.assertIsNone(cw.firefox_path(ctx))
        self.put_app(apps, "firefox", "161.0", ["firefox/firefox"])
        self.assertEqual(cw.firefox_path(ctx), "/run/cwrap/apps/firefox/firefox/firefox")

    def test_gui_env(self):
        ctx = self.ctx(ini="[gui]\ndisplay = :120\nclipboard = to-sandbox\n")
        env = cw.gui_env(ctx)
        self.assertEqual(env["DISPLAY"], ":120")
        self.assertTrue(env["DBUS_SESSION_BUS_ADDRESS"].startswith("unix:path=/run/user/"))
        self.assertTrue(env["XAUTHORITY"].startswith("/run/user/"))
        self.assertEqual(env["CWRAP_CLIPBOARD"], "to-sandbox")
        for bad in ("[gui]\nclipboard = sometimes\n", "[gui]\ndisplay = x\n"):
            with self.assertRaises(cw.CwrapError):
                cw.gui_env(self.ctx(ini=bad))

    def test_visible_path(self):
        ctx = self.ctx()
        data = self.mkdir("data", "sub")
        inst = {"pid": 4242, "container": "c", "mounts": [[os.path.join(self.tmp, "data"), "/d"]]}
        ctx.host._files["/proc/4242/mountinfo"] = "8 1 0:9 / /d rw - ext4 /dev/x rw\n"
        self.assertEqual(cw.visible_path(ctx, inst, data), "/d/sub")
        inside_home = self.mkdir("sbx", "default", "home", "wrk")
        self.assertEqual(cw.visible_path(ctx, inst, inside_home), ctx.host.home + "/wrk")
        self.assertEqual(cw.visible_path(ctx, inst, "/usr/share"), "/usr/share")
        self.assertIsNone(cw.visible_path(ctx, inst, self.mkdir("elsewhere")))

    def test_code_args(self):
        self.assertEqual(cw.code_path_args(["-n", "a.py", "--locale", "fi", "b"]), [1, 4])
        self.assertEqual(cw.code_path_args(["--diff", "a", "b"]), [1, 2])
        with self.assertRaises(cw.CwrapError):
            cw.code_path_args(["--user-data-dir", "/x"])
        self.assertEqual(cw.split_goto("/nonexistent/x.py:12:3"), ("/nonexistent/x.py", ":12:3"))

    def test_browser_url(self):
        self.assertEqual(cw.browser_url("claude.ai/login"), "https://claude.ai/login")
        self.assertEqual(cw.browser_url(" https://x.org/a?b=1 "), "https://x.org/a?b=1")
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "-x", "two words", ""):
            self.assertIsNone(cw.browser_url(bad), bad)

    def test_keyring_password_file_mode(self):
        ctx = self.ctx(argv=("shell",), ini="[desktop]\nkeyring = file\n")
        self.assertTrue(cw.keyring_password_file(ctx).startswith(self.tmp))    # never the real config
        pw, where = cw.sandbox_keyring_password(ctx)
        self.assertEqual(len(pw), 43)
        self.assertEqual(oct(os.stat(where).st_mode & 0o777), "0o600")
        self.assertEqual(cw.sandbox_keyring_password(ctx)[0], pw)
        self.assertIsNone(cw.sandbox_keyring_password(self.ctx(ini="[desktop]\nkeyring = off\n"))[0])

    def keyring_ctx(self, err="secret-tool: Cannot create an item in a locked collection"):
        ctx = self.ctx(argv=("shell",))
        ctx.host.which = lambda name: "/usr/bin/" + name
        ctx.host.run = lambda argv, timeout=60, input_text=None: (1, "", err)
        return ctx

    def answer_on_tty(self, answer):
        stdin = unittest.mock.Mock(isatty=lambda: True, readline=lambda: answer + "\n")
        stderr = unittest.mock.Mock(isatty=lambda: True)
        return unittest.mock.patch.multiple(cw.sys, stdin=stdin, stderr=stderr), stderr

    def test_keyring_problem(self):
        h = FakeHost(self.tmp)
        self.assertEqual(cw.keyring_problem(h, "The name org.freedesktop.secrets was not provided by "
                                               "any .service files")[0], "noservice")
        self.assertEqual(cw.keyring_problem(h, "secret-tool: Cannot create an item in a locked "
                                               "collection")[0], "locked")
        self.assertEqual(cw.keyring_problem(h, "x\nweird failure"), ("other", "weird failure"))

    def test_keyring_unusable_asks_before_a_file(self):
        pf = lambda c: cw.keyring_password_file(c)
        # no terminal, no menu launch: an error, no file
        ctx = self.keyring_ctx()
        with unittest.mock.patch.dict(os.environ, {"CWRAP_GUI_ERRORS": ""}), \
                unittest.mock.patch.multiple(cw.sys, stdin=unittest.mock.Mock(isatty=lambda: False)):
            with self.assertRaisesRegex(cw.CwrapError, "no terminal or display"):
                cw.sandbox_keyring_password(ctx)
        self.assertFalse(os.path.exists(pf(ctx)))
        # status and dry runs never ask
        self.assertIsNone(cw.sandbox_keyring_password(ctx, create=False)[0])
        # cancel (also the default): how to fix, then an error, no file
        for answer in ("1", ""):
            patch, stderr = self.answer_on_tty(answer)
            with patch, self.assertRaisesRegex(cw.CwrapError, "cancelled"):
                cw.sandbox_keyring_password(ctx)
            out = "".join(c.args[0] for c in stderr.write.call_args_list)
            self.assertIn("Your desktop keyring cannot be used: it is locked", out)
            self.assertIn("Change Password", out)
            self.assertFalse(os.path.exists(pf(ctx)))
        # 2: the file, then used without asking
        patch, _ = self.answer_on_tty("2")
        with patch:
            pw, where = cw.sandbox_keyring_password(ctx)
        self.assertEqual(where, pf(ctx))
        self.assertEqual(oct(os.stat(where).st_mode & 0o777), "0o600")
        with unittest.mock.patch.object(cw, "choose_password_file", lambda *a: self.fail("asked")):
            self.assertEqual(cw.sandbox_keyring_password(ctx)[0], pw)

    def test_keyring_unusable_menu_dialog(self):
        ctx = self.keyring_ctx(err="")
        ctx.host.which = lambda name: None                 # secret-tool missing
        ctx.host.env["DISPLAY"] = ":0"
        shown = []
        def dialog(title, text, buttons, kind=None):
            shown.append((title, text, buttons))
            return answers.pop(0)
        notty = unittest.mock.patch.multiple(cw.sys, stdin=unittest.mock.Mock(isatty=lambda: False))
        with notty, unittest.mock.patch.dict(os.environ, {"CWRAP_GUI_ERRORS": "1"}), \
                unittest.mock.patch.object(cw, "host_dialog", dialog):
            answers = ["Cancel and show me how to fix", "OK"]
            with self.assertRaisesRegex(cw.CwrapError, "cancelled"):
                cw.sandbox_keyring_password(ctx)
            self.assertEqual(shown[0][2], ["Cancel and show me how to fix", "Use a password file"])
            self.assertIn("secret-tool is not installed", shown[0][1])
            self.assertIn("Install libsecret-tools", shown[1][1])
            self.assertFalse(os.path.exists(cw.keyring_password_file(ctx)))
            answers = ["Use a password file"]
            self.assertEqual(cw.sandbox_keyring_password(ctx)[1], cw.keyring_password_file(ctx))

    def test_no_display_is_an_error(self):
        ctx = self.ctx()
        ctx.dry_run = False
        ctx.host.env.pop("DISPLAY", None)
        with self.assertRaisesRegex(cw.CwrapError, "DISPLAY is not set"):
            cw.ensure_instance(ctx)

    def test_gui_commands_parse(self):
        a = cw.parse_args(["browser", "--clipboard"])
        self.assertTrue(a.from_clipboard)
        a = cw.parse_args(["--profile", "lab", "code", "-n", "x.py"])
        self.assertEqual((a.cmd, a.prog_args, a.global_argv), ("code", ["-n", "x.py"], ["--profile", "lab"]))
        a = cw.parse_args(["--gui", "run", "xeyes"])
        self.assertTrue(a.gui)
        self.assertEqual(cw.parse_args(["stop", "--all"]).all, True)


class SystemdTest(Base):
    def test_properties_split_between_slice_and_service(self):
        ctx = self.ctx(ini="[systemd]\nMemoryMax = 8G\nTasksMax = 2000\nCPUQuota = 200%\n"
                           "RuntimeMaxSec = 12h\nNice = 5\nMemoryDenyWriteExecute = no\n"
                           "IOSchedulingClass = idle\nOOMScoreAdjust =\n")
        slc, svc = cw.systemd_properties(ctx)
        self.assertEqual(slc, ["MemoryMax=8G", "TasksMax=2000", "CPUQuota=200%"])
        self.assertEqual(svc, ["RuntimeMaxSec=12h", "Nice=5", "MemoryDenyWriteExecute=no",
                               "IOSchedulingClass=idle"])

    def test_reserved_and_bad_keys(self):
        for ini, msg in (("KillMode = process", "set by cwrap"), ("ExecStart = /bin/true", "set by cwrap"),
                         ("memorymax = 1G", "not a systemd setting")):
            with self.assertRaisesRegex(cw.CwrapError, msg):
                cw.systemd_properties(self.ctx(ini="[systemd]\n" + ini + "\n"))

    def test_unit_names(self):
        self.assertEqual(cw.unit_names("lab-gpu"), ("cwrap-lab-gpu.service", "cwrap-lab\\x2dgpu.slice"))

    def test_group_value_can_be_unset(self):
        ctx = self.ctx(ini="[systemd]\nMemoryMax =\n")
        self.assertEqual(cw.systemd_properties(ctx), ([], []))

    def test_joining_a_running_instance_warns_about_start_options(self):
        warned = []
        inst = {"home": None, "gpu": False}
        for argv, ini, expect in (
                (("--gpu", "--net", "host", "desktop"), "",
                 "the GUI instance of profile default is already running. Options --gpu, --net may have no "
                 "effect if they contradict the current state (to apply them: cwrap stop, then start again)"),
                (("--no-gpu", "code"), "", "Option --no-gpu may have no effect if it contradicts"),
                (("--ro", "/data", "--gui", "shell"), "", "; to add a directory now: cwrap bind DIR)"),
                (("--env", "A=1", "--no-cwd", "desktop"), "", None),
                (("--gpu", "desktop"), "[general]\noption_warnings = no\n", None)):
            ctx = self.ctx(argv=argv, ini=ini)
            ctx.dry_run = False
            inst["home"] = ctx.sbx.home
            del warned[:]
            with unittest.mock.patch.object(cw, "check_running", lambda c: None), \
                    unittest.mock.patch.object(cw, "wait_unit_settled", lambda c: "active"), \
                    unittest.mock.patch.object(cw, "read_instance", lambda c: dict(inst)), \
                    unittest.mock.patch.object(cw, "warn", warned.append):
                cw.ensure_instance(ctx)
            if expect is None:
                self.assertEqual(warned, [], argv)
            else:
                self.assertEqual(len(warned), 1, argv)
                self.assertIn(expect, warned[0])

    def gui_ctx(self, ini=""):
        ctx = self.ctx(argv=("desktop",), ini="[desktop]\nkeyring = off\n" + ini)
        ctx.host.env["DISPLAY"] = ":0"
        ctx.host.which = lambda name: "/usr/bin/" + name
        return ctx

    def test_instance_starts_as_transient_service(self):
        ctx = self.gui_ctx("[systemd]\nMemoryMax = 8G\nRuntimeMaxSec = 12h\n")
        ctx.host.systemd = {"systemd-run --user --quiet": (1, "", "boom")}
        with unittest.mock.patch.object(cw, "gui_root", lambda c: (None, "/tree")), \
                unittest.mock.patch.object(cw, "host_x_display", lambda env: {}):
            with self.assertRaisesRegex(cw.CwrapError, "did not start \\(boom"):
                cw.ensure_instance(ctx, quiet=True)
        calls = ctx.host.calls
        setprop = [c for c in calls if "set-property" in c]
        self.assertEqual(setprop, [["systemctl", "--user", "set-property", "--runtime", "cwrap-default.slice",
                                    "MemoryMax=8G"]])
        run = [c for c in calls if c[0] == "systemd-run"][0]
        for arg in ("--unit=cwrap-default.service", "--slice=cwrap-default.slice", "Type=notify",
                    "KillMode=mixed", "RuntimeMaxSec=12h"):
            self.assertIn(arg, run)
        self.assertNotIn("MemoryMax=8G", run)
        self.assertEqual(run[-3:], ["--profile", "default", "_instance"])
        # the instance outlives the starting command: never in that command's directory
        self.assertIn("--working-directory=" + ctx.sbx.home, run)
        # the environment goes through a private file, removed again
        self.assertFalse(any(a.startswith("DISPLAY") for a in run))
        envarg = [a for a in run if a.startswith("--setenv=CWRAP_ENV_FILE=")][0]
        self.assertIn(str(os.getpid()), envarg)
        self.assertFalse(os.path.exists(envarg.split("=", 2)[2]))

    def test_read_instance_needs_active_unit_with_its_supervisor(self):
        ctx = self.gui_ctx()
        ctx.sbx.ensure()
        rec = {"pid": os.getpid(), "supervisor": 42, "home": ctx.sbx.home, "runtime": "podman"}
        with open(cw.instance_paths(ctx)["json"], "w") as fh:
            json.dump(rec, fh)
        ctx.host.systemd = {"show cwrap-default.service": (0, "MainPID=42\nActiveState=active\n", "")}
        self.assertEqual(cw.read_instance(ctx)["pid"], os.getpid())
        ctx.host.systemd = {"show cwrap-default.service": (0, "MainPID=43\nActiveState=active\n", "")}
        self.assertIsNone(cw.read_instance(ctx))
        ctx.host.systemd = {"show cwrap-default.service": (0, "MainPID=0\nActiveState=inactive\n", "")}
        self.assertIsNone(cw.read_instance(ctx))
        # an instance of cwrap 0.2's bwrap runtime is not taken for ours
        ctx.host.systemd = {"show cwrap-default.service": (0, "MainPID=42\nActiveState=active\n", "")}
        del rec["runtime"]
        with open(cw.instance_paths(ctx)["json"], "w") as fh:
            json.dump(rec, fh)
        self.assertIsNone(cw.read_instance(ctx))

    def test_stop_force_uses_systemctl_stop(self):
        ctx = self.ctx(argv=("stop", "--force"))
        self._instance_json(ctx)
        self.assertEqual(self._patched_stop(ctx, [("active", 42), ("inactive", 0)]), 0)
        self.assertIn(["systemctl", "--user", "stop", "cwrap-default.service"], ctx.host.calls)
        self.assertFalse(any("--signal=SIGUSR1" in c for c in ctx.host.calls))
        self.assertFalse(any("--signal=SIGKILL" in c for c in ctx.host.calls))

    def test_stop_force_kills_a_hanging_instance(self):
        ctx = self.ctx(argv=("--force", "stop"))
        self._instance_json(ctx)
        ctx.host.systemd = {"--user stop": (1, "", "Job for cwrap-default.service canceled.")}
        self.assertEqual(self._patched_stop(ctx, [("active", 42), ("deactivating", 42), ("inactive", 0)]), 0)
        self.assertIn(["systemctl", "--user", "kill", "--signal=SIGKILL", "cwrap-default.service"],
                      ctx.host.calls)
        self.assertIn(["systemctl", "--user", "reset-failed", "cwrap-default.service"], ctx.host.calls)

    def _patched_stop(self, ctx, states, on_sleep=None):
        orig = cw.unit_state, cw.time.sleep
        seq = list(states)
        cw.unit_state = lambda c, prof=None: seq.pop(0) if len(seq) > 1 else seq[0]
        cw.time.sleep = on_sleep or (lambda t: None)
        try:
            return cw.cmd_stop(ctx)
        finally:
            cw.unit_state, cw.time.sleep = orig

    def _instance_json(self, ctx, graceful=True):
        d = os.path.join(ctx.sbx.run_base, "default")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "instance.json"), "w") as fh:
            json.dump({"pid": 7, "graceful_quit": 1} if graceful else {"pid": 7}, fh)

    def test_stop_of_an_older_manager_uses_systemctl_stop(self):
        ctx = self.ctx(argv=("stop",))
        self._instance_json(ctx, graceful=False)
        self._patched_stop(ctx, [("active", 42), ("inactive", 0)])
        self.assertIn(["systemctl", "--user", "stop", "cwrap-default.service"], ctx.host.calls)
        self.assertFalse(any("kill" in c for c in ctx.host.calls))

    def test_stop_dry_run_stops_nothing(self):
        ctx = self.ctx(argv=("--dry-run", "stop"))
        self._instance_json(ctx)
        self._patched_stop(ctx, [("active", 42)])
        self.assertFalse(any(c[2] in ("stop", "kill") for c in getattr(ctx.host, "calls", []) if len(c) > 2))

    def test_stop_asks_the_manager_to_quit(self):
        ctx = self.ctx(argv=("stop",))
        self._instance_json(ctx)
        rc = self._patched_stop(ctx, [("active", 42), ("active", 42), ("inactive", 0)])
        self.assertEqual(rc, 0)
        self.assertIn(["systemctl", "--user", "kill", "--kill-who=main", "--signal=SIGUSR1",
                       "cwrap-default.service"], ctx.host.calls)
        self.assertNotIn(["systemctl", "--user", "stop", "cwrap-default.service"], ctx.host.calls)

    def test_stop_cancelled_in_the_dialog(self):
        ctx = self.ctx(argv=("stop",))
        self._instance_json(ctx)
        qf = os.path.join(ctx.sbx.run_base, "default", "quit-state")
        os.makedirs(os.path.dirname(qf), exist_ok=True)

        def user_cancels(t):
            with open(qf, "w") as fh:
                fh.write("cancelled\n")
        self.assertEqual(self._patched_stop(ctx, [("active", 42)], user_cancels), 1)

    def test_parse_duration(self):
        self.assertEqual(cw.parse_duration("15m"), 900)
        self.assertEqual(cw.parse_duration("1h"), 3600)
        self.assertEqual(cw.parse_duration("90"), 90)
        self.assertEqual(cw.parse_duration("30s"), 30)
        for off in ("never", "off", "0", ""):
            self.assertEqual(cw.parse_duration(off), 0)
        self.assertRaises(cw.CwrapError, cw.parse_duration, "soon")

    def test_slice_app_pids(self):
        root = os.path.join(self.tmp, "cg")
        sl = os.path.join(root, "user.slice", "cwrap.slice", "cwrap-p.slice")
        for d, procs in (("cwrap-p.service", "10\n11\n"), ("run-a.scope", "20\n21\n"), ("run-b.scope", "")):
            os.makedirs(os.path.join(sl, d))
            with open(os.path.join(sl, d, "cgroup.procs"), "w") as fh:
                fh.write(procs)
        cg = os.path.join(self.tmp, "cgroup")
        with open(cg, "w") as fh:
            fh.write("0::/user.slice/cwrap.slice/cwrap-p.slice/cwrap-p.service\n")
        self.assertEqual(cw.own_slice_dir(cg, root), sl)
        self.assertEqual(sorted(cw.slice_app_pids(sl)), [20, 21])        # the service is not an app
        self.assertEqual(cw.slice_app_pids(os.path.join(self.tmp, "nope")), [])

    def test_instance_env_file(self):
        saved = dict(os.environ)
        path = os.path.join(self.tmp, "env.json")
        with open(path, "w") as fh:
            fh.write('{"DISPLAY": ":7", "HOME": "/h"}')
        try:
            os.environ["CWRAP_ENV_FILE"] = path
            os.environ["NOTIFY_SOCKET"] = "@/x"
            cw.load_instance_env()
            self.assertEqual(dict(os.environ), {"DISPLAY": ":7", "HOME": "/h"})
            self.assertEqual(cw._NOTIFY_SOCKET, "@/x")
            self.assertFalse(os.path.exists(path))
            os.environ["CWRAP_ENV_FILE"] = path          # gone: refuse rather than run with systemd's env
            with self.assertRaises(cw.CwrapError):
                cw.load_instance_env()
        finally:
            os.environ.clear()
            os.environ.update(saved)
            cw._NOTIFY_SOCKET = None

    def test_session_argv_in_profile_scope(self):
        ctx = self.ctx()
        pre = cw.scope_argv(ctx, "shell")
        self.assertEqual(pre[:3], ["systemd-run", "--user", "--scope"])
        self.assertIn("--slice=cwrap-default.slice", pre)


class StopOneTest(Base):
    """cwrap stop NAME: one sandbox of the profile."""

    def session(self, ctx, name, kind="shell"):
        d = cw.podman_sessions_dir(ctx)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name + ".json"), "w") as fh:
            json.dump({"kind": kind, "started": 1}, fh)
        fd = os.open(os.path.join(d, name + ".lock"), os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def test_parse(self):
        a = cw.parse_args(["stop", "shell-1a2b3c", "--force"])
        self.assertEqual((a.name, a.force, a.all), ("shell-1a2b3c", True, False))
        self.assertIsNone(cw.parse_args(["stop"]).name)

    def test_gui_session_gets_a_named_scope(self):
        ctx = self.ctx(argv=("--gui", "shell"))
        argv = cw.scope_argv(ctx, "--gui shell", unit="cwrap-default-shell-abcdef.scope")
        self.assertIn("--unit=cwrap-default-shell-abcdef.scope", argv)
        self.assertNotIn("--unit", " ".join(cw.scope_argv(ctx, "x")))

    def test_gui_sessions_listed_by_exact_name(self):
        ctx = self.ctx(argv=("status",))
        ctx.host.systemd = {"list-units": (0, "cwrap-default-shell-0a1b2c.scope loaded active running x\n"
                                              "cwrap-default-shell-zz.scope loaded active running x\n"
                                              "cwrap-default-x-shell-0a1b2c.scope loaded active running x\n"
                                              "cwrap-default-run-ffffff.scope loaded active running x\n", "")}
        self.assertEqual(cw.gui_sessions(ctx, "default"),
                         [("cwrap-default-run-ffffff.scope", "run-ffffff"),
                          ("cwrap-default-shell-0a1b2c.scope", "shell-0a1b2c")])

    def test_stop_container_session_sends_hup(self):
        ctx = self.ctx(argv=("stop", "1a2b3c"))
        fd = self.session(ctx, "cwrap-default-shell-1a2b3c")
        calls = []

        def run(argv, timeout=60, input_text=None):
            calls.append(argv)
            if argv[:2] == ["podman", "kill"]:
                os.close(fd)                   # the shell ends on SIGHUP
            return 0, "", ""
        ctx.host.run = run
        with unittest.mock.patch.object(cw, "gui_sessions", lambda c, p: []):
            self.assertEqual(cw.cmd_stop(ctx), 0)
        self.assertEqual(calls, [["podman", "kill", "--signal", "HUP", "cwrap-default-shell-1a2b3c"]])

    def test_stop_container_session_force(self):
        ctx = self.ctx(argv=("stop", "--force", "shell-1a2b3c"))
        fd = self.session(ctx, "cwrap-default-shell-1a2b3c")
        calls = []

        def run(argv, timeout=60, input_text=None):
            calls.append(argv)
            os.close(fd)
            return 0, "", ""
        ctx.host.run = run
        with unittest.mock.patch.object(cw, "gui_sessions", lambda c, p: []):
            self.assertEqual(cw.cmd_stop(ctx), 0)
        self.assertEqual(calls, [["podman", "stop", "-t", "0", "cwrap-default-shell-1a2b3c"]])

    def test_unknown_or_instance_name(self):
        ctx = self.ctx(argv=("stop", "nope"))
        fd = self.session(ctx, "cwrap-default-shell-1a2b3c")
        fd2 = self.session(ctx, "cwrap-default-gui-999999", kind="gui")
        self.addCleanup(os.close, fd)
        self.addCleanup(os.close, fd2)
        with unittest.mock.patch.object(cw, "gui_sessions", lambda c, p: [("u.scope", "run-0a0a0a")]):
            with self.assertRaisesRegex(cw.CwrapError, "running: run-0a0a0a, shell-1a2b3c"):
                cw.cmd_stop(ctx)
            ctx.args.name = "gui-999999"
            with self.assertRaisesRegex(cw.CwrapError, "is the GUI instance itself"):
                cw.cmd_stop(ctx)

    def test_stop_gui_session_hups_its_program(self):
        ctx = self.ctx(argv=("stop", "shell-0a1b2c"))
        killed = []
        state = {"active": "active"}
        ctx.host.systemd = {"is-active": (0, "active", "")}
        orig_run = ctx.host.run

        def run(argv, timeout=60, input_text=None):
            if "is-active" in argv:
                return 0, state["active"], ""
            return orig_run(argv, timeout, input_text)
        ctx.host.run = run

        def kill(pid, sig):
            killed.append((pid, sig))
            state["active"] = "inactive"
        with unittest.mock.patch.object(cw, "gui_sessions", lambda c, p: [("cwrap-default-shell-0a1b2c.scope",
                                                                              "shell-0a1b2c")]), \
                unittest.mock.patch.object(cw, "scope_exec_pids", lambda c, u: [4242]), \
                unittest.mock.patch.object(cw.os, "kill", kill):
            self.assertEqual(cw.cmd_stop(ctx), 0)
        self.assertEqual(killed, [(4242, signal.SIGHUP)])
        self.assertFalse(any("stop" in c for c in ctx.host.__dict__.get("calls", [])))

    def test_scope_exec_pids_from_conmon(self):
        ctx = self.ctx(argv=("stop",))
        ctx.host.systemd = {"ControlGroup": (0, "/user.slice/x.scope\n", "")}
        ctx.host._files = {"/sys/fs/cgroup/user.slice/x.scope/cgroup.procs": "10\n11\n",
                           "/proc/10/cmdline": "/usr/bin/podman\0exec\0-p\0/nope\0",
                           "/proc/11/cmdline": "/usr/bin/conmon\0-c\0abc\0-p\0/state/exec_pid\0-n\0x\0",
                           "/state/exec_pid": "777"}
        self.assertEqual(cw.scope_exec_pids(ctx, "x.scope"), [777])


class ArgParseTest(unittest.TestCase):
    def test_split(self):
        self.assertEqual(cw.split_argv(["--gpu", "run", "make", "-j4"]), (["--gpu"], "run", [], ["make", "-j4"]))
        # everything after a program command goes to the program, "--" included
        self.assertEqual(cw.split_argv(["run", "--net", "none", "--", "curl", "x"]),
                         ([], "run", [], ["--net", "none", "--", "curl", "x"]))
        self.assertEqual(cw.split_argv(["--profile", "run", "shell"]), (["--profile", "run"], "shell", [], []))
        self.assertEqual(cw.split_argv(["shell", "--gpu", "-c", "ls"]), ([], "shell", [], ["--gpu", "-c", "ls"]))
        self.assertEqual(cw.split_argv(["bind", "/x", "--ro"]), ([], "bind", ["/x", "--ro"], []))

    def test_shell_args_go_to_the_login_shell(self):
        a = cw.parse_args(["shell", "-c", "make test"])
        self.assertEqual((a.cmd, a.prog_args, a.gpu), ("shell", ["-c", "make test"], None))
        a = cw.parse_args(["--gpu", "shell"])
        self.assertEqual((a.prog_args, a.gpu), ([], True))

    def test_misplaced_options(self):
        m = cw.misplaced_options
        self.assertEqual(m("desktop", ["--gpu"]), [(0, "--gpu")])
        self.assertEqual(m("shell", ["--net", "none", "--gui"]), [(0, "--net"), (2, "--gui")])
        self.assertEqual(m("code", ["--net=none", "-n", "--gpu", "x.py", "--gui"]),
                         [(0, "--net=none"), (2, "--gpu")])     # only up to the first non-option
        self.assertEqual(m("run", ["git", "push", "--force"]), [])
        self.assertEqual(m("claude", ["--", "--gpu"]), [])
        self.assertEqual(m("claude", ["-v", "--help", "--dry-run"]), [(2, "--dry-run")])  # long, not --help
        self.assertEqual(m("bind", ["--gpu"]), [])
        warned = []
        with unittest.mock.patch.object(cw, "warn", warned.append):
            cw.warn_misplaced_options("desktop", ["--net", "none"])
            cw.warn_misplaced_options("run", ["--gpu", "nvidia-smi"])
        self.assertEqual(warned[0], "--net looks like a cwrap option but will be passed to Claude Desktop. "
                         "If it is intended for cwrap, move it before 'desktop': cwrap --net none desktop ...")
        self.assertIn("--gpu looks like a cwrap option but will be taken as the program to run", warned[1])

    def test_bind_args(self):
        a = cw.parse_args(["bind", "/x", "name", "--ro", "--to", "shell-1"])
        self.assertEqual((a.cmd, a.src, a.name, a.bind_ro, a.ro, a.to), ("bind", "/x", "name", True, None, "shell-1"))
        a = cw.parse_args(["--cover-ro", "wrkbind", "/x"])                  # the old name
        self.assertEqual((a.cmd, a.src, a.bind_ro, a.cover_ro), ("bind", "/x", False, True))
        a = cw.parse_args(["wrkunbind", "--all"])
        self.assertEqual((a.cmd, a.all, a.name, a.to), ("unbind", True, None, None))
        a = cw.parse_args(["unbind", "2", "--to", "abc"])
        self.assertEqual((a.name, a.to), ("2", "abc"))
        a = cw.parse_args(["--ro", "/data", "shell"])
        self.assertEqual(a.ro, ["/data"])
        a = cw.parse_args(["bind", "/x", "-p"])
        self.assertEqual((a.src, a.persistent, a.profile), ("/x", True, None))
        a = cw.parse_args(["unbind", "--persistent", "name"])
        self.assertEqual((a.name, a.persistent), ("name", True))
        a = cw.parse_args(["bind", "--sync", "--to", "x"])
        self.assertEqual((a.sync, a.src, a.to), (True, None, "x"))


class AdminTest(Base):
    PACKAGES = """Package: xpra-common
Version: 6.5.6-r0-1
Filename: dists/jammy/main/binary-amd64/xpra-common_6.5.6-r0-1_amd64.deb
SHA256: aa
Size: 10
Description: first line
 continuation line

""" + "".join("""Package: %s
Version: 7.0-r0-1
Filename: dists/jammy/main/binary-amd64/%s_7.0-r0-1_amd64.deb
SHA256: %s
Size: 5

""" % (n, n, "bb") for n in cw.XPRA_PACKAGES) + """Package: xpra-server
Version: 7.1-r0-1
Filename: dists/jammy/main/binary-amd64/xpra-server_7.1-r0-1_amd64.deb
SHA256: cc
"""

    def patched(self, name, value):
        orig = getattr(cw, name)
        setattr(cw, name, value)
        self.addCleanup(setattr, cw, name, orig)

    def test_parse_and_latest_xpra(self):
        stanzas = cw.parse_deb_packages(self.PACKAGES)
        self.assertEqual(stanzas[0]["Description"], "first line")
        self.patched("http_get", lambda url, timeout=60: self.PACKAGES.encode())
        ver, files = cw.latest_xpra("jammy")
        # 7.1 is incomplete (only xpra-server): the newest complete release wins
        self.assertEqual(ver, "7.0-r0-1")
        self.assertEqual(len(files), len(cw.XPRA_PACKAGES))
        self.assertTrue(all(f[0].startswith("https://xpra.org/dists/jammy/") and f[3] == "deb" for f in files))

    def test_version_key(self):
        self.assertGreater(cw.version_key("7.0-r0-1"), cw.version_key("6.5.6-r0-1"))
        self.assertGreater(cw.version_key("1.148.0"), cw.version_key("1.99.3"))

    def _ctx_with_apps(self):
        ctx = self.ctx(argv=("admin",))
        ctx.apps = os.path.join(self.tmp, "apps")
        return ctx

    def _version(self, ctx, app, ver, current=False):
        base = os.path.join(ctx.apps, app)
        os.makedirs(os.path.join(base, ver))
        if current:
            cw.write_current(base, ver)

    def test_fetch_check_and_current(self):
        ctx = self._ctx_with_apps()
        self.patched("latest_app", lambda app, code=None: ("2.0", [("https://x/y.tar.gz", "00", 0, "tar")]))
        self._version(ctx, "vscode", "1.0", current=True)
        self.assertTrue(cw.fetch_app(ctx, "vscode", check=True))       # newer one available
        self.assertEqual(cw.read_current(os.path.join(ctx.apps, "vscode")), "1.0")
        self._version(ctx, "vscode", "2.0")                             # already extracted earlier
        self.assertTrue(cw.fetch_app(ctx, "vscode"))                   # only switches `current`
        self.assertEqual(cw.read_current(os.path.join(ctx.apps, "vscode")), "2.0")
        self.assertFalse(cw.fetch_app(ctx, "vscode"))

    def test_fetch_refuses_odd_versions(self):
        ctx = self._ctx_with_apps()
        self.patched("latest_app", lambda app, code=None: ("../evil", []))
        self.assertRaises(cw.CwrapError, cw.fetch_app, ctx, "vscode")

    def test_prune_keeps_current_and_newest(self):
        ctx = self._ctx_with_apps()
        for v in ("1.0", "2.0", "3.0", "4.0"):
            self._version(ctx, "vscode", v, current=(v == "2.0"))
        os.makedirs(os.path.join(ctx.apps, "vscode", "5.0.partial"))
        self.patched("versions_in_use", lambda c: {})
        self.assertEqual(cw.prune_apps(ctx, 2), 2)
        left = sorted(os.listdir(os.path.join(ctx.apps, "vscode")))
        # current (2.0) and the newest other (4.0) stay; a fresh .partial is left alone
        self.assertEqual(left, ["2.0", "4.0", "5.0.partial", "current"])

    def test_prune_spares_versions_in_use(self):
        ctx = self._ctx_with_apps()
        for v in ("1.0", "2.0", "3.0"):
            self._version(ctx, "vscode", v, current=(v == "3.0"))
        self.patched("versions_in_use", lambda c: {"vscode": {"1.0"}})
        cw.prune_apps(ctx, 1)
        self.assertEqual(sorted(os.listdir(os.path.join(ctx.apps, "vscode"))), ["1.0", "3.0", "current"])


@unittest.skipUnless(shutil.which("mksquashfs"), "needs mksquashfs")
class AppImageTest(Base):
    """App versions as squashfs images (APP/VERSION.sqfs), mounted in podman's namespace."""

    ICON = "VSCode-linux-x64/resources/app/resources/linux/code.png"

    def patched(self, name, value):
        orig = getattr(cw, name)
        setattr(cw, name, value)
        self.addCleanup(setattr, cw, name, orig)

    def actx(self, argv=("admin",), ini="", squashfuse=True):
        ctx = self.ctx(argv=argv, ini=ini)
        ctx.apps = os.path.join(self.tmp, "apps")
        real = shutil.which
        ctx.host.which = lambda name: (("/usr/bin/" + name if squashfuse else None)
                                       if name.startswith("squashfuse") else real(name))
        return ctx

    def tree(self, path, app="vscode"):
        for rel in (cw.APP_MAIN[app], self.ICON):
            p = os.path.join(path, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(b"icon" if rel == self.ICON else b"#!/bin/sh\n")
        os.makedirs(os.path.join(path, "usr", "bin"), exist_ok=True)
        os.symlink("usr/bin", os.path.join(path, "bin"))
        return path

    def test_squash_makes_an_image_that_wins(self):
        ctx = self.actx(argv=("admin", "squash", "vscode"))
        base = os.path.join(ctx.apps, "vscode")
        self.tree(os.path.join(base, "1.0"))
        cw.write_current(base, "1.0")
        self.assertFalse(cw.app_current(ctx, "vscode").image)
        self.assertEqual(cw.cmd_admin(ctx), 0)
        cur = cw.app_current(ctx, "vscode")
        self.assertTrue(cur.image)
        self.assertEqual(cur.path, os.path.join(base, "1.0.sqfs"))
        self.assertEqual(cur.links(), {"/bin": "usr/bin"})
        self.assertEqual(cur.icon(self.ICON), b"icon")
        self.assertEqual(cur.form(), " (image)")
        self.assertEqual(cw.code_dir(ctx), "/run/cwrap/apps/vscode/VSCode-linux-x64")
        listing = subprocess.run(["unsquashfs", "-l", cur.path], stdout=subprocess.PIPE,
                                 universal_newlines=True).stdout
        self.assertIn("VSCode-linux-x64/code", listing)
        self.assertFalse(any(n.endswith(".partial") for n in os.listdir(base)))
        # again: nothing to do
        self.assertFalse(cw.squash_app(ctx, "vscode"))

    def test_squash_refuses_a_tree_without_its_program(self):
        ctx = self.actx()
        base = os.path.join(ctx.apps, "vscode")
        os.makedirs(os.path.join(base, "1.0", "VSCode-linux-x64"))
        cw.write_current(base, "1.0")
        with self.assertRaisesRegex(cw.CwrapError, "has no VSCode-linux-x64/code"):
            cw.squash_app(ctx, "vscode")
        self.assertEqual(sorted(os.listdir(base)), ["1.0", "current"])

    def test_fetch_makes_an_image(self):
        ctx = self.actx()
        self.patched("latest_app", lambda app: ("2.0", [("https://x/y.tar.gz", "00", 0, "tar")]))
        self.patched("download_app", lambda c, app, files, part: self.tree(part))
        self.assertTrue(cw.fetch_app(ctx, "vscode"))
        base = os.path.join(ctx.apps, "vscode")
        self.assertEqual(sorted(os.listdir(base)), ["2.0.sqfs", "2.0.sqfs.json", "current"])
        self.assertTrue(cw.app_current(ctx, "vscode").image)
        self.assertEqual(os.listdir(ctx.sbx.state), [])           # the work dir is gone
        self.assertFalse(cw.fetch_app(ctx, "vscode"))             # current already
        # [admin] format = dir: unpacked as before
        ctx = self.actx(ini="[admin]\nformat = dir\n")
        self.patched("latest_app", lambda app: ("3.0", [("https://x/y.tar.gz", "00", 0, "tar")]))
        cw.fetch_app(ctx, "vscode")
        self.assertTrue(os.path.isdir(os.path.join(base, "3.0")))
        self.assertFalse(cw.app_current(ctx, "vscode").image)
        with self.assertRaisesRegex(cw.CwrapError, "format must be"):
            cw.app_format(self.actx(ini="[admin]\nformat = zip\n"))

    def test_prune_images(self):
        ctx = self.actx()
        base = os.path.join(ctx.apps, "vscode")
        for v in ("1.0", "2.0", "3.0"):
            cw.squash_tree(ctx, "vscode", self.tree(os.path.join(self.tmp, "t" + v)), os.path.join(base, v + ".sqfs"))
        os.makedirs(os.path.join(base, "3.0"))             # the directory it was made from
        cw.write_current(base, "3.0")
        self.assertEqual(cw.app_versions(base), ["3.0", "2.0", "1.0"])
        self.patched("versions_in_use", lambda c: {})
        self.assertEqual(cw.prune_apps(ctx, 2), 2)          # 1.0, and the directory of 3.0
        self.assertEqual(sorted(os.listdir(base)), ["2.0.sqfs", "2.0.sqfs.json", "3.0.sqfs", "3.0.sqfs.json",
                                                    "current"])
        # [admin] format = both: the directories stay
        os.makedirs(os.path.join(base, "3.0"))
        self.assertEqual(cw.prune_apps(self.actx(ini="[admin]\nformat = both\n"), 2), 0)
        self.assertTrue(os.path.isdir(os.path.join(base, "3.0")))

    def image_ctx(self, argv, ini="", squashfuse=True):
        ctx = self.actx(argv=argv, ini=ini, squashfuse=squashfuse)
        base = os.path.join(ctx.apps, "vscode")
        cw.squash_tree(ctx, "vscode", self.tree(os.path.join(tempfile.mkdtemp(dir=self.tmp), "t")),
                       os.path.join(base, "1.0.sqfs"))
        cw.write_current(base, "1.0")
        return ctx

    def test_sandbox_binds_the_mounted_image(self):
        ctx = self.image_ctx(("--dry-run", "shell"))
        argv, info = cw.build_podman_argv(ctx, "shell", [], interactive=False)
        mnt = cw.app_mount_dir(ctx, cw.app_current(ctx, "vscode"))
        self.assertTrue(mnt.startswith(os.path.join(ctx.sbx.run_base, ".apps", "vscode-")))
        mounts = [m for m in argv if "destination=/run/cwrap/apps" in m]
        self.assertEqual(mounts, ["type=bind,source=%s,destination=/run/cwrap/apps/vscode,ro=true" % mnt])
        # a directory, though the host sees nothing in it
        self.assertNotIn("/run/cwrap/apps/vscode", info["skeleton"]["files"])

    def test_mount_request(self):
        ctx = self.image_ctx(("shell",))
        ctx.host.which = lambda name: "/usr/bin/" + name
        ctx.host.systemd = {"appmount.py": (0, '[{"ok": true}]\n', "")}
        roots = cw.app_roots(ctx, cw.SANDBOX_APP_NAMES)
        self.assertEqual(list(roots), ["vscode"])
        call = [c for c in ctx.host.calls if "appmount.py" in " ".join(c)][0]
        self.assertEqual(call[:5], ["systemd-run", "--user", "--scope", "--quiet", "--collect"])
        self.assertEqual(call[-5:-1], ["podman", "unshare", "/usr/bin/python3", "-I"])
        cw.app_roots(ctx, cw.SANDBOX_APP_NAMES)             # once per command
        self.assertEqual(len([c for c in ctx.host.calls if "appmount.py" in " ".join(c)]), 1)
        # a failed mount
        ctx = self.image_ctx(("shell",))
        ctx.host.which = lambda name: "/usr/bin/" + name
        ctx.host.systemd = {"appmount.py": (0, '[{"ok": false, "error": "squashfuse: boom"}]\n', "")}
        with self.assertRaisesRegex(cw.CwrapError, "cannot mount the app image: vscode: squashfuse: boom"):
            cw.app_roots(ctx, cw.SANDBOX_APP_NAMES)
        # no squashfuse
        ctx = self.image_ctx(("shell",))
        ctx.host.which = lambda name: None
        with self.assertRaisesRegex(cw.CwrapError, "squashfuse is not installed"):
            cw.app_roots(ctx, cw.SANDBOX_APP_NAMES)

    def test_directory_while_squashfuse_is_missing(self):
        ctx = self.image_ctx(("shell",), squashfuse=False)
        os.makedirs(os.path.join(ctx.apps, "vscode", "1.0"))      # what the image was made from
        roots = cw.app_roots(ctx, cw.SANDBOX_APP_NAMES)
        self.assertEqual(roots["vscode"][1], os.path.join(ctx.apps, "vscode", "1.0"))
        self.assertFalse(roots["vscode"][0].image)

    def test_preference(self):
        """[apps] prefer picks the form; a warning only when the preferred one is missing."""
        def choice(ini, image=True, unpacked=True, squashfuse=True):
            shutil.rmtree(os.path.join(self.tmp, "apps"), ignore_errors=True)
            ctx = self.actx(ini=ini, squashfuse=squashfuse)
            base = os.path.join(ctx.apps, "vscode")
            os.makedirs(base)
            cw.write_current(base, "1.0")
            if image:
                open(os.path.join(base, "1.0.sqfs"), "w").close()
            if unpacked:
                os.makedirs(os.path.join(base, "1.0"))
            av, note = cw.app_choice(ctx, "vscode")
            return ("image" if av.image else "dir"), bool(note)
        for ini in ("", "[apps]\nprefer = auto\n", "[apps]\nprefer = squashfs\n"):
            self.assertEqual(choice(ini), ("image", False))
            self.assertEqual(choice(ini, unpacked=False), ("image", False))
            self.assertEqual(choice(ini, squashfuse=False), ("dir", True))
        self.assertEqual(choice("", image=False), ("dir", False))                      # auto: no fuss
        self.assertEqual(choice("[apps]\nprefer = squashfs\n", image=False), ("dir", True))
        dir_ini = "[apps]\nprefer = dir\n"
        self.assertEqual(choice(dir_ini), ("dir", False))
        self.assertEqual(choice(dir_ini, squashfuse=False), ("dir", False))
        self.assertEqual(choice(dir_ini, image=False), ("dir", False))
        self.assertEqual(choice(dir_ini, unpacked=False), ("image", True))
        with self.assertRaisesRegex(cw.CwrapError, "prefer must be"):
            choice("[apps]\nprefer = zip\n")
        with self.assertRaises(cw.CwrapError):
            cw.check_config_value(self.actx(), "apps", "prefer", "zip")

    def test_fetch_both(self):
        ctx = self.actx(argv=("admin", "fetch", "--format", "both"))
        self.assertEqual(cw.app_format(ctx), "both")
        self.patched("latest_app", lambda app: ("2.0", [("https://x/y.tar.gz", "00", 0, "tar")]))
        self.patched("download_app", lambda c, app, files, part: self.tree(part))
        self.assertTrue(cw.fetch_app(ctx, "vscode"))
        base = os.path.join(ctx.apps, "vscode")
        self.assertEqual(sorted(os.listdir(base)), ["2.0", "2.0.sqfs", "2.0.sqfs.json", "current"])
        self.assertTrue(os.path.isfile(os.path.join(base, "2.0", "VSCode-linux-x64", "code")))
        self.assertTrue(os.path.islink(os.path.join(base, "2.0", "bin")))
        self.assertFalse(cw.fetch_app(ctx, "vscode"))
        # one form there: the other is made from it, nothing is downloaded
        self.patched("download_app", lambda *a: self.fail("downloaded again"))
        shutil.rmtree(os.path.join(base, "2.0"))
        self.assertTrue(cw.fetch_app(ctx, "vscode"))
        self.assertTrue(os.path.isfile(os.path.join(base, "2.0", "VSCode-linux-x64", "code")))
        for f in ("2.0.sqfs", "2.0.sqfs.json"):
            os.unlink(os.path.join(base, f))
        self.assertTrue(cw.fetch_app(ctx, "vscode"))
        self.assertTrue(os.path.isfile(os.path.join(base, "2.0.sqfs")))
        # without --format: the configured squashfs; either form counts as there
        self.assertFalse(cw.fetch_app(self.actx(), "vscode"))

    def test_menu_icon_from_image(self):
        ctx = self.image_ctx(("--profile", "default", "menu"))
        ctx.host.env["XDG_DATA_HOME"] = os.path.join(self.tmp, "data")
        cw.cmd_menu(ctx)
        with open(os.path.join(self.tmp, "data", "icons", "cwrap", "code.png"), "rb") as fh:
            self.assertEqual(fh.read(), b"icon")

    @unittest.skipUnless(shutil.which("rsync"), "needs rsync")
    def test_self_update_copies_images(self):
        src = self.image_ctx(("admin",))
        ctx = self.actx(argv=("self-update",))
        ctx.apps = os.path.join(self.tmp, "local-apps")
        self.patched("run_rsync", lambda args: subprocess.check_call(["rsync", "-q"] + args))
        cw.self_update_apps(ctx, os.path.dirname(src.apps))
        self.assertEqual(sorted(os.listdir(os.path.join(ctx.apps, "vscode"))),
                         ["1.0.sqfs", "1.0.sqfs.json", "current"])
        self.assertTrue(cw.app_current(ctx, "vscode").image)
        # a laptop that prefers directories, from an install that has both
        os.makedirs(os.path.join(src.apps, "vscode", "1.0", "VSCode-linux-x64"))
        open(os.path.join(src.apps, "vscode", "1.0", "VSCode-linux-x64", "code"), "w").close()
        ctx = self.actx(argv=("self-update",), ini="[apps]\nprefer = dir\n")
        ctx.apps = os.path.join(self.tmp, "laptop-apps")
        cw.self_update_apps(ctx, os.path.dirname(src.apps))
        self.assertEqual(sorted(os.listdir(os.path.join(ctx.apps, "vscode"))), ["1.0", "current"])
        self.assertFalse(cw.app_current(ctx, "vscode").image)


class InstallTest(Base):
    def test_self_update_refuses_git_checkouts(self):
        ctx = self.ctx(argv=("self-update", "--from", "srv:/x"))
        ctx.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(ctx.repo, ".git"))
        self.assertRaises(cw.CwrapError, cw.cmd_self_update, ctx)

    def test_self_update_needs_a_source(self):
        ctx = self.ctx(argv=("self-update",))
        ctx.repo = os.path.join(self.tmp, "repo")
        os.makedirs(ctx.repo)
        with self.assertRaises(cw.CwrapError) as cm:
            cw.cmd_self_update(ctx)
        self.assertIn("--from", str(cm.exception))
        cw.write_install_record(ctx, "srv:/share/claude-wrap")
        self.assertEqual(cw.install_record(ctx)["source"], "srv:/share/claude-wrap")

    def test_menu_entries(self):
        ctx = self.ctx(argv=("--profile", "default", "menu"))
        ctx.host.env["XDG_DATA_HOME"] = os.path.join(self.tmp, "data")
        ctx.apps = os.path.join(self.tmp, "apps")
        icon = os.path.join(ctx.apps, "vscode", "1.0", "VSCode-linux-x64/resources/app/resources/linux/code.png")
        os.makedirs(os.path.dirname(icon))
        open(icon, "w").close()
        cw.write_current(os.path.join(ctx.apps, "vscode"), "1.0")
        cw.cmd_menu(ctx)
        apps = os.path.join(self.tmp, "data", "applications")
        with open(os.path.join(apps, "cwrap-default-code.desktop")) as fh:
            text = fh.read()
        self.assertIn("Name=VS Code (cwrap)\n", text)
        self.assertIn("Exec=env CWRAP_GUI_ERRORS=1 %s code %%F\n" % os.path.join(ctx.repo, "bin", "cwrap"), text)
        self.assertIn("Icon=%s\n" % os.path.join(self.tmp, "data", "icons", "cwrap", "code.png"), text)
        self.assertFalse(os.path.exists(os.path.join(apps, "cwrap-default-claude.desktop")))  # not installed
        ctx.args.action = "remove"
        cw.cmd_menu(ctx)
        self.assertFalse(any(n.endswith(".desktop") for n in os.listdir(apps)))


class ConfigSetTest(Base):
    EXAMPLE = "[sandbox]\n# base = auto     ; comment\n# tmp_clean = stale\n\n[gui]\nclipboard = both\n\n[env]\n"

    def test_ini_set_text(self):
        t = cw.ini_set_text(self.EXAMPLE, "sandbox", "base", "/l/x")
        self.assertIn("# base = auto     ; comment\nbase = /l/x\n# tmp_clean", t)
        t = cw.ini_set_text(t, "sandbox", "base", "/l/y")
        self.assertEqual(t.count("base = /l/"), 1)
        self.assertIn("base = /l/y", t)
        t = cw.ini_set_text(t, "gui", "clipboard", "off")
        self.assertIn("[gui]\nclipboard = off\n", t)
        t = cw.ini_set_text(t, "env", "EDITOR", "vim")
        self.assertIn("[env]\nEDITOR = vim\n", t)
        t = cw.ini_set_text(t, "network", "mode", "none")
        self.assertTrue(t.endswith("\n[network]\nmode = none\n"))
        self.assertIn("[gui]\nclipboard = off\n\n[env]", t)       # blank lines kept

    def test_config_set_files_and_checks(self):
        ctx = self.ctx(argv=("config", "set", "gui.clipboard", "to-sandbox"))
        ctx.host.env["XDG_CONFIG_HOME"] = os.path.join(self.tmp, "xdg")
        cw.cmd_config(ctx)
        with open(os.path.join(self.tmp, "xdg", "cwrap", "cwrap.ini")) as fh:
            text = fh.read()
        self.assertIn("\nclipboard = to-sandbox\n", text)
        self.assertIn("# clipboard = both", text)                     # from the example
        for bad in (["gui.clipboard", "sideways"], ["sandbox.base", "relative"], ["sandbox.root", "/x"],
                    ["sandbox.runtime", "bwrap"],
                    ["sandbox.base", ctx.host.home], ["nosuch.key", "1"], ["clipboard", "off"]):
            ctx.args.rest = bad
            self.assertRaises(cw.CwrapError, cw.cmd_config, ctx)
        ctx = self.ctx(argv=("--profile", "default", "config", "set", "sandbox.home", "/l/alice/home"))
        ctx.host.env["XDG_CONFIG_HOME"] = os.path.join(self.tmp, "xdg")
        cw.cmd_config(ctx)
        with open(os.path.join(self.tmp, "xdg", "cwrap", "profiles", "default.ini")) as fh:
            self.assertIn("[sandbox]\nhome = /l/alice/home\n", fh.read())

class CopyFromHostTest(Base):
    def test_copy_once_and_refusals(self):
        ctx = self.ctx(argv=("shell",), ini="[copy_from_host]\nitems = .config/mc .vimrc ~/.ssh .config "
                                             ".local/share/keyrings ../x .missing\n")
        home = ctx.host.home
        os.makedirs(os.path.join(home, ".config", "mc"))
        os.makedirs(os.path.join(home, ".ssh"))
        with open(os.path.join(home, ".config", "mc", "ini"), "w") as fh:
            fh.write("host")
        with open(os.path.join(home, ".vimrc"), "w") as fh:
            fh.write("set nu")
        ctx.sbx.ensure()
        self.assertEqual(cw.copy_from_host(ctx), [".config/mc", ".vimrc"])
        sb = ctx.sbx.home
        self.assertFalse(os.path.exists(os.path.join(sb, ".ssh")))
        with open(os.path.join(sb, ".config", "mc", "ini"), "w") as fh:
            fh.write("changed in sandbox")
        self.assertEqual(cw.copy_from_host(ctx), [])                  # once: kept
        self.assertEqual(cw.copy_from_host(ctx, overwrite=True), [".config/mc", ".vimrc"])
        with open(os.path.join(sb, ".config", "mc", "ini")) as fh:
            self.assertEqual(fh.read(), "host")


class PlantedLinkTest(Base):
    """Programs in the sandbox can put symbolic links into what it can write (its home, /tmp, the
    instance's run dir). cwrap on the host must never write, rename or delete through them."""

    def setUp(self):
        super().setUp()
        self.victim = self.mkdir("victim")
        self.vfile = os.path.join(self.victim, "precious")
        with open(self.vfile, "w") as fh:
            fh.write("keep")

    def assert_victim_intact(self):
        with open(self.vfile) as fh:
            self.assertEqual(fh.read(), "keep")
        self.assertEqual(sorted(os.listdir(self.victim)), ["precious"])

    def test_state_files_not_followed(self):
        ctx = self.ctx(argv=("shell",))
        ctx.sbx.ensure()
        path = os.path.join(ctx.sbx.run, "quit-state")
        os.symlink(self.vfile, path)
        with self.assertRaises(OSError):
            cw.open_state(path, "w")
        os.symlink(self.vfile, os.path.join(ctx.sbx.run, "dirs.json.new"))
        cw.write_state(os.path.join(ctx.sbx.run, "dirs.json"), "{}")
        self.assertFalse(os.path.islink(os.path.join(ctx.sbx.run, "dirs.json")))
        self.assert_victim_intact()

    def test_shared_dir_reset_and_keyring_password(self):
        ctx = self.ctx(argv=("desktop",), ini="[desktop]\nkeyring = file\n")
        ctx.sbx.ensure()
        p = cw.instance_paths(ctx)
        os.symlink(self.vfile, p["keyring"])
        os.symlink(self.victim, os.path.join(p["shared"], "dir"))
        cw.reset_shared_dir(ctx)
        self.assertEqual(os.listdir(p["shared"]), [])
        os.symlink(self.vfile, p["keyring"])        # planted again: replaced, not followed
        cw.write_keyring_password_file(ctx)
        self.assertFalse(os.path.islink(p["keyring"]))
        self.assertEqual(os.stat(p["keyring"]).st_mode & 0o777, 0o600)
        self.assert_victim_intact()

    def test_copy_from_host_does_not_follow_links_in_sandbox_home(self):
        ctx = self.ctx(argv=("shell",), ini="[copy_from_host]\nitems = .config/mc .vimrc\n")
        home = ctx.host.home
        os.makedirs(os.path.join(home, ".config", "mc"))
        with open(os.path.join(home, ".config", "mc", "ini"), "w") as fh:
            fh.write("host")
        with open(os.path.join(home, ".vimrc"), "w") as fh:
            fh.write("set nu")
        ctx.sbx.ensure()
        sb = ctx.sbx.home
        # a link as a parent directory: refused, nothing written
        os.symlink(self.victim, os.path.join(sb, ".config"))
        os.symlink(self.vfile, os.path.join(sb, ".vimrc"))
        self.assertEqual(cw.copy_from_host(ctx, overwrite=True), [".vimrc"])
        self.assertFalse(os.path.islink(os.path.join(sb, ".vimrc")))     # replaced, not written through
        self.assert_victim_intact()
        # a link inside a copied directory
        os.unlink(os.path.join(sb, ".config"))
        os.makedirs(os.path.join(sb, ".config", "mc"))
        os.symlink(self.vfile, os.path.join(sb, ".config", "mc", "ini"))
        self.assertEqual(cw.copy_from_host(ctx, overwrite=True), [".config/mc", ".vimrc"])
        with open(os.path.join(sb, ".config", "mc", "ini")) as fh:
            self.assertEqual(fh.read(), "host")
        self.assert_victim_intact()

    def test_keyring_aside_not_through_links(self):
        ctx = self.ctx(argv=("desktop",))
        ctx.sbx.ensure()
        with open(os.path.join(self.victim, "login.keyring"), "w") as fh:
            fh.write("real keyring")
        os.makedirs(os.path.join(ctx.sbx.home, ".local", "share"))
        os.symlink(self.victim, os.path.join(ctx.sbx.home, ".local", "share", "keyrings"))
        self.assertEqual(cw.sandbox_keyring_files(ctx), [])
        cw.move_sandbox_keyring_aside(ctx, "test")
        self.assertEqual(sorted(os.listdir(self.victim)), ["login.keyring", "precious"])
        # the real thing still works
        os.unlink(os.path.join(ctx.sbx.home, ".local", "share", "keyrings"))
        kr = self.mkdir("sbx", "default", "home", ".local", "share", "keyrings")
        open(os.path.join(kr, "login.keyring"), "w").close()
        self.assertEqual(len(cw.sandbox_keyring_files(ctx)), 1)
        cw.move_sandbox_keyring_aside(ctx, "test")
        self.assertEqual(len(cw.sandbox_keyring_files(ctx)), 0)
        self.assertTrue([f for f in os.listdir(kr) if f.startswith("login.keyring.old-")])

    def test_tmp_clean_skips_linked_directories(self):
        ctx = self.ctx(argv=("shell",))
        ctx.sbx.ensure()
        x11 = self.mkdir("victim-x11")
        open(os.path.join(x11, "X0"), "w").close()
        os.symlink(x11, os.path.join(ctx.sbx.tmp, ".X11-unix"))
        open(os.path.join(ctx.sbx.tmp, ".X5-lock"), "w").close()
        cw.clean_tmp(ctx, "stale")
        self.assertEqual(os.listdir(x11), ["X0"])
        self.assertFalse(os.path.exists(os.path.join(ctx.sbx.tmp, ".X5-lock")))


if __name__ == "__main__":
    unittest.main()
