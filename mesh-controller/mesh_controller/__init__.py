"""mesh-controller: describe all computers of a mesh in one file, see what would change, apply it, watch every link.

    mesh-controller check    FAMILY     is the file right? (--probe: and is every computer reached? changes nothing)
    mesh-controller plan     FAMILY     what would change on each (changes nothing)
    mesh-controller deploy   FAMILY     change it: only what differs
    mesh-controller status   FAMILY     does it run, and do they answer each other?

    mesh-controller snapshot FAMILY     how every computer reaches every other one, and what is wrong (--json: as data)
    mesh-controller watch    FAMILY     the same as live text
    mesh-controller tui      FAMILY     live tables in the terminal
    mesh-controller web      FAMILY     live page on http://127.0.0.1:8790/
    mesh-controller history  FAMILY     what changed, and when
    mesh-controller diff     FAMILY A B what differs between two snapshots or times
    mesh-controller buildinfo FAMILY    which version runs where

    mesh-controller window  [FAMILY]    check, plan, deploy and status in a window

Each of them has its own help: mesh-controller <command> --help"""
from __future__ import annotations

import importlib
import os
import sys

__version__ = "20270101.1"

# command -> the program that does it, and whether that program wants the command's own name first
PROGRAMS = {
    **{c: ("family", "tfam", True) for c in ("check", "plan", "deploy", "status")},
    **{c: ("diag", "tdiag", True) for c in ("snapshot", "watch", "history", "diff", "buildinfo")},
    "tui": ("diag", "tui", False), "web": ("diag", "web", False), "window": ("console", "console", False),
}


def main() -> int:
    args = sys.argv[1:]
    if args in (["--version"], ["-V"]):
        print(f"mesh-controller {__version__}")
        return 0
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0 if args else 2
    if args[0] not in PROGRAMS:
        print(f"mesh-controller: no command {args[0]!r}; they are: {', '.join(PROGRAMS)}", file=sys.stderr)
        return 2
    folder, name, keeps = PROGRAMS[args[0]]
    here = os.path.dirname(os.path.abspath(__file__))
    root = here if os.path.isdir(os.path.join(here, "family")) else os.path.dirname(here)   # installed, or in a clone
    sys.path.insert(0, os.path.join(root, folder))
    return importlib.import_module(name).main(args if keeps else args[1:]) or 0
