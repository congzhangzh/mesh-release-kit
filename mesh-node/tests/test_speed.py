"""The speed table: its arithmetic with made-up looks, and the command against made-up tinc output (no program is
started, so all of it runs on every system)."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import typing as T
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from mesh_node import cli, core, speed  # noqa: E402

MBIT = 125_000   # the bytes of one Mbit


def count(up: float = 0, down: float = 0, size: int = 1000) -> speed.Counters:
    """tinc's counters after so many bytes of IP packets of one size: it adds 14 to each packet."""
    u, d = int(up) // size, int(down) // size
    return speed.Counters(d, d * (size + 14), u, u * (size + 14))


def line(name: str, c: speed.Counters, at: str = "192.0.2.1", status: str = "00da", more: str = "") -> str:
    return (f"{name} id 1 at {at} port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status {status} "
            f"nexthop {name} via {name} distance 1 pmtu 1400 (min 0 max 1400) rx {c.rx_packets} {c.rx_bytes} "
            f"tx {c.tx_packets} {c.tx_bytes}{more}")


class TableTest(unittest.TestCase):
    def setUp(self) -> None:
        self.t = speed.Table()

    def look(self, clock: float, process: str = "1", away: T.Iterable[str] = (), **nodes: speed.Counters) -> T.Dict[str, speed.Row]:
        self.t.add(speed.Look(clock, process, {n: (c, n not in away) for n, c in nodes.items()}))
        return self.rows()

    def rows(self) -> T.Dict[str, speed.Row]:
        return {r.name: r for r in self.t.rows()}

    def near(self, got: T.Optional[float], mbit: float) -> None:
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got / 1e6, mbit, places=2)

    def test_speed_of_whole_ip_packets(self) -> None:
        """(a) 52-byte packets: tinc's 14 bytes on each would make 27 % too much."""
        for s in range(7):
            r = self.look(s, hub=count(up=s * 2 * MBIT, down=s * 52 * 1000, size=52))
        self.near(r["hub"].speeds[5].up, 2)
        self.near(r["hub"].speeds[5].down, 0.416)
        self.assertEqual(r["hub"].down_total, 6 * 52000)

    def test_by_the_time_really_between_the_looks(self) -> None:
        for s in (0, 1.4, 2.9, 4.1, 5.6):
            r = self.look(s, hub=count(up=s * MBIT * 8))
        self.near(r["hub"].speeds[5].up, 8)

    def test_a_window_that_is_not_full(self) -> None:
        r = self.look(0, hub=count(up=10 * MBIT))
        self.assertEqual(r["hub"].speeds, {5: None, 60: None, 300: None})
        self.assertIsNone(r["all"].both[5])
        self.assertEqual(self.t.waits(), "5 s: in 5 s, 1 min: in 1 min, 5 min: in 5 min")
        for s in range(1, 21):
            r = self.look(s, hub=count(up=(10 + s) * MBIT))
        self.near(r["hub"].speeds[5].up, 1)
        self.assertIsNone(r["hub"].speeds[60])
        self.assertEqual(self.t.waits(), "1 min: in 40 s, 5 min: in 4 min 40 s")
        for s in range(21, 400):
            r = self.look(s, hub=count(up=(10 + s) * MBIT))
        self.assertEqual(self.t.waits(), "")
        self.near(r["hub"].speeds[300].up, 1)
        self.assertLessEqual(len(self.t.computers["hub"].looks), 302)

    def test_windows_differ(self) -> None:
        for s in range(0, 70):
            r = self.look(s, hub=count(up=max(0, s - 59) * 60 * MBIT))
        self.near(r["hub"].speeds[5].up, 60)
        self.near(r["hub"].speeds[60].up, 10)

    def test_restart_of_tinc_starts_every_row_again(self) -> None:
        for s in range(10):
            self.look(s, hub=count(up=s * MBIT), far=count(up=s * MBIT), gone=count(up=MBIT))
        # the counters of the new process are already HIGHER than the old ones: only the process number tells
        r = self.look(10, "2", hub=count(up=500 * MBIT), far=count())
        for name in ("hub", "far", "all"):
            self.assertIsNone(r[name].speeds[5], name)
        self.assertNotIn("gone", r)
        for s in range(11, 17):
            r = self.look(s, "2", hub=count(up=(500 + s - 10) * MBIT), far=count())
        self.near(r["hub"].speeds[5].up, 1)
        self.near(r["hub"].fastest.up, 1)
        self.near(r["all"].fastest.up, 2)   # measured before the restart, and still true
        self.assertEqual(r["far"].up_total, 0)

    def test_one_lower_counter_starts_only_that_row_again(self) -> None:
        """(b)"""
        for s in range(10):
            self.look(s, hub=count(up=s * MBIT), far=count(up=s * MBIT, down=s * MBIT))
        r = self.look(10, hub=count(up=10 * MBIT), far=count(up=11 * MBIT, down=0))   # its upload alone looks fine
        self.assertIsNone(r["far"].speeds[5])
        self.near(r["hub"].speeds[5].up, 1)
        self.assertIsNotNone(r["all"].speeds[5])
        for s in range(11, 16):
            r = self.look(s, hub=count(up=s * MBIT), far=count(up=11 * MBIT, down=0))
            for name in ("hub", "all"):
                self.assertGreaterEqual(r[name].speeds[5].down, 0)
        self.near(r["far"].speeds[5].up, 0)

    def test_all_is_the_sum_of_the_speeds(self) -> None:
        """(c) a row that starts again makes no hole: the difference of two sums would be -19 Mbit/s here."""
        for s in range(10):
            self.look(s, hub=count(up=s * MBIT), far=count(up=100 * MBIT))
        r = self.look(10, hub=count(up=10 * MBIT), far=count())
        self.near(r["all"].speeds[5].up, 1)

    def test_fastest_of_all_is_the_highest_sum(self) -> None:
        """(c) two computers fast one after the other: never both at once. (d) and both directions together."""
        for s in range(0, 31):
            r = self.look(s, hub=count(up=min(s, 10) * 8 * MBIT), far=count(up=max(0, s - 20) * 6 * MBIT, down=max(0, s - 20) * MBIT))
        self.near(r["hub"].fastest.up, 8)
        self.near(r["far"].fastest.up, 6)
        self.near(r["all"].fastest.up, 8)       # not 14
        self.near(r["all"].fastest.down, 1)
        self.near(r["all"].both_fastest, 8)     # not 9
        self.near(r["all"].both[5], 7)

    def test_away_and_back(self) -> None:
        for s in range(10):
            self.look(s, hub=count(up=s * MBIT), far=count(up=s * MBIT))
        for s in range(10, 13):
            r = self.look(s, away=["far"], hub=count(up=s * MBIT), far=count(up=9 * MBIT))
        self.assertTrue(r["far"].away)
        for s in range(13, 17):      # tinc does not even name it any more
            r = self.look(s, hub=count(up=s * MBIT))
        self.assertTrue(r["far"].away)
        self.assertEqual((r["far"].speeds[5].up, r["far"].up_total), (0, 9 * MBIT))
        r = self.look(17, hub=count(up=17 * MBIT), far=count(up=MBIT))   # back, counted from 0
        self.assertFalse(r["far"].away)
        self.assertEqual((r["far"].speeds[5], r["far"].up_total), (None, MBIT))
        self.near(r["far"].fastest.up, 1)

    def test_a_gap_starts_the_windows_again(self) -> None:
        for s in range(10):
            self.look(s, hub=count(up=s * MBIT))
        r = self.look(15.5, hub=count(up=300 * MBIT))
        self.assertIsNone(r["hub"].speeds[5])
        self.near(r["hub"].fastest.up, 1)
        self.assertEqual(r["hub"].up_total, 300 * MBIT)
        self.assertTrue(self.t.waits().startswith("5 s: in 5 s"))

    def test_nothing_there(self) -> None:
        r = self.look(0)
        self.assertEqual(list(r), ["all"])
        self.assertEqual(speed.lines(self.t)[2].split(), ["all"] + ["-"] * 8 + ["0", "MB", "0", "MB"])


