"""tdiag and the UDP pin (status bit 13 `udp_pinned`; `at <host> port <port>` is the pin): link info, findings,
TUI/history text. No lab needed.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests -p "test_*.py"
"""
from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "diag"))
import history  # noqa: E402
import tdiag  # noqa: E402
import tfam  # noqa: E402
import tui  # noqa: E402

FAMILY = ("net = lab\nfirst = lab1\nipv4 = 10.213.0.0/16\nipv6 = fd00:db8:1::/64\n"
          "lab1 1 tfam-lab-1 10.214.99.2 on\n"
          "lab2 2 tfam-lab-2 - auto\n"
          "lab4 4 tfam-lab-4 - auto\n")

REACH, VALIDKEY, SPTPS, CONFIRMED, PINNED = 0x10, 0x02, 0x40, 0x80, 0x2000


def node(name, host, port, status, via=None):
    return (f"{name} id 0 at {host} port {port} cipher 0 digest 0 maclength 0 compression 0 options 700000c "
            f"status {status:04x} nexthop {name} via {via or name} distance 1 pmtu 1451 (min 1451 max 1451) "
            f"rx 1 100 tx 1 100 rtt 0.300")


def view_state(pin_line, lab4_host, lab4_port, lab4_status):
    fam, errors = tfam.parse_family("x.family", FAMILY + pin_line)
    assert not errors, errors
    acc = tdiag.Access("x.family", "lab", "", [tdiag.Target("lab2", "tfam-lab-2")], fam)
    lines = ["### meta", "hostname=h", "time=1", "tinc=tinc version 1.1", "### nodes",
             node("lab2", "MYSELF", 655, 0x18).replace("nexthop lab2", "nexthop -"),
             node("lab1", "10.214.99.2", 655, REACH | VALIDKEY | SPTPS | CONFIRMED),
             node("lab4", lab4_host, lab4_port, lab4_status),
             "### edges", "### subnets", "### connections", "### end"]
    return tdiag.summarize(acc, {"lab2": tdiag.parse_frame("lab2", "\n".join(lines))})


def pin_findings(s):
    return sorted((f["id"], f["severity"]) for f in s["findings"] if f["id"].startswith("udp-"))


UP = REACH | VALIDKEY | SPTPS | CONFIRMED


class UdpPinDiag(unittest.TestCase):
    def test_bit_13(self):
        self.assertEqual(tdiag.STATUS_BITS[13], "udp_pinned")
        self.assertIn("udp_pinned", tdiag.decode_bits(0x2000, tdiag.STATUS_BITS))

    def test_pinned_and_answering(self):
        s = view_state("udp_pin lab2 lab4 10.214.98.3:655\n", "10.214.98.3", 655, UP | PINNED)
        info = s["mesh"]["matrix"]["lab2"]["lab4"]
        self.assertEqual((info["kind"], info["pin"], info["pin_up"]), ("direct-udp", "10.214.98.3 port 655", True))
        self.assertEqual(pin_findings(s), [])
        self.assertEqual(tui.kind_text(info), ("UDP·pin 0.3", "direct-udp"))  # P1: data path + rtt
        self.assertEqual(history.link_text(info), "direct-udp+pin 10.214.98.3 port 655 data=UDP·pin")

    def test_pin_down_replaces_udp_unconfirmed(self):
        s = view_state("udp_pin lab2 lab4 10.214.98.3:655\n", "10.214.98.3", 655, (UP & ~CONFIRMED) | PINNED)
        info = s["mesh"]["matrix"]["lab2"]["lab4"]
        self.assertFalse(info["pin_up"])
        self.assertEqual(pin_findings(s), [("udp-pin-down", "warn")])  # not also udp-unconfirmed
        self.assertEqual(tui.kind_text(info), ("TCP pin✗ 0.3", "direct-pending"))  # P1: the data rides TCP
        self.assertTrue(history.link_text(info).endswith(" down data=TCP"))

    def test_pin_missing_old_tincd(self):
        s = view_state("udp_pin lab2 lab4 10.214.98.3\n", "10.214.99.5", 655, UP)
        self.assertEqual(pin_findings(s), [("udp-pin-missing", "warn")])
        f = next(f for f in s["findings"] if f["id"] == "udp-pin-missing")
        self.assertIn("sends to 10.214.99.5 port 655", f["message"])

    def test_pin_mismatch_host(self):
        s = view_state("udp_pin lab2 lab4 10.214.98.3\n", "10.214.98.9", 655, UP | PINNED)
        self.assertEqual(pin_findings(s), [("udp-pin-mismatch", "error")])

    def test_pin_mismatch_port_only_when_the_family_fixes_it(self):
        s = view_state("udp_pin lab2 lab4 10.214.98.3:655\n", "10.214.98.3", 7655, UP | PINNED)
        self.assertEqual(pin_findings(s), [("udp-pin-mismatch", "error")])
        # host-only pin (the default): the port follows what tinc learns, so another port is fine
        s = view_state("udp_pin lab2 lab4 10.214.98.3\n", "10.214.98.3", 7655, UP | PINNED)
        self.assertEqual(pin_findings(s), [])

    def test_pinned_without_a_family_pin(self):
        s = view_state("", "10.214.98.3", 655, UP | PINNED)
        self.assertEqual(pin_findings(s), [("udp-pin-mismatch", "error")])

    def test_star_pin_applies_to_lab2(self):
        s = view_state("udp_pin * lab4 10.214.98.3\n", "10.214.99.5", 655, UP)
        self.assertEqual(pin_findings(s), [("udp-pin-missing", "warn")])

    def test_no_pin_anywhere_is_quiet(self):
        s = view_state("", "10.214.99.5", 655, UP)
        self.assertEqual(pin_findings(s), [])
        self.assertNotIn("pin", s["mesh"]["matrix"]["lab2"]["lab4"])

    def test_unreachable_pinned_node_is_left_to_unreachable(self):
        s = view_state("udp_pin lab2 lab4 10.214.98.3\n", "10.214.98.3", 655, PINNED)
        self.assertEqual(pin_findings(s), [])
        self.assertIn("unreachable", [f["id"] for f in s["findings"]])


if __name__ == "__main__":
    unittest.main()
