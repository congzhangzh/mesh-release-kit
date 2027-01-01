"""tcp_only pair line: parse, refusals, what it renders and where.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

DataOverTCP is read from the local copy of the peer's host file and is local to that node, so the line must reach
both sides (T1): hosts/<b> on a and hosts/<a> on b, and nothing else anywhere (T2: every other pair keeps UDP). The
golden render tests (test_tfam_pin.py, test_tfam_knobs.py) prove a family without the line renders the same bytes (T3);
here, the same family with the line differs only in those two files.
"""
from __future__ import annotations

import pathlib
import sys
import unittest

FAMILY = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

BASE = (FAMILY / "tests" / "lab.family").read_text(encoding="utf-8")
L = len(BASE.splitlines()) + 1  # the number of the first line after lab.family


def keys(fam):
    return {h.name: f"Ed25519PublicKey = KEY{h.name}" for h in fam.hosts}


def parse(extra: str):
    return tfam.parse_family("t", BASE + extra)


class Parse(unittest.TestCase):
    def test_ok(self) -> None:
        fam, errors = parse("tcp_only lab2 lab1\n")
        self.assertEqual(errors, [])
        self.assertEqual([(t.a, t.b, t.line) for t in fam.tcp_only_pairs], [("lab2", "lab1", L)])
        self.assertEqual([t.other("lab2") for t in fam.tcp_only_of("lab2")], ["lab1"])
        self.assertEqual([t.other("lab1") for t in fam.tcp_only_of("lab1")], ["lab2"])
        self.assertEqual(fam.tcp_only_of("lab3"), [])

    def test_refusals(self) -> None:
        for extra, want in (
            ("tcp_only lab2\n", "want 'tcp_only <a> <b>', got 2 columns"),
            ("tcp_only lab2 lab1 x\n", "got 4 columns"),
            ("tcp_only labX lab1\n", "no host named 'labX'"),
            ("tcp_only lab2 lab2\n", "a pair needs two hosts"),
            ("tcp_only lab2 lab1\ntcp_only lab1 lab2\n", f"this pair is already on line {L}"),
            ("udp_pin lab2 lab1 192.0.2.9:700\ntcp_only lab2 lab1\n", f"the udp_pin on line {L} sends UDP"),
        ):
            _, errors = parse(extra)
            self.assertTrue(any(want in e for e in errors), f"{extra!r}: {errors}")

    def test_refuses_a_side_that_is_tcponly_already(self) -> None:
        text = BASE.replace("lab2  2  tfam-lab-2  -  auto",
                            "lab2  2  tfam-lab-2  -  off")
        self.assertNotEqual(text, BASE)
        _, errors = tfam.parse_family("t", text + "tcp_only lab2 lab1\n")
        self.assertTrue(any("lab2 is TCPOnly for every peer already" in e for e in errors), errors)

    def test_reserved_as_a_name(self) -> None:
        _, errors = parse("tcp_only 9 x - auto\n")
        self.assertTrue(errors)


class Render(unittest.TestCase):
    def test_both_sides_and_nothing_else(self) -> None:
        plain_fam, _ = parse("")
        fam, errors = parse("tcp_only lab2 lab1\n")
        self.assertEqual(errors, [])
        plain, got = tfam.render(plain_fam, keys(plain_fam)), tfam.render(fam, keys(fam))
        changed = sorted((viewer, path) for viewer in got for path in got[viewer]
                         if got[viewer][path] != plain[viewer].get(path))
        self.assertEqual(changed, [("lab1", "hosts/lab2"), ("lab2", "hosts/lab1")])   # T1 both sides, T2 nothing else
        for viewer, peer in (("lab1", "lab2"), ("lab2", "lab1")):
            text = got[viewer][f"hosts/{peer}"].decode("utf-8").splitlines()
            self.assertIn("DataOverTCP = yes", text)
            self.assertIn(f"# tcp_only line {L}: lab2 <-> lab1: own data over their meta connection (TCP), not UDP", text)
            # before the key, like the other per-viewer lines; the shared lines stay as they were
            self.assertLess(text.index("DataOverTCP = yes"), next(i for i, l in enumerate(text) if l.startswith("Ed25519")))
            self.assertEqual([l for l in text if not l.startswith(("# tcp_only", "DataOverTCP"))],
                             plain[viewer][f"hosts/{peer}"].decode("utf-8").splitlines())
        for name in got:   # no node-wide TCPOnly added (lab3 has one already: udp off)
            self.assertEqual(got[name]["tinc.conf"], plain[name]["tinc.conf"])

    def test_dist_check(self) -> None:
        fam, _ = parse("tcp_only lab2 lab1\n")
        self.assertIn("predates DataOverTCP", tfam.data_tcp_dist_problem(fam, "lab2", b"tincd without it", "old"))
        self.assertIsNone(tfam.data_tcp_dist_problem(fam, "lab2", b"..DataOverTCP..", "new"))
        self.assertIsNone(tfam.data_tcp_dist_problem(fam, "lab3", b"tincd without it", "old"))   # no line on lab3

    def test_describe(self) -> None:
        fam, _ = parse("tcp_only lab2 lab1\n")
        self.assertEqual(tfam.describe_tcp_only(fam.tcp_only_pairs[0], "lab2"), f"lab1: own data over TCP, DataOverTCP (tcp_only line {L})")


if __name__ == "__main__":
    unittest.main()
