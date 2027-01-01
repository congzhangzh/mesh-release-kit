"""path_order pair line: parse, refusals, what it renders and where.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

PathOrder is read from the local copy of the peer's host file and is local to that node: the line must reach
hosts/<b> on a and hosts/<a> on b, and nothing else anywhere (every other member keeps its files byte for byte;
unlike direct_path it needs no TCPHolePunch, so both tinc.conf files stay as they were).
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


def parse(extra: str, base: str = BASE):
    return tfam.parse_family("t", base + extra)


class Parse(unittest.TestCase):
    def test_ok(self) -> None:
        for extra in ("path_order lab2 lab1 UDP4,tcp4\n", "path_order lab2 lab1 udp4, tcp4\n"):
            fam, errors = parse(extra)
            self.assertEqual(errors, [])
            self.assertEqual([(p.a, p.b, p.entries, p.line) for p in fam.path_pairs],
                             [("lab2", "lab1", ["udp4", "tcp4"], L)])
            self.assertEqual(fam.path_pairs[0].value(), "udp4, tcp4")
            self.assertEqual([p.other("lab1") for p in fam.path_of("lab1")], ["lab2"])
            self.assertEqual(fam.path_of("lab3"), [])

    def test_refusals(self) -> None:
        for extra, want in (
            ("path_order lab2 lab1\n", "got 3 columns"),
            ("path_order labX lab1 udp4\n", "no host named 'labX'"),
            ("path_order lab2 lab2 udp4\n", "a pair needs two hosts"),
            ("path_order lab2 lab1 udp5\n", "the entries must be some of udp6, udp4, tcp6, tcp4"),
            # the older names: refused, no aliases
            ("path_order lab2 lab1 ipv4-udp, ipv4-tcp\n", "the entries must be some of udp6, udp4, tcp6, tcp4"),
            ("path_order lab2 lab1 udp4,udp4\n", "each at most once"),
            ("path_order lab2 lab1 udp4\npath_order lab1 lab2 tcp4\n", f"this pair is already on line {L}"),
            ("direct_path lab2 lab1 tcp\npath_order lab1 lab2 tcp4\n", f"the direct_path line {L} sets this pair's paths too"),
            ("tcp_only lab2 lab1\npath_order lab1 lab2 tcp4\n", f"the tcp_only line {L} sets this pair's paths too"),
        ):
            _, errors = parse(extra)
            self.assertTrue(any(want in e for e in errors), f"{extra!r}: {errors}")

    def test_udp_off_side(self) -> None:
        lines = BASE.splitlines(keepends=True)
        lab2 = next(i for i, line in enumerate(lines) if line.startswith("lab2 "))
        self.assertTrue(lines[lab2].rstrip().endswith("auto"))
        lines[lab2] = lines[lab2].rstrip()[:-len("auto")] + "off\n"
        base = "".join(lines)
        _, errors = parse("path_order lab2 lab1 udp4, tcp4\n", base)
        self.assertTrue(any("lab2 is TCPOnly for every peer already" in e for e in errors), errors)
        _, errors = parse("path_order lab2 lab1 tcp4\n", base)
        self.assertEqual(errors, [])


class Render(unittest.TestCase):
    def changed(self, extra: str):
        plain_fam, _ = parse("")
        fam, errors = parse(extra)
        self.assertEqual(errors, [])
        plain, got = tfam.render(plain_fam, keys(plain_fam)), tfam.render(fam, keys(fam))
        return plain, got, sorted((viewer, path) for viewer in got for path in got[viewer]
                                  if got[viewer][path] != plain[viewer].get(path))

    def test_both_sides_and_nothing_else(self) -> None:
        plain, got, changed = self.changed("path_order lab2 lab1 udp6,udp4,tcp4\n")
        self.assertEqual(changed, [("lab1", "hosts/lab2"), ("lab2", "hosts/lab1")])
        for viewer, peer in (("lab1", "lab2"), ("lab2", "lab1")):
            text = got[viewer][f"hosts/{peer}"].decode("utf-8").splitlines()
            self.assertIn("PathOrder = udp6, udp4, tcp4", text)
            self.assertIn(f"# path_order line {L}: lab2 <-> lab1: only these families and protocols", text)
            self.assertLess(text.index("PathOrder = udp6, udp4, tcp4"),
                            next(i for i, l in enumerate(text) if l.startswith("Ed25519")))
            self.assertEqual([l for l in text if not l.startswith(("# path_order", "PathOrder"))],
                             plain[viewer][f"hosts/{peer}"].decode("utf-8").splitlines())

    def test_dist_check(self) -> None:
        fam, _ = parse("path_order lab2 lab1 tcp4\n")
        self.assertIn("predates the PathOrder names", tfam.path_dist_problem(fam, "lab2", b"tincd without it", "old"))
        # a stage 1 tincd knows PathOrder but only the old names
        self.assertIn("predates the PathOrder names", tfam.path_dist_problem(fam, "lab2", b"..PathOrder replaces..", "s1"))
        self.assertIsNone(tfam.path_dist_problem(fam, "lab2", b"..\nPathOrder names: udp6 udp4 tcp6 tcp4\n..", "new"))
        self.assertIsNone(tfam.path_dist_problem(fam, "lab3", b"tincd without it", "old"))

    def test_describe(self) -> None:
        fam, _ = parse("path_order lab2 lab1 udp4\n")
        self.assertEqual(tfam.describe_path(fam.path_pairs[0], "lab2"),
                         f"lab1: paths udp4 only, PathOrder (path_order line {L})")


if __name__ == "__main__":
    unittest.main()
