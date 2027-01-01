"""dist = latest: the newest build wins, not the larger SHA on the same day.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s family/tests -p "test_*.py"
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import tfam  # noqa: E402


def make(root: str, version: str, plat: str, date: str = "", mtime: float = 0.0) -> str:
    path = os.path.join(root, version, plat)
    os.makedirs(path)
    names = ("tincd.exe", "tinc.exe") if plat.startswith("windows") else ("tincd", "tinc")
    for name in names:
        with open(os.path.join(path, name), "wb") as file:
            file.write(b"x")
    if date:
        with open(os.path.join(path, "BUILDINFO"), "w", encoding="utf-8") as file:
            file.write(f"ref=x\nsha=y\ndate={date}\n")
    if mtime:
        os.utime(path, (mtime, mtime))
    return path


class Latest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(tfam, "DIST_ROOT", self.tmp.name)
        patch.start()
        self.addCleanup(patch.stop)
        self.fam = tfam.Family(path="x", dist="latest")

    def pick(self, os_name: str = "Linux", arch: str = "x86_64") -> str:
        return os.path.basename(os.path.dirname(tfam.dist_dir(self.fam, os_name, arch)))

    def test_same_day_newer_build_wins_over_larger_sha(self) -> None:
        make(self.tmp.name, "20261128-ea9f8914", "linux-x86_64", "2026-11-28T07:13:24-0500")
        make(self.tmp.name, "20261128-aaa0a023", "linux-x86_64", "2026-11-28T07:33:04-0500")
        self.assertEqual(self.pick(), "20261128-aaa0a023")

    def test_later_day_wins_whatever_the_time(self) -> None:
        make(self.tmp.name, "20261127-ffffffff", "linux-x86_64", "2026-11-27T23:59:59-0500")
        make(self.tmp.name, "20261128-00000000", "linux-x86_64", "2026-11-28T00:00:01-0500")
        self.assertEqual(self.pick(), "20261128-00000000")

    def test_the_package_s_versions_are_numbers(self) -> None:
        for version, built in (("20261231-ffffffff", "08:00"), ("20270101.10", "06:00"), ("20270101.9", "07:00")):
            make(self.tmp.name, version, "linux-x86_64", f"2027-01-01T{built}:00+0000")
        self.assertEqual(self.pick(), "20270101.10")

    def test_time_zones_compare_as_instants(self) -> None:
        make(self.tmp.name, "20261128-bbbbbbbb", "linux-x86_64", "2026-11-28T08:00:00+0100")  # 07:00 UTC
        make(self.tmp.name, "20261128-aaaaaaaa", "linux-x86_64", "2026-11-28T03:00:00-0500")  # 08:00 UTC
        self.assertEqual(self.pick(), "20261128-aaaaaaaa")

    def test_no_buildinfo_falls_back_to_mtime(self) -> None:
        now = time.time()
        make(self.tmp.name, "20261128-ffffffff", "macos-arm64", mtime=now - 600)
        make(self.tmp.name, "20261128-11111111", "macos-arm64", mtime=now)
        self.assertEqual(self.pick("Darwin", "arm64"), "20261128-11111111")

    def test_only_versions_that_have_the_platform(self) -> None:
        make(self.tmp.name, "20261128-ea9f8914", "windows-x86_64", "2026-11-28T09:00:00-0500")
        make(self.tmp.name, "20261128-aaa0a023", "linux-x86_64", "2026-11-28T07:33:04-0500")
        self.assertEqual(self.pick(), "20261128-aaa0a023")
        self.assertEqual(self.pick("Windows", "AMD64"), "20261128-ea9f8914")

    def test_replaced_dirs_are_ignored(self) -> None:
        make(self.tmp.name, "20261128-aaa0a023", "linux-x86_64", "2026-11-28T07:00:00-0500")
        make(self.tmp.name, "20261128-bbbbbbbb", "linux-x86_64.replaced-20261128-080000", "2026-11-28T08:00:00-0500")
        self.assertEqual(self.pick(), "20261128-aaa0a023")


if __name__ == "__main__":
    unittest.main()
