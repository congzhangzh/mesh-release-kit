"""tdiag P1, intent vs fact: the path model, rtt, intents,
slow-path / off-fast-path / only-broken / knob-missing / knob-extra / knob-ignored, their suppressions, the remote
sections, history rtt events and the old history schema, per-pair rtt budgets (fast_rtt_ms <a> <b> <ms>). No lab
needed.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests -p "test_*.py"
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "family"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "diag"))
import history  # noqa: E402
import intent  # noqa: E402
import tdiag  # noqa: E402
import tfam  # noqa: E402
import tui  # noqa: E402

FAMILY = ("net = lab\nfirst = lab1\nipv4 = 10.213.0.0/16\n"
          "lab1 1 tfam-lab-1 10.214.99.2 on\n"
          "lab2 2 tfam-lab-2 10.214.99.3 auto\n"
          "lab3 3 tfam-lab-3 - off\n"
          "lab4 4 tfam-lab-4 10.214.99.5 auto\n")
ONLY = "udp_pin lab2 lab4 10.214.98.3:655 --only\n"
PIN = "udp_pin lab2 lab4 10.214.98.3:655 --one-way\n"

REACH, VALIDKEY, SPTPS, CONFIRMED, PINNED = 0x10, 0x02, 0x40, 0x80, 0x2000
UP = REACH | VALIDKEY | SPTPS | CONFIRMED
OPT, TCPONLY_OPT = 0x700000C, 0x700000B  # a TCPOnly node also has the indirect option (lab3 on the lab)


def node(name, host="10.0.0.9", port=655, status=UP, nexthop=None, via=None, minmtu=1451, rtt=0.3, options=OPT):
    line = (f"{name} id 0 at {host} port {port} cipher 0 digest 0 maclength 0 compression 0 options {options:x} "
            f"status {status:04x} nexthop {nexthop or name} via {via or name} distance 1 pmtu 1451 "
            f"(min {minmtu} max 1451) rx 1 100 tx 1 100")
    return line + (f" rtt {rtt:.3f}" if rtt is not None else "")


def me(name, options=OPT):
    return node(name, "MYSELF", status=0x18, nexthop="-", via=name, rtt=None, options=options).replace(
        f"nexthop - via {name}", f"nexthop {name} via {name}")


def edge(a, b, host, local="10.214.99.2", port=655):
    return f"{a} to {b} at {host} port {port} local {local} port 655 options 700000c weight 10"


def frame(self_line, nodes, edges=(), conns=(), extra=()):
    return "\n".join(["### meta", "hostname=h", "time=1000", "tinc=tinc version 1.1", "### nodes", self_line, *nodes,
                      "### edges", *edges, "### subnets", "### connections", *conns, *extra, "### end"])


def state(fam_text, frames, labels=None, fast=None):
    fam, errors = tfam.parse_family("x.family", fam_text)
    assert not errors, errors
    if fast is not None:
        fam.fast_rtt_ms = fast
    targets = [tdiag.Target(lbl, lbl) for lbl in (labels or frames)]
    acc = tdiag.Access("x.family", "lab", "", targets, fam, fam.fast_rtt_ms)
    return tdiag.summarize(acc, {lbl: tdiag.parse_frame(lbl, text) for lbl, text in frames.items()})


NOISE = {"missing-node", "edges-disagree", "views-disagree", "asymmetric"}  # the small fixtures leave nodes out


def ids(s, pair=None):
    return sorted(f["id"] for f in s["findings"]
                  if f["id"] not in NOISE and (pair is None or f["hosts"] == list(pair)))


def cell(s, a, b):
    return s["mesh"]["matrix"][a][b]


class PathModel(unittest.TestCase):
    """D1: data = tincd's send_sptps_data (relay = via if its UDP works, else nexthop; TCP if TCPOnly or no UDP)."""

    def lab2(self, lab4, lab1=None, options=OPT, fam=FAMILY + ONLY):
        return state(fam, {"lab2": frame(me("lab2", options), [lab1 or node("lab1", "10.214.99.2"), lab4])})

    def test_pin_under_forwarded_meta(self):
        s = self.lab2(node("lab4", "10.214.98.3", status=UP | PINNED, nexthop="lab1", via="lab4"))
        c = cell(s, "lab2", "lab4")
        self.assertEqual((c["kind"], c["meta"], c["data"], c["relay"]), ("forwarded", "via lab1", "UDP·pin", "lab4"))
        self.assertEqual((c["intent"], c["only"]), ("UDP·pin", "udp_pin line 8 --only"))
        self.assertEqual(ids(s), [])  # forwarded is the intent: no not-direct, no only-broken

    def test_pin_down_rides_udp_via_the_nexthop(self):
        s = self.lab2(node("lab4", "10.214.98.3", status=(UP & ~CONFIRMED) | PINNED, nexthop="lab1", minmtu=0, rtt=None))
        self.assertEqual(cell(s, "lab2", "lab4")["data"], "UDP via lab1")

    def test_tcp_via_when_the_nexthop_has_no_udp(self):
        lab1 = node("lab1", "10.214.99.2", status=UP & ~CONFIRMED, minmtu=0, rtt=None)
        s = self.lab2(node("lab4", "10.214.98.3", status=(UP & ~CONFIRMED) | PINNED, nexthop="lab1", minmtu=0, rtt=None),
                      lab1)
        self.assertEqual(cell(s, "lab2", "lab4")["data"], "TCP via lab1")

    def test_tcponly_relay(self):
        lab1 = node("lab1", "10.214.99.2", options=TCPONLY_OPT)
        s = self.lab2(node("lab4", status=UP & ~CONFIRMED, nexthop="lab1", minmtu=0, rtt=None), lab1)
        self.assertEqual(cell(s, "lab2", "lab4")["data"], "TCP via lab1")

    def test_tcponly_self(self):
        s = self.lab2(node("lab4", status=REACH, rtt=None), options=TCPONLY_OPT, fam=FAMILY)
        self.assertEqual(cell(s, "lab2", "lab4")["data"], "TCP")  # a TCPOnly neighbour never needs SPTPS

    def test_idle(self):
        s = self.lab2(node("lab4", "10.214.98.3", status=REACH | PINNED, nexthop="lab1", minmtu=0, rtt=None))
        c = cell(s, "lab2", "lab4")
        self.assertEqual(c["data"], "idle")
        self.assertEqual([i for i in ids(s) if i not in ("udp-pin-down",)], [])

    def test_static_udp_relay(self):
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1", "10.214.99.2"), node("lab3"),
                                                      node("lab4", status=REACH | VALIDKEY, nexthop="lab1", via="lab3",
                                                           minmtu=0, rtt=None)])})
        self.assertEqual(cell(s, "lab2", "lab4")["data"], "UDP via lab3")
        self.assertNotIn("off-fast-path", ids(s))  # UDP via R: slow-path judges it


