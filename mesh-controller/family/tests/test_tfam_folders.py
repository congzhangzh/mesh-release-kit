"""Where tfam and tdiag keep their files: a private data folder, moved by TFAM_DIST, TFAM_STATE and TDIAG_ROOT."""
from __future__ import annotations

import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
FAMILY = """
net = lab
first = lab1
ipv4 = 10.213.0.0/16
lab1 1 h1 192.0.2.1 on
lab2 2 h2 - auto
"""


class Folders(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        self.family = self.home / "lab.family"
        self.family.write_text(FAMILY, encoding="utf-8")

    def run_it(self, *args: str, **more: str) -> "subprocess.CompletedProcess[str]":
        env = {k: v for k, v in os.environ.items() if k not in ("TFAM_DIST", "TFAM_STATE", "TDIAG_ROOT", "XDG_DATA_HOME")}
        env.update(HOME=str(self.home), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", **more)
        return subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)

    def check(self, **more: str) -> "subprocess.CompletedProcess[str]":
        return self.run_it(str(ROOT / "family" / "tfam.py"), "check", str(self.family), **more)

    def test_the_default_is_printed_and_check_makes_nothing(self) -> None:
        got = self.check()
        data = self.home / ".local" / "share" / "mesh-controller"
        self.assertEqual(got.returncode, 0, got.stdout + got.stderr)
        self.assertIn(f"(state: {data / 'family' / 'lab'}, dist: {data / 'dist'})", got.stdout)
        self.assertFalse(data.exists())

    def test_xdg_data_home(self) -> None:
        self.assertIn(f"(state: {self.home / 'x' / 'mesh-controller' / 'family' / 'lab'},", self.check(XDG_DATA_HOME=str(self.home / "x")).stdout)
        self.assertIn(f"(state: {self.home / '.local'}", self.check(XDG_DATA_HOME="relative").stdout)

    def test_the_next_command_names_the_same_folders(self) -> None:
        code = "import sys; sys.path.insert(0, sys.argv[1]); import tfam; print(tfam.next_steps('plan', 'my.family', True)[0])"
        (self.home / "my state").mkdir()
        plain = self.run_it("-c", code, str(ROOT / "family")).stdout
        self.assertIn("apply with: mesh-controller ", plain)
        moved = self.run_it("-c", code, str(ROOT / "family"), TFAM_STATE=str(self.home / "my state")).stdout
        self.assertIn(f"apply with: TFAM_STATE='{self.home / 'my state'}' mesh-controller ", moved)

    def test_a_variable_wins_and_its_folder_must_exist(self) -> None:
        (self.home / "mine").mkdir()
        self.assertIn(f"(state: {self.home / 'mine' / 'lab'},", self.check(TFAM_STATE=str(self.home / "mine")).stdout)
        for variable in ("TFAM_STATE", "TFAM_DIST"):
            got = self.check(**{variable: str(self.home / "mien")})
            self.assertEqual(got.returncode, 1)
            self.assertIn(f"{variable} names a folder that does not exist: {self.home / 'mien'}", got.stderr)
        got = self.run_it(str(ROOT / "diag" / "tdiag.py"), "history", str(self.family), TDIAG_ROOT=str(self.home / "mien"))
        self.assertIn(f"TDIAG_ROOT names a folder that does not exist: {self.home / 'mien'}", got.stderr)
        self.assertFalse((self.home / "mien").exists())

    @unittest.skipIf(os.name == "nt", "no such rights on Windows")
    def test_new_folders_are_private(self) -> None:
        code = ("import sys, os; sys.path.insert(0, sys.argv[1]); os.umask(0); import tfam; "
                "fam, errors = tfam.parse_family('lab', open(sys.argv[2], encoding='utf-8').read()); print(tfam.state_dir(fam))")
        got = self.run_it("-c", code, str(ROOT / "family"), str(self.family))
        path = pathlib.Path(got.stdout.strip())
        self.assertTrue(path.is_dir(), got.stderr)
        self.private(path)

    def private(self, path: pathlib.Path) -> None:
        while path != self.home:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
            path = path.parent

    @unittest.skipIf(os.name == "nt", "no such rights on Windows")
    def test_the_history_is_private_too(self) -> None:
        root = self.home / "data" / "diag"
        code = ("import sys, os; sys.path.insert(0, sys.argv[1]); os.umask(0); import history; "
                "print(history.Recorder(sys.argv[2], 'lab', 'web')._take_lock())")
        got = self.run_it("-c", code, str(ROOT / "diag"), str(root))
        self.assertEqual(got.stdout.strip(), "True", got.stderr)
        self.private(root / "lab" / "history")


if __name__ == "__main__":
    unittest.main()