class WordsTest(unittest.TestCase):
    def test_numbers(self) -> None:
        self.assertEqual([speed.mbit(x) for x in (None, 0, 400, 5000, 1.234e6, 9.996e6, 56.78e6, 99.96e6, 941.4e6, 2.5e9)],
                         ["-", "0", "<0.01", "0.01", "1.23", "10.0", "56.8", "100", "941", "2500"])
        self.assertEqual([speed.size(x) for x in (0, 1, 1.5e6, 999.4e6, 999.6e6, 12.34e9)],
                         ["0 MB", "<0.01 MB", "1.50 MB", "999 MB", "1.00 GB", "12.3 GB"])

    def test_lines_fit_under_their_heads(self) -> None:
        t = speed.Table()
        for s in range(7):
            t.add(speed.Look(s, "1", {"hub": (count(up=s * 941 * MBIT, down=s * MBIT), True), "pod": (count(), False)}))
        got = speed.lines(t)
        self.assertEqual(got[0].split(), ["5", "s", "1", "min", "5", "min", "fastest", "total"])
        self.assertEqual(got[1].split(), ["up", "down"] * 5)
        self.assertEqual(got[2].split(), "hub 941 1.00 - - - - 941 1.00 706 MB 0.75 MB".split())
        self.assertEqual(got[3].split()[:3], ["pod*", "0", "0"])
        self.assertEqual(got[5].split(), "up + down 942 - - 942 706 MB".split())
        self.assertEqual(got[6:], ["* away"])
        self.assertEqual({len(x) for x in got[1:6]}, {79})   # an ordinary terminal, and every line ends in one column
        self.assertEqual(speed.lines(t, 79), got)
        small = speed.lines(t, 60)
        self.assertLessEqual(max(map(len, small)), 60)
        self.assertEqual(small[2].split(), "hub 941 1.00 941 1.00 706 MB 0.75 MB".split())
        self.assertEqual(small[-1], "a wider terminal also shows: 1 min, 5 min")


