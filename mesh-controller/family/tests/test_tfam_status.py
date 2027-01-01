"""tfam status: a VPN ping counts only from a running node and only through tinc's interface.

Acceptance G6: on a Windows host with no tinc, another program's tunnel answered every ping, and status said
"ping over the VPN: 2 ok".

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

FAMILY = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

TEXT = """
net = fam
first = a
ipv4 = 10.213.0.0/16
ipv6 = fd00:db8:1::/64
a 21 host-a 192.0.2.1 auto
b 22 host-b - auto
"""


class Status(unittest.TestCase):
    def run_status(self, os_name: str, status_out: str, ping_out: str = ""):
        fam, errors = tfam.parse_family("t.family", TEXT)
        self.assertEqual(errors, [])
        calls, lines = [], []

        def fake_remote(fam_, host, action, data=b"", extra="", restart=False, plat="Linux"):
            calls.append((host.name, action, extra))
            return tfam.Result(0, status_out if action == "status" else ping_out, "")
        with mock.patch.object(tfam, "detect_os", return_value=tfam.OSInfo(True, os_name, "x86_64", "t")), \
             mock.patch.object(tfam, "remote", side_effect=fake_remote):
            good = tfam.status(fam, ["b"], lines.append)
        return good, calls, lines

    def test_not_running_never_pings(self) -> None:
        good, calls, lines = self.run_status("Windows", "running=0\n")
        self.assertFalse(good)
        self.assertEqual([c[1] for c in calls], ["status"], "no ping without a running tincd")
        self.assertTrue(any("not tried (tincd not running)" in l for l in lines), lines)
        self.assertFalse(any(" ok" in l and "ping over the VPN" in l for l in lines), lines)

    def test_off_vpn_reply_is_a_failure(self) -> None:
        ping = "ping:10.213.0.21=ok\nping:fd00:db8:1::15=offvpn\n"
        good, _, lines = self.run_status("Linux", "running=1\nnode:a\nnode:b\n", ping)
        self.assertFalse(good)
        self.assertTrue(any("1 ok" in l and "NOT ROUTED through tf-fam: fd00:db8:1::15" in l for l in lines), lines)

    def test_all_through_vpn(self) -> None:
        ping = "ping:10.213.0.21=ok\nping:fd00:db8:1::15=ok\n"
        good, calls, lines = self.run_status("Linux", "running=1\nnode:a\nnode:b\n", ping)
        self.assertTrue(good, lines)
        self.assertEqual(calls[-1], ("b", "ping", "10.213.0.21 fd00:db8:1::15"))

    def test_macos_gets_its_own_addresses(self) -> None:
        _, calls, _ = self.run_status("Darwin", "running=1\n", "ping:10.213.0.21=ok\nping:fd00:db8:1::15=ok\n")
        self.assertEqual(calls[-1][2], "self=10.213.0.22,fd00:db8:1::16 10.213.0.21 fd00:db8:1::15")


class LinuxScript(unittest.TestCase):
    """The Linux remote script's ping, run here as an unprivileged user (no tincd running)."""

    def test_no_daemon_no_ping(self) -> None:
        proc = subprocess.run(["sh", "-c", tfam.REMOTE, "tfam", "ping", "zz", "x", "tf-zz", "192.0.2.77"],
                              capture_output=True, timeout=30, env=dict(os.environ))
        out = proc.stdout.decode("utf-8", errors="replace")
        self.assertIn("ping:skipped=not running", out)
        self.assertNotIn("192.0.2.77", out)


class DarwinScript(unittest.TestCase):
    def test_no_daemon_no_ping(self) -> None:
        proc = subprocess.run(["sh", str(FAMILY / "remote" / "darwin.sh"), "ping", "zz", "x", "tf-zz",
                               "self=10.213.0.22 192.0.2.77"], capture_output=True, timeout=30,
                              env=dict(os.environ, TFAM_SANDBOX=str(FAMILY / "tests" / "no-such-dir")))
        out = proc.stdout.decode("utf-8", errors="replace")
        self.assertIn("ping:skipped=not running", out)
        self.assertNotIn("192.0.2.77", out)


class NextSteps(unittest.TestCase):
    def test_plan_line(self) -> None:
        with mock.patch("os.getcwd", return_value="/home/me"):
            self.assertEqual(tfam.next_steps("plan", "/home/me/my.family", False),
                             ["dry run only; apply with: mesh-controller deploy my.family"])
            self.assertEqual(tfam.next_steps("plan", "/srv/a b/my.family", True),
                             ["dry run only; apply with: mesh-controller deploy '/srv/a b/my.family'"])

    def test_watch_block_only_when_good(self) -> None:
        with mock.patch("os.getcwd", return_value="/home/me"):
            self.assertEqual(tfam.next_steps("deploy", "/home/me/my.family", False), [])
            block = tfam.next_steps("status", "/home/me/my.family", True)
        self.assertEqual(block[0], "next: watch it")
        self.assertEqual([line.split("  ")[1] for line in block[1:]],
                         [f"mesh-controller {c} my.family" for c in ("snapshot", "tui", "web", "buildinfo")])


if __name__ == "__main__":
    unittest.main()
