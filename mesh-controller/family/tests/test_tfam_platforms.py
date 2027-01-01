"""tfam on macOS and Windows (EXPERIMENTAL), tested without touching any host.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"

- render(): the files a macOS / Windows host gets, and Linux unchanged.
- The guard: deploy without --experimental makes no remote call beyond OS detection.
- Windows without a TAP adapter: deploy stops after the probe.
- family/remote/darwin.sh in sandbox mode, run here with the Linux dist binaries: install, genkey,
  apply twice; the second apply changes nothing (the idempotency rule).
"""
from __future__ import annotations

import glob
import io
import os
import pathlib
import plistlib
import subprocess
import sys
import tarfile
import tempfile
import typing as T
import unittest
from unittest import mock

FAMILY = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

TEXT = """
net = fam
first = mac
ipv4 = 10.213.0.0/16
ipv6 = fd00:db8:1::/64
mac 21 host-mac 192.0.2.1 auto
win 22 host-win - auto
lnx 23 host-linux 192.0.2.3 auto
"""
KEYS = {n: f"Ed25519PublicKey = KEY{n}" for n in ("mac", "win", "lnx")}
OSES = {"mac": "Darwin", "win": "Windows", "lnx": "Linux"}


def family() -> tfam.Family:
    fam, errors = tfam.parse_family("test.family", TEXT)
    assert not errors, errors
    return fam


class NoWayOut(unittest.TestCase):
    """A mesh and nothing more: nobody offers a way to the internet, no firewall rule, no forwarding."""

    def test_nothing_of_it(self) -> None:
        for name, files in tfam.render(family(), KEYS, OSES).items():
            for path, text in files.items():
                for word in (b"/0\n", b"iptables", b"nft", b"MASQUERADE", b"ip_forward", b"FWMark"):
                    self.assertNotIn(word, text, f"{name}: {path}")

    def test_the_setting_is_unknown(self) -> None:
        _, errors = tfam.parse_family("t", "exit = lnx\n" + TEXT)
        self.assertTrue(errors)


class Mtu(unittest.TestCase):
    """Setting `mtu`: every member's mesh interface."""

    def test_default_untouched(self) -> None:
        files = tfam.render(family(), KEYS, OSES)
        self.assertIn(b'ip link set dev "$INTERFACE" up\n', files["lnx"]["tinc-up"])
        self.assertNotIn(b"mtu", files["mac"]["tinc-up"] + files["win"]["tinc-up.bat"] + files["lnx"]["tinc-up"])

    def test_mtu_on_every_platform(self) -> None:
        fam, errors = tfam.parse_family("t", "mtu = 1400\n" + TEXT)
        self.assertEqual((errors, fam.mtu), ([], 1400))
        files = tfam.render(fam, KEYS, OSES)
        up = files["lnx"]["tinc-up"].decode()
        self.assertIn('ip link set dev "$INTERFACE" mtu 1400 up', up)
        self.assertIn('ifconfig "$INTERFACE" mtu 1400', files["mac"]["tinc-up"].decode())
        bat = files["win"]["tinc-up.bat"].decode()
        self.assertIn('netsh interface ipv4 set subinterface "%INTERFACE%" mtu=1400 store=persistent', bat)
        self.assertIn('netsh interface ipv6 set subinterface "%INTERFACE%" mtu=1400 store=persistent', bat)

    def test_range(self) -> None:
        _, errors = tfam.parse_family("t", "mtu = 1000\n" + TEXT)
        self.assertIn("mtu 1000: use 1280-1500 (IPv6 needs at least 1280)", errors)


