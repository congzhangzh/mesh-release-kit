"""A config folder this user may not read (the kit closes it: Windows administrators only, 0700 elsewhere) is "no
permission to look", with how to start it with rights. Never "no network", "no peers", "not running" or a default."""
from __future__ import annotations

import io
import os
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from desktop import open_root  # noqa: E402
from test_networks import NetworksTest as _Networks  # noqa: E402
from mesh_node import cli, core, networks, tools  # noqa: E402

LOOK = "no permission to look in "
WRONG = ("no tinc network", "no peer", "NOT running", "not running:", "tinc's default", "no history", "Traceback")


class _Closed(_Networks):
    """The networks sandbox (mesh, home; a fake service), without its own tests."""

    def close(self, *parts: str) -> str:
        path = os.path.join(self.tmp.name, "etc", "tinc", *parts)
        mode = os.stat(path).st_mode & 0o777
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, mode)
        return path

    def all_cli(self, *argv: str):
        """(exit code, everything printed)."""
        err = io.StringIO()
        with redirect_stderr(err):
            rc, out = self.run_cli(*argv)
        return rc, out + err.getvalue()

    def right(self, text: str, command: str) -> None:
        self.assertRegex(text, r"no permission to (look|read)")
        self.assertRegex(text, rf"Start it with rights: sudo .*mesh-node-cli.* {command}")
        for w in WRONG:
            self.assertNotIn(w, text)


for _name in [n for n in dir(_Closed) if n.startswith("test_")]:
    setattr(_Closed, _name, None)
del _Networks   # or unittest runs its tests here again


