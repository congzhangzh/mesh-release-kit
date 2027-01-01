"""direct_path pair line: parse, refusals, what it renders and where.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

DirectPath is read from the local copy of the peer's host file and is local to that node, and a TCP hole punch needs
TCPHolePunch on both ends: the line must reach hosts/<b> on a, hosts/<a> on b and the tinc.conf of both, and nothing
else anywhere (every other member keeps its files byte for byte).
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
        fam, errors = parse("direct_path lab2 lab1 UDP,TCP\n")
        self.assertEqual(errors, [])
        self.assertEqual([(d.a, d.b, d.order, d.line) for d in fam.direct_pairs], [("lab2", "lab1", "udp,tcp", L)])
        self.assertEqual([d.other("lab1") for d in fam.direct_of("lab1")], ["lab2"])
        self.assertEqual(fam.direct_of("lab3"), [])

    def test_refusals(self) -> None:
        for extra, want in (
            ("direct_path lab2 lab1\n", "got 3 columns"),
            ("direct_path labX lab1 tcp\n", "no host named 'labX'"),
            ("direct_path lab2 lab2 tcp\n", "a pair needs two hosts"),
            ("direct_path lab2 lab1 tcp,sctp\n", "the order must be one of udp, udp,tcp, tcp,udp, tcp"),
            ("direct_path lab2 lab1 tcp\ndirect_path lab1 lab2 udp\n", f"this pair is already on line {L}"),
            ("tcp_only lab2 lab1\ndirect_path lab1 lab2 tcp\n", f"the tcp_only line {L} sets this pair's data path too"),
        ):
            _, errors = parse(extra)
            self.assertTrue(any(want in e for e in errors), f"{extra!r}: {errors}")


class Render(unittest.TestCase):
    def changed(self, extra: str):
        plain_fam, _ = parse("")
        fam, errors = parse(extra)
        self.assertEqual(errors, [])
        plain, got = tfam.render(plain_fam, keys(plain_fam)), tfam.render(fam, keys(fam))
        return plain, got, sorted((viewer, path) for viewer in got for path in got[viewer]
                                  if got[viewer][path] != plain[viewer].get(path))

    def test_both_sides_and_nothing_else(self) -> None:
        plain, got, changed = self.changed("direct_path lab2 lab1 udp,tcp\n")
        self.assertEqual(changed, [("lab1", "hosts/lab2"), ("lab1", "tinc.conf"),
                                   ("lab2", "hosts/lab1"), ("lab2", "tinc.conf")])
        for viewer, peer in (("lab1", "lab2"), ("lab2", "lab1")):
            text = got[viewer][f"hosts/{peer}"].decode("utf-8").splitlines()
            self.assertIn("DirectPath = udp,tcp", text)
            self.assertIn(f"# direct_path line {L}: lab2 <-> lab1: direct paths in the order udp,tcp", text)
            self.assertLess(text.index("DirectPath = udp,tcp"), next(i for i, l in enumerate(text) if l.startswith("Ed25519")))
            self.assertEqual([l for l in text if not l.startswith(("# direct_path", "DirectPath"))],
                             plain[viewer][f"hosts/{peer}"].decode("utf-8").splitlines())
            conf = got[viewer]["tinc.conf"].decode("utf-8").splitlines()
            self.assertEqual([l for l in conf if l != "TCPHolePunch = yes"],
                             plain[viewer]["tinc.conf"].decode("utf-8").splitlines())
            self.assertEqual(conf.count("TCPHolePunch = yes"), 1)

    def test_udp_order_needs_no_hole_punch(self) -> None:
        _, _, changed = self.changed("direct_path lab2 lab1 udp\n")
        self.assertEqual(changed, [("lab1", "hosts/lab2"), ("lab2", "hosts/lab1")])

    def test_dist_check(self) -> None:
        fam, _ = parse("direct_path lab2 lab1 tcp\n")
        self.assertIn("predates DirectPath", tfam.direct_dist_problem(fam, "lab2", b"tincd without it", "old"))
        self.assertIsNone(tfam.direct_dist_problem(fam, "lab2", b"..DirectPath..", "new"))
        self.assertIsNone(tfam.direct_dist_problem(fam, "lab3", b"tincd without it", "old"))

    def test_describe(self) -> None:
        fam, _ = parse("direct_path lab2 lab1 tcp,udp\n")
        self.assertEqual(tfam.describe_direct(fam.direct_pairs[0], "lab2"),
                         f"lab1: direct paths tcp,udp, DirectPath + TCPHolePunch (direct_path line {L})")


if __name__ == "__main__":
    unittest.main()