class ParseTest(unittest.TestCase):
    def test_by_name_not_by_position(self) -> None:
        c = speed.Counters(5, 458, 1, 98)
        text = "\n".join([line("me", speed.Counters(9, 9, 9, 9), at="MYSELF"),
                          line("mid", c, more=" rtt 2.274 datasuite chacha20-poly1305 metasuite x"),
                          line("rx", c, at="2001:db8::4", status="0002"), line("tx", c, more=" path node:udp4 using udp4")])
        self.assertEqual(speed.parse(text), {"mid": (c, True), "rx": (c, False), "tx": (c, True)})

    def test_a_tinc_without_counters(self) -> None:
        with self.assertRaisesRegex(core.MeshNodeError, "update tinc"):
            speed.parse("me id 1 at MYSELF port 655 status 0058\nhub id 2 at 192.0.2.1 port 655 status 00da")


class CommandTest(unittest.TestCase):
    """The command with a made-up tinc: ``answers`` is what it says, one after the other (the last one again and again)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pid = os.path.join(tmp.name, "pid")
        self.process("77")
        self.m = core.Machine("Linux", "mesh", tmp.name, ["tinc", f"--pidfile={self.pid}"], [])
        self.now, self.asked = 100.0, []
        self.answers: T.List[T.Any] = []
        for what, new in ((("mesh_node.core", "machine"), lambda net=None: self.m), (("mesh_node.core", "_run"), self.run_tinc),
                          (("mesh_node.speed", "clock"), lambda: self.now), (("time", "monotonic"), lambda: self.now),
                          (("time", "sleep"), self.sleep)):
            p = mock.patch(".".join(what), new)
            p.start()
            self.addCleanup(p.stop)
        self.once = mock.patch.object(speed.once, "__defaults__", ("", self.sleep))   # it took the real sleep when defined
        self.once.start()
        self.addCleanup(self.once.stop)

    def process(self, number: str) -> None:
        with open(self.pid, "w", encoding="utf-8") as file:
            file.write(f"{number} 0123SECRET 127.0.0.1 port 655\n")

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def run_tinc(self, cmd: T.List[str], timeout: int = 20) -> T.Tuple[int, str]:
        self.assertEqual(cmd[-2:], ["dump", "nodes"])
        self.asked.append(self.now)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, BaseException):
            raise a
        return a if isinstance(a, tuple) else (0, a)

    def cli(self, *argv: str, tty: bool = False) -> T.Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        out.isatty = lambda: tty   # type: ignore[method-assign]
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(["speed", *argv])
        return rc, out.getvalue(), err.getvalue()

    def hub(self, up: float, down: float = 0) -> str:
        return line("me", count(), at="MYSELF") + "\n" + line("hub", count(up, down)) + "\n"

    def test_json_looks_twice(self) -> None:
        self.answers = [self.hub(0), self.hub(5 * MBIT, 10 * MBIT)]
        rc, out, _ = self.cli("--json")
        self.assertEqual((rc, self.asked), (0, [100.0, 105.0]))
        got = json.loads(out)
        self.assertEqual((got["net"], got["seconds"]), ("mesh", 5.0))
        self.assertEqual(got["computers"], [{"name": "hub", "away": False, "up_mbit_s": {"5s": 1.0, "1min": None, "5min": None},
                                             "down_mbit_s": {"5s": 2.0, "1min": None, "5min": None},
                                             "up_total_bytes": 5 * MBIT, "down_total_bytes": 10 * MBIT}])
        self.assertEqual((got["all"]["both_mbit_s"]["5s"], got["all"]["both_total_bytes"]), (3.0, 15 * MBIT))
        self.assertNotIn("SECRET", out)

    def test_no_terminal_prints_one_table(self) -> None:
        self.answers = [self.hub(0), self.hub(5 * MBIT)]
        rc, out, _ = self.cli()
        self.assertEqual((rc, len(self.asked)), (0, 2))
        self.assertIn("measured over 5.0 s", out)
        self.assertNotIn("\x1b", out)

    def test_live(self) -> None:
        """Once a second; tinc away for a while, then another process: the table stays and starts again."""
        stopped = (1, "Could not open pid file: No such file or directory")
        self.answers = [*(self.hub(s * MBIT) for s in range(7)), stopped, stopped, self.hub(999 * MBIT), KeyboardInterrupt()]
        real = self.run_tinc

        def restarted(cmd: T.List[str], timeout: int = 20) -> T.Tuple[int, str]:
            if len(self.asked) == 7:
                self.process("78")
            return real(cmd, timeout)
        with mock.patch("mesh_node.core._run", restarted):
            rc, out, _ = self.cli(tty=True)
        self.assertEqual(rc, 0)
        self.assertTrue(all(b - a >= 1 for a, b in zip(self.asked, self.asked[1:]) if b != a), self.asked)
        screens = out.split("\x1b[H")[1:]
        self.assertIn("not full yet: 5 s: in 5 s", screens[0])
        self.assertRegex(screens[6], r"hub +1\.00 +0 ")
        self.assertIn("tinc does not answer: Could not open pid file", screens[7])
        self.assertIn("from its last answer", " ".join(screens[8].replace("\x1b[K", "").split()))
        self.assertRegex(screens[9], r"hub +- +- ")
        self.assertNotIn("does not answer", screens[9])

    def test_ctrl_c_while_it_measures(self) -> None:
        self.answers = [self.hub(0), KeyboardInterrupt()]
        self.assertEqual(self.cli("--json"), (130, "\n", ""))

    def test_a_tiny_terminal(self) -> None:
        self.answers = [self.hub(0), KeyboardInterrupt()]
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((0, 5))):
            self.assertEqual(self.cli(tty=True)[0], 0)

    def test_restart_during_a_look(self) -> None:
        """The process number changes while tinc answers: that look does not count, the next one does."""
        self.answers = [self.hub(0)]
        real, n = self.run_tinc, []

        def during(cmd: T.List[str], timeout: int = 20) -> T.Tuple[int, str]:
            n.append(1)
            self.process("80")
            return real(cmd, timeout)
        with mock.patch("mesh_node.core._run", during):
            self.assertEqual(speed.look(self.m).process, "80")
        self.assertEqual(len(n), 2)

    def test_without_the_right_to_look(self) -> None:
        self.answers = [(1, "Could not open pid file /run/tfam-mesh.pid: Permission denied")]
        for argv, tty in (((), True), ((), False), (("--json",), False)):
            rc, out, err = self.cli(*argv, tty=tty)
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("no permission to look at tinc. Start it with rights: sudo ", err)
            self.assertRegex(err, r" --net mesh speed\n$")

    def test_tinc_is_off(self) -> None:
        self.answers = [(1, "Could not open pid file: No such file or directory")]
        rc, out, err = self.cli(tty=True)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("tinc does not answer", err)

    def test_the_help_says_what_counts(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["speed", "--help"])
        said = " ".join(out.getvalue().split())
        for part in ("sealed for each other, is counted nowhere here", "handed to tinc for sending, also when it is lost"):
            self.assertIn(part, said)


if __name__ == "__main__":
    unittest.main()
