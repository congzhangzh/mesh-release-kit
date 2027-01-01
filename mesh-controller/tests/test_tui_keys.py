"""The live curses TUI, driven in a pseudo-terminal: do ←/→ and h/l switch the observer?

Runs diag/tui.py for real (curses, keypad, getch) in a pty with TERM=vt100, with tdiag.Live
replaced by a fake that serves a canned 3-observer state (no ssh, no lab). A tiny VT100 screen
model turns curses' output back into rows of text, so the test reads the screen as a person would.

    python3 -I -X warn_default_encoding -W error::EncodingWarning -m unittest discover -s tests -p "test_*.py"
"""
from __future__ import annotations

import fcntl
import os
import pathlib
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

KIT = pathlib.Path(__file__).resolve().parent.parent
ROWS, COLS = 50, 170

# The child: tui.main() with a fake Live serving three observers' views.
CHILD = r'''
import sys
sys.path.insert(0, sys.argv[1])
import tdiag, tui

def frame(me, peers):
    lines = ["### meta", f"hostname={me}", "time=1700000000", "tinc=tinc version 1.1", "### nodes"]
    for name, i in [("lab1", 1), ("lab2", 2), ("lab3", 3)]:
        if name == me:
            lines.append(f"{name} id 0{i} at MYSELF port 655 cipher 0 digest 0 maclength 0 compression 0 options 700000c "
                         f"status 0018 nexthop - via {name} distance 0 pmtu 1518 (min 0 max 1518) rx 0 0 tx 0 0")
        else:
            lines.append(f"{name} id 0{i} at 192.0.2.{i} port 655 cipher 0 digest 0 maclength 0 compression 0 "
                         f"options 700000c status 0892 nexthop {name} via {name} distance 1 pmtu 1451 (min 1451 max 1451) "
                         f"rx 1 100 tx 1 100 rtt 0.{i}00")
    lines += ["### edges", "### subnets", "### connections", "### end"]
    return "\n".join(lines)

class FakeLive:
    def __init__(self, acc, interval, on_change):
        self.acc = acc
    def start(self): pass
    def close(self): pass
    def state(self):
        views = {n: tdiag.parse_frame(n, frame(n, None)) for n in ("lab1", "lab2", "lab3")}
        return tdiag.summarize(self.acc, views)

tdiag.Live = FakeLive
sys.exit(tui.main([sys.argv[2], "--interval", "1"]))
'''


class Screen:
    """Just enough VT100 for ncurses with TERM=vt100: cup, el, ed, cursor moves, SGR ignored."""

    CSI = re.compile(rb"\x1b\[([?0-9;]*)([A-Za-z@])")

    def __init__(self, rows: int, cols: int):
        self.rows, self.cols = rows, cols
        self.buf = [[" "] * cols for _ in range(rows)]
        self.y = self.x = 0
        self.pending = b""

    def feed(self, data: bytes) -> None:
        data = self.pending + data
        self.pending = b""
        i = 0
        while i < len(data):
            c = data[i]
            if c == 0x1B:
                m = self.CSI.match(data, i)
                if m:
                    self._csi(m.group(1).decode("ascii"), m.group(2).decode("ascii"))
                    i = m.end()
                    continue
                if i + 1 >= len(data) or (data[i + 1] in b"()" and i + 2 >= len(data)) or (
                        data[i + 1:i + 2] == b"[" and not self.CSI.match(data, i)):
                    self.pending = data[i:]  # incomplete sequence: wait for more bytes
                    return
                nxt = data[i + 1]
                i += 3 if nxt in b"()" else 2  # charset designation takes one more byte; =, >, 7, 8, M ignored
                continue
            if c == 0x0D:
                self.x = 0
            elif c == 0x0A:
                self.y = min(self.rows - 1, self.y + 1)
            elif c == 0x08:
                self.x = max(0, self.x - 1)
            elif c == 0x09:
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif c >= 0x20:
                # UTF-8: decode one character
                n = 1 if c < 0x80 else 2 if c < 0xE0 else 3 if c < 0xF0 else 4
                if i + n > len(data):
                    self.pending = data[i:]
                    return
                ch = data[i:i + n].decode("utf-8", errors="replace")
                if self.x < self.cols:
                    self.buf[self.y][self.x] = ch
                self.x += 1
                i += n
                continue
            i += 1

    def _csi(self, params: str, final: str) -> None:
        nums = [int(p) if p.isdigit() else 0 for p in params.lstrip("?").split(";")] if params else []
        n = (nums[0] if nums and nums[0] else 1)
        if final in "Hf":
            self.y = min(self.rows - 1, max(0, (nums[0] if nums and nums[0] else 1) - 1))
            self.x = min(self.cols - 1, max(0, (nums[1] if len(nums) > 1 and nums[1] else 1) - 1))
        elif final == "J":
            mode = nums[0] if nums else 0
            if mode == 2:
                self.buf = [[" "] * self.cols for _ in range(self.rows)]
            else:
                self.buf[self.y][self.x:] = [" "] * (self.cols - self.x)
                for r in range(self.y + 1, self.rows):
                    self.buf[r] = [" "] * self.cols
        elif final == "K":
            self.buf[self.y][self.x:] = [" "] * (self.cols - self.x)
        elif final == "A":
            self.y = max(0, self.y - n)
        elif final == "B":
            self.y = min(self.rows - 1, self.y + n)
        elif final == "C":
            self.x = min(self.cols - 1, self.x + n)
        elif final == "D":
            self.x = max(0, self.x - n)
        # m (SGR), r (scroll region), h/l (modes): no effect on the text

    def line(self, y: int) -> str:
        return "".join(self.buf[y]).rstrip()

    def text(self) -> str:
        return "\n".join(self.line(y) for y in range(self.rows))


