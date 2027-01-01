"""`plan` says what `apply` does with files in hosts/ that the family does not have (2026-12-16).

apply removes only what an earlier deploy wrote (.tfam-managed). plan used to announce every extra file as removed,
with a restart, for ever: a hand-made hosts/mid.bak was never removed, and the deploy did not restart for it.
"""
import io
import os
import pathlib
import subprocess
import sys
import tarfile
import tempfile
import typing as T
import unittest

FAMILY = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FAMILY))
import tfam  # noqa: E402

NET = "ffl"   # a network name no real machine uses
BASE = {"tinc.conf": "Name = mac\n", "tinc-up": "#!/bin/sh\n", "tinc-down": "#!/bin/sh\n", "hosts/mid": "Port = 1\n",
        "_unit": "<plist/>\n"}


def _tar(files: T.Dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class ForeignFiles(unittest.TestCase):
    def sh(self, root: str, action: str, data: bytes = b"") -> T.List[str]:
        p = subprocess.run(["sh", str(FAMILY / "remote" / "darwin.sh"), action, NET, "mac", f"tf-{NET}"], input=data,
                           capture_output=True, env=dict(os.environ, TFAM_SANDBOX=root), timeout=60)
        out = p.stdout.decode("utf-8", errors="replace")
        self.assertEqual(p.returncode, 0, out + p.stderr.decode("utf-8", errors="replace"))
        return out.splitlines()

    def probe(self, root: str) -> tfam.Probe:
        out = self.sh(root, "probe")
        files = dict(l[len("file:"):].rsplit("=", 1) for l in out if l.startswith("file:"))
        return tfam.Probe(T.cast(tfam.Host, None), True, files=files,
                          managed=frozenset(l[len("managed:"):] for l in out if l.startswith("managed:")))

    def test_plan_names_exactly_what_apply_removes(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            self.sh(root, "apply", _tar(dict(BASE, **{"hosts/gone": "Port = 2\n"})))
            conf = next(p.parent for p in pathlib.Path(root).rglob("tinc.conf"))
            (conf / "hosts" / "mid.bak").write_text("by hand\n", encoding="utf-8")

            self.assertEqual(tfam.stale_files(self.probe(root), BASE), (["hosts/gone"], ["hosts/mid.bak"]))
            out = self.sh(root, "apply", _tar(BASE))
            self.assertEqual([l for l in out if l.startswith("removed=")], ["removed=hosts/gone"])
            self.assertTrue((conf / "hosts" / "mid.bak").exists())

            self.assertEqual(tfam.stale_files(self.probe(root), BASE), ([], ["hosts/mid.bak"]))
            self.assertIn("changed=0", self.sh(root, "apply", _tar(BASE)), "nothing to do: no restart for the .bak")

    def test_nothing_is_stale_on_a_host_no_deploy_has_touched(self) -> None:
        pr = tfam.Probe(T.cast(tfam.Host, None), True, files={"hosts/old": "0", "_unit": "0"})
        self.assertEqual(tfam.stale_files(pr, BASE), ([], ["hosts/old"]))


if __name__ == "__main__":
    unittest.main()
