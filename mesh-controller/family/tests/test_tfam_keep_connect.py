"""A deploy keeps the machine's connect state .

mesh-node's Disconnect leaves the network's service disabled (Linux: `systemctl disable --now`; macOS:
bootout + `launchctl disable`; Windows: Stop-Service + StartupType Disabled). A later tfam deploy must update
files and binary but never enable, start or restart it; the first install still enables and starts it.

- Linux: tfam.REMOTE runs in a private mount namespace (`unshare -rm`): temp folders are bind-mounted over
  /etc/tinc and /etc/systemd/system, and a stub `systemctl` first in PATH records every call and answers
  is-enabled from a state file. Nothing on this machine is touched.
- macOS: family/remote/darwin.sh in its sandbox (TFAM_SANDBOX); the file <root>/launchd-disabled stands in
  for launchd's disabled record.
- Windows: windows.ps1 has the same rule (StartType Disabled); it runs on Windows, not here.
"""
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import typing as T
import unittest

FAMILY = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

NET = "kcl"   # a network name no real machine uses

STUB = """#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1" in
  is-enabled)
    # like systemd: a unit file that was never enabled is "disabled"; no unit file: an error, no word
    if [ -f "$STUB_STATE" ]; then s=$(cat "$STUB_STATE")
    elif [ -f "/etc/systemd/system/$2.service" ]; then s=disabled
    else exit 1; fi
    echo "$s"; [ "$s" = enabled ] ;;
  is-active) exit 1 ;;
  stop) [ -z "${STUB_HANGUP:-}" ] || kill -HUP $PPID ;;   # the session ends right here
  *) exit 0 ;;
esac
"""


def _tar(files: T.Dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, content in files.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _files(version: str) -> T.Dict[str, str]:
    return {
        "tinc.conf": f"Name = x\n# {version}\n",
        "tinc-up": "#!/bin/sh\n",
        "tinc-down": "#!/bin/sh\n",
        "_unit": f"[Unit]\nDescription=tfam {NET} {version}\n",
    }


def _kv(out: str) -> T.Dict[str, str]:
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)


def _unshare_ok() -> bool:
    if not shutil.which("unshare") or not os.path.isdir("/run/systemd/system"):
        return False
    with tempfile.TemporaryDirectory() as d:
        r = subprocess.run(["unshare", "-rm", "sh", "-c", f"mount --bind {d} /etc/tinc"], capture_output=True)
        return r.returncode == 0


