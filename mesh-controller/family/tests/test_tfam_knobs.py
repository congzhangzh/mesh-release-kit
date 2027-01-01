"""addr knob lines and the udp_pin flags, rows V8-V11.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

Pure rendering: no ssh, no network (plan runs against a mocked probe, as in test_tfam_pin.py).
golden/render-pin-oneway.json holds the sha256 of every file tfam renders for a family with pins, each with
--one-way and no addr line (made 2026-12-13): that family must render exactly these bytes.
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

PINNED = json.loads((FAMILY / "tests" / "golden" / "render-pin-oneway.json").read_text(encoding="utf-8"))

# lab1 is the center; lab2 dials out only; lab3 is TCPOnly (udp off); lab4 has an address;
# lab5 sends no UDP. The first extra line is line 11.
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
PIN = "udp_pin lab2 lab4 10.214.98.3:655"


def parse(extra: str):
    return tfam.parse_family("t.family", BASE + extra)


def good(extra: str):
    fam, errors = parse(extra)
    if errors:
        raise AssertionError(errors)
    return fam


def keys(fam):
    return {h.name: f"Ed25519PublicKey = KEY{h.name}" for h in fam.hosts}


def render(extra: str, oses=None):
    fam = good(extra)
    return tfam.render(fam, keys(fam), oses)


def text(files, host: str, path: str) -> str:
    return files[host][path].decode("utf-8")


def changed(a, b):
    """{(host, file)} whose bytes differ between two renders."""
    out = set()
    for host in set(a) | set(b):
        for path in set(a.get(host, {})) | set(b.get(host, {})):
            if a.get(host, {}).get(path) != b.get(host, {}).get(path):
                out.add((host, path))
    return out


class OneWayUnchanged(unittest.TestCase):
    """No addr line and --one-way on every pin: the bytes of an earlier tfam."""

    def test_pinned_family_with_one_way(self) -> None:
        src = PINNED["pinned_text"]
        lines = [l + " --one-way" if l.startswith(tfam.PIN_WORD) else l for l in src.splitlines()]
        fam, errors = tfam.parse_family("pinned", "\n".join(lines) + "\n")
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam), PINNED["oses"])
        got = {h: {f: tfam.sha256(c) for f, c in sorted(fs.items())} for h, fs in sorted(files.items())}
        self.assertEqual(got, PINNED["families"]["pinned"], "--one-way pins without addr lines changed the output")

    def test_the_default_does_change_it(self) -> None:
        # Unchanged, the old family is accepted (udp knobs about the center are fine), and the
        # default --both-ways changes the output: lab5 gets `UDPPull = no` in its hosts/lab1.
        fam, errors = tfam.parse_family("pinned", PINNED["pinned_text"])
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam), PINNED["oses"])
        got = {h: {f: tfam.sha256(c) for f, c in sorted(fs.items())} for h, fs in sorted(files.items())}
        self.assertNotEqual(got, PINNED["families"]["pinned"], "--both-ways is the default (§4)")
        self.assertIn("UDPPull = no", files["lab5"]["hosts/lab1"].decode("utf-8"))


class Refusals(unittest.TestCase):
    """V8: every check refusal, one by one; each message names its line."""

    def refused(self, extra: str, *needles: str) -> list:
        _, errors = parse(extra)
        joined = "\n".join(errors)
        self.assertTrue(errors, f"not refused: {extra!r}")
        for needle in needles:
            self.assertIn(needle, joined, errors)
        return errors

    def test_unknown_name(self) -> None:
        self.refused("addr labX lab4 udp pull off\n", "line 11: addr labX lab4 udp pull off: no host named 'labX' (on)")
        self.refused("addr lab2 labY udp pull off\n", "line 11: addr lab2 labY udp pull off: no host named 'labY' (peer)")
        self.refused("addr * lab4 udp pull off\n", "no host named '*' (on): <on> is one host, never *")

    def test_unknown_transport(self) -> None:
        self.refused("addr lab2 lab4 icmp pull off\n", "line 11: addr lab2 lab4 icmp pull off: unknown transport 'icmp'")

    def test_unknown_source(self) -> None:
        self.refused("addr lab2 lab4 udp push off\n", "line 11: addr lab2 lab4 udp push off: unknown source 'push'")

    def test_unknown_state(self) -> None:
        self.refused("addr lab2 lab4 udp pull no\n", "line 11: addr lab2 lab4 udp pull no: unknown state 'no'")

    def test_columns(self) -> None:
        self.refused("addr lab2 lab4 udp pull\n", "line 11: want 'addr <on> <peer|*> <tcp|udp|all> "
                     "<config|pull|passive> <on|off>', got 5 columns")

    def test_self_pair(self) -> None:
        self.refused("addr lab2 lab2 tcp pull off\n", "line 11: addr lab2 lab2 tcp pull off: on and peer are the same host")

    def test_udp_config(self) -> None:
        self.refused("addr lab2 lab4 udp config off\n", "line 11: addr lab2 lab4 udp config off: udp config is not a knob",
                     "write a udp_pin line")
        self.refused("addr lab2 lab4 all config off\n", "line 11: addr lab2 lab4 all config off: udp config is not a knob")

    def test_peer_is_first(self) -> None:
        # only tcp knobs about the center are refused (they cut its ConnectTo and the meta graph).
        self.refused("addr lab2 lab1 tcp pull off\n",
                     "line 11: addr lab2 lab1 tcp pull off: the center (first = lab1) is never a tcp knob's peer")
        self.refused("addr lab2 lab1 tcp config off\n", "never a tcp knob's peer")
        self.refused("addr lab2 lab1 all passive off\n", "never a tcp knob's peer")
        self.assertEqual(parse("addr lab4 lab1 udp pull off\n")[1], [])
        # A pin from the center keeps the default --both-ways: on lab4, `lab1 udp pull off`.
        self.assertEqual(parse("udp_pin lab1 lab4 10.214.98.3:655\n")[1], [])
        self.assertEqual(parse("udp_pin lab1 lab4 10.214.98.3:655 --one-way\n")[1], [])
        # On the center itself, a pair line is fine.
        self.assertEqual(parse("addr lab1 lab4 tcp passive off\n")[1], [])

    def test_tcp_passive_off_on_first_for_star(self) -> None:
        self.refused("addr lab1 * tcp passive off\n",
                     "line 11: addr lab1 * tcp passive off: tcp passive off on the center (first = lab1) for *")
        self.refused("addr lab1 * all passive off\n", "tcp passive off on the center (first = lab1) for *")
        self.assertEqual(parse("addr lab1 * tcp pull off\n")[1], [])

    def test_udp_pull_and_passive_off_without_a_pin(self) -> None:
        self.refused("addr lab2 lab4 udp pull off\naddr lab2 lab4 udp passive off\n",
                     "line 11 (addr lab2 lab4 udp pull off) and line 12 (addr lab2 lab4 udp passive off): on lab2 "
                     "for lab4, udp pull off and udp passive off with no udp_pin")
        self.refused("addr lab2 * udp pull off\naddr lab2 lab4 udp passive off\n", "on lab2 for lab4, udp pull off")
        # With a pin (host and port) it is allowed: the pin is the address.
        self.assertEqual(parse(f"{PIN}\naddr lab2 lab4 udp pull off\naddr lab2 lab4 udp passive off\n")[1], [])

    def test_host_only_pin_with_both_udp_knobs_off(self) -> None:
        self.refused("udp_pin lab2 lab4 10.214.98.3\naddr lab2 lab4 udp pull off\naddr lab2 lab4 udp passive off\n",
                     "line 12 (addr lab2 lab4 udp pull off) and line 13 (addr lab2 lab4 udp passive off): on lab2 for "
                     "lab4, udp pull off and udp passive off with the host-only udp_pin on line 11",
                     "nothing could set the port")
        self.assertEqual(parse("udp_pin lab2 lab4 10.214.98.3\naddr lab2 lab4 udp pull off\n")[1], [])

    def test_deadlock_udp_pull_off_on_both_ends(self) -> None:
        self.refused("addr lab2 lab4 udp pull off\naddr lab4 lab2 udp pull off\n",
                     "line 11 (addr lab2 lab4 udp pull off) and line 12 (addr lab4 lab2 udp pull off): udp pull off "
                     "on both lab2 (for lab4) and lab4 (for lab2) with no udp_pin either way")
        self.refused("addr lab2 * udp pull off\naddr lab4 * udp pull off\n", "with no udp_pin either way")
        # A pin either way breaks it: the pinned side sends the first packet.
        self.assertEqual(parse("addr lab2 lab4 udp pull off\naddr lab4 lab2 udp pull off\n"
                               "udp_pin lab4 lab2 10.214.98.4:655 --one-way\n")[1], [])
        # The default --both-ways plus the other end's own line: lab2 pins, so no deadlock.
        self.assertEqual(parse(f"{PIN}\naddr lab2 lab4 udp pull off\n")[1], [])

    def test_two_lines_for_the_same_knob(self) -> None:
        self.refused("addr lab2 lab4 tcp pull off\naddr lab2 lab4 tcp pull off\n",
                     "line 12: addr lab2 lab4 tcp pull off: lab2 lab4 tcp pull is already set on line 11")
        self.refused("addr lab2 lab4 udp pull off\naddr lab2 lab4 all pull off\n",
                     "line 12: addr lab2 lab4 all pull off: lab2 lab4 udp pull is already set on line 11")
        self.refused("addr lab2 * tcp pull off\naddr lab2 * tcp pull off\n", "already set on line 11")

    def test_only_with_first(self) -> None:
        self.refused("udp_pin lab1 lab4 10.214.98.3:655 --only\n",
                     "line 11: udp_pin lab1 lab4: --only when <from> or <to> is the center (first = lab1)")
        self.refused("udp_pin lab4 lab1 10.214.98.3:655 --only\n", "--only when <from> or <to> is the center")
        self.refused("udp_pin * lab4 10.214.98.3:655 --only\n",
                     "line 11: udp_pin * lab4: --only needs a named <from>")

    # Beyond the V8 list: the rules of §4 that a line can still break.

    def test_on_lines_only_undo_a_star_line(self) -> None:
        self.refused("addr lab2 lab4 tcp pull on\n",
                     "line 11: addr lab2 lab4 tcp pull on: an on line only undoes a * line")
        self.refused("addr lab2 * tcp pull on\n", "line 11: addr lab2 * tcp pull on: an on line only undoes a * line")
        self.assertEqual(parse("addr lab2 * tcp pull off\naddr lab2 lab4 tcp pull on\n")[1], [])
        # A udp_pin * line implies *-level knobs: a pair on line may undo one for one member.
        self.assertEqual(parse("udp_pin * lab4 198.51.100.7\naddr lab4 lab2 udp pull on\n")[1], [])

    def test_a_line_against_an_implied_knob(self) -> None:
        self.refused(f"{PIN} --only\naddr lab2 * tcp config off\naddr lab2 lab4 tcp config on\n",
                     "line 13: addr lab2 lab4 tcp config on: conflicts with udp_pin line 11 --only (line 11), "
                     "which sets lab2 lab4 tcp config off")
        # The same knob, said twice the same way: allowed.
        self.assertEqual(parse(f"{PIN}\naddr lab4 lab2 udp pull off\n")[1], [])

    def test_pin_flags(self) -> None:
        self.refused(f"{PIN} --two-way\n", "line 11: udp_pin flag '--two-way'")
        self.refused(f"{PIN} --both-ways --one-way\n", "--both-ways or --one-way, not both")
        self.refused(f"{PIN} --only --only\n", "give each flag once")
        self.refused(f"{PIN} --only --one-way\n", "--only includes --both-ways")
        for flags, both, only in (("", True, False), (" --both-ways", True, False), (" --one-way", False, False),
                                  (" --only", True, True), (" --both-ways --only", True, True)):
            pin = good(PIN + flags + "\n").pins[0]
            self.assertEqual((pin.both, pin.only), (both, only), flags)

    def test_reserved_name(self) -> None:
        _, errors = tfam.parse_family("t", BASE.replace("lab5 5 h5 - off", "addr 5 h5 -"))
        self.assertTrue(errors)
        _, errors = tfam.parse_family("t", BASE.replace("lab5 5 h5 - off", "addr 5 h5 - off"))
        self.assertIn("got 5 columns", "\n".join(errors))



class BothWays(unittest.TestCase):
    """V9: --both-ways (the default) writes UDPPull = no in the to-side's hosts/<from>; --one-way doesn't."""

    def test_default_and_explicit_both_ways(self) -> None:
        one = render(PIN + " --one-way\n")
        for flags in ("", " --both-ways"):
            files = render(PIN + flags + "\n")
            self.assertIn("\nUDPPull = no\nEd25519PublicKey = KEYlab2\n", text(files, "lab4", "hosts/lab2"))
            self.assertEqual(changed(files, one), {("lab4", "hosts/lab2")}, flags)
            self.assertEqual(text(files, "lab4", "hosts/lab2").count("UDPPull"), 1)

    def test_one_way(self) -> None:
        files = render(PIN + " --one-way\n")
        for host, fs in files.items():
            for path, content in fs.items():
                self.assertNotIn(b"UDPPull", content, (host, path))
        self.assertEqual(changed(files, render("")), {("lab2", "hosts/lab4")}, "the pin line alone")

    def test_star_pin_both_ways(self) -> None:
        # udp_pin * lab4: on lab4, UDPPull = no for every member the pin covers, but never the center lab1
        # and not lab3/lab5 (they send no UDP, the pin does not apply on them).
        files = render("udp_pin * lab4 198.51.100.7\n")
        self.assertIn(b"UDPPull = no", files["lab4"]["hosts/lab2"])
        for peer in ("lab1", "lab3", "lab5"):
            self.assertNotIn(b"UDPPull", files["lab4"][f"hosts/{peer}"], peer)
        # A pair pin --one-way wins over the * pin for its member.
        files = render("udp_pin * lab4 198.51.100.7\nudp_pin lab2 lab4 10.214.98.3:655 --one-way\n")
        self.assertNotIn(b"UDPPull", files["lab4"]["hosts/lab2"])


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
            ok = tfam.plan(fam, None, lines.append)
        return ok, lines

    @staticmethod
    def have(files):
        return {h: {f: tfam.sha256(c) for f, c in fs.items()} for h, fs in files.items()}


class Only(Plan):
    """V10: --only = exactly the effects of §4 on the right sides; plan lists each; a second run changes nothing."""

    def test_exact_effects(self) -> None:
        files = render(PIN + " --only\n")
        pin_only = render(PIN + " --one-way\n")
        self.assertEqual(changed(files, pin_only),
                         {("lab2", "tinc.conf"), ("lab2", "hosts/lab4"), ("lab4", "hosts/lab2")})
        # on lab2 (from): no ConnectTo = lab4, and only that line went
        self.assertNotIn("ConnectTo = lab4", text(files, "lab2", "tinc.conf"))
        self.assertIn("ConnectTo = lab4", text(pin_only, "lab2", "tinc.conf"))
        self.assertEqual(text(files, "lab2", "tinc.conf"),
                         text(pin_only, "lab2", "tinc.conf").replace("ConnectTo = lab4\n", ""))
        # on lab2: hosts/lab4 has no Address, keeps the pin, and says TCPPull = no
        h = text(files, "lab2", "hosts/lab4")
        self.assertNotIn("Address = ", h.replace("UDPAddress = ", ""))
        self.assertIn("Address = 10.214.99.5 655", text(pin_only, "lab2", "hosts/lab4"))
        self.assertIn("\nUDPAddress = 10.214.98.3 655\n", h)
        self.assertEqual([l for l in h.splitlines() if not l.startswith("#") and " = no" in l], ["TCPPull = no"])
        # on lab4 (to): hosts/lab2 says UDPPull, TCPPull and TCPPassive = no, in that order
        h = text(files, "lab4", "hosts/lab2")
        self.assertEqual([l for l in h.splitlines() if " = no" in l and not l.startswith("#")],
                         ["UDPPull = no", "TCPPull = no", "TCPPassive = no"])
        self.assertTrue(h.endswith("TCPPassive = no\nEd25519PublicKey = KEYlab2\n"), h)
        # lab4 still dials nobody it did not before (lab2 has no address); lab4's tinc.conf unchanged
        self.assertEqual(files["lab4"]["tinc.conf"], pin_only["lab4"]["tinc.conf"])

    def test_rendering_twice_is_byte_identical(self) -> None:
        self.assertEqual(render(PIN + " --only\n"), render(PIN + " --only\n"))
        oses = {"lab2": "Darwin", "lab4": "Windows"}
        self.assertEqual(render(PIN + " --only\n", oses), render(PIN + " --only\n", oses))

    def test_same_on_macos_and_windows(self) -> None:
        lin = render(PIN + " --only\n")
        other = render(PIN + " --only\n", {"lab2": "Darwin", "lab4": "Windows"})
        self.assertEqual(other["lab2"]["hosts/lab4"], lin["lab2"]["hosts/lab4"])
        self.assertEqual(other["lab4"]["hosts/lab2"], lin["lab4"]["hosts/lab2"])
        self.assertNotIn(b"ConnectTo = lab4", other["lab2"]["tinc.conf"])

    def test_plan_lists_each_knob_and_a_second_run_is_clean(self) -> None:
        fam = good(PIN + " --only\n")
        _, lines = self.run_plan(fam, {})
        marks = [l for l in lines if "◆" in l]
        self.assertEqual(marks, [
            "[lab2] ◆ UDP to lab4 pinned at 10.214.98.3:655 (host and port fixed; from udp_pin line 11)",
            "[lab2] ◆ lab4: tcp config off (no Address, no ConnectTo; from udp_pin line 11 --only)",
            "[lab2] ◆ lab4: tcp pull off (TCPPull = no; from udp_pin line 11 --only)",
            "[lab4] ◆ lab2: udp pull off (UDPPull = no; from udp_pin line 11 --only)",
            "[lab4] ◆ lab2: tcp pull off (TCPPull = no; from udp_pin line 11 --only)",
            "[lab4] ◆ lab2: tcp passive off (TCPPassive = no; from udp_pin line 11 --only)",
        ])
        _, lines = self.run_plan(fam, self.have(tfam.render(fam, keys(fam))))
        self.assertEqual([l for l in lines if "→" in l], [], lines)
        self.assertEqual(sum("✓ config up to date" in l for l in lines), 5)
        self.assertEqual(len([l for l in lines if "◆" in l]), 6, "the knobs stay listed when nothing changes")

    def test_check_lists_each_knob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "t.family"
            path.write_text(BASE + PIN + " --only\naddr lab3 * tcp pull off\naddr lab3 lab2 tcp pull on\n",
                            encoding="utf-8")
            out = []
            with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                self.assertEqual(tfam.main(["check", str(path)]), 0)
        marks = [l for l in out if l.startswith("◆")]
        self.assertIn("◆ lab2         lab4: tcp config off (no Address, no ConnectTo; from udp_pin line 11 --only)", marks)
        self.assertIn("◆ lab3         lab2: tcp pull on (the default again; addr line 13 undoes a * line)", marks)
        self.assertIn("◆ lab3         lab4: tcp pull off (TCPPull = no; addr line 12 for *)", marks)
        self.assertNotIn("◆ lab3         lab1: tcp pull off (TCPPull = no; addr line 12 for *)", marks,
                         "* never covers the center")
        self.assertEqual(len(marks), 1 + 5 + 3, marks)    # the pin, five --only knobs, lab3's three


class AddrLines(unittest.TestCase):
    """Explicit addr lines: where they write, `*`, `all`, precedence."""

    def test_pair_line_writes_only_on_its_host(self) -> None:
        files = render("addr lab2 lab4 tcp passive off\n")
        self.assertEqual(changed(files, render("")), {("lab2", "hosts/lab4")})
        self.assertIn("# tcp passive off (addr lab2 lab4 tcp passive off)\nTCPPassive = no\nEd25519PublicKey = KEYlab4\n",
                      text(files, "lab2", "hosts/lab4"))

    def test_star_covers_every_member_but_on_and_first(self) -> None:
        files = render("addr lab4 * udp passive off\n")
        self.assertEqual(changed(files, render("")),
                         {("lab4", "hosts/lab2"), ("lab4", "hosts/lab3"), ("lab4", "hosts/lab5")})

    def test_all(self) -> None:
        files = render("addr lab2 lab4 all pull off\n")
        h = text(files, "lab2", "hosts/lab4")
        self.assertEqual([l for l in h.splitlines() if " = no" in l and not l.startswith("#")],
                         ["UDPPull = no", "TCPPull = no"])

    def test_tcp_config_off_drops_address_and_connect_to_together(self) -> None:
        files = render("addr lab2 lab4 tcp config off\n")
        self.assertEqual(changed(files, render("")), {("lab2", "tinc.conf"), ("lab2", "hosts/lab4")})
        self.assertNotIn("ConnectTo = lab4", text(files, "lab2", "tinc.conf"))
        self.assertIn("ConnectTo = lab1", text(files, "lab2", "tinc.conf"))
        self.assertNotIn("\nAddress = ", text(files, "lab2", "hosts/lab4"))

    def test_autoconnect_off_on_every_member(self) -> None:
        """tfam's ConnectTo lines are the only dials: AutoConnect would reach a member behind a forward at the relay."""
        files = render("")
        for host in files:
            conf = text(files, host, "tinc.conf").splitlines()
            self.assertEqual(conf.count("AutoConnect = no"), 1, host)
            dials = [i for i, l in enumerate(conf) if l.startswith("ConnectTo = ")]
            self.assertTrue(all(conf.index("AutoConnect = no") < i for i in dials), host)

    def test_pair_line_wins_over_star(self) -> None:
        files = render("addr lab2 * tcp config off\naddr lab2 lab4 tcp config on\n")
        # lab4 undone, lab1 never covered; lab3 and lab5 have no Address to drop, only the comment says so.
        self.assertEqual(changed(files, render("")), {("lab2", "hosts/lab3"), ("lab2", "hosts/lab5")})
        self.assertIn("ConnectTo = lab4", text(files, "lab2", "tinc.conf"))
        files = render("addr lab4 * tcp pull off\naddr lab4 lab2 tcp pull on\n")
        self.assertNotIn(b"TCPPull", files["lab4"]["hosts/lab2"])
        self.assertIn(b"TCPPull = no", files["lab4"]["hosts/lab3"])