class Keepalive(unittest.TestCase):
    """Setting `keepalive`: mesh-tinc's UDPKeepalive in every host file, so every member probes every peer when idle."""

    def test_default_none(self) -> None:
        self.assertNotIn(b"UDPKeepalive", tfam.render(family(), KEYS, OSES)["lnx"]["hosts/mac"])

    def test_every_host_file(self) -> None:
        fam, errors = tfam.parse_family("t", "keepalive = 25\n" + TEXT)
        self.assertEqual((errors, fam.keepalive), ([], 25))
        files = tfam.render(fam, KEYS, OSES)
        for viewer in ("mac", "win", "lnx"):
            for peer in ("mac", "win", "lnx"):
                self.assertIn(b"\nUDPKeepalive = 25\n", files[viewer][f"hosts/{peer}"])
        self.assertNotIn(b"UDPKeepalive", files["lnx"]["tinc.conf"])

    def test_range(self) -> None:
        _, errors = tfam.parse_family("t", "keepalive = 900\n" + TEXT)
        self.assertIn("keepalive 900: use 0 (off) to 300 seconds", errors)


class Render(unittest.TestCase):
    def setUp(self) -> None:
        self.files = tfam.render(family(), KEYS, OSES)

    def test_macos(self) -> None:
        f = self.files["mac"]
        conf = f["tinc.conf"].decode("utf-8")
        self.assertIn("DeviceType = utun", conf)
        self.assertNotIn("Interface =", conf)
        up = f["tinc-up"].decode("utf-8")
        self.assertIn('ifconfig "$INTERFACE" inet 10.213.0.21 10.213.0.21 netmask 255.255.255.255 up', up)
        self.assertIn('route -q -n add -inet 10.213.0.0/16 -interface "$INTERFACE"', up)
        self.assertIn('ifconfig "$INTERFACE" inet6 fd00:db8:1::15 prefixlen 128 alias', up)
        self.assertIn('route -q -n add -inet6 fd00:db8:1::/64 -interface "$INTERFACE"', up)
        plist = plistlib.loads(f["_unit"])
        self.assertEqual(plist["Label"], "local.tfam.fam")
        self.assertEqual(plist["ProgramArguments"][:4], ["/opt/tinc-fam/sbin/tincd", "-c", "/etc/tinc/fam", "-D"])
        self.assertTrue(plist["KeepAlive"] and plist["RunAtLoad"])
        self.assertEqual(sorted(k for k in f if k.startswith("hosts/")), ["hosts/lnx", "hosts/mac", "hosts/win"])

    def test_windows(self) -> None:
        f = self.files["win"]
        conf = f["tinc.conf"].decode("utf-8")
        self.assertIn("Interface = tf-fam", conf)
        self.assertNotIn("DeviceType", conf)
        self.assertNotIn("_unit", f)
        self.assertNotIn("tinc-up", f)
        up = f["tinc-up.bat"]
        self.assertTrue(up.endswith(b"\r\n") and b"\n" not in up.replace(b"\r\n", b""))
        text = up.decode("utf-8")
        self.assertIn('netsh interface ip set address "%INTERFACE%" static 10.213.0.22 255.255.0.0', text)
        self.assertIn('netsh interface ipv6 add address "%INTERFACE%" fd00:db8:1::16/64', text)

    def test_linux_unchanged(self) -> None:
        fam = family()
        self.assertEqual(tfam.render(fam, KEYS)["lnx"], tfam.render(fam, KEYS, OSES)["lnx"])
        conf = self.files["lnx"]["tinc.conf"].decode("utf-8")
        self.assertIn("DeviceType = tun", conf)
        self.assertIn("Interface = tf-fam", conf)


