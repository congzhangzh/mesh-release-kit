"""Ping, the log and its export, retry, and "no permission to look", against fakes."""
from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_core import Sandbox  # noqa: E402
from mesh_node import core, networks, tools  # noqa: E402

LINUX = """\
PING 192.0.2.1 (192.0.2.1) 56(84) bytes of data.
64 bytes from 192.0.2.1: icmp_seq=1 ttl=64 time=160.4 ms
64 bytes from 192.0.2.1: icmp_seq=1 ttl=64 time=161.0 ms (DUP!)
64 bytes from 192.0.2.1: icmp_seq=2 ttl=64 time=0.030 ms

--- 192.0.2.1 ping statistics ---
2 packets transmitted, 2 received, 0% packet loss, time 1001ms
rtt min/avg/max/mdev = 0.030/80.200/160.400/0.000 ms
"""
WINDOWS_ZH = """\
正在 Ping 192.0.2.1 具有 32 字节的数据:
来自 192.0.2.1 的回复: 字节=32 时间=12ms TTL=64
来自 192.0.2.1 的回复: 字节=32 时间<1ms TTL=64

192.0.2.1 的 Ping 统计信息:
    数据包: 已发送 = 2，已接收 = 2，丢失 = 0 (0% 丢失)，
往返行程的估计时间(以毫秒为单位):
    最短 = 0ms，最长 = 12ms，平均 = 6ms
"""
MAC_LOST = """\
PING 192.0.2.1 (192.0.2.1): 56 data bytes
ping: sendto: No route to host
Request timeout for icmp_seq 0

--- 192.0.2.1 ping statistics ---
2 packets transmitted, 0 packets received, 100.0% packet loss
"""


def pem(kind: str, body: str) -> str:
    """A made-up key file. Put together here, so a secret scanner does not take this file for a real key."""
    return "\n".join(f"-----{word} {kind} PRIVATE " + "KEY-----" for word in ("BEGIN", "END")).replace("\n", f"\n{body}\n") + "\n"


SUITE = ("hub id 2 at 192.0.2.1 port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c status 08da nexthop hub "
         "via hub distance 1 pmtu 1371 (min 1371 max 1371) rx 1 1 tx 1 1 rtt {rtt} datasuite chacha20-poly1305 metasuite "
         "aes-256-gcm\n")


class ParseTest(unittest.TestCase):
    def test_linux_duplicates_and_summary_do_not_count(self) -> None:
        self.assertEqual(tools.parse_ping(LINUX), ([160.4, 0.03], False, ""))

    def test_windows_in_chinese(self) -> None:
        self.assertEqual(tools.parse_ping(WINDOWS_ZH), ([12.0, 1.0], True, ""))
        # as it arrives from a GBK console, read as UTF-8 with replacement
        garbled = WINDOWS_ZH.encode("gbk").decode("utf-8", errors="replace")
        self.assertEqual(tools.parse_ping(garbled), ([12.0, 1.0], True, ""))

    def test_the_tools_own_error(self) -> None:
        self.assertEqual(tools.parse_ping(MAC_LOST), ([], False, "sendto: No route to host"))

    def test_commands(self) -> None:
        self.assertEqual(tools.ping_command("Darwin", "2001:db8::1", 4)[0], "/sbin/ping6")
        win = tools.ping_command("Windows", "192.0.2.1", 4)
        self.assertTrue(win[0].endswith("ping.exe") and "System32" in win[0])
        self.assertEqual(win[1:], ["-4", "-n", "4", "-w", "2000", "192.0.2.1"])