@unittest.skipIf(sys.platform == "win32", "chmod does not close a folder there")
@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root may read every folder")
class ClosedTest(_Closed):
    def only_mesh(self) -> None:
        home = os.path.join(self.tmp.name, "etc", "tinc", "home")
        os.rename(home, os.path.join(self.tmp.name, "home-away"))

    def test_a_closed_copy_is_no_network(self) -> None:
        self.only_mesh()
        os.makedirs(os.path.join(self.tmp.name, "etc", "tinc", "mesh.bak-20261216"))
        self.close("mesh.bak-20261216")
        self.assertEqual(core.closed_nets("Linux"), [])
        core.require_open("Linux")   # it stops no change either
        self.assertEqual(core.machine(None, "Linux").net, "mesh")
        self.assertEqual(core.left_out("Linux"), ["mesh.bak-20261216"])   # `nets` names it
        with self.assertRaisesRegex(core.MeshNodeError, "^Not shown, not set up by mesh-controller: mesh.bak-20261216$"):
            core.machine("mesh.bak-20261216", "Linux")

    def test_a_closed_config_root_is_no_wrong_name(self) -> None:
        self.only_mesh()
        self.close()
        core.require_ours("mesh", "Linux")
        with self.assertRaises(core.NoPermission):
            core.require_ours("Office", "Linux")

    def test_nets_shows_a_closed_network_by_its_service(self) -> None:
        self.only_mesh()
        self.close("mesh")
        self.set("mesh", "active", "enabled")
        rc, out = self.all_cli("nets")
        self.assertEqual(rc, 0, out)
        self.assertIn("mesh  ● on, no permission to look inside", out)
        self.right(out, "nets")
        self.set("mesh", "inactive", "disabled")
        rc, out = self.all_cli("nets")
        self.assertIn("mesh  no permission to look (and its service is not running)", out)
        self.right(out, "nets")

    def test_nets_one_closed_beside_an_open_one(self) -> None:
        self.close("mesh")
        self.set("mesh", "active", "enabled")
        self.set("home", "active", "enabled")
        rc, out = self.all_cli("nets")
        self.assertIn("home  ● connected", out)
        self.assertIn("mesh  ● on, no permission", out)
        self.assertIn("2 networks are on (home, mesh)", out)

    def test_every_command_on_a_closed_folder(self) -> None:
        self.only_mesh()
        self.close("mesh")
        for argv in (["status"], ["status", "--json"], ["ping"], ["ping", "far"], ["log"], ["retry"], ["speed"], ["af", "ipv4"],
                     ["order"], ["restart"], ["history"], ["diff"], ["restore", "1"], ["disconnect", "mesh"],
                     ["connect", "mesh"]):
            for net in ([], ["--net", "mesh"]):
                with self.subTest(argv=argv, net=net):
                    rc, out = self.all_cli(*net, *argv)
                    self.assertEqual(rc, 2, out)
                    self.assertIn(LOOK + os.path.join(self.tmp.name, "etc", "tinc", "mesh"), out)
                    self.right(out, " ".join(argv))
        self.assertEqual([c for c in core.read_lines(self.calls) if not c.startswith("is-")], [], "nothing was changed")
        self.assertEqual(self.restart_count(), 0)

    def test_the_folder_above_is_closed(self) -> None:
        self.close()
        for argv in (["nets"], ["status"], ["ping"], ["connect", "mesh"], ["disconnect", "mesh"], ["nets", "--history"]):
            with self.subTest(argv=argv):
                rc, out = self.all_cli(*argv)
                self.assertEqual(rc, 2, out)
                self.right(out, " ".join(argv))

    def test_really_no_network(self) -> None:
        self.only_mesh()
        os.rename(self.conf, os.path.join(self.tmp.name, "mesh-away"))
        self.assertEqual(self.all_cli("nets"), (1, "no tinc network on this machine\n"))
        self.assertIn("no tinc network found", self.all_cli("status")[1])
        os.makedirs(os.path.join(self.tmp.name, "etc", "tinc", "mesh-node"))
        self.close("mesh-node")
        self.assertEqual(core.closed_nets("Linux"), [], "mesh-node's own state folder is not a network")

    def test_connect_never_guesses_about_a_closed_network(self) -> None:
        """mesh is on and closed: what connecting home would cut cannot be read, so nothing is asked or changed."""
        self.close("mesh")
        self.set("mesh", "active", "enabled")
        with mock.patch.object(cli, "_confirm", side_effect=AssertionError("asked")):
            rc, out = self.all_cli("connect", "home")
        self.assertEqual(rc, 2)
        self.right(out, "connect home")
        with self.assertRaises(core.NoPermission):
            networks.connect("home", force=True, system="Linux", up_wait=1)
        self.assertEqual([c for c in core.read_lines(self.calls) if c.startswith(("connect", "disconnect"))], [])

    def test_which_network_with_one_closed(self) -> None:
        self.close("mesh")
        rc, out = self.all_cli("status")
        self.assertIn("several tinc networks (home, mesh)", out, "as with rights: the open one is not the only one")
        self.assertEqual(core.machine("home", "Linux").net, "home")

    # parts of the folder closed
    def test_closed_files_are_not_defaults(self) -> None:
        for part, commands in ((("mesh", "tinc.conf"), ("status", "ping", "order", "disconnect mesh")),
                               (("mesh", "hosts"), ("ping", "status")),
                               (("mesh", "hosts", "me"), ("disconnect mesh",)),
                               (("mesh", "hosts", "far"), ("ping far",))):
            path = self.close(*part)
            for command in commands:
                with self.subTest(part=part, command=command):
                    rc, out = self.all_cli("--net", "mesh", *command.split())
                    self.assertEqual(rc, 2, out)
                    self.right(out, command)
            os.chmod(path, 0o755)

    def test_closed_conf_d_and_history(self) -> None:
        self.assertEqual(self.all_cli("--net", "mesh", "af", "ipv4")[0], 0)
        for part, commands in (("conf.d", ("status", "order", "diff", "af ipv6")),
                               ("mesh-node", ("history", "diff", "restore 1"))):
            path = self.close("mesh", part)
            for command in commands:
                with self.subTest(part=part, command=command):
                    rc, out = self.all_cli("--net", "mesh", *command.split())
                    self.assertEqual(rc, 2, out)
                    self.right(out, command)
            os.chmod(path, 0o755)
        self.assertEqual(self.restart_count(), 1)

    def test_closed_switch_state(self) -> None:
        self.set("mesh", "active", "enabled")
        networks._write_intent({"when": "t", "from": [{"net": "mesh"}], "to": "home", "step": "start"}, "Linux")
        self.close("mesh-node")
        rc, out = self.all_cli("nets")
        self.assertIn("mesh  ● connected", out, "the list itself is still shown")
        self.assertIn("WARNING: no permission to read ", out)
        self.right(out, "nets")
        for flag in ("--finish", "--rollback", "--history"):
            rc, out = self.all_cli("nets", flag)
            self.assertEqual(rc, 2, out)
            self.right(out, f"nets {flag}")

    def test_export_with_a_closed_key_still_works(self) -> None:
        """tinc's private key is 0600 everywhere: an export by a plain user must not fail on it."""
        key = os.path.join(self.conf, "ed25519_key.priv")
        with open(key, "w", encoding="utf-8") as f:
            f.write("x" * 43 + "\n")
        self.close("mesh", "ed25519_key.priv")
        self.assertEqual(tools.scrub(core.machine("mesh", "Linux"), "a line"), "a line")

    def test_windows_words(self) -> None:
        with mock.patch("platform.system", return_value="Windows"):
            text = core.explain(core.NoPermission("no permission to look in X"), "nets")
        self.assertEqual(text, "no permission to look in X. Open a terminal with 'Run as administrator' and start "
                               "mesh-node-cli nets there")