class Guard(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patches = [mock.patch.object(tfam, "STATE_ROOT", self.tmp.name), mock.patch.object(tfam, "SANDBOX", "")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.calls: list = []
        self.lines: list = []

    def run_plan(self, os_name: str, arch: str, probe_kv: str, **kw) -> bool:
        def fake_remote(fam, host, action, *a, **k):
            self.calls.append(action)
            if action == "probe":
                return tfam.Result(0, probe_kv, "")
            raise AssertionError(f"remote action {action} must not run")
        with mock.patch.object(tfam, "detect_os", return_value=tfam.OSInfo(True, os_name, arch, "test")), \
             mock.patch.object(tfam, "remote", side_effect=fake_remote):
            return tfam.plan(family(), ["mac"], self.lines.append, **kw)

    def test_deploy_needs_experimental(self) -> None:
        for os_name in ("Darwin", "Windows"):
            self.calls.clear()
            self.assertFalse(self.run_plan(os_name, "x", "", apply=True))
            self.assertEqual(self.calls, [], "no remote call beyond OS detection")
            self.assertTrue(any("pass --experimental" in l for l in self.lines))

    def test_windows_without_tap_stops_after_probe(self) -> None:
        kv = "os=Windows\narch=AMD64\nroot=1\nbin=-\nkey=-\nrunning=0\ntap=missing\n"
        self.assertFalse(self.run_plan("Windows", "x86_64", kv, apply=True, experimental=True))
        self.assertEqual(self.calls, ["probe"])
        self.assertTrue(any("no TAP-Windows adapter" in l and "nothing was changed" in l for l in self.lines))

    def test_macos_without_root_stops_after_probe(self) -> None:
        kv = "os=Darwin\narch=arm64\nroot=0\nbin=-\nkey=-\nrunning=0\n"
        self.assertFalse(self.run_plan("Darwin", "arm64", kv, apply=True, experimental=True))
        self.assertEqual(self.calls, ["probe"])
        self.assertTrue(any("needs root" in l for l in self.lines))


class DetachedRestart(unittest.TestCase):
    """Windows over the mesh (seen once): apply answers restart=detached, tfam then waits for running=1."""

    def wait(self, answers: list) -> tuple:
        slept, asked = [], []
        def fake_remote(fam, host, action, *a, **k):
            asked.append(action)
            return answers.pop(0)
        with mock.patch.object(tfam, "remote", side_effect=fake_remote):
            got = tfam.wait_running(family(), family().host("win"), "Windows", sleep=slept.append)
        return got, slept, asked

    def test_back_after_a_failed_probe(self) -> None:
        got, slept, asked = self.wait([tfam.Result(255, "", "Connection reset"), tfam.Result(0, "running=1\n", "")])
        self.assertEqual((got, slept, asked), (15, [8, 7], ["status", "status"]))

    def test_never_back(self) -> None:
        got, slept, _ = self.wait([tfam.Result(0, "running=0\n", "")] * len(tfam.DETACHED_WAIT))
        self.assertIsNone(got)
        self.assertEqual(sum(slept), tfam.DETACHED_WAIT[-1])

    def test_script_detaches_only_over_the_mesh(self) -> None:
        ps = (FAMILY / "remote" / "windows.ps1").read_text(encoding="utf-8")
        self.assertIn("if (OverMesh) { Restart-Detached; 'restarted=1'; 'restart=detached' }", ps)
        self.assertIn("else { Restart-Service -Name $Svc -Force; 'restarted=1' }", ps)
        self.assertIn("-UserId 'SYSTEM'", ps)       # outside the ssh session's job object
        self.assertIn("Unregister-ScheduledTask -TaskName '$task'", ps)   # the task removes itself


def _tar(files: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


LINUX_DIST = sorted(glob.glob(os.path.join(tfam.DIST_ROOT, "*", "linux-x86_64")))


@unittest.skipUnless(LINUX_DIST, "no linux-x86_64 dist to run darwin.sh with")


class DarwinScriptSandbox(unittest.TestCase):
    """darwin.sh's install/genkey/apply logic, in a sandbox, with this machine's tinc."""

    def sh(self, root: str, action: str, data: bytes = b"") -> dict:
        env = dict(os.environ, TFAM_SANDBOX=root)
        proc = subprocess.run(["sh", str(FAMILY / "remote" / "darwin.sh"), action, "fam", "mac", "tf-fam"],
                              input=data, capture_output=True, env=env, timeout=60)
        out = proc.stdout.decode("utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, out + proc.stderr.decode("utf-8", errors="replace"))
        return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)

    def test_install_genkey_apply_twice(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            dist = LINUX_DIST[-1]
            bins = {b: open(os.path.join(dist, b), "rb").read() for b in ("tincd", "tinc")}
            self.assertEqual(self.sh(root, "probe")["bin"], "-")
            self.assertEqual(self.sh(root, "install", _tar(bins))["bin"], f"{tfam.sha256(bins['tincd'])}:{tfam.sha256(bins['tinc'])}")
            key = self.sh(root, "genkey")["key"]
            self.assertTrue(key.startswith("Ed25519PublicKey = "))
            self.assertEqual(self.sh(root, "genkey")["key"], key, "a key is never replaced")
            files = tfam.render(family(), dict(KEYS, mac=key), OSES)["mac"]
            first = self.sh(root, "apply", _tar(files))
            self.assertEqual(first["changed"], str(len(files)))
            second = self.sh(root, "apply", _tar(files))
            self.assertEqual(second["changed"], "0", "a second apply changes nothing")
            pr = self.sh(root, "probe")
            self.assertEqual(pr["key"], key)
            probe_out = subprocess.run(["sh", str(FAMILY / "remote" / "darwin.sh"), "probe", "fam", "mac", "tf-fam"],
                                       capture_output=True, env=dict(os.environ, TFAM_SANDBOX=root)).stdout.decode()
            seen = {l[5:].rsplit("=", 1)[0]: l.rsplit("=", 1)[1] for l in probe_out.splitlines() if l.startswith("file:")}
            for name, content in files.items():
                self.assertEqual(seen.get(name), tfam.sha256(content), name)

    def raw(self, root: str, action: str, data: bytes = b"") -> T.Tuple[int, str]:
        env = dict(os.environ, TFAM_SANDBOX=root)
        proc = subprocess.run(["sh", str(FAMILY / "remote" / "darwin.sh"), action, "fam", "mac", "tf-fam"],
                              input=data, capture_output=True, env=env, timeout=60)
        return proc.returncode, proc.stdout.decode("utf-8", errors="replace")

    def test_cut_off_upload_installs_nothing(self) -> None:
        """A tar cut short (the ssh timed out mid-upload) or a binary that does not match its checksum
        installs nothing: on the pod a cut-off upload once left a truncated tincd in place."""
        dist = LINUX_DIST[-1]
        bins = {b: open(os.path.join(dist, b), "rb").read() for b in ("tincd", "tinc")}
        sums = "".join(f"{tfam.sha256(c)} {n}\n" for n, c in sorted(bins.items())).encode()
        whole = _tar(dict(bins, SHA256SUMS=sums))
        with tempfile.TemporaryDirectory() as root:
            rc, out = self.raw(root, "install", whole[: len(whole) * 2 // 3])
            self.assertNotEqual(rc, 0, out)
            self.assertIn("nothing installed", out)
            self.assertEqual(self.sh(root, "probe")["bin"], "-")
        with tempfile.TemporaryDirectory() as root:
            bad = dict(bins, tincd=bins["tincd"][:-1000])         # whole tar, wrong content
            rc, out = self.raw(root, "install", _tar(dict(bad, SHA256SUMS=sums)))
            self.assertNotEqual(rc, 0, out)
            self.assertIn("tincd checksum", out)
            self.assertEqual(self.sh(root, "probe")["bin"], "-")
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.sh(root, "install", whole)["bin"], f"{tfam.sha256(bins['tincd'])}:{tfam.sha256(bins['tinc'])}")

    def test_tinc_conf_has_no_address_family_default(self) -> None:
        files = tfam.render(family(), dict(KEYS, mac="Ed25519PublicKey = x"), OSES)["mac"]
        self.assertNotIn("AddressFamily", files["tinc.conf"].decode())


if __name__ == "__main__":
    unittest.main()