class Rtt(unittest.TestCase):
    PING = ["### ping", "time=990",
            "lab3 10.213.0.3 3 packets transmitted, 2 received, 33.3333% packet loss, time 401ms "
            "rtt min/avg/max/mdev = 0.799/31.058/61.451/0.282 ms "]

    def test_tinc_rtt_first(self):
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1", rtt=0.412)])})
        self.assertEqual((cell(s, "lab2", "lab1")["rtt_ms"], cell(s, "lab2", "lab1")["rtt_src"]), (0.412, "udp"))

    def test_ping_when_no_tinc_rtt(self):
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab3", status=REACH | VALIDKEY, rtt=None, via="lab2",
                                                                         options=TCPONLY_OPT)], extra=self.PING)})
        c = cell(s, "lab2", "lab3")
        self.assertEqual((c["rtt_ms"], c["rtt_src"], c["ping_loss"], c["rtt_age_s"]), (31.058, "ping", 33.3, 10))
        self.assertEqual(c["intent"], "TCP")
        self.assertEqual(ids(s, ("lab2", "lab3")), ["slow-path"])  # TCP intent: no off-fast-path
        self.assertEqual(s["pinged"], {"lab2": {"time": 990, "to": ["lab3"], "error": ""}})
        self.assertIn("ping sent: lab2 → lab3", tdiag.text_report(s))
        self.assertIn("TCP 31.1p*", tdiag.text_report(s))

    def test_a_high_tinc_rtt_is_checked_with_the_ping(self):  # 410.9 ms seen right after a session start
        def ping(avg):
            return ["### ping", "time=1000", f"lab4 10.213.0.4 3 packets transmitted, 3 received, 0% packet loss, "
                    f"time 400ms rtt min/avg/max/mdev = 0.1/{avg}/9.9/0.1 ms "]
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", rtt=410.9)], extra=ping(0.6))})
        c = cell(s, "lab2", "lab4")
        self.assertEqual((c["rtt_ms"], c["rtt_src"], c["rtt_tinc"]), (0.6, "ping", 410.9))
        self.assertEqual(ids(s, ("lab2", "lab4")), [])
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", rtt=30.3)], extra=ping(30.6))})
        self.assertEqual((cell(s, "lab2", "lab4")["rtt_ms"], ids(s, ("lab2", "lab4"))), (30.6, ["slow-path"]))
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", rtt=1432.4)])})  # no ping: unchecked
        f = next(f for f in s["findings"] if f["id"] == "slow-path")
        self.assertEqual((cell(s, "lab2", "lab4")["rtt_unchecked"], f["severity"]), (True, "info"))
        self.assertIn("unchecked", f["message"])
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", rtt=0.3)], extra=ping(5.0))})
        self.assertEqual(cell(s, "lab2", "lab4")["rtt_src"], "udp")  # a fast tinc rtt is not second-guessed

    def test_parse_ping_variants(self):
        p = intent.parse_ping(["time=5", "error=no ping command", "lab4 - no host subnet",
                               "lab1 10.213.0.1 3 packets transmitted, 0 received, 100% packet loss, time 2002ms "])
        self.assertEqual(p["error"], "no ping command")
        self.assertEqual(p["results"]["lab4"]["addr"], None)
        self.assertEqual((p["results"]["lab1"]["loss"], p["results"]["lab1"]["avg_ms"]), (100.0, None))

    def test_live_keeps_the_last_ping(self):
        acc = tdiag.Access("x", "lab", "", [tdiag.Target("lab2", "lab2")])
        live = tdiag.Live(acc, 2, lambda s: None)
        with_ping = tdiag.parse_frame("lab2", frame(me("lab2"), [node("lab3", rtt=None)], extra=self.PING))
        live._set("lab2", with_ping)
        live._set("lab2", tdiag.parse_frame("lab2", frame(me("lab2"), [node("lab3", rtt=None)])))
        self.assertEqual(cell(live.state(), "lab2", "lab3")["rtt_src"], "ping")

    def test_schema_4(self):  # 4: fast_rtt_pairs beside the global fast_rtt_ms
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1")])})
        self.assertEqual((s["schema"], s["fast_rtt_ms"], s["fast_rtt_pairs"]), (4, 10.0, []))


