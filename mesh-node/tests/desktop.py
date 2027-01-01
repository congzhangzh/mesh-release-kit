"""One way for every window test to get its window, and to skip, with the reason in words, where none can be seen."""
from __future__ import annotations

import os
import sys
import time
import typing as T
import unittest


def open_root(test: unittest.TestCase) -> T.Any:
    """A Tk window that is really on a screen. The caller destroys it."""
    if sys.platform == "darwin" and os.environ.get("SSH_CONNECTION"):
        test.skipTest("over ssh a Mac shows these windows on its owner's desktop")
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as ex:   # noqa: BLE001 - no tkinter, or no display
        test.skipTest(f"no window here: {ex}")
    deadline = time.monotonic() + 3
    while not root.winfo_viewable() and time.monotonic() < deadline:
        root.update()
        time.sleep(0.01)
    if not root.winfo_viewable():
        root.destroy()
        test.skipTest("a window opened here is never seen (an ssh session on Windows has no desktop)")
    return root
