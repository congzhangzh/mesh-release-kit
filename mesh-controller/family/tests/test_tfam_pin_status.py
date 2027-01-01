"""tfam status against mesh-tinc: the wanted pin vs what `dump nodes` reports on <from>.

mesh-tinc adds no dump field: a pinned node has status bit 13 (0x2000), and its `at <host> port <port>`
is the pin; bit 7 (0x80) is udp_confirmed.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import tfam  # noqa: E402

TEXT = """
net = lab
first = lab1
ipv4 = 10.213.0.0/16
lab1 1 h1 10.214.99.2 on
lab2 2 h2 - auto
lab4 4 h4 10.214.99.5 auto
"""


def node(name: str, host: str, port: str, status: int) -> str:
    return (f"{name} id 0123456789ab at {host} port {port} cipher 0 digest 0 maclength 0 compression 0 "
            f"options 700000c status {status:04x} nexthop {name} via {name} distance 1 pmtu 1451 "
            f"(min 1451 max 1451) rx 1 2 tx 3 4 rtt 0.5 datasuite aes-256-gcm metasuite aes-256-gcm")


SELF = "lab2 id 89abcdef0123 at MYSELF port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 0018 nexthop - via lab2 distance 0 pmtu 1518 (min 0 max 1518) rx 0 0 tx 0 0"
REACH = 0x10 | 0x02 | 0x40


def report(pin_line: str, lines):
    fam, errors = tfam.parse_family("t", TEXT + pin_line)
    assert not errors, errors
    return tfam.pin_report(fam, "lab2", [SELF] + lines)


class PinReport(unittest.TestCase):
    def test_pinned_and_confirmed(self) -> None:
        r = report("udp_pin lab2 lab4 10.214.98.3:655\n",
                   [node("lab4", "10.214.98.3", "655", REACH | tfam.UDP_PINNED | tfam.UDP_CONFIRMED)])
        self.assertEqual(r, [(True, "✓ UDP pin to lab4 at 10.214.98.3 port 655: pinned, UDP confirmed")])

    def test_host_only_takes_any_port(self) -> None:
        r = report("udp_pin lab2 lab4 10.214.98.3\n",
                   [node("lab4", "10.214.98.3", "40123", REACH | tfam.UDP_PINNED | tfam.UDP_CONFIRMED)])
        self.assertTrue(r[0][0], r)

    def test_wanted_but_not_pinned(self) -> None:
        r = report("udp_pin lab2 lab4 10.214.98.3\n", [node("lab4", "10.214.99.5", "655", REACH | tfam.UDP_CONFIRMED)])
        self.assertFalse(r[0][0])
        self.assertIn("not pinned (status 00d2", r[0][1])
        self.assertIn("tinc sends to 10.214.99.5 port 655", r[0][1])

    def test_pinned_but_not_answering(self) -> None:
        r = report("udp_pin lab2 lab4 10.214.98.3:655\n", [node("lab4", "10.214.98.3", "655", REACH | tfam.UDP_PINNED)])
        self.assertFalse(r[0][0])
        self.assertIn("pinned but not answering (UDP not confirmed; traffic runs over TCP)", r[0][1])

    def test_mismatch_host_or_port(self) -> None:
        bits = REACH | tfam.UDP_PINNED | tfam.UDP_CONFIRMED
        r = report("udp_pin lab2 lab4 10.214.98.3:655\n", [node("lab4", "10.214.98.9", "655", bits)])
        self.assertIn("pinned at 10.214.98.9 port 655, the family wants 10.214.98.3:655", r[0][1])
        r = report("udp_pin lab2 lab4 10.214.98.3:655\n", [node("lab4", "10.214.98.3", "656", bits)])
        self.assertFalse(r[0][0])

    def test_ipv6_and_names(self) -> None:
        bits = REACH | tfam.UDP_PINNED | tfam.UDP_CONFIRMED
        r = report("udp_pin lab2 lab4 [fd00::0007]:655\n", [node("lab4", "fd00::7", "655", bits)])
        self.assertTrue(r[0][0], r)
        r = report("udp_pin lab2 lab4 gw.example.net\n", [node("lab4", "198.51.100.7", "655", bits)])
        self.assertTrue(r[0][0])
        self.assertIn("the family names gw.example.net; not compared", r[0][1])

    def test_unreachable_and_other_viewers(self) -> None:
        r = report("udp_pin lab2 lab4 10.214.98.3\n", [])
        self.assertIn("lab4 is not reachable from here", r[0][1])
        fam, _ = tfam.parse_family("t", TEXT + "udp_pin lab2 lab4 10.214.98.3\n")
        self.assertEqual(tfam.pin_report(fam, "lab1", [node("lab4", "10.214.99.5", "655", REACH)]), [])

    def test_status_uses_it(self) -> None:
        fam, _ = tfam.parse_family("t", TEXT + "udp_pin lab2 lab4 10.214.98.3:655\n")
        dump = "\n".join("node:" + l for l in [SELF, node("lab1", "10.214.99.2", "655", REACH | tfam.UDP_CONFIRMED),
                                                node("lab4", "10.214.98.3", "655", REACH | tfam.UDP_PINNED)])
        lines = []

        def fake_remote(fam_, host, action, data=b"", extra="", restart=False, plat="Linux"):
            if action == "status":
                return tfam.Result(0, "running=1\n" + dump + "\n", "")
            return tfam.Result(0, "".join(f"ping:{ip}=ok\n" for ip in extra.split()), "")
        with mock.patch.object(tfam, "detect_os", return_value=tfam.OSInfo(True, "Linux", "x86_64", "t")), \
             mock.patch.object(tfam, "remote", side_effect=fake_remote):
            good = tfam.status(fam, ["lab2"], lines.append)
        self.assertFalse(good, "a pin that does not answer fails the status")
        self.assertIn("[lab2]   ✗ UDP pin to lab4 at 10.214.98.3 port 655: pinned but not answering "
                      "(UDP not confirmed; traffic runs over TCP)", lines)


if __name__ == "__main__":
    unittest.main()
