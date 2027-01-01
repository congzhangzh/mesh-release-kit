"""mesh-node core and CLI against a fake tinc in a temporary root (no real network is touched)."""
from __future__ import annotations

import io
import os
import stat
import sys
import tempfile
import textwrap
import time
import typing as T
import unittest
from unittest import mock
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from mesh_node import cli, core  # noqa: E402

NODES = """\
me id 1 at MYSELF port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 0058 nexthop me via me distance 0 pmtu 1400 (min 0 max 1400) rx 0 0 tx 0 0
hub id 2 at 192.0.2.1 port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 08da nexthop hub via hub distance 1 pmtu 1371 (min 1371 max 1371) rx 1 1 tx 1 1
lan id 3 at 192.0.2.14 port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 00da nexthop hub via lan distance 2 pmtu 1371 (min 1371 max 1371) rx 1 1 tx 1 1
far id 4 at 2001:db8::4 port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 105a nexthop far via far distance 1 pmtu 1400 (min 0 max 1400) rx 1 1 tx 1 1
cell id 5 at 192.0.2.99 port 49233 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 105a nexthop hub via hub distance 2 pmtu 1400 (min 0 max 1400) rx 1 1 tx 1 1
"""
CONNS = """\
<control> at localhost port unix options 0 socket 9 status 200
hub at 192.0.2.1 port 655 options 700000c socket 10 status 100 proxy -
far at 2001:db8::4 port 655 options 700000c socket 11 status 100 proxy -
"""


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.conf = os.path.join(root, "etc", "tinc", "mesh")
        os.makedirs(os.path.join(self.conf, "hosts"))
        with open(os.path.join(self.conf, "tinc.conf"), "w", encoding="utf-8") as file:
            file.write("# written by tfam\nName = me\nMode = router\nAutoConnect = no\n")
        with open(os.path.join(self.conf, "hosts", "far"), "w", encoding="utf-8") as file:
            file.write("Address = far.example\nDirectPath = udp,tcp\n")
        data = os.path.join(root, "data")
        os.makedirs(data)
        for name, text in (("nodes", NODES), ("conns", CONNS)):
            with open(os.path.join(data, name), "w", encoding="utf-8") as file:
                file.write(text)
        self.restarts = os.path.join(root, "restarts")
        fake = os.path.join(root, "fake-tinc")
        with open(fake, "w", encoding="utf-8") as file:
            file.write(textwrap.dedent(f"""\
                #!{sys.executable}
                import sys
                a = sys.argv[1:]
                if "--version" in a: print("tinc version 1.1pre18 (fake)"); sys.exit(0)
                if a[-3:] == ["dump", "reachable", "nodes"]: print(open({os.path.join(data, "nodes")!r}, encoding="utf-8").read(), end="")
                elif a[-1:] == ["fsck"]:
                    import os
                    if os.environ.get("FAKE_OLD_TINC"): print("Failed to read `" + a[a.index("-c") + 1] + "/conf.d': No such file or directory")
                elif a[-2:] == ["dump", "connections"]: print(open({os.path.join(data, "conns")!r}, encoding="utf-8").read(), end="")
                else: sys.exit(1)
                """))
        restart = os.path.join(root, "fake-restart")
        with open(restart, "w", encoding="utf-8") as file:
            file.write(f"#!/bin/sh\necho x >> {self.restarts}\n")
        for f in (fake, restart):
            os.chmod(f, os.stat(f).st_mode | stat.S_IXUSR)
        self.env = {"MESH_NODE_ROOT": root, "MESH_NODE_TINC": fake, "MESH_NODE_RESTART": restart}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def cli(self, *argv: str) -> (int, str):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(["--net", "mesh", *argv]) if argv[0] != "auto" else cli.main(list(argv[1:]))
        return rc, out.getvalue()

    def restart_count(self) -> int:
        return len(core.read_lines(self.restarts))


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class StatusTest(Sandbox):
    def test_finds_the_only_network(self) -> None:
        rc, out = self.cli("auto", "status")
        self.assertEqual(rc, 0, out)
        self.assertIn("network   mesh (this machine: me)", out)

    def test_paths_per_peer(self) -> None:
        s = core.status(core.machine("mesh", "Linux"))
        paths = {p.name: p.path for p in s.peers}
        self.assertEqual(paths, {"hub": "udp4", "lan": "udp4", "far": "tcp6", "cell": "via hub"})
        self.assertNotIn("me", paths, "this machine is not its own peer")
        far = next(p for p in s.peers if p.name == "far")
        self.assertEqual(far.settings, {"DirectPath": "udp,tcp"})
        self.assertEqual(far.address, "2001:db8::4 port 655")
        self.assertEqual((s.family, s.family_from), ("any", "tinc's default"))


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class HistoryTest(Sandbox):
    def test_af_saves_a_version_and_restarts(self) -> None:
        rc, out = self.cli("af", "ipv4")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.restart_count(), 1)
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.family_in_effect(m), ("ipv4", os.path.join("conf.d", "mesh-node.conf")))
        hist = core.history(m)
        self.assertEqual([(v.number, v.command, v.change) for v in hist], [(1, "af ipv4", "AddressFamily default -> ipv4")])
        self.assertEqual(core.version_text(m, 1), "", "version 1 is the file before: there was none")
        rc, out = self.cli("af", "ipv4")
        self.assertIn("nothing to do", out)
        self.assertEqual(self.restart_count(), 1, "no change, no restart")

    def test_diff_one_and_two_versions(self) -> None:
        self.cli("af", "ipv4")
        self.cli("af", "ipv6")
        m = core.machine("mesh", "Linux")
        one = core.diff(m, 2)              # version 2 (= ipv4) against current (ipv6)
        self.assertIn("-AddressFamily = ipv4", one)
        self.assertIn("+AddressFamily = ipv6", one)
        two = core.diff(m, 1, 2)           # nothing -> ipv4
        self.assertIn("+AddressFamily = ipv4", two)
        self.assertNotIn("ipv6", two)

    def test_restore_asks_twice_and_is_a_new_version(self) -> None:
        self.cli("af", "ipv4")
        self.cli("af", "ipv6")
        m = core.machine("mesh", "Linux")
        rc, out = self.cli("restore", "2")   # not a terminal, no --yes: refuses
        self.assertEqual(rc, 2)
        self.assertEqual(core.family_in_effect(m)[0], "ipv6")
        rc, out = self.cli("restore", "2", "--yes")
        self.assertEqual(rc, 0, out)
        self.assertIn("+AddressFamily = ipv4", out, "the preview shows the change first")
        self.assertEqual(core.family_in_effect(m)[0], "ipv4")
        hist = core.history(m)
        self.assertEqual(hist[-1].command, "restore 2")
        self.assertEqual(len(hist), 3, "a restore is recorded as a new version; nothing is deleted")
        self.assertIn("AddressFamily = ipv6", core.version_text(m, 3))

    def test_conf_d_line_beats_tinc_conf(self) -> None:
        with open(os.path.join(self.conf, "tinc.conf"), "a", encoding="utf-8") as file:
            file.write("AddressFamily = any\n")
        self.cli("af", "ipv4", "--no-restart")
        self.assertEqual(core.family_in_effect(core.machine("mesh", "Linux"))[0], "ipv4")
        self.assertEqual(self.restart_count(), 0)


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class PrecedenceTest(Sandbox):
    """tinc keeps the entry with the lowest line number, then the smaller path (conf.c config_compare)."""

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.conf, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(text)

    def test_own_setting_is_line_1(self) -> None:
        self.cli("af", "ipv4", "--no-restart")
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.read_lines(m.own_file)[0], "AddressFamily = ipv4")
        self.assertEqual(core.winner(m, "AddressFamily"), ("ipv4", os.path.join("conf.d", "mesh-node.conf"), 1))

    def test_equal_lines_conf_d_wins(self) -> None:
        self.write("tinc.conf", "AddressFamily = any\nName = me\n")   # line 1 too: the paths decide
        rc, out = self.cli("af", "ipv6", "--no-restart")
        self.assertEqual(rc, 0, out)
        self.assertEqual(core.family_in_effect(core.machine("mesh", "Linux")), ("ipv6", os.path.join("conf.d", "mesh-node.conf")))

    def test_refuses_when_another_file_wins(self) -> None:
        self.write(os.path.join("conf.d", "a-admin.conf"), "AddressFamily = any\n")   # line 1, sorts first
        rc, out = self.cli("af", "ipv4")
        self.assertEqual(rc, 2)
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.history(m), [], "nothing changed")
        self.assertFalse(os.path.exists(m.own_file))
        self.assertEqual(self.restart_count(), 0)
        self.assertEqual(core.family_in_effect(m), ("any", os.path.join("conf.d", "a-admin.conf")))

    def test_old_own_file_layout_still_read(self) -> None:
        # the first builds wrote the comment on line 1; tfam's tinc.conf line 6 would then lose to it (2 < 6)
        self.write(os.path.join("conf.d", "mesh-node.conf"), "# old\nAddressFamily = ipv4\n")
        self.write("tinc.conf", "# 1\nName = me\n# 3\n# 4\n# 5\nAddressFamily = any\n")
        self.assertEqual(core.family_in_effect(core.machine("mesh", "Linux"))[0], "ipv4")
        self.write("tinc.conf", "AddressFamily = any\nName = me\n")
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.family_in_effect(m), ("any", "tinc.conf"))
        self.assertEqual(len(core.shadowed(m, core.own_text(m))), 1, "status warns")


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class ConfirmTest(Sandbox):
    def restore_with(self, answers: T.List[str]) -> (int, str):
        class Tty(io.StringIO):
            def isatty(self) -> bool:
                return True
        it = iter(answers)
        with mock.patch.object(cli.sys, "stdin", Tty()), mock.patch("builtins.input", lambda q: next(it)):
            return self.cli("restore", "1", "--no-restart")

    def test_restore_needs_the_number_then_yes(self) -> None:
        self.cli("af", "ipv4", "--no-restart")
        m = core.machine("mesh", "Linux")
        for answers in (["y", "yes"], ["1", "y"], ["2", "yes"]):
            rc, out = self.restore_with(answers)
            self.assertEqual(rc, 1, answers)
            self.assertEqual(len(core.history(m)), 1, f"{answers}: nothing restored")
        rc, out = self.restore_with(["1", "yes"])
        self.assertEqual(rc, 0, out)
        self.assertEqual(core.own_text(m), "")
        self.assertEqual(core.history(m)[-1].command, "restore 1")

    def test_history_file_names_carry_the_time(self) -> None:
        self.cli("af", "ipv4", "--no-restart")
        v = core.history(core.machine("mesh", "Linux"))[0]
        self.assertRegex(os.path.basename(v.path), r"^0001-\d{8}T\d{6}Z\.conf$")
        self.assertNotIn(":", os.path.basename(v.path))