@unittest.skipUnless(_unshare_ok(), "needs unshare -rm, /etc/tinc and systemd on this machine")
class LinuxKeepsConnectState(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="tfam-keepconn-")
        for d in ("etc-tinc", "units", "bin"):
            os.makedirs(os.path.join(self.tmp, d))
        stub = os.path.join(self.tmp, "bin", "systemctl")
        with open(stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        os.chmod(stub, 0o755)
        self.log = os.path.join(self.tmp, "calls.log")
        self.state = os.path.join(self.tmp, "state")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def remote(self, action: str, data: bytes = b"", sent: int = 4, rc: int = 0, heard: bool = True) -> T.Dict[str, str]:
        """``sent``: how many files tfam says it sent; ``heard`` False: nobody reads what the script prints."""
        t = self.tmp
        inner = (f"mount --bind {t}/etc-tinc /etc/tinc && mount --bind {t}/units /etc/systemd/system && "
                 f'exec sh -c "$TFAM_REMOTE" tfam {action} {NET} x tf-{NET} {sent}')
        env = dict(os.environ, PATH=f"{t}/bin:" + os.environ["PATH"], STUB_LOG=self.log, STUB_STATE=self.state,
                   TFAM_REMOTE=tfam.REMOTE)
        if not heard:
            env["STUB_HANGUP"] = "1"
            inner = f"({inner}) 2>/dev/null | true; exit 0"   # "true" is gone long before the first line
        p = subprocess.run(["unshare", "-rm", "sh", "-c", inner], input=data, capture_output=True, env=env,
                           timeout=60)
        out = p.stdout.decode("utf-8", errors="replace")
        self.assertEqual(p.returncode, rc, out + p.stderr.decode("utf-8", errors="replace"))
        return _kv(out)

    def calls(self) -> T.List[str]:
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as f:
            lines = f.read().splitlines()
        os.remove(self.log)
        return lines

    def test_first_install_enables_and_starts(self) -> None:
        kv = self.remote("apply", _tar(_files("v1")))
        self.assertEqual(kv.get("restarted"), "1")
        self.assertNotEqual(kv.get("disconnected"), "1")
        calls = self.calls()
        self.assertIn(f"enable --quiet tfam-{NET}", calls)
        self.assertIn(f"restart tfam-{NET}", calls)

    def test_disconnected_stays_stopped_and_disabled(self) -> None:
        self.remote("apply", _tar(_files("v1")))
        self.calls()
        with open(self.state, "w", encoding="utf-8") as f:
            f.write("disabled")              # mesh-node: systemctl disable --now
        self.assertEqual(self.remote("probe").get("disconnected"), "1")
        self.calls()
        kv = self.remote("apply", _tar(_files("v2")))
        self.assertEqual(kv.get("disconnected"), "1")
        self.assertEqual(kv.get("restarted"), "0")
        self.assertEqual(kv.get("changed"), "2", "tinc.conf and the unit are still updated")
        calls = self.calls()
        self.assertFalse([c for c in calls if c.split()[0] in ("enable", "restart", "start")], calls)
        self.assertIn("daemon-reload", calls)
        with open(os.path.join(self.tmp, "etc-tinc", NET, "tinc.conf"), encoding="utf-8") as f:
            self.assertIn("v2", f.read())

    def test_connected_and_stopped_is_still_started(self) -> None:
        """Enabled but not running (a crash, a reboot race): a deploy starts it, as before."""
        self.remote("apply", _tar(_files("v1")))
        with open(self.state, "w", encoding="utf-8") as f:
            f.write("enabled")
        self.calls()
        kv = self.remote("apply", _tar(_files("v1")))
        self.assertEqual(kv.get("restarted"), "1")
        self.assertEqual(kv.get("disconnected", "0"), "0")

    # -- the ssh session may run through the very tincd that stops

    def test_a_lost_session_never_leaves_tinc_stopped(self) -> None:
        for heard in (True, False):
            self.remote("apply", _tar(_files("v1")))
            self.calls()
            with open(self.state, "w", encoding="utf-8") as f:
                f.write("enabled")
            self.remote("apply", _tar(_files("v2")), heard=heard)
            self.assertEqual([c for c in self.calls() if c.split()[0] in ("stop", "restart")], [f"restart tfam-{NET}"])
            os.remove(self.state)
            shutil.rmtree(os.path.join(self.tmp, "etc-tinc", NET))

    def test_a_cut_off_upload_changes_nothing(self) -> None:
        self.remote("apply", _tar(_files("v1")))
        self.calls()
        whole, few = _tar(_files("v2")), dict(list(_files("v2").items())[:2])
        for data in (_tar(few), whole[:1300], b""):   # between two files; in the middle of one; nothing came
            self.assertIn("nothing changed", self.remote("apply", data, rc=1)["error"])
            self.assertFalse([c for c in self.calls() if c.split()[0] != "is-enabled"])
        for name, text in _files("v1").items():
            if name != "_unit":
                with open(os.path.join(self.tmp, "etc-tinc", NET, name), encoding="utf-8") as f:
                    self.assertEqual(f.read(), text)


LINUX_DIST = sorted(pathlib.Path(tfam.DIST_ROOT).glob("*/linux-x86_64"))


class DarwinKeepsConnectState(unittest.TestCase):
    def sh(self, root: str, action: str, data: bytes = b"") -> T.Dict[str, str]:
        p = subprocess.run(["sh", str(FAMILY / "remote" / "darwin.sh"), action, NET, "mac", f"tf-{NET}"],
                           input=data, capture_output=True, env=dict(os.environ, TFAM_SANDBOX=root), timeout=60)
        out = p.stdout.decode("utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, out + p.stderr.decode("utf-8", errors="replace"))
        return _kv(out)

    def test_disconnected_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            first = self.sh(root, "apply", _tar(_files("v1")))
            self.assertNotEqual(first.get("disconnected"), "1")
            pathlib.Path(root, "launchd-disabled").touch()       # mesh-node: launchctl disable
            self.assertEqual(self.sh(root, "probe").get("disconnected"), "1")
            kv = self.sh(root, "apply", _tar(_files("v2")))
            self.assertEqual(kv.get("disconnected"), "1")
            self.assertEqual(kv.get("restarted"), "0")
            self.assertNotIn("service", kv, "no bootstrap attempt at all")
            self.assertIn("v2", pathlib.Path(root, "etc/tinc", NET, "tinc.conf").read_text(encoding="utf-8"))

    def test_first_install_ignores_a_stale_disabled_record(self) -> None:
        """A label disabled long ago, with no plist on disk yet: the first install still starts it."""
        with tempfile.TemporaryDirectory() as root:
            pathlib.Path(root, "launchd-disabled").touch()
            kv = self.sh(root, "apply", _tar(_files("v1")))
            self.assertNotEqual(kv.get("disconnected"), "1")
            self.assertEqual(kv.get("restarted"), "1")


class WindowsScriptHasTheRule(unittest.TestCase):
    """windows.ps1 runs on Windows; here only its text: the disconnected branch comes before any start."""

    def test_order(self) -> None:
        s = (FAMILY / "remote" / "windows.ps1").read_text(encoding="utf-8")
        self.assertIn("$s.StartType -eq 'Disabled'", s)
        d = s.index("} elseif (Disconnected) {")
        self.assertLess(d, s.index("} elseif (-not (Service)) {"))
        self.assertLess(d, s.index("} elseif ($changed -gt 0"))
        self.assertIn("if (Disconnected) { 'disconnected=1' } else { 'disconnected=0' }", s)


if __name__ == "__main__":
    unittest.main()
