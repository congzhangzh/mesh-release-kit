"""udp_pin pair lines: parse, check, per-viewer render, plan line, no change without pins.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

golden/render-nopin.json holds the sha256 of every file tfam renders for tests/lab.family and a mixed
Linux/macOS/Windows family (made 2026-12-13; its made_from says from what): a family without pins must
render exactly these bytes. A change to the rendered files updates the golden in the same commit.
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

FAMILY = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

GOLDEN = json.loads((FAMILY / "tests" / "golden" / "render-nopin.json").read_text(encoding="utf-8"))

BASE = """
net = lab
first = lab1
ipv4 = 10.213.0.0/16
ipv6 = fd00:db8:1::/64
lab1 1 h1 10.214.99.2 on
lab2 2 h2 - auto
lab3 3 h3 - off
lab4 4 h4 10.214.99.5 auto
lab5 5 h5 - off
"""


def parse(extra: str):
    return tfam.parse_family("t.family", BASE + extra)


def keys(fam):
    return {h.name: f"Ed25519PublicKey = KEY{h.name}" for h in fam.hosts}


class NoPinsUnchanged(unittest.TestCase):
    def check(self, label: str, text: str, oses) -> None:
        fam, errors = tfam.parse_family(label, text)
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam), oses)
        got = {h: {f: tfam.sha256(c) for f, c in sorted(fs.items())} for h, fs in sorted(files.items())}
        self.assertEqual(got, GOLDEN["families"][label], f"{label}: rendering without pins changed")

    def test_lab_family(self) -> None:
        self.check("lab", (FAMILY / "tests" / "lab.family").read_text(encoding="utf-8"), None)

    def test_mixed_platforms(self) -> None:
        self.check("mixed", GOLDEN["mixed_text"], {"mac": "Darwin", "win": "Windows", "lnx": "Linux"})


class Parse(unittest.TestCase):
    def test_forms(self) -> None:
        # lab1 is the center: a pin from it may use --one-way or the default --both-ways.
        fam, errors = parse("udp_pin lab2 lab4 10.214.98.3:655\nudp_pin lab1 lab4 10.214.98.3 --one-way\n"
                            "udp_pin * lab1 [fd00::7]:700\nudp_pin lab4 lab2 gw.example.net\n")
        self.assertEqual(errors, [])
        lines = [p.tinc_line() for p in fam.pins]
        self.assertEqual(lines, ["UDPAddress = 10.214.98.3 655", "UDPAddress = 10.214.98.3",
                                 "UDPAddress = fd00::7 700", "UDPAddress = gw.example.net"])
        self.assertEqual(fam.pins[2].address(), "[fd00::7]:700")

    def refused(self, extra: str, *needles: str) -> None:
        _, errors = parse(extra)
        text = "\n".join(errors)
        for needle in needles:
            self.assertIn(needle, text, errors)

    def test_unknown_names(self) -> None:
        self.refused("udp_pin labX lab4 10.0.0.1\n", "no host named 'labX' (from)")
        self.refused("udp_pin lab2 labY 10.0.0.1\n", "no host named 'labY' (to)")
        self.refused("udp_pin * labY 10.0.0.1\n", "no host named 'labY' (to)")

    def test_from_equals_to(self) -> None:
        self.refused("udp_pin lab2 lab2 10.0.0.1\n", "from and to are the same host")

    def test_bad_addresses(self) -> None:
        self.refused("udp_pin lab2 lab4 10.0.0.1:0\n", "port 0 is not 1-65535")
        self.refused("udp_pin lab2 lab4 10.0.0.1:70000\n", "port 70000 is not 1-65535")
        self.refused("udp_pin lab2 lab4 bad_host!\n", "neither an IP address nor a DNS name")
        self.refused("udp_pin lab2 lab4 10.0.0.1:x\n", "udp_pin address")
        self.refused("udp_pin lab2 lab4 fd00::zz\n", "udp_pin address")

    def test_duplicates(self) -> None:
        self.refused("udp_pin lab2 lab4 10.0.0.1\nudp_pin lab2 lab4 10.0.0.2:655\n",
                     "this pair is already pinned on line")
        self.refused("udp_pin * lab4 10.0.0.1\nudp_pin * lab4 10.0.0.2\n", "already pinned")

    def test_dead_pins(self) -> None:
        self.refused("udp_pin lab2 lab5 10.0.0.1\n", "lab5 sends no UDP (it has udp off")
        self.refused("udp_pin lab2 lab3 10.0.0.1\n", "lab3 sends no UDP (it has udp off")
        self.refused("udp_pin lab5 lab4 10.0.0.1\n", "lab5 sends no UDP")

    def test_pin_on_a_members_address(self) -> None:
        # lab1 is at 10.214.99.2 port 655 (the family port); lab4 at 10.214.99.5.
        self.refused("udp_pin lab2 lab4 10.214.99.2:655\n", "10.214.99.2:655 is lab1's own address")
        self.refused("udp_pin lab2 lab4 10.214.99.2\n", "host-only pin 10.214.99.2 is lab1's address",
                     "give the pin a port")
        fam, errors = parse("udp_pin lab2 lab4 10.214.99.2:7000\n")
        self.assertEqual(errors, [], "another port on that host is fine")
        self.assertEqual(fam.warnings, [])
        fam, errors = parse("udp_pin lab2 lab4 10.214.99.5:655\n")
        self.assertEqual(errors, [], "lab4's own address: allowed")

    def test_host_only_pin_warns_when_ports_differ(self) -> None:
        text = BASE.replace("lab1 1 h1 10.214.99.2 on", "lab1 1 h1 10.214.99.2:7000 on")
        fam, errors = tfam.parse_family("t", text + "udp_pin lab2 lab4 10.214.99.2\n")
        self.assertEqual(errors, [])
        self.assertEqual(len(fam.warnings), 1)
        self.assertIn("if lab4's port becomes 7000 they collide", fam.warnings[0])

    def test_columns_and_reserved_name(self) -> None:
        self.refused("udp_pin lab2 lab4\n", "want 'udp_pin <from|*> <to> <address>[:<port>] "
                                           "[--both-ways|--one-way] [--only]', got 3 columns")
        # 6 columns are a pin with flags now (knobs): this one fails on its address.
        self.refused("udp_pin 9 h9 -\n", "udp_pin address '-'")
        self.refused("udp_pin 9 h9 - on\n", "udp_pin address '-'")
        _, errors = tfam.parse_family("t", BASE.replace("lab5 5 h5", "udp_pin 5 h5"))
        self.assertTrue(errors)


class Render(unittest.TestCase):
    def test_only_the_viewer_gets_the_line(self) -> None:
        # --one-way: the pin alone (the default --both-ways also writes UDPPull = no on lab4: test_tfam_knobs.py).
        fam, errors = parse("udp_pin lab2 lab4 10.214.98.3:655 --one-way\n")
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam))
        plain = tfam.render(parse("")[0], keys(fam))
        lab4_on_lab2 = files["lab2"]["hosts/lab4"].decode("utf-8")
        self.assertIn("\nUDPAddress = 10.214.98.3 655\nEd25519PublicKey = KEYlab4\n", lab4_on_lab2)
        for viewer in ("lab1", "lab3", "lab4", "lab5"):
            self.assertEqual(files[viewer], plain[viewer], f"{viewer} must not change")
        for name, content in files["lab2"].items():
            if name != "hosts/lab4":
                self.assertEqual(content, plain["lab2"][name], name)

    def test_star_and_pair_precedence(self) -> None:
        fam, errors = parse("udp_pin * lab4 198.51.100.7\nudp_pin lab2 lab4 10.214.98.3:655\n")
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam))
        self.assertIn("UDPAddress = 10.214.98.3 655", files["lab2"]["hosts/lab4"].decode("utf-8"))
        self.assertIn("UDPAddress = 198.51.100.7\n", files["lab1"]["hosts/lab4"].decode("utf-8"))
        self.assertNotIn(b"UDPAddress", files["lab4"]["hosts/lab4"], "not on the pinned node itself")
        self.assertNotIn(b"UDPAddress", files["lab5"]["hosts/lab4"], "not on a node that sends no UDP")
        self.assertNotIn(b"UDPAddress", files["lab3"]["hosts/lab4"], "lab3 is TCPOnly (udp off)")

    def test_macos_and_windows_get_the_same_line(self) -> None:
        fam, _ = parse("udp_pin * lab4 10.214.98.3\n")
        files = tfam.render(fam, keys(fam), {"lab1": "Darwin", "lab2": "Windows"})
        self.assertEqual(files["lab1"]["hosts/lab4"].replace(b"on lab1,", b"on X,"),
                         files["lab2"]["hosts/lab4"].replace(b"on lab2,", b"on X,"))
        self.assertIn(b"UDPAddress = 10.214.98.3\n", files["lab1"]["hosts/lab4"])

    def test_no_key_for_dst_yet(self) -> None:
        fam, _ = parse("udp_pin lab2 lab4 10.214.98.3\n")
        k = keys(fam)
        del k["lab4"]
        self.assertNotIn("hosts/lab4", tfam.render(fam, k)["lab2"])


class Plan(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(tfam, "STATE_ROOT", self.tmp.name), mock.patch.object(tfam, "SANDBOX", "")):
            p.start()
            self.addCleanup(p.stop)

    def run_plan(self, fam, probe_files):
        lines = []
        binary = b"tincd"

        def fake_remote(fam_, host, action, *a, **k):
            if action != "probe":
                raise AssertionError(f"{action} must not run in a plan")
            kv = ["os=Linux", "arch=x86_64", "systemd=1", f"bin={tfam.sha256(binary)}:{tfam.sha256(binary)}",
                  f"key=Ed25519PublicKey = KEY{host.name}", "running=1"]
            kv += [f"file:{f}={d}" for f, d in probe_files.get(host.name, {}).items()]
            return tfam.Result(0, "\n".join(kv) + "\n", "")
        with mock.patch.object(tfam, "detect_os", return_value=tfam.OSInfo(True, "Linux", "x86_64", "t")), \
             mock.patch.object(tfam, "remote", side_effect=fake_remote), \
             mock.patch.object(tfam, "dist_dir", return_value=self.tmp.name), \
             mock.patch("builtins.open", mock.mock_open(read_data=binary)):
            good = tfam.plan(fam, None, lines.append)
        return good, lines

    def test_plan_shows_the_pin_and_a_second_run_is_clean(self) -> None:
        fam, errors = parse("udp_pin lab2 lab4 10.214.98.3:655\n")
        self.assertEqual(errors, [])
        _, lines = self.run_plan(fam, {})
        self.assertIn("[lab2] ◆ UDP to lab4 pinned at 10.214.98.3:655 (host and port fixed; from udp_pin line 11)",
                      lines)
        # The default --both-ways adds one knob on lab4, on its own line too (knobs).
        self.assertEqual([l for l in lines if "◆" in l and not l.startswith("[lab2]")],
                         ["[lab4] ◆ lab2: udp pull off (UDPPull = no; from udp_pin line 11 --both-ways)"])
        # Every host already has exactly what render wants: the plan changes nothing.
        rendered = tfam.render(fam, keys(fam))
        have = {h: {f: tfam.sha256(c) for f, c in fs.items()} for h, fs in rendered.items()}
        _, lines = self.run_plan(fam, have)
        self.assertEqual([l for l in lines if "→" in l], [], lines)
        self.assertEqual(sum("✓ config up to date" in l for l in lines), 5)


if __name__ == "__main__":
    unittest.main()
