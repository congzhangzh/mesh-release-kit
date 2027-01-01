"""fast_rtt_ms family setting and pair line (for tdiag P1): parse, refusals, and tfam renders nothing from either.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

The golden render tests (test_tfam_pin.py, test_tfam_knobs.py) prove that a family without the line renders the
same bytes as before; here a family with the line renders the same bytes as the one without.
"""
from __future__ import annotations

import contextlib
import io
import json
import pathlib
import sys
import unittest
from unittest import mock

FAMILY = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

BASE = (FAMILY / "tests" / "lab.family").read_text(encoding="utf-8")
L = len(BASE.splitlines()) + 1  # the number of the first line after lab.family
GOLDEN = json.loads((FAMILY / "tests" / "golden" / "render-nopin.json").read_text(encoding="utf-8"))


def keys(fam):
    return {h.name: f"Ed25519PublicKey = KEY{h.name}" for h in fam.hosts}


class FastRtt(unittest.TestCase):
    def test_default_is_10(self) -> None:
        fam, errors = tfam.parse_family("t", BASE)
        self.assertEqual(errors, [])
        self.assertEqual(fam.fast_rtt_ms, 10.0)

    def test_values(self) -> None:
        for text, want in (("50", 50.0), ("2.5", 2.5), ("10", 10.0)):
            fam, errors = tfam.parse_family("t", f"fast_rtt_ms = {text}\n" + BASE)
            self.assertEqual(errors, [], text)
            self.assertEqual(fam.fast_rtt_ms, want, text)

    def test_refused(self) -> None:
        for text in ("0", "-1", "abc", "nan", "inf"):
            _, errors = tfam.parse_family("t", f"fast_rtt_ms = {text}\n" + BASE)
            self.assertEqual(len(errors), 1, f"{text}: {errors}")
            self.assertIn("fast_rtt_ms must be a number of milliseconds above 0", errors[0])

    def test_renders_nothing(self) -> None:
        plain, e1 = tfam.parse_family("t", BASE)
        fast, e2 = tfam.parse_family("t", "fast_rtt_ms = 50\n" + BASE)
        self.assertEqual((e1, e2), ([], []))
        self.assertEqual(tfam.render(fast, keys(fast)), tfam.render(plain, keys(plain)))