class Findings(unittest.TestCase):
    def test_slow_path_and_threshold_from_the_family(self):
        frames = {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", rtt=30.6)])}
        self.assertEqual(ids(state(FAMILY, frames), ("lab2", "lab4")), ["slow-path"])
        self.assertEqual(ids(state("fast_rtt_ms = 50\n" + FAMILY, frames), ("lab2", "lab4")), [])  # M6
        self.assertEqual(ids(state(FAMILY, {"lab2": frame(me("lab2"), [node("lab4", rtt=10.0)])})), [])  # not above

    def test_off_fast_path_replaces_udp_unconfirmed(self):
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", status=UP & ~CONFIRMED, minmtu=0, rtt=None)])})
        self.assertEqual(cell(s, "lab2", "lab4")["data"], "TCP")
        self.assertEqual(ids(s, ("lab2", "lab4")), ["off-fast-path"])

    def test_off_fast_path_replaces_not_direct(self):
        lab1 = node("lab1", status=UP & ~CONFIRMED, minmtu=0, rtt=None)
        s = state(FAMILY, {"lab2": frame(me("lab2"), [lab1, node("lab4", status=REACH | VALIDKEY, nexthop="lab1",
                                                                  minmtu=0, rtt=None)])})
        self.assertEqual(ids(s, ("lab2", "lab4")), ["off-fast-path"])
        self.assertEqual(ids(s, ("lab2", "lab1")), ["off-fast-path"])

    def test_no_off_fast_path_beside_a_pin_finding(self):
        s = state(FAMILY + PIN, {"lab2": frame(me("lab2"), [node("lab1"),
                  node("lab4", "10.214.98.3", status=(UP & ~CONFIRMED) | PINNED, minmtu=0, rtt=None)])})
        self.assertEqual(ids(s, ("lab2", "lab4")), ["udp-pin-down"])

    def test_without_family_only_the_old_findings(self):
        acc = tdiag.Access("x", "lab", "", [tdiag.Target("lab2", "lab2")])
        v = tdiag.parse_frame("lab2", frame(me("lab2"), [node("lab4", status=UP & ~CONFIRMED, minmtu=0, rtt=None)]))
        s = tdiag.summarize(acc, {"lab2": v})
        self.assertEqual(ids(s), ["udp-unconfirmed"])
        self.assertNotIn("intent", cell(s, "lab2", "lab4"))


class OnlyBroken(unittest.TestCase):
    LAB4_AT_B = node("lab4", "10.214.98.3", status=UP | PINNED, nexthop="lab1")

    def test_quiet_when_kept(self):
        s = state(FAMILY + ONLY, {
            "lab2": frame(me("lab2"), [node("lab1", "10.214.99.2"), self.LAB4_AT_B],
                          edges=[edge("lab2", "lab1", "10.214.99.2", "10.214.99.3")]),
            "lab4": frame(me("lab4"), [node("lab1", "10.214.99.2"), node("lab2", "10.214.98.3", nexthop="lab1")])})
        self.assertEqual(ids(s), [])

    def test_f1_link_seen_only_by_the_center(self):
        s = state(FAMILY + ONLY, {"lab1": frame(me("lab1"), [node("lab2", "10.214.99.3"), node("lab4", "10.214.99.5")],
                                                edges=[edge("lab2", "lab4", "10.214.99.5", "10.214.99.3")])})
        f = next(f for f in s["findings"] if f["id"] == "only-broken")
        self.assertEqual((f["severity"], f["hosts"]), ("error", ["lab2", "lab4"]))
        self.assertIn("a direct meta link lab2↔lab4 (seen by lab1)", f["message"])

    def test_f2_far_end_holds_a_direct_address(self):  # M11: nat snat off
        s = state(FAMILY + ONLY, {"lab4": frame(me("lab4"), [node("lab1", "10.214.99.2"),
                                                             node("lab2", "10.214.99.3", nexthop="lab1")])})
        f = next(f for f in s["findings"] if f["id"] == "only-broken")
        self.assertIn("lab4 holds lab2's own address 10.214.99.3", f["message"])
        self.assertNotIn("not-direct", ids(s))

    def test_f2_address_learned_from_edge_local(self):
        s = state(FAMILY + ONLY, {"lab4": frame(me("lab4"), [node("lab1", "10.214.99.2"),
                                                             node("lab2", "192.0.2.7", nexthop="lab1")],
                                                edges=[edge("lab2", "lab1", "10.214.99.2", "192.0.2.7"),
                                                       edge("lab2", "lab3", "10.0.0.9", "unspec")])})
        self.assertIn("only-broken", ids(s))

    def test_strict_center_down(self):  # M14
        s = state(FAMILY + ONLY, {"lab2": frame(me("lab2"), [node("lab4", status=PINNED, rtt=None)])})
        self.assertEqual(ids(s, ("lab2", "lab4")), ["unreachable"])
        f = next(f for f in s["findings"] if f["id"] == "unreachable")
        self.assertIn("(udp_pin line 8 --only, strict: the center is the only path)", f["message"])


class Knobs(unittest.TestCase):
    def knobs_state(self, lines, fam=FAMILY + ONLY):
        return state(fam, {"lab4": frame(me("lab4"), [node("lab1"), node("lab2", "10.214.98.3", nexthop="lab1")],
                                         extra=["### knobs", *lines])})

    def test_parse(self):
        k = intent.parse_knobs(["host lab2 UDPPull no", "host lab2 tcppassive No", "host lab2 Address",
                                "host lab3 UDPPull yes", "conf ConnectTo lab1"])
        self.assertEqual(k["hosts"]["lab2"], {"address": True, "off": ["UDPPull", "TCPPassive"]})
        self.assertEqual(k["hosts"]["lab3"]["off"], [])
        self.assertEqual(intent.parse_knobs(["nodir"])["readable"], False)

    def test_all_there(self):
        s = self.knobs_state(["host lab2 UDPPull no", "host lab2 TCPPull no", "host lab2 TCPPassive no"])
        self.assertEqual([i for i in ids(s) if i.startswith("knob")], [])

    def test_missing(self):  # M16
        s = self.knobs_state(["host lab2 TCPPull no", "host lab2 TCPPassive no"])
        f = next(f for f in s["findings"] if f["id"] == "knob-missing")
        self.assertEqual((f["hosts"], f["severity"]), (["lab4", "lab2"], "warn"))
        self.assertIn("lacks UDPPull = no", f["message"])

    def test_extra(self):  # M16
        s = self.knobs_state(["host lab2 UDPPull no", "host lab2 TCPPull no", "host lab2 TCPPassive no",
                              "host lab3 UDPPull no"])
        f = next(f for f in s["findings"] if f["id"] == "knob-extra")
        self.assertEqual(f["hosts"], ["lab4", "lab3"])

    def test_tcp_config_off_with_an_address_left(self):
        s = state(FAMILY + ONLY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", "10.214.98.3", status=UP | PINNED,
                                                                                    nexthop="lab1")],
                                                extra=["### knobs", "host lab4 Address", "host lab4 TCPPull no"])})
        f = next(f for f in s["findings"] if f["id"] == "knob-missing")
        self.assertIn("tcp config off (Address still there)", f["message"])

    def test_unreadable_or_old_kit_says_nothing(self):
        self.assertEqual([i for i in ids(self.knobs_state(["nodir"])) if i.startswith("knob")], [])
        s = state(FAMILY + ONLY, {"lab4": frame(me("lab4"), [node("lab1")])})
        self.assertEqual([i for i in ids(s) if i.startswith("knob")], [])

    def test_knob_ignored(self):  # M17, F6
        old, intent._KNOWS_KNOBS["oldsha"], intent._KNOWS_KNOBS["newsha"] = tdiag.build_of, False, True
        tdiag.build_of = lambda sha: {"dist": f"d-{sha}", "platform": "linux-x86_64"} if sha else None
        try:
            for sha, want in (("oldsha", ["knob-ignored"]), ("newsha", [])):
                text = frame(me("lab4"), [node("lab1")]).replace("hostname=h", f"hostname=h\ntincd_sha256={sha}")
                s = state(FAMILY + ONLY, {"lab4": text})
                found = [f for f in s["findings"] if f["id"] == "knob-ignored"]
                self.assertEqual([f["id"] for f in found], want, sha)
                if found:
                    self.assertEqual(found[0]["severity"], "error")
                    self.assertIn("dist d-oldsha predates the knobs", found[0]["message"])
        finally:
            tdiag.build_of = old