@unittest.skipIf(sys.platform == "win32", "chmod does not close a folder there")
@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root may read every folder")
class ClosedWindowTest(_Closed):
    """The window; skipped where there is no display (xvfb-run gives one)."""

    def setUp(self) -> None:
        self.root = open_root(self)
        self.addCleanup(self.shut)
        super().setUp()
        self.set("mesh", "active", "enabled")
        self.addCleanup(self.quiet)   # runs first: before the folder goes that a read may still write into

    def quiet(self) -> None:
        while True:   # a running read ends into the live window; then no timer is left that could start another one
            self.until(lambda: threading.active_count() == 1)
            for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(timer)
            if threading.active_count() == 1:
                break

    def shut(self) -> None:
        self.until(lambda: threading.active_count() == 1)   # let a running read finish into the live window
        self.root.destroy()

    def until(self, what) -> None:
        """Run Tk's own loop (the window's threads call back into it) until ``what`` is true, 8 s at most."""
        deadline, seen = time.monotonic() + 8, []

        def look() -> None:
            if what():
                seen.append(True)   # asked once: the loop may go on a little after quit, and it may be over by then
            if seen or time.monotonic() > deadline:
                self.root.quit()
            else:
                self.root.after(20, look)
        self.root.after(0, look)
        self.root.mainloop()
        self.assertTrue(seen)

    def window(self, net: str):
        from mesh_node import window
        return window.Window(self.root, core.machine(net, "Linux"))

    def test_a_closed_network_in_the_list(self) -> None:
        self.close("mesh")
        w = self.window("home")
        self.until(lambda: w.nets.exists("mesh") and w.nets.selection() == ("home",))
        self.assertEqual(w.nets.item("mesh", "values"), ("● on, no permission to look inside",))
        w.nets.selection_set("mesh")
        self.until(lambda: w.msg.get().startswith("✗ " + LOOK))
        self.right(w.msg.get().replace("mesh-node --net", "mesh-node-cli --net"), "")
        self.until(lambda: w.nets.selection() == ("home",))   # the buttons still act on home: it stays marked
        with mock.patch("tkinter.messagebox.askyesno", return_value=True):
            w.root.after(0, w.switch)
            self.until(lambda: "no permission to look in" in w.msg.get() and not w.busy)
        self.assertEqual([c for c in core.read_lines(self.calls) if c.startswith(("connect", "disconnect"))], [])

    def test_the_folder_closes_under_an_open_window(self) -> None:
        w = self.window("mesh")
        self.until(lambda: len(w.peers.get_children()) == 5)   # four computers and the row for all of them
        self.close("mesh")
        w.refresh_once()
        self.until(lambda: w.head.get() == "mesh: no permission to look")
        self.assertEqual((w.peers.get_children(), w.af_var.get()), ((), ""))
        self.assertIn("Start it with rights: sudo ", w.warn.get())
        self.assertIn("no permission to read ", w.diff.get("1.0", "end"))
        w.root.after(0, lambda: w.set_af("ipv4"))
        self.until(lambda: "no permission to read " in w.msg.get())

    def test_start_on_a_closed_folder(self) -> None:
        from mesh_node import window
        os.rename(os.path.join(self.tmp.name, "etc", "tinc", "home"), os.path.join(self.tmp.name, "home-away"))
        self.close("mesh")
        with mock.patch("tkinter.messagebox.showerror") as said, mock.patch("tkinter.Tk", return_value=self.root):
            self.assertEqual(window.main([]), 2)
        self.assertRegex(said.call_args[0][1], LOOK + r".*/mesh\. Start it with rights: sudo .* mesh-node$")


if __name__ == "__main__":
    unittest.main()