class RemoveALine(Plan):
    """V11: removing a line takes its option away (and gives Address/ConnectTo back) on that host only."""

    FULL = (PIN + " --one-way\n"
            "addr lab2 lab4 tcp config off\n"
            "addr lab4 lab2 tcp passive off\n"
            "addr lab4 lab2 udp pull off\n")

    def without(self, line: str) -> str:
        self.assertIn(line + "\n", self.FULL)
        return self.FULL.replace(line + "\n", "")

    def test_remove_tcp_config_off(self) -> None:
        before = render(self.FULL)
        after = render(self.without("addr lab2 lab4 tcp config off"))
        self.assertEqual(changed(before, after), {("lab2", "tinc.conf"), ("lab2", "hosts/lab4")})
        self.assertIn("ConnectTo = lab4", text(after, "lab2", "tinc.conf"))
        self.assertIn("\nAddress = 10.214.99.5 655\n", "\n" + text(after, "lab2", "hosts/lab4"))
        self.assertNotIn("tcp config", text(after, "lab2", "hosts/lab4"))

    def test_remove_a_peer_option(self) -> None:
        before = render(self.FULL)
        after = render(self.without("addr lab4 lab2 tcp passive off"))
        self.assertEqual(changed(before, after), {("lab4", "hosts/lab2")})
        self.assertNotIn("TCPPassive", text(after, "lab4", "hosts/lab2"))
        self.assertIn("UDPPull = no", text(after, "lab4", "hosts/lab2"))

    def test_moving_a_line_changes_no_file(self) -> None:
        lines = self.FULL.splitlines()
        moved = "\n".join([lines[0], lines[3], lines[2], lines[1]]) + "\n"
        self.assertEqual(render(moved), render(self.FULL))

    def test_remove_every_knob_back_to_the_pin_alone(self) -> None:
        after = render(PIN + " --one-way\n")
        self.assertEqual(changed(render(self.FULL), after),
                         {("lab2", "tinc.conf"), ("lab2", "hosts/lab4"), ("lab4", "hosts/lab2")})
        self.assertEqual(changed(render(PIN + " --only\n"), after),
                         {("lab2", "tinc.conf"), ("lab2", "hosts/lab4"), ("lab4", "hosts/lab2")})

    def test_plan_after_removing_touches_that_host_only(self) -> None:
        old = good(self.FULL)
        have = self.have(tfam.render(old, keys(old)))
        new = good(self.without("addr lab2 lab4 tcp config off"))
        _, lines = self.run_plan(new, have)
        self.assertEqual([l for l in lines if "→ config" in l], ["[lab2] → config: tinc.conf, hosts/lab4"])
        self.assertEqual([l for l in lines if "→ service" in l], ["[lab2] → service will restart"])


