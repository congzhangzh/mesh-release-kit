"""Tests for diag/history.py and `tdiag history` / `tdiag diff` (no lab needed).

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests -p "test_*.py"
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "diag"))
import history  # noqa: E402
import tdiag  # noqa: E402

T0 = 1_795_000_000.0  # a fixed epoch for the tests


def state(t: float, lab2_up: bool = True, kind12: str = "direct-udp", connecting: bool = False):
    """A small hand-made state: lab1 and lab2, one link each way."""
    hosts = {"lab1": {"ok": True, "error": "", "self": "lab1", "hostname": "", "tinc": "", "time": t},
             "lab2": {"ok": lab2_up, "error": "" if lab2_up else ("connecting…" if connecting else "ssh: refused"),
                      "self": "lab2" if lab2_up else "", "hostname": "", "tinc": "", "time": t}}
    m = {"lab1": {"lab1": {"kind": "self"}, "lab2": {"kind": kind12}}}
    if lab2_up:
        m["lab2"] = {"lab2": {"kind": "self"}, "lab1": {"kind": kind12}}
    found = []
    if not lab2_up:
        found.append({"id": "collect-failed", "severity": "error", "hosts": ["lab2"], "message": "lab2: down",
                      "evidence": []})
    if kind12 == "unreachable":
        found.append({"id": "unreachable", "severity": "error", "hosts": ["lab1", "lab2"],
                      "message": "lab1 cannot reach lab2", "evidence": []})
    return {"schema": tdiag.SCHEMA, "net": "lab", "time": t, "hosts": hosts, "views": {},
            "mesh": {"nodes": {}, "links": [], "matrix": m}, "findings": found}


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.old_root = tdiag.DIAG_ROOT
        tdiag.DIAG_ROOT = self.root
        self.access = os.path.join(self.root, "access")
        with open(self.access, "w", encoding="utf-8") as f:
            f.write("net = lab\nroot lab1\nroot lab2\n")

    def tearDown(self):
        tdiag.DIAG_ROOT = self.old_root
        self.tmp.cleanup()

    def feed(self, rec, states):
        out = []
        for s in states:
            out += rec.observe(s)
        return out

    def test_changes_only_and_replay(self):
        rec = history.Recorder(self.root, "lab", "test")
        seq = [state(T0, connecting=True, lab2_up=False),   # not news: still connecting
               state(T0 + 1), state(T0 + 2), state(T0 + 3),  # start, then two identical frames
               state(T0 + 10, kind12="unreachable"),
               state(T0 + 20, lab2_up=False, kind12="unreachable"),
               state(T0 + 30)]
        evs = self.feed(rec, seq)
        rec.close()
        recs = history.read(self.root, "lab")
        self.assertEqual([r["type"] for r in recs][0], "start")
        self.assertEqual(recs[0]["t"], T0 + 1)                  # the connecting frame was skipped
        self.assertEqual(recs[-1]["type"], "stop")
        self.assertEqual(len(recs), 2 + len(evs))               # start + events + stop: nothing for same frames
        kinds = [(e["type"], e.get("pair") or e.get("host") or e.get("id"), e.get("to", e.get("op"))) for e in evs]
        self.assertIn(("link", "lab1>lab2", "unreachable"), kinds)
        self.assertIn(("finding", "unreachable", "+"), kinds)
        self.assertIn(("host", "lab2", None), [(a, b, None) for a, b, _ in kinds if a == "host"])
        self.assertTrue(all(r["schema"] == history.HISTORY_SCHEMA for r in recs))
        # replay: every moment equals the digest of the state that was live then
        for t, s in ((T0 + 5, seq[3]), (T0 + 15, seq[4]), (T0 + 25, seq[5]), (T0 + 35, seq[6])):
            self.assertEqual(history.state_at(self.root, "lab", t), history.digest(s), t)
        self.assertIsNone(history.state_at(self.root, "lab", T0 - 1))

    def test_one_writer_others_passive_then_take_over(self):
        a = history.Recorder(self.root, "lab", "web")
        b = history.Recorder(self.root, "lab", "tui")
        a.observe(state(T0))
        b.observe(state(T0))
        self.assertTrue(a.active)
        self.assertFalse(b.active)
        a.observe(state(T0 + 1, kind12="unreachable"))
        b.observe(state(T0 + 1, kind12="unreachable"))
        a.close()
        b.next_try = 0  # don't wait the 30 s retry in a test
        b.observe(state(T0 + 2))
        self.assertTrue(b.active)
        b.close()
        recs = history.read(self.root, "lab")
        self.assertEqual([(r["type"], r.get("by")) for r in recs if r["type"] in ("start", "stop")],
                         [("start", "web"), ("stop", "web"), ("start", "tui"), ("stop", "tui")])
        links = [r for r in recs if r["type"] == "link"]
        self.assertEqual(len(links), 2)  # written once (by web), not twice

    def test_snapshots_in_the_same_second_do_not_collide(self):
        acc = tdiag.Access("x", "lab", "", [tdiag.Target("lab1", "root@lab1")])
        old = tdiag.collect_once
        tdiag.collect_once = lambda acc, tgt, ping=True: (tdiag.failed_view(tgt.label, "test"), "")
        try:
            dirs = [tdiag.snapshot(acc)[1] for _ in range(3)]
        finally:
            tdiag.collect_once = old
        self.assertEqual(len(set(dirs)), 3)
        self.assertTrue(all(os.path.isfile(os.path.join(d, "snapshot.json")) for d in dirs))

    def test_parse_when(self):
        now = T0
        self.assertEqual(history.parse_when("10m", now), now - 600)
        self.assertEqual(history.parse_when("2h", now), now - 7200)
        self.assertEqual(history.parse_when("now", now), now)
        self.assertEqual(history.parse_when(str(int(T0)), now), T0)
        self.assertAlmostEqual(history.parse_when("2026-11-28T07:00"), history.parse_when("2026-11-28T07:00:00"))
        with self.assertRaises(ValueError):
            history.parse_when("yesterday-ish")

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = tdiag.main(list(argv))
        return rc, out.getvalue()

    def test_cli_history_and_diff(self):
        rec = history.Recorder(self.root, "lab", "test")
        self.feed(rec, [state(T0), state(T0 + 10, kind12="unreachable"), state(T0 + 20)])
        rec.close()
        rc, out = self.run_cli("history", self.access, "--since", str(int(T0 - 5)), "--until", str(int(T0 + 100)))
        self.assertEqual(rc, 0)
        self.assertIn("recorder started", out)
        self.assertIn("lab1 → lab2: direct-udp ⇒ unreachable", out)
        self.assertIn("(cleared)", out)
        rc, out = self.run_cli("history", self.access, "--since", str(int(T0 - 5)), "--until", str(int(T0 + 100)), "--json")
        self.assertEqual(rc, 0)
        # start, 3 events down (2 link kinds + finding), 3 back, stop
        self.assertEqual([e["type"] for e in json.loads(out)["events"]],
                         ["start"] + ["link", "link", "finding"] * 2 + ["stop"])

        # diff by time (rebuilt from history) and by snapshot file
        rc, out = self.run_cli("diff", self.access, str(int(T0 + 5)), str(int(T0 + 15)))
        self.assertEqual(rc, 1)
        self.assertIn("lab1 → lab2: direct-udp ⇒ unreachable", out)
        rc, out = self.run_cli("diff", self.access, str(int(T0 + 5)), str(int(T0 + 25)))
        self.assertEqual((rc, "no difference" in out), (0, True))
        snap = os.path.join(self.root, "s1")
        os.makedirs(snap)
        with open(os.path.join(snap, "snapshot.json"), "w", encoding="utf-8") as f:
            json.dump(state(T0 + 50, lab2_up=False), f)
        rc, out = self.run_cli("diff", self.access, snap, str(int(T0 + 25)))
        self.assertEqual(rc, 1)
        self.assertIn("lab2 collected again", out)
        rc, _ = self.run_cli("diff", self.access, str(int(T0 - 100)), snap)
        self.assertEqual(rc, 2)  # no history that early


if __name__ == "__main__":
    unittest.main()
