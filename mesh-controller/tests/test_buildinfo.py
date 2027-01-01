"""Build fingerprint: a tincd sha256 maps to the dist (and mesh-tinc commit) it came from."""

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "diag"))
import tdiag  # noqa: E402


class BuildInfoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old_root = tdiag.tfam.DIST_ROOT
        tdiag.tfam.DIST_ROOT = self.tmp.name
        tdiag._BUILDS.clear()
        for version, plat, name, sha in (("20261128-aaa0a023", "linux-x86_64", "tincd", "a" * 64),
                                         ("20261128-aaa0a023", "windows-x86_64", "tincd.exe", "b" * 64),
                                         ("20261127-ea9f8914.replaced-x", "linux-x86_64", "tincd", "c" * 64)):
            d = os.path.join(self.tmp.name, version, plat)
            os.makedirs(d)
            with open(os.path.join(d, "SHA256SUMS"), "w", encoding="utf-8") as f:
                f.write(f"{sha}  {name}\n{'d' * 64}  tinc\n")
            with open(os.path.join(d, "BUILDINFO"), "w", encoding="utf-8") as f:
                f.write(f"sha={version.split('-')[1][:8]}0000\ndate=2026-11-28T07:33:04-0500\n")

    def tearDown(self) -> None:
        tdiag.tfam.DIST_ROOT = self.old_root
        tdiag._BUILDS.clear()
        self.tmp.cleanup()

    def test_known_linux_and_windows(self) -> None:
        b = tdiag.build_of("a" * 64)
        self.assertEqual((b["dist"], b["platform"], b["source_commit"]), ("20261128-aaa0a023", "linux-x86_64", "aaa0a0230000"))
        self.assertEqual(tdiag.build_of("b" * 64)["platform"], "windows-x86_64")

    def test_unknown_empty_and_replaced(self) -> None:
        self.assertIsNone(tdiag.build_of("e" * 64))   # not one of our builds
        self.assertIsNone(tdiag.build_of(""))         # older collector / no tincd
        self.assertIsNone(tdiag.build_of("c" * 64))   # a replaced dist never counts
        self.assertIsNone(tdiag.build_of("d" * 64))   # the tinc (ctl) binary is not tincd

    def test_buildinfo_shape(self) -> None:
        state = {"net": "lab", "time": 1, "kit": "abc1234",
                 "hosts": {"lab1": {"self": "lab1", "hostname": "h", "tinc": "tinc version 1.1pre18",
                                    "tincd_sha256": "a" * 64, "build": tdiag.build_of("a" * 64)}}}
        bi = tdiag.buildinfo(state)
        self.assertEqual(bi["schema"], 1)
        self.assertEqual(bi["hosts"]["lab1"]["build"]["dist"], "20261128-aaa0a023")
        self.assertIn("mesh-tinc aaa0a023", tdiag.buildinfo_text(bi))


if __name__ == "__main__":
    unittest.main()
