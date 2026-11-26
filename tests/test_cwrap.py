#!/usr/bin/env python3
"""Unit tests for bin/cwrap. Run:  python3 -m unittest discover -s tests

The host is faked (FakeHost) where it matters; system paths like /usr, /etc and /run/systemd are
taken from the machine running the tests (Linux only)."""

import grp
import importlib.machinery
import importlib.util
import os
import pwd
import shutil
import tempfile
import unittest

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


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="cwrap-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def ctx(self, argv=("--dry-run", "shell"), ini="", host=None, **hostkw):
        host = host or FakeHost(self.tmp, **hostkw)
        ini_path = os.path.join(self.tmp, "cwrap.ini")
        with open(ini_path, "w") as fh:
            fh.write("[sandbox]\nroot = %s\n" % os.path.join(self.tmp, "sbx") + ini)
        args = cw.parse_args(["--config", ini_path] + list(argv))
        cfg = cw.load_config(host, args)
        return cw.Context(host, cfg, args)

    def mkdir(self, *parts):
        p = os.path.join(self.tmp, *parts)
        os.makedirs(p, exist_ok=True)
        return p


class MountOrderTest(Base):
    """The rule from the phase 0 DNS bug: no mount may be hidden by a later one on a parent path."""

    def assert_nothing_hidden(self, ctx, prog=("true",)):
        argv, info = cw.build_bwrap_argv(ctx, "run", list(prog), interactive=False)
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
        links = [("/rota", "/m/phys/rota")]
        ops = [cw.Op("ro-bind", "/rota/x", "/src/x"), cw.Op("bind", "/m/phys/rota", "/src")]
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

    def test_isolated_not_yet(self):
        ctx = self.ctx(ini="[network]\nmode = isolated\n")
        with self.assertRaises(cw.CwrapError):
            ctx.network()

    def test_relative_and_tmpfs_paths(self):
        ctx = self.ctx(ini="home = h\ntmp = tmpfs\nvar = /abs/var\n")
        self.assertEqual(ctx.sbx.home, os.path.join(self.tmp, "sbx", "h"))
        self.assertIsNone(ctx.sbx.tmp)
        self.assertEqual(ctx.sbx.var, "/abs/var")

    def test_profile_dirs(self):
        ctx = self.ctx(argv=("--dry-run", "--profile", "lab", "shell"))
        self.assertEqual(ctx.sbx.home, os.path.join(self.tmp, "sbx", "profiles", "lab", "home"))
        self.assertTrue(ctx.sbx.run.endswith("/cwrap/lab"))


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
               cw.Mount(data, "/wrk/x", "ro", "t"),
               cw.Mount(data, "/run/cwrap/x", "ro", "t"),
               cw.Mount(data, home, "ro", "t"),
               cw.Mount(os.path.join(self.tmp, "missing"), "/x", "ro", "t"),
               cw.Mount(self.tmp, "/x", "ro", "t")]          # contains the sandbox root
        for m in bad:
            with self.assertRaises(cw.CwrapError, msg=repr(m)):
                cw.check_mount(m, ctx)
        cw.check_mount(cw.Mount(data, "/data", "rw", "t"), ctx)
        cw.check_mount(cw.Mount(data, "/usr/share", "ro", "t"), ctx)    # exists on the host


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
        d = self.mkdir("sbx", "home", "wrk", "x")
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

    def test_wrkbind_source(self):
        src = self.mkdir("docs")
        sub = self.mkdir("docs", "a")
        xrd = os.path.join(self.tmp, "xrd")
        mi = ("100 50 0:77 / %s/cwrap/wrkbind/papers rw,nosuid,nodev - fuse %s rw\n" % (xrd, src))
        ctx = self.ctx(cwd=sub, mountinfo=mi)
        self.assertEqual(cw.wrkbind_mounts(ctx), {"papers": src})
        mounts, chdir, start = cw.collect_mounts(ctx)
        self.assertEqual(start, "/wrk/papers/a")
        self.assertFalse(any(m.origin == "current directory" for m in mounts))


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
    def test_env_is_clean(self):
        argv, _ = cw.build_bwrap_argv(self.ctx(), "shell", [], interactive=True)
        self.assertIn("--clearenv", argv)
        setenv = {argv[i + 1]: argv[i + 2] for i, a in enumerate(argv) if a == "--setenv"}
        self.assertNotIn("SSH_AUTH_SOCK", setenv)
        self.assertEqual(setenv["HOME"], os.path.join(self.tmp, "realhome"))
        self.assertEqual(setenv["CWRAP_GIT_NAME"], "Alice")
        self.assertNotIn("--new-session", argv)            # interactive keeps the terminal
        argv, _ = cw.build_bwrap_argv(self.ctx(), "run", ["true"], interactive=False)
        self.assertIn("--new-session", argv)

    def test_env_passthrough(self):
        ctx = self.ctx(ini="[env]\nTERM =\nFOO = $USER-x\n")
        env = cw.session_env(ctx, "shell")
        self.assertEqual(env["TERM"], "xterm")
        self.assertEqual(env["FOO"], "alice-x")

    def test_network_none_and_hostname(self):
        argv, _ = cw.build_bwrap_argv(self.ctx(ini="hostname = box\n[network]\nmode = none\n"),
                                      "run", ["true"], interactive=False)
        self.assertIn("--unshare-net", argv)
        self.assertEqual(argv[argv.index("--hostname") + 1], "box")
        argv, _ = cw.build_bwrap_argv(self.ctx(), "run", ["true"], interactive=False)
        self.assertNotIn("--unshare-net", argv)
        self.assertNotIn("--hostname", argv)

    def test_gpu_devices(self):
        class GpuHost(FakeHost):
            def glob(self, pattern):
                return {"/dev/nvidia*": ["/dev/nvidia0", "/dev/nvidiactl"], "/dev/dri": ["/dev/dri"]}.get(pattern, [])
        ctx = self.ctx(argv=("--dry-run", "--gpu", "shell"), host=GpuHost(self.tmp))
        argv, info = cw.build_bwrap_argv(ctx, "run", ["true"], interactive=False)
        self.assertIn(["--dev-bind-try", "/dev/nvidia0", "/dev/nvidia0"],
                      [argv[i:i + 3] for i in range(len(argv))])
        self.assertEqual(cw.hidden_ops(info["ops"]), [])

    def test_command_tail(self):
        argv, _ = cw.build_bwrap_argv(self.ctx(), "run", ["make", "-j4"], interactive=False)
        self.assertEqual(argv[-4:], ["/bin/bash", "/run/cwrap/lib/entry.sh", "make", "-j4"])


class ArgParseTest(unittest.TestCase):
    def test_split(self):
        self.assertEqual(cw.split_argv(["--gpu", "run", "make", "-j4"]), (["--gpu"], "run", [], ["make", "-j4"]))
        self.assertEqual(cw.split_argv(["run", "--net", "none", "--", "curl", "x"]),
                         ([], "run", ["--net", "none"], ["curl", "x"]))
        self.assertEqual(cw.split_argv(["--profile", "run", "shell"]), (["--profile", "run"], "shell", [], []))

    def test_wrkbind_ro_flag(self):
        a = cw.parse_args(["wrkbind", "/x", "name", "--ro"])
        self.assertEqual((a.src, a.name, a.wrk_ro, a.ro), ("/x", "name", True, None))
        a = cw.parse_args(["--ro", "/data", "shell"])
        self.assertEqual(a.ro, ["/data"])


if __name__ == "__main__":
    unittest.main()
