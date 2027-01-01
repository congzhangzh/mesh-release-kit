"""try_addr pair line (b: a mobile member tries a peer's IPv6 first): parse, refusals, what it renders and where.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

The golden render tests (test_tfam_pin.py, test_tfam_knobs.py) prove a family without the line renders the same
bytes as before; here the line changes hosts/<peer> on <on> only, and puts its Address first.
"""
from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import unittest

FAMILY = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

BASE = (FAMILY / "tests" / "lab.family").read_text(encoding="utf-8")
L = len(BASE.splitlines()) + 1  # the number of the first line after lab.family
V6 = "2001:db8::7"              # documentation prefix


def keys(fam):
    return {h.name: f"Ed25519PublicKey = KEY{h.name}" for h in fam.hosts}


def parse(extra: str):
    return tfam.parse_family("t", BASE + extra)


def lines(files, viewer: str, peer: str):
    return files[viewer][f"hosts/{peer}"].decode("utf-8").splitlines()


class Parse(unittest.TestCase):
    def test_ok_forms(self) -> None:
        for text, host, port in ((f"[{V6}]:700", V6, 700), (V6, V6, None), ("192.0.2.9", "192.0.2.9", None),
                                 ("192.0.2.9:701", "192.0.2.9", 701), ("mid.example.org", "mid.example.org", None)):
            fam, errors = parse(f"try_addr lab2 lab1 {text}\n")
            self.assertEqual(errors, [], text)
            self.assertEqual([(t.on, t.peer, t.host, t.port, t.line) for t in fam.try_addrs],
                             [("lab2", "lab1", host, port, L)], text)

    def test_refusals(self) -> None:
        for extra, want in (
            ("try_addr lab2 lab1\n", "want 'try_addr <on> <peer> <address>[:<port>]', got 3 columns"),
            (f"try_addr lab2 lab1 {V6} x\n", "got 5 columns"),
            ("try_addr lab2 lab1 [::1]:0\n", "port 0 is not 1-65535"),
            ("try_addr lab2 lab1 bad_name!\n", "neither an IP address nor a DNS name"),
            (f"try_addr labX lab1 {V6}\n", "no host named 'labX'"),
            (f"try_addr lab2 lab2 {V6}\n", "does not connect to itself"),
            (f"try_addr lab2 lab1 {V6}\ntry_addr lab2 lab1 [{V6}]:655\n", f"already on line {L}"),
            ("try_addr lab2 lab1 10.214.99.2\n", "address column already gives it"),
            (f"try_addr lab2 lab3 {V6}\naddr lab2 lab3 tcp config off\n", "tcp config is off for lab3 on lab2"),
        ):
            _, errors = parse(extra)
            self.assertTrue(any(want in e for e in errors), f"{extra!r}: {errors}")

    def test_reserved_name(self) -> None:
        _, errors = tfam.parse_family("t", BASE + "try_addr 9 x -\n")
        self.assertTrue(errors)

    def test_other_port_is_another_address(self) -> None:
        _, errors = parse(f"try_addr lab2 lab1 {V6}\ntry_addr lab2 lab1 [{V6}]:700\n")
        self.assertEqual(errors, [])


class ImpliedTcpPullOff(unittest.TestCase):
    """tinc dials its address cache and the edges' addresses before any Address line (mesh-tinc's address_cache.c), so the
    order holds only with TCPPull = no: try_addr implies it, for that pair only, even with the center as the peer."""

    def test_rendered_on_viewer_only(self) -> None:
        fam, errors = parse(f"try_addr lab2 lab1 {V6}\n")
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam))
        self.assertIn("TCPPull = no", lines(files, "lab2", "lab1"))
        self.assertNotIn("TCPPull = no", lines(files, "lab2", "lab3"))
        self.assertNotIn("TCPPull = no", lines(files, "lab3", "lab1"))
        knobs = [(k.on, k.peer, k.transport, k.source, k.state, k.origin()) for k in fam.knobs_of("lab2")]
        self.assertIn(("lab2", "lab1", "tcp", "pull", "off", f"from try_addr line {L}"), knobs)

    def test_explicit_opposite_refused(self) -> None:
        _, errors = parse(f"try_addr lab2 lab3 {V6}\naddr lab2 lab3 tcp pull on\n")
        self.assertTrue(errors, "an addr line saying tcp pull on against try_addr's implied off must be refused")


class Render(unittest.TestCase):
    def test_only_on_viewer_and_first(self) -> None:
        fam, errors = parse(f"try_addr lab2 lab1 {V6}\n")
        self.assertEqual(errors, [])
        files = tfam.render(fam, keys(fam))
        plain_fam, _ = parse("")
        plain = tfam.render(plain_fam, keys(plain_fam))
        got = lines(files, "lab2", "lab1")
        addrs = [l for l in got if l.startswith("Address = ")]
        self.assertEqual(addrs, [f"Address = {V6} 655", "Address = 10.214.99.2 655"])     # v6 first, then shared
        self.assertIn(f"# try_addr line {L}: on lab2, try this address for lab1 first", got)
        for viewer in ("lab1", "lab3"):          # everyone else: byte-identical
            self.assertEqual(files[viewer], plain[viewer], viewer)
        for f in files["lab2"]:                  # on lab2 only hosts/lab1 changed
            if f != "hosts/lab1":
                self.assertEqual(files["lab2"][f], plain["lab2"][f], f)

    def test_file_order_and_port(self) -> None:
        fam, errors = parse(f"try_addr lab2 lab1 [{V6}]:700\ntry_addr lab2 lab1 192.0.2.9\n")
        self.assertEqual(errors, [])
        addrs = [l for l in lines(tfam.render(fam, keys(fam)), "lab2", "lab1") if l.startswith("Address = ")]
        self.assertEqual(addrs, [f"Address = {V6} 700", "Address = 192.0.2.9 655", "Address = 10.214.99.2 655"])

    def test_peer_without_address_column(self) -> None:
        fam, errors = parse(f"try_addr lab1 lab2 {V6}\n")
        self.assertEqual(errors, [])
        got = lines(tfam.render(fam, keys(fam)), "lab1", "lab2")
        self.assertEqual([l for l in got if l.startswith("Address = ")], [f"Address = {V6} 655"])
        self.assertLess(got.index(f"Address = {V6} 655"), next(i for i, l in enumerate(got) if l.startswith("Port = ")))

    def test_with_pin_and_knob(self) -> None:
        fam, errors = parse(f"try_addr lab2 lab1 {V6}\nudp_pin lab2 lab1 192.0.2.5:9\naddr lab2 lab1 udp pull off\n")
        self.assertEqual(errors, [])
        got = lines(tfam.render(fam, keys(fam)), "lab2", "lab1")
        self.assertEqual([l for l in got if l.startswith(("Address = ", "UDPAddress", "UDPPull", "TCPPull"))],
                         [f"Address = {V6} 655", "Address = 10.214.99.2 655", "UDPAddress = 192.0.2.5 9",
                          "UDPPull = no", "TCPPull = no"])

    def test_check_shows_diamond(self) -> None:
        out = io.StringIO()
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "t.family"
            f.write_text(BASE + f"try_addr lab2 lab1 {V6}\n", encoding="utf-8")
            with contextlib.redirect_stdout(out):
                rc = tfam.main(["check", str(f)])
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn(f"◆ lab2         lab1: tries [{V6}]:655 first, then its shared addresses (try_addr line {L})",
                      out.getvalue())


if __name__ == "__main__":
    unittest.main()