class Views(unittest.TestCase):
    def test_tui_cells(self):
        s = state(FAMILY, {"lab2": frame(me("lab2"), [node("lab1"), node("lab4", rtt=30.6)])})
        self.assertEqual(tui.kind_text(cell(s, "lab2", "lab4"), 10.0), ("UDP 30.6*", "direct-pending"))
        self.assertEqual(tui.kind_text(cell(s, "lab2", "lab1"), 10.0), ("UDP 0.3", "direct-udp"))
        tui.render(s, "lab2", [])  # draws without error


class History(unittest.TestCase):
    def test_rtt_events_cross_and_return_only(self):  # M7
        def st(r):
            return state(FAMILY, {"lab2": frame(me("lab2"), [node("lab4", rtt=r)])})
        seq = [0.6, 0.7, 30.8, 31.2, 30.5, 0.6, 0.5]
        with tempfile.TemporaryDirectory() as root:
            rec = history.Recorder(root, "lab", "test")
            evs = [e for r in seq for e in rec.observe(st(r)) if e["type"] == "rtt"]
            rec.close()
        self.assertEqual([(e["from"], e["to"]) for e in evs], [(0.6, 30.8), (30.8, 0.6)])

    def test_slow_drift_adds_up(self):
        a = {"hosts": {}, "links": {}, "findings": {}, "rtt": {"x>y": 1.0}, "fast_rtt_ms": 10.0}
        b = dict(a, rtt={"x>y": 2.8})  # sub-threshold jitter (lab1↔lab4 on the lab): no event
        self.assertEqual(history.changes(a, b), [])
        c = dict(a, rtt={"x>y": 6.5})  # 5.5 ms from the last recorded 1.0: more than fast/2
        self.assertEqual(len(history.changes(history.recorded(a, b, []), c)), 1)

    def test_schema_1_file_replays(self):  # M19
        start = {"schema": 1, "t": 100.0, "type": "start", "by": "web", "pid": 1, "digest": {
            "hosts": {"lab2": {"ok": True, "error": ""}}, "links": {"lab2>lab4": "direct-udp"}, "findings": {}}}
        link = {"schema": 1, "t": 101.0, "type": "link", "pair": "lab2>lab4", "from": "direct-udp", "to": "forwarded(lab1)"}
        with tempfile.TemporaryDirectory() as root:
            d = os.path.join(root, "lab", "history")
            os.makedirs(d)
            import datetime as dt
            day = dt.datetime.fromtimestamp(100).strftime("%Y%m%d")
            with open(os.path.join(d, f"{day}.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps(start) + "\n" + json.dumps(link) + "\n")
            got = history.state_at(root, "lab", 102.0)
        self.assertEqual(got["links"], {"lab2>lab4": "forwarded(lab1)"})
        now = history.digest(state(FAMILY, {"lab2": frame(me("lab2"), [node("lab4")])}))
        types = {e["type"] for e in history.compare(got, now)}  # an old digest (no rtt) against a new one
        self.assertTrue({"link", "rtt"} <= types, types)

    def test_rtt_event_text(self):
        t = history.event_text({"type": "rtt", "t": 0, "pair": "lab2>lab4", "from": 0.6, "to": 30.8, "fast_rtt_ms": 10})
        self.assertIn("⏱ lab2 → lab4: rtt 0.6 ⇒ 30.8 ms  (slow)", t)


class PairBudget(unittest.TestCase):
    """A family `fast_rtt_ms <a> <b> <ms>` line: that pair (either direction) is judged against its own budget."""
    FAR = FAMILY + "fast_rtt_ms lab4 lab2 250\n"  # written lab4 first: order does not matter

    @staticmethod
    def ping(name, avg):
        return [f"{name} 10.213.0.9 3 packets transmitted, 3 received, 0% packet loss, "
                f"time 400ms rtt min/avg/max/mdev = {avg}/{avg}/{avg}/0.1 ms "]

    def far(self):
        # lab2 sees lab1 and lab4 both at 165 ms (the ping agrees for lab1, so its slow-path is a checked warn)
        return state(self.FAR, {"lab2": frame(me("lab2"), [node("lab1", rtt=165.0), node("lab4", rtt=165.0)],
                                              extra=["### ping", "time=1000", *self.ping("lab1", 165.0)])})

    def test_far_pair_is_not_slow_the_other_pair_is(self):
        s = self.far()
        self.assertEqual(ids(s, ("lab2", "lab4")), [])
        self.assertEqual(ids(s, ("lab2", "lab1")), ["slow-path"])
        f = next(f for f in s["findings"] if f["id"] == "slow-path")
        self.assertEqual(f["severity"], "warn")
        self.assertIn("lab2 → lab1: rtt 165.0 ms (ping) > fast_rtt_ms 10, data", f["message"])
        self.assertNotIn("pair", f["message"])
        c = cell(s, "lab2", "lab4")  # 165 is within 250: tinc's sample is not suspect, so no ping is wanted for it
        self.assertEqual((c["rtt_ms"], c["rtt_src"], "rtt_unchecked" in c), (165.0, "udp", False))

    def test_other_direction_and_without_ping(self):
        s = state(self.FAR, {"lab4": frame(me("lab4"), [node("lab2", rtt=165.0), node("lab1", rtt=165.0)])})
        self.assertEqual(ids(s, ("lab4", "lab2")), [])
        self.assertEqual(ids(s, ("lab4", "lab1")), ["slow-path"])  # unchecked (no ping): info, still found

    def test_a_tighter_pair_budget_names_the_pair(self):
        s = state(FAMILY + "fast_rtt_ms lab2 lab4 5\n",
                  {"lab2": frame(me("lab2"), [node("lab1", rtt=7.0), node("lab4", rtt=7.0)],
                                 extra=["### ping", "time=1000", *self.ping("lab4", 7.0)])})
        self.assertEqual((ids(s, ("lab2", "lab1")), ids(s, ("lab2", "lab4"))), ([], ["slow-path"]))
        f = next(f for f in s["findings"] if f["id"] == "slow-path")
        self.assertIn("lab2 → lab4: rtt 7.0 ms (ping) > fast_rtt_ms 5 (pair lab2↔lab4), data", f["message"])
        self.assertEqual(f["severity"], "warn")

    def test_json_state_and_views(self):
        s = self.far()
        self.assertEqual((s["schema"], s["fast_rtt_ms"]), (4, 10.0))
        self.assertEqual(s["fast_rtt_pairs"], [{"a": "lab4", "b": "lab2", "ms": 250.0}])
        self.assertEqual(json.loads(json.dumps(s))["fast_rtt_pairs"], s["fast_rtt_pairs"])
        self.assertEqual((intent.fast_for(s, "lab2", "lab4"), intent.fast_for(s, "lab4", "lab2"),
                          intent.fast_for(s, "lab2", "lab1"), intent.fast_for({}, "a", "b")), (250.0, 250.0, 10.0, None))
        report = tdiag.text_report(s)
        self.assertIn("UDP 165.0p*", report)  # lab1: above the global
        self.assertIn("UDP 165.0 ", report)   # lab4: within its pair budget, no *
        self.assertIn("* = above fast_rtt_ms 10; pairs: lab4↔lab2 250)", report)
        self.assertEqual(tui.kind_text(cell(s, "lab2", "lab4"), intent.fast_for(s, "lab2", "lab4")),
                         ("UDP 165.0", "direct-udp"))
        self.assertEqual(tui.kind_text(cell(s, "lab2", "lab1"), intent.fast_for(s, "lab2", "lab1")),
                         ("UDP 165.0p*", "direct-pending"))
        tui.render(s, "lab2", [])  # draws without error

    def test_history_uses_the_pair_budget(self):
        def st(r):
            return history.digest(state(self.FAR, {"lab2": frame(me("lab2"), [node("lab1", rtt=r), node("lab4", rtt=r)])}))
        a, b = st(0.6), st(165.0)
        self.assertEqual(b["fast_rtt_pairs"], [{"a": "lab4", "b": "lab2", "ms": 250.0}])
        evs = {e["pair"]: e for e in history.changes(a, b) if e["type"] == "rtt"}
        self.assertEqual((evs["lab2>lab1"]["fast_rtt_ms"], evs["lab2>lab4"]["fast_rtt_ms"]), (10.0, 250.0))
        self.assertIn("(slow)", history.event_text(dict(evs["lab2>lab1"], t=0)))
        self.assertNotIn("(slow)", history.event_text(dict(evs["lab2>lab4"], t=0)))
        # 165 ⇒ 240: under max(250/2, 50 %) and no crossing of 250 for the far pair; a crossing of 10's move for lab1
        c = st(240.0)
        self.assertEqual(sorted(e["pair"] for e in history.changes(b, c) if e["type"] == "rtt"), [])
        self.assertEqual(history.pair_fast(c, "lab4>lab2"), 250.0)
        self.assertEqual(history.pair_fast({"fast_rtt_ms": 10.0}, "lab4>lab2"), 10.0)  # an older digest

    def test_remote_ping_rule_gets_the_pair_table(self):
        fam, errors = tfam.parse_family("x.family", self.FAR + "fast_rtt_ms lab1 lab3 40\n")
        self.assertEqual(errors, [])
        acc = tdiag.Access("x.family", "lab", "", [tdiag.Target(h.name, h.ssh) for h in fam.hosts], fam, fam.fast_rtt_ms)
        self.assertEqual((acc.fast_peers("lab2"), acc.fast_peers("lab4"), acc.fast_peers("lab1"), acc.fast_peers("lab9")),
                         ("lab4=250", "lab2=250", "lab3=40", ""))
        cmd, _ = tdiag.ssh_argv(acc, acc.targets[1], 0, 1)  # lab2
        self.assertIn("tdiag lab 0 1 10 lab4=250;", cmd[-1])
        plain = tdiag.Access("x", "lab", "", [tdiag.Target("lab2", "root@lab2")])
        self.assertEqual((plain.fast_peers("lab2"), plain.fast_for("lab2", "lab4"), plain.fast_rtt_pairs()), ("", 10.0, []))
        import shlex
        inner = shlex.split(tdiag.ssh_argv(plain, plain.targets[0], 0, 1)[0][-1])[2]  # /bin/sh -c '<inner>'
        self.assertIn("tdiag lab 0 1 10 '';", inner)  # an empty 5th argument: every peer uses FAST

    def test_remote_want_awk(self):  # the remote side's "who to ping" rule, run locally (no ssh), with each awk here
        import re
        import shutil
        import subprocess
        func = re.search(r"^want\(\) \{.*?^\}", tdiag.REMOTE, re.S | re.M).group(0)
        nodes = "\n".join([me("lab2"), node("lab1", rtt=165.0), node("lab4", rtt=165.0), node("lab3", rtt=None),
                           node("lab5", rtt=3.0)])
        awks = [a for a in ("awk", "mawk", "gawk") if shutil.which(a)] + (["busybox awk"] if shutil.which("busybox") else [])
        self.assertTrue(awks)
        for awk in awks:
            body = func.replace("awk -v", f"{awk} -v")
            for peers, want in (("lab4=250", ["lab1", "lab3"]), ("", ["lab1", "lab4", "lab3"]),
                                ("lab4=250,lab5=2", ["lab1", "lab3", "lab5"])):  # in dump order
                r = subprocess.run(["/bin/sh", "-c", body + '\nwant "$1"', "sh", nodes], capture_output=True,
                                   encoding="utf-8", errors="replace", timeout=30,
                                   env=dict(os.environ, FAST="10", FAST_PEERS=peers))
                self.assertEqual(r.returncode, 0, f"{awk}: {r.stderr}")
                self.assertEqual([line.split()[0] for line in r.stdout.splitlines()], want, f"{awk} {peers!r}")


class Scripts(unittest.TestCase):
    def test_each_script_imports_on_its_own(self):  # run as a script, tui.py imports intent before tdiag
        import subprocess
        diag = pathlib.Path(__file__).resolve().parent.parent / "diag"
        env = dict(os.environ, PYTHONUTF8="1")
        for script in ("tdiag.py", "tui.py", "web.py"):
            r = subprocess.run([sys.executable, "-I", str(diag / script), "--help"], capture_output=True,
                               encoding="utf-8", errors="replace", env=env, timeout=60)
            self.assertEqual(r.returncode, 0, f"{script}: {r.stderr[-500:]}")


if __name__ == "__main__":
    unittest.main()
