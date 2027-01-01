"""Parser tests for diag/tdiag.py: old tincd lines, mesh-tinc's new fields, unknown future fields.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests -p "test_*.py"
"""
from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "diag"))
import tdiag  # noqa: E402
import tui  # noqa: E402

OLD_NODE = ("bar id 0123456789ab at 192.0.2.2 port 655 cipher 0 digest 0 maclength 0 compression 0 "
            "options 700000c status 0852 nexthop bar via bar distance 1 pmtu 1451 (min 1451 max 1451) "
            "rx 10 1200 tx 12 1500 rtt 0.412")
OLD_SELF = ("foo id 89abcdef0123 at MYSELF port 655 cipher 0 digest 0 maclength 0 compression 0 "
            "options 700000c status 0018 nexthop - via foo distance 0 pmtu 1518 (min 0 max 1518) "
            "rx 0 0 tx 0 0")
OLD_CONN = "bar at 192.0.2.2 port 655 options 700000c socket 5 status 10"
CTRL = "<control> at localhost port unix options 0 socket 7 status 200"


def frame(nodes, conns):
    return "\n".join(["### meta", "hostname=h", "time=1", "tinc=tinc version 1.1",
                      "### nodes", *nodes, "### edges", "### subnets", "### connections", *conns, "### end"])


