"""Networks list, Connect / Disconnect, one at a time, rollback, the session guard
against a fake service that keeps each network's state in files (no real service is touched)."""
from __future__ import annotations

import io
import os
import shutil
import stat
import sys
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_core import Sandbox  # noqa: E402
from mesh_node import cli, core, networks  # noqa: E402


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class NetworksTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        root = self.tmp.name
        home = os.path.join(root, "etc", "tinc", "home")
        os.makedirs(os.path.join(home, "hosts"))
        with open(os.path.join(home, "tinc.conf"), "w", encoding="utf-8") as f:
            f.write("Name = me\nConnectTo = hub\n")
        with open(os.path.join(self.conf, "hosts", "me"), "w", encoding="utf-8") as f:
            f.write("Subnet = 192.0.2.201/32\nSubnet = 2001:db8:99::1/128\n")
        self.svc_dir = os.path.join(root, "svc")
        os.makedirs(self.svc_dir)
        self.calls = os.path.join(root, "svc-calls")
        fake = os.path.join(root, "fake-service")
        with open(fake, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(f"""\
                #!{sys.executable}
                import os, sys
                verb, net = sys.argv[1:3]
                d = {self.svc_dir!r}
                def get(k, default):
                    p = os.path.join(d, net + "." + k)
                    return open(p, encoding="utf-8").read().strip() if os.path.exists(p) else default
                def put(k, v):
                    open(os.path.join(d, net + "." + k), "w", encoding="utf-8").write(v)
                open({self.calls!r}, "a", encoding="utf-8").write(verb + " " + net + "\\n")
                if verb == "is-active": print(get("active", "inactive"))
                elif verb == "is-enabled": print(get("enabled", "disabled"))
                elif verb == "connect":
                    put("enabled", "enabled")
                    put("active", "failed" if os.environ.get("FAKE_BROKEN") == net else "active")
                elif verb == "disconnect": put("enabled", "disabled"); put("active", "inactive")
                """))
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IXUSR)
        os.environ["MESH_NODE_SERVICE"] = fake
        os.environ["MESH_NODE_SESSIONS"] = ""
        self.addCleanup(os.environ.pop, "MESH_NODE_SERVICE", None)
        self.addCleanup(os.environ.pop, "MESH_NODE_SESSIONS", None)
        ours = mock.patch.dict(os.environ)   # a real ssh session is no part of these tests, but the next test needs to know of it
        ours.start()
        self.addCleanup(ours.stop)
        os.environ.pop("SSH_CONNECTION", None)
        self.addCleanup(os.environ.pop, "FAKE_BROKEN", None)

    def set(self, net: str, active: str, enabled: str) -> None:
        for k, v in (("active", active), ("enabled", enabled)):
            with open(os.path.join(self.svc_dir, f"{net}.{k}"), "w", encoding="utf-8") as f:
                f.write(v)

    def states(self):
        return {s.net: s.state for s in networks.all_states("Linux")}

    def run_cli(self, *argv: str):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(list(argv))
        return rc, out.getvalue()

    def test_n1_list_with_real_states(self) -> None:
        self.set("mesh", "active", "enabled")
        self.assertEqual(self.states(), {"home": "disconnected", "mesh": "connected"})
        self.set("home", "inactive", "enabled")
        self.set("mesh", "active", "disabled")
        self.assertEqual(self.states(), {"home": "off-but-enabled", "mesh": "on-not-enabled"})
        rc, out = self.run_cli("nets")
        self.assertIn("off after a reboot", out)
        self.assertIn("4 peer(s) reachable", out)

    def test_a_copied_folder_is_no_network(self) -> None:
        """A copy beside the network made `status` ask which of the two."""
        base = os.path.join(self.tmp.name, "etc", "tinc")
        shutil.move(os.path.join(base, "home"), os.path.join(self.tmp.name, "home-away"))
        for copy in ("mesh.bak-20261216", "mesh-old", "mesh (copy)", "Mesh copy", ".mesh", "mesh~"):
            shutil.copytree(self.conf, os.path.join(base, copy))
        self.assertEqual((core.find_nets("Linux"), core.closed_nets("Linux")), (["mesh"], []))
        self.assertEqual(core.machine(None, "Linux").net, "mesh")
        self.assertEqual([s.net for s in networks.all_states("Linux")], ["mesh"])
        shutil.copytree(self.conf, os.path.join(base, "mesh_2"))   # a name that a network can have
        self.assertEqual(core.find_nets("Linux"), ["mesh", "mesh_2"])

    def copy_to(self, *names: str) -> None:
        for n in names:
            shutil.copytree(self.conf, os.path.join(self.tmp.name, "etc", "tinc", n))

    def test_nets_names_what_it_leaves_out(self) -> None:
        self.set("mesh", "active", "enabled")
        rc, before = self.run_cli("nets")
        self.assertNotIn("Not shown", before)
        self.copy_to("Office", "mesh.bak-20261216")
        os.makedirs(os.path.join(self.tmp.name, "etc", "tinc", "no-tinc-in-it"))
        os.makedirs(os.path.join(self.tmp.name, "etc", "tinc", core.STATE_FOLDER), exist_ok=True)
        rc2, out = self.run_cli("nets")
        self.assertEqual((rc2, out), (rc, before + "Not shown, not set up by mesh-controller: Office, mesh.bak-20261216\n"))
        for name in ("home", "mesh"):
            os.rename(os.path.join(self.tmp.name, "etc", "tinc", name), os.path.join(self.tmp.name, name + "-away"))
        self.assertEqual(self.run_cli("nets"), (1, "no tinc network on this machine\n"
                                                   "Not shown, not set up by mesh-controller: Office, mesh.bak-20261216\n"))

    def test_status_says_nothing_about_the_left_out(self) -> None:
        shutil.move(os.path.join(self.tmp.name, "etc", "tinc", "home"), os.path.join(self.tmp.name, "home-away"))
        before = self.run_cli("status")
        self.copy_to("Office")
        self.assertEqual(self.run_cli("status"), before)

    def test_no_network_of_ours_names_the_left_out(self) -> None:
        base = os.path.join(self.tmp.name, "etc", "tinc")
        for name in ("home", "mesh"):
            os.rename(os.path.join(base, name), os.path.join(self.tmp.name, name + "-away"))

        def said(*argv: str):
            err = io.StringIO()
            with redirect_stderr(err):
                return self.run_cli(*argv) + (err.getvalue(),)
        plain = f"mesh-node: no tinc network found under {base}"
        for argv in (["status"], ["ping"], ["af", "ipv4"]):
            self.assertEqual(said(*argv), (2, "", plain + "\n"))
        shutil.copytree(os.path.join(self.tmp.name, "mesh-away"), os.path.join(base, "Office"))
        for argv in (["status"], ["ping"], ["af", "ipv4"]):
            self.assertEqual(said(*argv), (2, "", plain + ". Not shown, not set up by mesh-controller: Office\n"))

    def test_a_left_out_folder_is_refused_by_every_command(self) -> None:
        self.copy_to("Office")
        office = os.path.join(self.tmp.name, "etc", "tinc", "Office")

        def tree():
            return {p: (os.stat(p).st_mtime_ns, open(p, "rb").read() if os.path.isfile(p) else b"")
                    for d, _, fs in os.walk(office) for p in [d] + [os.path.join(d, f) for f in fs]}
        before = tree()
        commands = [["status"], ["status", "--json"], ["ping"], ["log"], ["log", "--export", os.path.join(self.tmp.name, "x.txt")],
                    ["retry"], ["speed"], ["speed", "--json"], ["af", "ipv4"], ["order"], ["order", "udp4"], ["nets"], ["connect", "mesh", "--yes"],
                    ["disconnect", "mesh", "--yes"], ["restart"],
                    ["history"], ["diff"], ["restore", "1", "--yes"]]
        sub = next(a for a in cli.parser()._actions if a.dest == "cmd")
        self.assertEqual({c[0] for c in commands}, set(sub.choices), "a new command belongs in this list")
        real = core._run
        core._run = lambda *a, **k: self.fail(f"it ran {a}")
        self.addCleanup(setattr, core, "_run", real)
        for argv in [["--net", "Office"] + c for c in commands] + [["connect", "Office", "--yes"], ["disconnect", "Office", "--yes"]]:
            err = io.StringIO()
            with self.subTest(argv=argv), redirect_stderr(err):
                self.assertEqual(self.run_cli(*argv), (2, ""))
                self.assertEqual(err.getvalue(), "mesh-node: Not shown, not set up by mesh-controller: Office\n")
        self.assertEqual(tree(), before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "x.txt")))
        self.assertFalse(os.path.exists(self.calls), "no service was touched")

    def test_a_name_that_leads_out_of_the_config_root(self) -> None:
        shutil.copytree(self.conf, os.path.join(self.tmp.name, "etc", "elsewhere"))
        for name in ("../elsewhere", "Nowhere", os.path.join(self.tmp.name, "etc", "elsewhere")):
            with self.assertRaisesRegex(core.MeshNodeError, "^no tinc network .* on this machine$"):
                core.machine(name, "Linux")

    def test_case_does_not_matter_to_windows_and_macos(self) -> None:
        self.copy_to("Office")
        with self.assertRaisesRegex(core.MeshNodeError, "^Not shown, not set up by mesh-controller: Office$"):
            core.require_ours("office", "Darwin")
        core.require_ours("office", "Linux")   # another name there: the next check finds no such network
        core.require_ours("mesh", "Darwin")

    def test_a_folder_name_cannot_write_to_the_terminal(self) -> None:
        self.assertEqual(core.left_out_words(["a\x1b[2J\nb", "x\udcff"]), "Not shown, not set up by mesh-controller: a?[2J?b, x?")

    def test_n2_disconnect_stays_disabled_connect_back(self) -> None:
        self.set("mesh", "active", "enabled")
        ok, msg = networks.disconnect("mesh", system="Linux")
        self.assertTrue(ok, msg)
        self.assertEqual(self.states()["mesh"], "disconnected")
        ok, msg = networks.connect("mesh", system="Linux", up_wait=2)
        self.assertTrue(ok, msg)
        self.assertEqual(self.states()["mesh"], "connected")

    def test_n3_one_at_a_time(self) -> None:
        self.set("mesh", "active", "enabled")
        ok, msg = networks.connect("home", system="Linux", up_wait=2)
        self.assertTrue(ok, msg)
        self.assertEqual(self.states(), {"home": "connected", "mesh": "disconnected"})
        self.assertIsNone(networks.unfinished("Linux"), "the intent file is gone after a finished switch")

    def test_n3_broken_target_rolls_back(self) -> None:
        self.set("mesh", "active", "enabled")
        os.environ["FAKE_BROKEN"] = "home"
        ok, msg = networks.connect("home", system="Linux", up_wait=1, back_wait=2)
        self.assertFalse(ok)
        self.assertIn("mesh is back", msg)
        self.assertEqual(self.states(), {"home": "disconnected", "mesh": "connected"})
        last = networks.history("Linux")[-1]
        self.assertEqual((last["from"], last["to"], last["result"]), ("mesh", "home", "failed, rolled back"))

    def test_broken_with_nothing_on_stays_on(self) -> None:
        os.environ["FAKE_BROKEN"] = "home"
        ok, msg = networks.connect("home", system="Linux", up_wait=1)
        self.assertFalse(ok)
        self.assertIn("left on and retrying", msg)
        self.assertEqual(self.states()["home"], "failed")

    def test_n4_refuses_to_cut_the_session(self) -> None:
        self.set("mesh", "active", "enabled")
        os.environ["SSH_CONNECTION"] = "192.0.2.7 50000 192.0.2.201 22"
        before = core.read_lines(self.calls)
        with self.assertRaises(core.MeshNodeError) as cm:
            networks.disconnect("mesh", system="Linux")
        self.assertIn("this ssh session from 192.0.2.7 comes over mesh", str(cm.exception))
        with self.assertRaises(core.MeshNodeError):
            networks.connect("home", system="Linux", up_wait=1)
        self.assertEqual([c for c in core.read_lines(self.calls) if c.startswith(("connect", "disconnect"))],
                         [c for c in before if c.startswith(("connect", "disconnect"))], "nothing changed")
        self.assertEqual(self.states()["mesh"], "connected")
        os.environ.pop("SSH_CONNECTION")
        os.environ["MESH_NODE_SESSIONS"] = "[2001:db8:99::1]:3389>2001:db8:99::5"
        self.assertEqual(networks.sessions_over("mesh", "Linux"), ["a RDP session from 2001:db8:99::5 comes over mesh"])
        ok, msg = networks.disconnect("mesh", force=True, system="Linux")
        self.assertTrue(ok)

    def test_reason_is_the_last_starts_own_words(self) -> None:
        with open(os.path.join(self.conf, "tinc.log"), "w", encoding="utf-8") as f:
            f.write("08:47:31 tinc[1]: Terminating\n08:47:33 tinc[2]: tincd 1.1 starting, debug level 0\n"
                    "08:47:33 tinc[2]: Reading Ed25519 private key file `x' failed\n08:47:33 tinc[2]: Terminating\n")
        self.assertEqual(networks.last_errors(core.machine("mesh", "Linux")),
                         "08:47:33 tinc[2]: Reading Ed25519 private key file `x' failed")

    def test_reason_skips_the_probes_noise(self) -> None:
        # as a tincd on Windows wrote it: a bad key is not fatal there, and every dump leaves a 10054 line
        with open(os.path.join(self.conf, "tinc.log"), "w", encoding="utf-8") as f:
            f.write("21:53:14 tinc.x[1]: tincd 1.1pre18 starting, debug level 0\n"
                    "21:53:14 tinc.x[1]: Reading Ed25519 private key file `k' failed\n"
                    "21:53:14 tinc.x[1]: Support for SPTPS disabled.\n21:53:14 tinc.x[1]: Ready\n"
                    + "21:53:15 tinc.x[1]: Metadata socket read error for <control> (127.0.0.1 port 1): (10054) x\n" * 3)
        self.assertEqual(networks.last_errors(core.machine("mesh", "Linux")),
                         "21:53:14 tinc.x[1]: Reading Ed25519 private key file `k' failed")

    def test_darwin_enabled_needs_the_plist(self) -> None:
        """macOS: print-disabled lists overrides only; enabled = the plist exists and no 'disabled' override."""
        os.environ.pop("MESH_NODE_SERVICE")
        out = {"text": '\tdisabled services = {\n\t\t"local.tfam.home" => disabled\n\t}\n'}
        real = networks.core._run
        networks.core._run = lambda cmd, timeout=20: (0, out["text"])
        self.addCleanup(setattr, networks.core, "_run", real)
        plist = os.path.join(self.tmp.name, "Library", "LaunchDaemons")
        os.makedirs(plist)
        self.assertFalse(networks.Service("Darwin", "mesh").enabled(), "no plist: no daemon, not enabled")
        for net in ("mesh", "home"):
            open(os.path.join(plist, f"local.tfam.{net}.plist"), "w", encoding="utf-8").close()
        self.assertTrue(networks.Service("Darwin", "mesh").enabled(), "plist, no override: enabled")
        self.assertFalse(networks.Service("Darwin", "home").enabled(), "override disabled: Disconnected (N7)")

    def test_history_names_the_person_under_sudo(self) -> None:
        real = networks.getpass.getuser
        networks.getpass.getuser = lambda: "root"
        self.addCleanup(setattr, networks.getpass, "getuser", real)
        os.environ["SUDO_USER"] = "alice"
        self.addCleanup(os.environ.pop, "SUDO_USER", None)
        self.assertEqual(networks._who(), "alice (sudo)")

    def test_n5_two_on_from_outside(self) -> None:
        self.set("mesh", "active", "enabled")
        self.set("home", "active", "enabled")
        self.assertIn("2 networks are on", networks.two_on_line(networks.all_states("Linux")))

    def test_n6_history_and_unfinished_switch(self) -> None:
        self.set("mesh", "active", "enabled")
        networks._write_intent({"when": "t", "from": [{"net": "mesh"}], "to": "home", "step": "others off"}, "Linux")
        rc, out = self.run_cli("nets")
        self.assertIn("unfinished switch to home", out)
        self.assertEqual(networks.resolve_unfinished("rollback", "Linux"), "rolled back")
        self.assertIsNone(networks.unfinished("Linux"))
        networks.disconnect("mesh", system="Linux")
        rec = networks.history("Linux")[-1]
        self.assertEqual((rec["command"], rec["from"], rec["result"]), ("disconnect", "mesh", "ok"))
        self.assertEqual(core.find_nets("Linux"), ["home", "mesh"], "the state folder is not a network")

    def test_cli_connect_asks_once(self) -> None:
        self.set("mesh", "active", "enabled")
        rc, out = self.run_cli("connect", "home")
        self.assertEqual(rc, 2, "no terminal and no --yes: refuses")
        self.assertEqual(self.states()["mesh"], "connected")


class LeavesNoTraceTest(unittest.TestCase):
    def test_a_real_ssh_session_is_still_known_after_a_test(self) -> None:
        """On a Mac the window tests skip over ssh by it; once lost, they opened windows on its owner's desktop."""
        with mock.patch.dict(os.environ, {"SSH_CONNECTION": "192.0.2.9 1 192.0.2.8 22"}):
            got = unittest.TestResult()
            NetworksTest("test_n4_refuses_to_cut_the_session").run(got)
            self.assertEqual((got.testsRun, got.errors, got.failures), (1, [], []))
            self.assertEqual(os.environ.get("SSH_CONNECTION"), "192.0.2.9 1 192.0.2.8 22")


if __name__ == "__main__":
    unittest.main()