class FastRttPair(unittest.TestCase):
    """fast_rtt_ms <a> <b> <ms>: the pair a↔b's own budget, both directions (tdiag only)."""

    def parse(self, *lines: str):
        return tfam.parse_family("t", BASE + "".join(line + "\n" for line in lines))

    def refused(self, line: str, want: str) -> None:
        _, errors = self.parse(line)
        self.assertEqual(len(errors), 1, f"{line}: {errors}")
        self.assertIn(want, errors[0], line)
        self.assertTrue(errors[0].startswith(f"line {L}: "), errors[0])

    def test_parse_and_lookup(self) -> None:
        fam, errors = self.parse("fast_rtt_ms  lab1  lab3  250")
        self.assertEqual(errors, [])
        self.assertEqual(fam.fast_rtt_ms, 10.0)  # the global stays
        self.assertEqual(fam.fast_rtt_pairs, {frozenset(("lab1", "lab3")): 250.0})
        self.assertEqual(fam.fast_rtt_lines, {frozenset(("lab1", "lab3")): L})
        self.assertEqual([(b.a, b.b, b.ms, b.line) for b in fam.rtt_budgets], [("lab1", "lab3", 250.0, L)])
        self.assertEqual(fam.fast_rtt_for("lab1", "lab3"), 250.0)
        self.assertEqual(fam.fast_rtt_for("lab3", "lab1"), 250.0)  # order does not matter
        self.assertEqual(fam.fast_rtt_pair("lab3", "lab1"), 250.0)
        self.assertEqual(fam.fast_rtt_for("lab1", "lab2"), 10.0)   # no line: the global
        self.assertIsNone(fam.fast_rtt_pair("lab1", "lab2"))

    def test_with_the_global_setting(self) -> None:
        fam, errors = tfam.parse_family("t", "fast_rtt_ms = 20\n" + BASE + "fast_rtt_ms lab2 lab3 2.5\n")
        self.assertEqual(errors, [])
        self.assertEqual((fam.fast_rtt_ms, fam.fast_rtt_for("lab2", "lab3"), fam.fast_rtt_for("lab1", "lab3")),
                         (20.0, 2.5, 20.0))

    def test_refused_column_count(self) -> None:
        for line in ("fast_rtt_ms lab1 lab3", "fast_rtt_ms lab1 lab3 250 300", "fast_rtt_ms lab1"):
            self.refused(line, "want 'fast_rtt_ms <a> <b> <ms>'")

    def test_refused_equals_in_a_pair_line(self) -> None:  # neither the setting nor the pair line
        for line in ("fast_rtt_ms = lab1 lab3 250", "fast_rtt_ms = 1 2", "fast_rtt_ms lab1 lab3 =250"):
            self.refused(line, "the setting is 'fast_rtt_ms = <ms>', the pair line 'fast_rtt_ms <a> <b> <ms>'")

    def test_refused_unknown_host(self) -> None:
        self.refused("fast_rtt_ms lab1 lab9 250", "no host named 'lab9'")
        self.refused("fast_rtt_ms lab9 lab1 250", "no host named 'lab9'")
        self.refused("fast_rtt_ms * lab1 250", "no host named '*'")  # no `*` form
        _, errors = self.parse("fast_rtt_ms lab8 lab9 250")
        self.assertEqual(len(errors), 2, errors)

    def test_refused_self_pair(self) -> None:
        self.refused("fast_rtt_ms lab2 lab2 250", "a pair needs two hosts")

    def test_refused_ms(self) -> None:
        for ms in ("0", "-1", "abc", "nan", "inf", "-inf", "250ms"):
            self.refused(f"fast_rtt_ms lab1 lab3 {ms}", "fast_rtt_ms must be a number of milliseconds above 0")

    def test_refused_same_pair_twice_either_order(self) -> None:
        for second in ("fast_rtt_ms lab1 lab3 300", "fast_rtt_ms lab3 lab1 300"):
            fam, errors = self.parse("fast_rtt_ms lab1 lab3 250", second)
            a, b = second.split()[1:3]
            self.assertEqual(errors, [f"line {L + 1}: fast_rtt_ms {a} {b}: this pair already has a budget on line {L} "
                                      "(order does not matter)"])
            self.assertEqual(fam.fast_rtt_for("lab3", "lab1"), 250.0)  # the first line, never the refused one

    def test_reserved_host_name(self) -> None:  # like udp_pin and addr: never a host
        for line in ("fast_rtt_ms 9 tfam-lab-9 -", "fast_rtt_ms 9 tfam-lab-9 - auto x"):
            self.refused(line, "fast_rtt_ms")

    def test_renders_nothing(self) -> None:
        plain, e1 = tfam.parse_family("t", BASE)
        pair, e2 = self.parse("fast_rtt_ms lab1 lab3 250", "fast_rtt_ms lab2 lab3 40")
        self.assertEqual((e1, e2), ([], []))
        self.assertEqual(tfam.render(pair, keys(pair)), tfam.render(plain, keys(plain)))

    def test_golden_bytes_unchanged(self) -> None:
        # render-nopin.json: the same sha256 per file with the pair lines in
        for label, text, oses in (("lab", BASE + "fast_rtt_ms lab1 lab3 250\nfast_rtt_ms lab3 lab2 40\n", None),
                                  ("mixed", GOLDEN["mixed_text"] + "fast_rtt_ms lnx mac 165\n",
                                   {"mac": "Darwin", "win": "Windows", "lnx": "Linux"})):
            fam, errors = tfam.parse_family(label, text)
            self.assertEqual(errors, [], label)
            self.assertTrue(fam.fast_rtt_pairs, label)
            files = tfam.render(fam, keys(fam), oses)
            got = {h: {f: tfam.sha256(c) for f, c in sorted(fs.items())} for h, fs in sorted(files.items())}
            self.assertEqual(got, GOLDEN["families"][label], label)

    def test_check_prints_a_diamond_line(self) -> None:
        fam, errors = self.parse("fast_rtt_ms lab1 lab3 250")
        self.assertEqual(errors, [])
        out = io.StringIO()
        with mock.patch.object(tfam, "parse_family", return_value=(fam, [])), contextlib.redirect_stdout(out):
            self.assertEqual(tfam.main(["check", "t"]), 0)
        self.assertIn(f"◆ lab1 ↔ lab3: rtt budget 250 ms (fast_rtt_ms line {L})\n", out.getvalue())
        self.assertEqual(tfam.describe_rtt_budget(fam.rtt_budgets[0]), f"lab1 ↔ lab3: rtt budget 250 ms (fast_rtt_ms line {L})")

    def test_plan_prints_a_diamond_line(self) -> None:
        fam, errors = self.parse("fast_rtt_ms lab1 lab3 250")
        self.assertEqual(errors, [])
        lines = []

        class NoSsh(Exception):
            pass

        # the ◆ lines come before any host is probed: stop there, nothing reaches ssh or the state dir
        with mock.patch.object(tfam, "_parallel", side_effect=NoSsh), self.assertRaises(NoSsh):
            tfam.plan(fam, None, lines.append)
        self.assertIn(f"◆ lab1 ↔ lab3: rtt budget 250 ms (fast_rtt_ms line {L})", lines)


if __name__ == "__main__":
    unittest.main()