class PathWordsTest(unittest.TestCase):
    def test_words(self) -> None:
        self.assertEqual([core.path_words(w) for w in ("udp4", "tcp6", "relay:mid", "none")],
                         ["udp4", "tcp6", "via mid", "none"])
        # an older mesh-tinc's dump words: shown in today's names (display only)
        self.assertEqual([core.path_words(w) for w in ("ipv4-udp", "ipv6-tcp", "proxy-tcp")],
                         ["udp4", "tcp6", "tcp via proxy"])
        # via = this node (a TCPOnly peer in the lab): the next hop decides, as in tinc's path_order_status
        f = {"status": "0878", "nexthop": "d", "via": "a", "at": "127.0.0.1"}
        self.assertEqual(core.classify("d", f, None, "a"), "tcp4")
        f = {"status": "105a", "nexthop": "b", "via": "c", "at": "::1"}
        self.assertEqual(core.classify("c", f, None, "a"), "via b")


class OrderParseTest(unittest.TestCase):
    def test_parse(self) -> None:
        self.assertEqual(core.parse_order("UDP6, udp4 tcp4"), ["udp6", "udp4", "tcp4"])
        with self.assertRaises(core.MeshNodeError) as cm:   # the old names: refused, no aliases (v1.4)
            core.parse_order("ipv4-udp, ipv4-tcp")
        self.assertIn("ipv4-udp is now udp4; ipv4-tcp is now tcp4", str(cm.exception))
        for bad in ("", "udp4,udp4", "ipv5-udp", "udp", "udp5", "ipv4-udp"):
            with self.assertRaises(core.MeshNodeError, msg=bad):
                core.parse_order(bad)
        self.assertEqual(core.order_families(["udp4", "tcp4"]), "ipv4")
        self.assertEqual(core.order_families(["udp6", "tcp4"]), "any")


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class PathOrderTest(Sandbox):
    """af: PathOrder where tinc has it, else AddressFamily + a warning."""

    def use(self, has: bool) -> None:
        os.environ["MESH_NODE_PATHORDER"] = "1" if has else "0"
        self.addCleanup(os.environ.pop, "MESH_NODE_PATHORDER", None)

    def test_af_writes_pathorder_where_tinc_has_it(self) -> None:
        self.use(True)
        rc, out = self.cli("af", "ipv4")
        self.assertEqual(rc, 0, out)
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.read_lines(m.own_file)[0], "PathOrder = udp4, tcp4")
        self.assertNotIn("AddressFamily", core.own_text(m), "PathOrder replaces AddressFamily")
        self.assertEqual(self.restart_count(), 1, "families change only at a restart")
        self.assertNotIn("WARNING", out)
        s = core.status(m)
        self.assertEqual((s.order, s.family), (["udp4", "tcp4"], "ipv4"))
        rc, out = self.cli("af", "any")
        self.assertEqual(core.own_text(m), "", "any: no line at all")
        self.assertEqual(core.history(m)[-1].change, "PathOrder udp4, tcp4 -> default")

    def test_order_rows_and_arrows(self) -> None:
        """Stage 2 (L5): rows = the list in force in its order, then the rest; arrows move one row, stop at the edge;
        the order written is the order of the ticked rows."""
        self.assertEqual(core.order_rows(["tcp4", "udp4"]), ["tcp4", "udp4", "udp6", "tcp6"])
        self.assertEqual(core.order_rows(core.DEFAULT_ORDER), ["udp6", "udp4", "tcp6", "tcp4"])
        rows = ["udp6", "udp4", "tcp6", "tcp4"]
        self.assertEqual(core.move(rows, "tcp4", -1), ["udp6", "udp4", "tcp4", "tcp6"])
        self.assertEqual(core.move(rows, "udp6", -1), rows, "the top row stays")
        self.assertEqual(core.move(rows, "tcp4", 1), rows, "the bottom row stays")
        self.assertEqual(core.render_order(["tcp4", "udp4"]).splitlines()[0], "PathOrder = tcp4, udp4")
        # arrows only where tinc obeys the order: the names line says it (stage 2 ships with the names)
        self.use(True)
        m = core.machine("mesh", "Linux")
        for names, want in (("0", False), ("1", True)):
            os.environ["MESH_NODE_PATHORDER_NAMES"] = names
            self.assertIs(core.pathorder_obeys_order(m), want)
        os.environ.pop("MESH_NODE_PATHORDER_NAMES")
        self.use(False)
        self.assertIs(core.pathorder_obeys_order(m), False, "no PathOrder at all: no arrows")

    def test_a_tinc_without_the_names_line_gets_no_pathorder(self) -> None:
        """Only a tincd whose --version prints the names line gets a PathOrder: an older one would ignore udp4."""
        self.use(True)
        os.environ["MESH_NODE_PATHORDER_NAMES"] = "0"
        self.addCleanup(os.environ.pop, "MESH_NODE_PATHORDER_NAMES", None)
        m = core.machine("mesh", "Linux")
        for argv in (("af", "ipv4"), ("order", "udp4,tcp4")):
            rc, out = self.cli(*argv)
            self.assertNotEqual(rc, 0, argv)
        self.assertEqual(core.own_text(m), "", "nothing written")
        self.assertEqual(self.restart_count(), 0)
        # with no test switch: the binary's bytes say PathOrder, its --version says the names
        for k in ("MESH_NODE_PATHORDER", "MESH_NODE_PATHORDER_NAMES"):
            os.environ.pop(k)
        tincd = core.tincd_path(m)
        for n, (line, want) in enumerate((("tinc version 1.1pre18", False),
                                          ("tinc version 1.1pre18\nPathOrder names: udp6 udp4 tcp6 tcp4", True))):
            with open(tincd, "w", encoding="utf-8") as file:
                file.write(f"#!/bin/sh\n# PathOrder replaces\nprintf '%s\\n' '{line}'\n".replace("\n'", "'"))
            os.chmod(tincd, 0o755)
            os.utime(tincd, (time.time(), time.time() + 10 + n))
            self.assertEqual((core.pathorder_supported(m), core.pathorder_names_ok(m)), (True, want), line)

    def test_default_order_when_nothing_is_set(self) -> None:
        """Nothing set -> udp6, udp4, tcp6, tcp4, labelled tinc's default."""
        self.use(True)
        m = core.machine("mesh", "Linux")
        default = ["udp6", "udp4", "tcp6", "tcp4"]
        self.assertEqual(core.shown_order(core.status(m)), (default, "tinc's default"))
        rc, out = self.cli("status")
        self.assertIn("order     udp6, udp4, tcp6, tcp4 (tinc's default; nothing set", out)
        rc, out = self.cli("order")
        self.assertIn("no PathOrder set: udp6, udp4, tcp6, tcp4 (tinc's default)", out)
        # a list set, then "tinc's defaults" (af any: no line) returns to it
        self.cli("af", "ipv4")
        self.assertEqual(core.shown_order(core.status(m))[0], ["udp4", "tcp4"])
        self.cli("af", "any")
        self.assertEqual(core.shown_order(core.status(m)), (default, "tinc's default"))
        # tinc's own words when it reports its default (mesh-tinc's L7); a stage-1 "legacy:" list (IPv4 first) is not
        nodes = os.path.join(self.tmp.name, "data", "nodes")
        with open(nodes, encoding="utf-8") as file:
            text = file.read()
        for src, want in (("legacy:udp4,udp6,tcp4,tcp6", (default, "tinc's default")),
                          ("default:udp6,udp4,tcp6,tcp4",
                           (default, "tinc's default, as tinc reports it"))):
            with open(nodes, "w", encoding="utf-8") as file:
                file.write(text.replace("tx 1 1\n", f"tx 1 1 datasuite - metasuite - path {src} using udp6\n", 1))
            self.assertEqual(core.shown_order(core.status(m)), want, src)
        with open(nodes, "w", encoding="utf-8") as file:
            file.write(text)
        # an admin's AddressFamily = ipv4 (no PathOrder): the default cut to IPv4
        with open(os.path.join(self.conf, "tinc.conf"), "a", encoding="utf-8") as file:
            file.write("AddressFamily = ipv4\n")
        entries, what = core.shown_order(core.status(m))
        self.assertEqual(entries, ["udp4", "tcp4"])
        self.assertIn("for AddressFamily = ipv4 in tinc.conf", what)

    def test_af_on_an_older_tinc_warns(self) -> None:
        self.use(False)
        rc, out = self.cli("af", "ipv4")
        self.assertEqual(rc, 0, out)
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.read_lines(m.own_file)[0], "AddressFamily = ipv4")
        self.assertIn("WARNING: IPv4 only for listening; this tinc may still connect to peers over IPv6", out)
        rc, out = self.cli("status")
        self.assertIn("IPv4 only for listening", out)

    def test_af_refuses_a_bind_address_of_the_other_family(self) -> None:
        self.use(False)
        with open(os.path.join(self.conf, "tinc.conf"), "a", encoding="utf-8") as file:
            file.write("BindToAddress = 127.0.0.1\nBindToAddress = ::1\n")
        rc, out = self.cli("af", "ipv4")
        self.assertEqual(rc, 2, "tincd would stop at start (getaddrinfo, then Terminating)")
        m = core.machine("mesh", "Linux")
        self.assertEqual((core.own_text(m), self.restart_count()), ("", 0))
        rc, out = self.cli("af", "ipv6", "--no-restart")
        self.assertEqual(rc, 2, "127.0.0.1 is the other family for ipv6")
        self.use(True)
        rc, out = self.cli("af", "ipv4", "--no-restart")
        self.assertEqual(rc, 0, "PathOrder skips such an address instead")

    def test_order_refuses_without_pathorder(self) -> None:
        self.use(False)
        rc, out = self.cli("order", "udp4,tcp4")
        self.assertEqual(rc, 2)
        m = core.machine("mesh", "Linux")
        self.assertEqual((core.history(m), core.own_text(m), self.restart_count()), ([], "", 0))

    def test_order_writes_and_warns_without_tcp(self) -> None:
        self.use(True)
        rc, out = self.cli("order", "udp6,", "udp4")
        self.assertEqual(rc, 0, out)
        self.assertIn(core.NO_TCP_WARNING, out)
        m = core.machine("mesh", "Linux")
        self.assertEqual(core.read_lines(m.own_file)[0], "PathOrder = udp6, udp4")
        self.assertEqual(core.history(m)[-1].command, "order udp6,udp4")
        rc, out = self.cli("order")
        self.assertIn("PathOrder = udp6, udp4 (from conf.d/mesh-node.conf)", out)
        rc, out = self.cli("order", "udp4,bogus")
        self.assertEqual(rc, 2)

    def test_restore_of_a_list_refuses_on_an_older_tinc(self) -> None:
        self.use(True)
        self.cli("order", "udp4,tcp4", "--no-restart")
        self.cli("af", "any", "--no-restart")
        self.use(False)
        rc, out = self.cli("restore", "2", "--yes", "--no-restart")
        self.assertEqual(rc, 2, out)
        self.assertEqual(core.own_text(core.machine("mesh", "Linux")), "")

    def test_pathorder_precedence_is_the_forks(self) -> None:
        self.use(True)
        m = core.machine("mesh", "Linux")
        with open(os.path.join(self.conf, "tinc.conf"), "w", encoding="utf-8") as file:
            file.write("PathOrder = udp6\nName = me\n")     # line 1 in tinc.conf: conf.d still wins
        self.cli("order", "udp4", "--no-restart")
        self.assertEqual(core.order_winner(m)[:2], ("udp4", os.path.join("conf.d", "mesh-node.conf")))
        with open(os.path.join(self.conf, "conf.d", "z-admin.conf"), "w", encoding="utf-8") as file:
            file.write("# z\n# z\nPathOrder = tcp6\n")      # a later conf.d file wins, whatever its line
        self.assertEqual(core.order_winner(m)[0], "tcp6")
        rc, out = self.cli("order", "tcp4", "--no-restart")
        self.assertEqual(rc, 2, "refused: it would have no effect")

    def test_marker_in_tincd(self) -> None:
        m = core.machine("mesh", "Linux")
        tincd = core.tincd_path(m)
        self.assertIsNone(core.pathorder_supported(m), "no tincd: unknown")
        for body, want in ((b"\x7fELF..AddressFamily..", False), (b"\x7fELF..PathOrder replaces AddressFamily..", True)):
            with open(tincd, "wb") as file:
                file.write(body)
            os.utime(tincd, (time.time(), time.time() + (1 if want else 0)))
            self.assertIs(core.pathorder_supported(m), want)

    def test_status_takes_tincs_entry_in_use(self) -> None:
        nodes = os.path.join(self.tmp.name, "data", "nodes")
        with open(nodes, encoding="utf-8") as file:
            text = file.read()
        text = text.replace("tx 1 1\n", "tx 1 1 datasuite - metasuite - path node:udp4,tcp4 using udp4\n", 1)
        text = text.replace("rx 1 1 tx 1 1\nfar", "rx 1 1 tx 1 1 datasuite - metasuite - path host:tcp4 using relay:hub\nfar")
        with open(nodes, "w", encoding="utf-8") as file:
            file.write(text)
        s = core.status(core.machine("mesh", "Linux"))
        got = {p.name: (p.path, p.path_list) for p in s.peers}
        self.assertEqual(got["hub"], ("udp4", "node:udp4,tcp4"))
        self.assertEqual(got["lan"], ("via hub", "host:tcp4"))
        self.assertEqual(got["far"][0], "tcp6", "no fields from an older tincd: mesh-node's own reading")
        self.assertEqual({p.name: p.using for p in s.peers}["lan"], "relay:hub", "tinc's own word kept in the JSON")
        rc, out = self.cli("status")
        self.assertIn("[list host:tcp4]", out)


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class OldTincTest(Sandbox):
    def test_af_refuses_on_a_tinc_without_the_conf_d_fix(self) -> None:
        os.environ["FAKE_OLD_TINC"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_OLD_TINC", None)
        m = core.machine("mesh", "Linux")
        self.assertIs(core.confd_supported(m), False)
        rc, out = self.cli("af", "ipv4")
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(os.path.join(self.conf, "conf.d")), "no conf.d folder may appear")
        self.assertEqual(core.history(m), [])
        self.assertEqual(self.restart_count(), 0)

    def test_fixed_tinc_passes_the_probe(self) -> None:
        self.assertIs(core.confd_supported(core.machine("mesh", "Linux")), True)


if __name__ == "__main__":
    unittest.main()