class ParseTests(unittest.TestCase):
    def test_old_daemon(self):
        v = tdiag.parse_frame("x", frame([OLD_NODE, OLD_SELF], [CTRL, OLD_CONN]))
        self.assertTrue(v["ok"], v["error"])
        self.assertEqual(v["self"], "foo")
        self.assertEqual(v["nodes"]["bar"]["rtt_ms"], 0.412)
        self.assertIsNone(v["nodes"]["bar"]["datasuite"])
        self.assertIsNone(v["nodes"]["bar"]["metasuite"])
        self.assertEqual(len(v["connections"]), 1)
        self.assertIsNone(v["connections"][0]["proxy"])
        self.assertEqual(v["unparsed"], [])

    def test_new_fields(self):
        v = tdiag.parse_frame("x", frame(
            [OLD_NODE + " datasuite aes-256-gcm metasuite chacha20-poly1305", OLD_SELF + " datasuite - metasuite -"],
            [CTRL + " proxy -", OLD_CONN + " proxy http"]))
        self.assertTrue(v["ok"], v["error"])
        bar, foo = v["nodes"]["bar"], v["nodes"]["foo"]
        self.assertEqual((bar["datasuite"], bar["metasuite"]), ("aes-256-gcm", "chacha20-poly1305"))
        self.assertEqual(bar["rtt_ms"], 0.412)
        self.assertEqual((foo["datasuite"], foo["metasuite"], foo["rtt_ms"]), ("-", "-", None))
        self.assertEqual([c["proxy"] for c in v["connections"]], ["http"])
        self.assertEqual(v["unparsed"], [])

    def test_the_rtt_says_which_path_it_is_of(self):
        suites = " datasuite aes-256-gcm metasuite aes-256-gcm"
        for using, src in (("udp4", "udp"), ("tcp4", "tcp"), ("tcp6", "tcp"), ("proxy", "tcp")):
            s, _ = self._state([OLD_NODE + suites + f" path udp6,udp4,tcp6,tcp4 using {using}", OLD_SELF + suites + " path - using none"], [OLD_CONN])
            self.assertEqual(s["views"]["foo"]["unparsed"], [])
            self.assertEqual(s["views"]["foo"]["nodes"]["bar"]["using"], using)
            cell = s["mesh"]["matrix"]["foo"]["bar"]
            self.assertEqual((cell["rtt_ms"], cell["rtt_src"]), (0.412, src))

    def test_the_rtt_of_a_tcponly_node_is_not_udps(self):
        # tinc prints no "path" for it (seen in the lab, 2026-12-22)
        node = ("bar id 1a0ff3048983 at 192.0.2.1 port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000b status 0078 "
                "nexthop bar via foo distance 1 pmtu 1518 (min 0 max 1518) rx 4 248 tx 17 1054 rtt 0.533 datasuite - metasuite aes-256-gcm")
        s, _ = self._state([node, OLD_SELF + " datasuite - metasuite -"], [OLD_CONN])
        cell = s["mesh"]["matrix"]["foo"]["bar"]
        self.assertEqual((cell["data"], cell["rtt_ms"], cell["rtt_src"]), ("TCP", 0.533, "tcp"))

    def test_unknown_future_fields_still_parse(self):
        v = tdiag.parse_frame("x", frame(
            [OLD_NODE + " datasuite aes-256-gcm metasuite aes-256-gcm newfield 7", OLD_SELF + " other x"],
            [OLD_CONN + " proxy http more 1"]))
        self.assertTrue(v["ok"], v["error"])
        self.assertEqual(v["nodes"]["bar"]["datasuite"], "aes-256-gcm")
        self.assertIsNone(v["nodes"]["foo"]["datasuite"])
        self.assertEqual(v["connections"][0]["proxy"], "http")
        self.assertEqual(len(v["unparsed"]), 3)  # kept as evidence, nothing lost

    def _state(self, nodes, conns):
        acc = tdiag.Access("x", "lab", "", [tdiag.Target("foo", "root@foo")])
        return tdiag.summarize(acc, {"foo": tdiag.parse_frame("foo", frame(nodes, conns))}), acc

    def test_display_new_fields(self):
        s, acc = self._state([OLD_NODE + " datasuite aes-256-gcm metasuite aes-256-gcm", OLD_SELF + " datasuite - metasuite -"],
                             [OLD_CONN + " proxy -"])
        v = s["views"]["foo"]
        self.assertEqual(tui.suite_text(v["nodes"]["bar"]), "gcm")
        text = tui.plain(tui.render(s, "foo"))
        self.assertIn("suite", text)
        self.assertRegex(text, r"bar .* gcm")

    def test_display_old_daemon(self):
        s, acc = self._state([OLD_NODE, OLD_SELF], [OLD_CONN])
        v = s["views"]["foo"]
        self.assertEqual(tui.suite_text(v["nodes"]["bar"]), "?")
        mixed = dict(v["nodes"]["bar"], datasuite="chacha20-poly1305", metasuite="aes-256-gcm")
        self.assertEqual(tui.suite_text(mixed), "chacha/gcm")

    def test_ssh_never_reads_the_terminal(self):
        # in the live TUI, ssh inherited the tty as stdin and stole the keys (←/→, q)
        acc = tdiag.Access("x", "lab", "", [tdiag.Target("foo", "root@foo")])
        cmd, _ = tdiag.ssh_argv(acc, acc.targets[0], 0)
        self.assertIn("-n", cmd)
        seen = []

        class Stop(Exception):
            pass

        def fake(*args, **kw):
            seen.append(kw.get("stdin"))
            raise Stop

        import subprocess
        old_run, old_popen = tdiag.subprocess.run, tdiag.subprocess.Popen
        tdiag.subprocess.run, tdiag.subprocess.Popen = fake, fake
        try:
            with self.assertRaises(Stop):
                tdiag.collect_once(acc, acc.targets[0])
            live = tdiag.Live(acc, 1, lambda s: None)
            with self.assertRaises(Stop):
                live._run(acc.targets[0])
        finally:
            tdiag.subprocess.run, tdiag.subprocess.Popen = old_run, old_popen
        self.assertEqual(seen, [subprocess.DEVNULL, subprocess.DEVNULL])

    def _family_state(self, lab2_suites):
        import tfam
        text = ("net = lab\nfirst = lab1\nipv4 = 10.213.0.0/16\nipv6 = fd00:db8:1::/64\ncipher = aes-256-gcm\n"
                "lab1 1 tfam-lab-1 192.0.2.1 on\nlab2 2 tfam-lab-2 - auto\n")
        fam, errors = tfam.parse_family("x.family", text)
        self.assertEqual(errors, [])
        acc = tdiag.Access("x.family", "lab", "", [tdiag.Target("lab1", "tfam-lab-1")], fam)
        me = OLD_SELF.replace("foo", "lab1")
        peer = OLD_NODE.replace("bar", "lab2") + lab2_suites
        return tdiag.summarize(acc, {"lab1": tdiag.parse_frame("lab1", frame([me, peer], []))})

    def test_suite_mismatch(self):
        f = [x for x in self._family_state(" datasuite chacha20-poly1305 metasuite aes-256-gcm")["findings"]
             if x["id"] == "suite-mismatch"]
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]["severity"], f[0]["hosts"]), ("warn", ["lab1", "lab2"]))
        self.assertIn("data chacha20-poly1305", f[0]["message"])
        f = [x for x in self._family_state(" datasuite aes-256-gcm metasuite chacha20-poly1305")["findings"]
             if x["id"] == "suite-mismatch"]
        self.assertEqual([x["severity"] for x in f], ["info"])  # only the meta connection differs

    def test_suite_ok_or_unknown_no_finding(self):
        for tail in (" datasuite aes-256-gcm metasuite aes-256-gcm", " datasuite - metasuite -", ""):
            ids = [x["id"] for x in self._family_state(tail)["findings"]]
            self.assertNotIn("suite-mismatch", ids, tail or "old tincd")

    def test_schema(self):
        self.assertGreaterEqual(tdiag.SCHEMA, 2)


if __name__ == "__main__":
    unittest.main()