if __name__ == "__main__":
    unittest.main()


class OldDist(unittest.TestCase):
    """A tincd older than the knobs ignores them silently (tested): plan warns, deploy stops."""

    def test_old_tincd_with_knobs(self) -> None:
        fam, errors = parse("udp_pin lab2 lab4 10.214.98.3:655\n")      # --both-ways: lab4 gets UDPPull = no
        self.assertEqual(errors, [])
        problem = tfam.knob_dist_problem(fam, "lab4", b"old tincd bytes", "20261130-cfb7a153")
        self.assertIn("dist 20261130-cfb7a153 predates the knobs", problem or "")
        self.assertIn("UDPPull", problem or "")
        self.assertIsNone(tfam.knob_dist_problem(fam, "lab4", b"..UDPPull..", "20261202-90feef8c"))
        self.assertIsNone(tfam.knob_dist_problem(fam, "lab2", b"old", "x"), "the pin alone needs no knob")

    def test_tcp_config_off_needs_no_new_tincd(self) -> None:
        fam, errors = parse("addr lab2 lab4 tcp config off\n")
        self.assertEqual(errors, [])
        self.assertIsNone(tfam.knob_dist_problem(fam, "lab2", b"old", "x"))

    def test_one_way_family_is_fine_on_an_old_dist(self) -> None:
        fam, _ = parse("udp_pin lab2 lab4 10.214.98.3:655 --one-way\n")
        self.assertIsNone(tfam.knob_dist_problem(fam, "lab4", b"old", "x"))