@unittest.skipIf(sys.platform == "win32", "the fakes are POSIX scripts")
class ToolsTest(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.host("hub", "Subnet = 192.0.2.201/32\nsubnet 2001:db8:99::1/128#5\nSubnet = 0.0.0.0/0\nSubnet = bad/32\n")
        self.host("gone", "Subnet = 192.0.2.202\n")
        self.m = core.machine("mesh", "Linux")
        self.real_run = core._run

    def host(self, name: str, text: str) -> None:
        with open(os.path.join(self.conf, "hosts", name), "w", encoding="utf-8") as f:
            f.write(text)

    def put(self, name: str, text: str, where: str = "data") -> None:
        path = os.path.join(self.tmp.name, where, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def fake(self, **answers):
        """core._run with canned answers for: ping, retry, journalctl, dump (the reachable nodes)."""
        self.asked = []

        def run(cmd, timeout=20, env=None):
            self.asked.append(cmd)
            for word, answer in answers.items():
                if word in cmd or os.path.basename(cmd[0]).rstrip("6") == word:   # macOS: ping6
                    return answer() if callable(answer) else answer
            return self.real_run(cmd, timeout, env)
        return mock.patch.object(core, "_run", run)

    # P1
    def test_addresses(self) -> None:
        self.assertEqual(tools.mesh_addresses(self.m, "hub"), ["192.0.2.201", "2001:db8:99::1"])
        self.assertEqual(tools.mesh_addresses(self.m, "gone"), ["192.0.2.202"])

    def test_ping_one_and_all(self) -> None:
        with self.fake(ping=(0, LINUX)):
            rc, out = self.cli("ping", "hub", "--count", "2")
            self.assertEqual(rc, 0, out)
            self.assertIn("hub  192.0.2.201     2/2 answered  min 0.0  avg 80.2  max 160.4 ms", out)
            self.assertIn("2001:db8:99::1", out)
            rc, out = self.cli("ping", "--count", "2")
            self.assertEqual(rc, 1, "one peer is not reachable")
            self.assertIn("gone  not reachable: tinc has no path to it now", out)
            self.assertIn("far   no mesh address", out)

    def test_ping_says_why(self) -> None:
        with self.fake(ping=(1, "")):
            self.assertIn("its firewall drops ping", tools.ping(self.m, ["hub"])[0].reason)
        with self.fake(ping=(2, MAC_LOST)):
            self.assertEqual(tools.ping(self.m, ["hub"])[0].text, "v4 0/4 (sendto: No route to host)")

    def test_ping_unknown_peer_and_bad_count(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(self.cli("ping", "../x")[0], 2)
            self.assertRaises(SystemExit, self.cli, "ping", "--count", "0")
        self.assertIn("peers: far, gone, hub", err.getvalue())

    # P2
    def test_delay_and_cipher_as_tinc_prints_them(self) -> None:
        for rtt, shown in (("160.432", "160.4 ms"), ("1500.000", "1500.0 ms"), ("0.041", "0.0 ms")):
            self.put("nodes", SUITE.format(rtt=rtt))
            p = core.status(self.m).peers[0]
            self.assertEqual((p.delay, p.cipher, p.rtt_ms), (shown, "chacha20-poly1305", float(rtt)))
        rc, out = self.cli("status")
        self.assertRegex(out, r"hub +udp4 +0\.0 ms +chacha20-poly1305 ")

    # P3
    def test_log_and_export(self) -> None:
        key = "not-a-key-" * 4
        self.put("ed25519_key.priv", pem("ED25519", key), "etc/tinc/mesh")
        path = os.path.join(self.tmp.name, "var", "log", "tfam-mesh.log")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(b"Ready\nConnection refused: \xbe\xdc\xbe\xf8\nleak " + key.encode("ascii")
                    + b"\n" + pem("RSA", "AAAA").encode("ascii") + b"last \xe8\xb7\xaf\n")
        rc, out = self.cli("log", "-n", "1")
        self.assertEqual(rc, 0)
        self.assertTrue(out.endswith("last 路\n"), out)
        target = os.path.join(self.tmp.name, "export.txt")
        rc, out = self.cli("log", "--export", target)
        self.assertEqual(rc, 0, out)
        with open(target, encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.startswith("tinc mesh export\nwhen: "))
        self.assertIn("  hub  udp4  192.0.2.1 port 655  -  -", text)
        self.assertNotIn(key, text)
        self.assertNotIn("AAAA", text)
        self.assertIn("last 路", text)
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.cli("log", "--export", target)[0], 2, "never overwrites")
        self.assertIn("exists already", err.getvalue())

    def test_export_on_windows_has_a_byte_order_mark(self) -> None:
        target = os.path.join(self.tmp.name, "w.txt")
        m = core.Machine("Windows", "mesh", self.conf, self.m.tinc, [])
        tools.export(m, target, core.status(self.m))
        with open(target, "rb") as f:
            self.assertTrue(f.read().startswith(b"\xef\xbb\xbftinc mesh export"))

    def test_journal_without_permission(self) -> None:
        with self.fake(journalctl=(0, "")), mock.patch("os.geteuid", return_value=1000):
            with self.assertRaisesRegex(core.NoPermission, "sudo .* log$"):
                tools.log_tail(self.m)
        with self.fake(journalctl=(0, "Ready\n")):
            self.assertEqual(tools.log_tail(self.m), ("journalctl -u tfam-mesh", ["Ready"]))

    # P4
    def test_retry_never_restarts_and_names_a_lost_link(self) -> None:
        with mock.patch("time.sleep"), self.fake(retry=(0, "")):
            rc, out = self.cli("retry")
            self.assertEqual(rc, 0)
            self.assertIn("2 of 2 live connection(s) kept", out)
        self.assertEqual(self.restart_count(), 0)

        def dropped():
            self.put("conns", "hub at 192.0.2.1 port 655 options 700000c socket 12 status 100\n")
            return 0, ""
        with mock.patch("time.sleep"), self.fake(retry=dropped):
            rc, out = self.cli("retry")
            self.assertEqual(rc, 2)
            self.assertIn("0 of 2 live connection(s) kept; changed meanwhile: far, hub", out)

    # P5
    DENIED = (1, "Could not open pid file /var/run/tfam-mesh.pid: Permission denied\n")

    def test_no_permission_is_not_not_running(self) -> None:
        m = core.machine("mesh", "Darwin")
        with self.fake(dump=self.DENIED, launchctl=(0, "\tstate = running\n")):
            s = core.status(m)
            self.assertTrue(s.denied)
            self.assertEqual(networks.running_words(m, s), "running, but no permission to look inside")
            st = networks.state("mesh", "Darwin")
            self.assertEqual((st.state, st.on), ("no-permission", True))
            self.assertRegex(st.reason, r"^Start it with rights: sudo .* --net mesh nets$")
        with self.fake(dump=self.DENIED, launchctl=(113, "Could not find service")):
            self.assertIn("service is not running", networks.running_words(m, core.status(m)))
            self.assertNotEqual(networks.state("mesh", "Darwin").state, "no-permission")

    def test_status_ping_and_retry_without_permission(self) -> None:
        with self.fake(dump=self.DENIED, ping=(0, LINUX), **{"is-active": (0, "active\n")}):
            rc, out = self.cli("status")
            self.assertEqual(rc, 1)
            self.assertNotIn("NOT running", out)
            self.assertRegex(out, r"rights +Start it with rights: sudo ")
            self.assertRegex(self.cli("ping", "--count", "2")[1], r"gone +192\.0\.2\.202 +2/2", "ping needs no rights")
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.cli("retry")[0], 2)
            self.assertIn("no permission to look at tinc", err.getvalue())

    def test_the_hint_names_the_right_program(self) -> None:
        m = core.machine("mesh", "Darwin")
        with mock.patch.object(sys, "argv", ["/opt/my tools/mesh-node"]):
            self.assertTrue(core.rights_hint(m).endswith(" '/opt/my tools/mesh-node' --net mesh"))
            self.assertTrue(core.rights_hint(m, "log").endswith(" '/opt/my tools/mesh-node-cli' --net mesh log"))
        self.assertIn("Run as administrator", core.rights_hint(core.Machine("Windows", "mesh", "", [], []), "log"))

    def test_really_not_running(self) -> None:
        with self.fake(dump=(1, "Could not open pid file /run/tfam-mesh.pid: No such file or directory")):
            self.assertIn("NOT running", self.cli("status")[1])
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(self.cli("ping")[0], 2)
            self.assertIn("tinc is not running", err.getvalue())

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root may list every folder")
    def test_config_folder_closed_to_this_user(self) -> None:
        os.chmod(self.conf, 0)
        self.addCleanup(os.chmod, self.conf, 0o755)
        for net in (None, "mesh"):
            with self.assertRaisesRegex(core.NoPermission, "no permission to look in "):
                core.machine(net, "Linux")


if __name__ == "__main__":
    unittest.main()