class TuiKeys(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        access = pathlib.Path(self.tmp.name) / "access"
        access.write_text("net = lab\nroot lab1\nroot lab2\nroot lab3\n", encoding="utf-8")
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        env = dict(os.environ, TERM="vt100", LINES=str(ROWS), COLUMNS=str(COLS), PYTHONUTF8="1",
                   TDIAG_ROOT=self.tmp.name, ESCDELAY="200")
        self.proc = subprocess.Popen([sys.executable, "-I", "-c", CHILD, str(KIT / "diag"), str(access)],
                                     stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        self.master = master
        self.screen = Screen(ROWS, COLS)
        self.settle()

    def tearDown(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(5)
        os.close(self.master)
        self.tmp.cleanup()

    def settle(self, quiet: float = 0.5, limit: float = 5.0) -> None:
        """Read the pty until it has been quiet for `quiet` seconds."""
        end = time.monotonic() + limit
        last = time.monotonic()
        while time.monotonic() < end:
            r, _, _ = select.select([self.master], [], [], 0.05)
            if r:
                try:
                    data = os.read(self.master, 65536)
                except OSError:
                    return  # child gone
                if not data:
                    return
                self.screen.feed(data)
                last = time.monotonic()
            elif time.monotonic() - last >= quiet:
                return

    def observer(self) -> str:
        m = re.search(r"\[(\w+)\]", self.screen.line(0))
        self.assertIsNotNone(m, f"no selected observer on the title row:\n{self.screen.text()}")
        return m.group(1)  # type: ignore[union-attr]

    def press(self, key: bytes) -> str:
        os.write(self.master, key)
        self.settle()
        return self.observer()

    def test_arrows_and_hl_switch_observer(self) -> None:
        self.assertEqual(self.observer(), "lab1")
        self.assertIn("NODES  (as seen by lab1)", self.screen.text())
        self.assertEqual(self.press(b"\x1bOC"), "lab2")   # → in keypad mode (what curses asked for)
        self.assertIn("NODES  (as seen by lab2)", self.screen.text())
        self.assertEqual(self.press(b"\x1bOC"), "lab3")
        self.assertEqual(self.press(b"\x1bOC"), "lab1")   # wraps
        self.assertEqual(self.press(b"\x1bOD"), "lab3")   # ← wraps back
        self.assertEqual(self.press(b"l"), "lab1")
        self.assertEqual(self.press(b"h"), "lab3")
        self.assertIsNone(self.proc.poll(), "TUI exited during the key presses")

    def test_csi_arrows_do_not_quit(self) -> None:
        # Terminals that ignore keypad mode send ESC [ C. It must switch, never read as ESC (quit).
        self.assertEqual(self.press(b"\x1b[C"), "lab2")
        self.assertEqual(self.press(b"\x1b[D"), "lab1")
        self.assertIsNone(self.proc.poll(), "TUI quit on a CSI arrow")
        # and the screen keeps refreshing without a key (frame age grows every second)
        before = re.findall(r"(\d+)s\b", self.screen.text())
        time.sleep(1.6)
        self.settle()
        after = re.findall(r"(\d+)s\b", self.screen.text())
        self.assertTrue(before and after and after != before, f"no refresh after an escape sequence: {before} {after}")

    def test_h_toggles_full_history(self) -> None:
        self.assertIn("HISTORY  (last 8 changes", self.screen.text())  # the section under FINDINGS
        os.write(self.master, b"H")
        self.settle()
        self.assertIn("HISTORY (newest first)", self.screen.line(0))
        self.assertIn("(no changes recorded yet)", self.screen.text())
        os.write(self.master, b"H")
        self.settle()
        self.assertEqual(self.observer(), "lab1")  # back to the tables, observer kept

    def test_q_quits(self) -> None:
        os.write(self.master, b"q")
        self.assertEqual(self.proc.wait(5), 0)


if __name__ == "__main__":
    unittest.main()
