"""mesh-node-cli: this machine's tinc from the command line (run with sudo / as admin to change it)."""
from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
import typing as T

from . import __version__, core, networks, speed, tools


def _confirm(question: str, expect: str, assume_yes: bool) -> bool:
    """Ask in the terminal; only the exact answer ``expect`` goes on (a typed word, not a reflex Enter)."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        raise core.MeshNodeError("needs a confirmation: run it in a terminal, or pass --yes (for scripts)")
    return input(f"{question} ").strip() == expect


def cmd_status(m: core.Machine, args: argparse.Namespace) -> int:
    s = core.status(m)
    if args.json:
        print(json.dumps(core.status_dict(s), indent=2))
        return 0 if s.running else 1
    print(f"network   {s.net} (this machine: {s.me})")
    print(f"tinc      {networks.running_words(m, s)}, {s.version}")
    print(f"family    {s.family} (from {s.family_from})")
    po = core.pathorder_supported(m)
    if s.order:
        print(f"order     {', '.join(s.order)} (from {s.order_from}; control link: TCP on the families listed)")
    elif po:
        entries, what = core.shown_order(s)
        print(f"order     {', '.join(entries)} ({what}; nothing set: mesh-node-cli order ... to change)")
    else:
        print("order     " + {True: "none set (this tinc knows PathOrder: mesh-node-cli order ...)",
                              False: "not supported by this tinc", None: "unknown (tincd could not be read)"}[po])
    for line in s.warnings + core.shadowed(m, core.own_text(m)):
        print(f"WARNING   {line}")
    ok = core.confd_supported(m)
    print("conf.d    " + {True: "supported", False: "NOT supported by this tinc: af and restore refuse until tinc is updated",
                          None: "unknown (tinc could not be run)"}[ok])
    if not s.running:
        print(f"rights    {core.rights_hint(m, 'status')}" if s.denied else f"error     {s.error}")
        return 1
    if not s.peers:
        print("peers     none reachable")
        return 0
    width = max(len(p.name) for p in s.peers)
    suite = max([len(p.cipher) for p in s.peers] + [6])
    print(f"{'peer':{width}}  {'path now':14}  {'delay':>9}  {'cipher':{suite}}  {'address':40}  pair settings (read-only)")
    for p in s.peers:
        pair = ", ".join(f"{k}={v}" for k, v in p.settings.items()) or "-"
        if p.path_list.startswith("host:") or "!" in p.path_list:   # a per-peer list, or one tinc ignored
            pair += f"  [list {p.path_list}]"
        print(f"{p.name:{width}}  {p.path:14}  {p.delay:>9}  {p.cipher or '-':{suite}}  {p.address:40}  {pair}")
    return 0


def _pings(m: core.Machine, s: core.Status, peer: T.Optional[str], count: int) -> T.List[tools.Ping]:
    known = tools.known_peers(m)
    if peer and peer not in known and peer != s.me:
        raise core.MeshNodeError(f"no peer {peer!r} in {m.net} (peers: {', '.join(known) or 'none'})")
    if not s.running and not s.denied:
        raise core.MeshNodeError(f"tinc is not running, so no peer can answer: {s.error}")
    reachable = {p.name for p in s.peers} | {s.me} if s.running else None
    return tools.ping(m, [peer] if peer else known, reachable, count)


def cmd_ping(m: core.Machine, args: argparse.Namespace) -> int:
    results = _pings(m, core.status(m), args.peer, args.count)
    if not results:
        print("no peers")
        return 1
    width = max(len(r.peer) for r in results)
    wide = max(len(r.address) for r in results)
    for r in results:
        if not r.address:
            print(f"{r.peer:{width}}  {r.reason}")
            continue
        less = "<" if r.below else ""
        times = (f"  min {less}{min(r.rtts_ms):.1f}  avg {less}{sum(r.rtts_ms) / len(r.rtts_ms):.1f}  "
                 f"max {max(r.rtts_ms):.1f} ms" if r.rtts_ms else "")
        print(f"{r.peer:{width}}  {r.address:{wide}}  {r.received}/{r.sent} answered{times}" + (f"  ({r.reason})" if r.reason else ""))
    return 0 if all(r.ok for r in results) else 1


def cmd_log(m: core.Machine, args: argparse.Namespace) -> int:
    if args.export:
        s = core.status(m)
        pings = _pings(m, s, None, tools.PING_COUNT) if args.ping and (s.running or s.denied) else []
        print(f"saved {tools.export(m, args.export, s, pings)} (it names your peers' addresses: share it with care)")
        return 0
    where, lines = tools.log_tail(m, args.lines)
    print(f"# {where}, last {len(lines)} line(s)")
    print("\n".join(lines))
    return 0


def _screen(table: speed.Table, head: str, foot: str) -> None:
    """Draw over the last drawing, from the top left corner, as large as the terminal is now."""
    size = shutil.get_terminal_size()
    room = max(20, size.columns - 1)
    lines = [*textwrap.wrap(head, room), "", *speed.lines(table, room), "", *textwrap.wrap(foot, room)]
    print("\x1b[H" + "".join(f"{line[:room]}\x1b[K\n" for line in lines[:size.lines - 1]) + "\x1b[J", end="", flush=True)


def cmd_speed(m: core.Machine, args: argparse.Namespace) -> int:
    try:
        return _speed(m, args.json)
    except KeyboardInterrupt:   # the way to end it
        print()
        return 0 if sys.stdout.isatty() and not args.json else 130


def _speed(m: core.Machine, as_json: bool) -> int:
    head = f"{m.net}: speed in Mbit/s"
    if as_json or not sys.stdout.isatty():
        table = speed.once(m, "speed")
        if as_json:
            print(json.dumps({"net": m.net, **speed.as_dict(table)}, indent=2))
        else:
            print("\n".join([f"{head}, measured over {table.measured():.1f} s (in a terminal: live)", *speed.lines(table)]))
        return 0
    table, said = speed.Table(), ""
    started = time.monotonic()
    table.add(speed.look(m, "speed"))   # an error here ends the command: there is nothing to show yet
    if os.name == "nt":
        os.system("")   # switches a Windows console to the drawing codes below
    print("\n" * shutil.get_terminal_size().lines, end="")   # what is on the screen moves up and is not lost
    head += f"; fastest since {time.strftime('%H:%M:%S')}; Ctrl-C ends it"
    while True:
        wait = table.waits()
        _screen(table, head, said or (f"not full yet: {wait}" if wait else ""))
        time.sleep(max(0.0, started + speed.EVERY - time.monotonic()))
        started = time.monotonic()
        try:
            table.add(speed.look(m, "speed"))
            said = ""
        except core.NoPermission:
            raise
        except core.MeshNodeError as ex:
            said = speed.silent(ex)


def cmd_retry(m: core.Machine, args: argparse.Namespace) -> int:
    ok, msg = tools.retry(m)
    print(msg)
    return 0 if ok else 2


def _apply_and_restart(m: core.Machine, new: str, command: str, no_restart: bool) -> int:
    v = core.apply_text(m, new, command)
    print(f"saved the previous file as version {v.number}; {v.change}")
    if no_restart:
        print("not restarted (--no-restart): tinc reads it at its next start")
        return 0
    ok, msg = core.restart(m)
    print(msg)
    return 0 if ok else 2


def cmd_af(m: core.Machine, args: argparse.Namespace) -> int:
    new = core.render_af(m, args.family)
    warning = core.af_warning(m, args.family)
    if new == core.own_text(m):
        print(f"already {args.family}; nothing to do")
        if warning:
            print(f"WARNING: {warning}")
        return 0
    rc = _apply_and_restart(m, new, f"af {args.family}", args.no_restart)
    if warning:
        print(f"WARNING: {warning}")
    return rc


def cmd_order(m: core.Machine, args: argparse.Namespace) -> int:
    if not args.entries:
        w = core.order_winner(m)
        if w:
            print(f"PathOrder = {w[0]} (from {w[1]})")
        else:
            entries, what = core.shown_order(core.status(m))
            print(f"no PathOrder set: {', '.join(entries)} ({what})")
        return 0
    core.require_pathorder(m)
    entries = core.parse_order(" ".join(args.entries))
    new = core.render_order(entries)
    if new == core.own_text(m):
        print(f"already {', '.join(entries)}; nothing to do")
        return 0
    if not any(e.startswith("tcp") for e in entries):
        print(f"WARNING: {core.NO_TCP_WARNING}")
    # a change of families needs a restart, not a reload: restart always
    return _apply_and_restart(m, new, f"order {','.join(entries)}", args.no_restart)


def cmd_restart(m: core.Machine, args: argparse.Namespace) -> int:
    ok, msg = core.restart(m)
    print(msg)
    return 0 if ok else 2


def cmd_history(m: core.Machine, args: argparse.Namespace) -> int:
    hist = core.history(m)
    if not hist:
        print("no history yet")
        return 0
    for v in hist:
        print(f"{v.number:4}  {v.when}  {v.command:14}  {v.change}")
    print("(each version is the file as it was BEFORE that change)")
    return 0


def cmd_diff(m: core.Machine, args: argparse.Namespace) -> int:
    out = core.diff(m, args.a, args.b)
    print(out if out else "no difference")
    return 0


def cmd_restore(m: core.Machine, args: argparse.Namespace) -> int:
    preview = core.restore_preview(m, args.version)
    if not preview:
        print(f"version {args.version} is the same as the current file; nothing to do")
        return 0
    print(preview, end="")
    n = str(args.version)
    if not _confirm(f"Restore version {n}? Type {n} to go on:", n, args.yes):
        print("not restored")
        return 1
    second = ("tinc reads it at its next start (--no-restart)." if args.no_restart
              else "tinc will restart and drop links for a few seconds.")
    if not _confirm(f"{second} Type yes to restore now:", "yes", args.yes):
        print("not restored")
        return 1
    return _apply_and_restart(m, core.version_text(m, args.version), f"restore {args.version}", args.no_restart)


def cmd_nets(m: T.Optional[core.Machine], args: argparse.Namespace) -> int:
    if args.finish or args.rollback:
        print(networks.resolve_unfinished("finish" if args.finish else "rollback"))
        return 0
    if args.history:
        for r in networks.history():
            print(f"{r['when']}  {r['who']:20}  {r['command']:22}  {r['from']} -> {r['to']}  {r['result']}"
                  + (f"  ({r['reason']})" if r.get("reason") else ""))
        return 0
    states = networks.all_states()
    others = core.left_out()
    if not states:
        print("no tinc network on this machine")
        if others:
            print(core.left_out_words(others))
        return 1
    width = max(len(s.net) for s in states)
    for s in states:
        extra = f", {s.peers} peer(s) reachable" if s.on and s.answers else ""
        print(f"{s.net:{width}}  {s.words}{extra}" + (f"\n{'':{width}}  why: {s.reason}" if s.reason else ""))
    line = networks.two_on_line(states)
    if line:
        print(f"WARNING: {line}")
    try:
        rec = networks.unfinished()
    except core.NoPermission as ex:
        print(f"WARNING: {core.explain(ex, 'nets')}")
        rec = None
    if rec:
        print(f"WARNING: unfinished switch to {rec['to']} from {rec['when']}: "
              "mesh-node-cli nets --finish, or --rollback")
    if others:
        print(core.left_out_words(others))
    return 0


def _force_ok(net: str, args: argparse.Namespace) -> bool:
    """--force: two asks, as for restore (type the network's name, then yes)."""
    return (_confirm(f"This cuts a session over {net}. Type {net} to go on:", net, args.yes)
            and _confirm("Type yes to do it now:", "yes", args.yes))


def cmd_connect(m: T.Optional[core.Machine], args: argparse.Namespace) -> int:
    core.require_open(platform.system())   # before any question
    on = [s.net for s in networks.all_states() if s.on and s.net != args.network]
    if on and not _confirm(f"Disconnect {', '.join(on)} and connect {args.network}? Type yes:", "yes", args.yes):
        print("nothing changed")
        return 1
    if args.force and not _force_ok(",".join(on) or args.network, args):
        print("nothing changed")
        return 1
    ok, msg = networks.connect(args.network, force=args.force, say=print)
    print(msg)
    return 0 if ok else 2


def cmd_disconnect(m: T.Optional[core.Machine], args: argparse.Namespace) -> int:
    if args.force and not _force_ok(args.network, args):
        print("nothing changed")
        return 1
    ok, msg = networks.disconnect(args.network, force=args.force, say=print)
    print(msg)
    return 0 if ok else 2


def _between(low: int, high: int) -> T.Callable[[str], int]:
    def number(text: str) -> int:
        if not text.isascii() or not text.isdigit() or not low <= int(text) <= high:
            raise argparse.ArgumentTypeError(f"a number from {low} to {high}")
        return int(text)
    return number


_count, _lines = _between(1, 100), _between(1, 100000)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mesh-node-cli", description=__doc__)
    p.add_argument("--version", action="version", version=f"mesh-node {__version__}")
    p.add_argument("--net", help="the tinc network (default: the only one on this machine)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="tinc, the address family, and the path to each peer")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)
    s = sub.add_parser("ping", help="ping a peer's mesh addresses, or every peer's (it must be able to read "
                                    "the config folder: the addresses are there)")
    s.add_argument("peer", nargs="?")
    s.add_argument("--count", type=_count, default=tools.PING_COUNT, help="how many, 1 to 100 (default %(default)s)")
    s.set_defaults(func=cmd_ping)
    s = sub.add_parser("log", help="tinc's last log lines; --export: status and log as one text file")
    s.add_argument("-n", "--lines", type=_lines, default=tools.LOG_LINES)
    s.add_argument("--export", metavar="FILE", help="write a new UTF-8 file (no private key in it)")
    s.add_argument("--ping", action="store_true", help="with --export: ping every peer first")
    s.set_defaults(func=cmd_log)
    s = sub.add_parser("speed", help="upload and download now, per computer and for all: live until Ctrl-C",
                       description=speed.HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    s.add_argument("--json", action="store_true", help="look twice, 5 s apart, and print once (Mbit/s, bytes)")
    s.set_defaults(func=cmd_speed)
    s = sub.add_parser("retry", help="try the missing connections now; no restart, live connections stay up")
    s.set_defaults(func=cmd_retry)
    s = sub.add_parser("af", help="IPv4 only, IPv6 only, or both (any); saves a version, then restarts")
    s.add_argument("family", choices=core.FAMILIES)
    s.add_argument("--no-restart", action="store_true")
    s.set_defaults(func=cmd_af)
    s = sub.add_parser("order", help="PathOrder: the entries tinc may use, e.g. udp6,udp4 "
                                     "(no entries: show it); saves a version, then restarts")
    s.add_argument("entries", nargs="*", metavar="entry", help=", ".join(core.ENTRIES))
    s.add_argument("--no-restart", action="store_true")
    s.set_defaults(func=cmd_order)
    s = sub.add_parser("nets", help="the tinc networks on this machine and their real state")
    s.add_argument("--history", action="store_true", help="every connect / disconnect")
    s.add_argument("--finish", action="store_true", help="finish a switch a crash left unfinished")
    s.add_argument("--rollback", action="store_true", help="roll back a switch a crash left unfinished")
    s.set_defaults(func=cmd_nets, no_machine=True)
    s = sub.add_parser("connect", help="connect a network (one at a time: the one that is on is disconnected; "
                                       "it comes back if the new one is not up within 60 s)")
    s.add_argument("network")
    s.add_argument("--force", action="store_true", help="even if it cuts a session over the mesh (asks twice)")
    s.add_argument("--yes", action="store_true", help="answer the questions yes (for scripts only)")
    s.set_defaults(func=cmd_connect, no_machine=True)
    s = sub.add_parser("disconnect", help="stop a network; it stays off after a reboot")
    s.add_argument("network")
    s.add_argument("--force", action="store_true", help="even if it cuts a session over it (asks twice)")
    s.add_argument("--yes", action="store_true", help="answer the questions yes (for scripts only)")
    s.set_defaults(func=cmd_disconnect, no_machine=True)
    s = sub.add_parser("restart", help="restart tinc and wait for the peers to come back")
    s.set_defaults(func=cmd_restart)
    s = sub.add_parser("history", help="every change, newest last")
    s.set_defaults(func=cmd_history)
    s = sub.add_parser("diff", help="no version: the last one vs current; one: it vs current; two: between them")
    s.add_argument("a", nargs="?", type=int)
    s.add_argument("b", nargs="?", type=int)
    s.set_defaults(func=cmd_diff)
    s = sub.add_parser("restore", help="restore a version (asks twice; recorded as a new version)")
    s.add_argument("version", type=int)
    s.add_argument("--yes", action="store_true", help="answer both questions yes (for scripts only)")
    s.add_argument("--no-restart", action="store_true")
    s.set_defaults(func=cmd_restore)
    return p


def _typed(argv: T.List[str], args: argparse.Namespace) -> str:
    """The command as typed, from its name on: the hint gives it back ready to copy (--net goes before it)."""
    words = argv[argv.index(args.cmd, 2 if argv[0] == "--net" else 0):]
    return subprocess.list2cmdline(words) if platform.system() == "Windows" else shlex.join(words)


def main(argv: T.Optional[T.List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    try:
        for net in (args.net, getattr(args, "network", None)):   # every command, also one that does not use --net
            if net:
                core.require_ours(net)
        if getattr(args, "no_machine", False):
            return args.func(None, args)
        m = core.machine(args.net)
        return args.func(m, args)
    except core.MeshNodeError as ex:
        print(f"mesh-node: {core.explain(ex, _typed(argv, args), args.net or '')}", file=sys.stderr)
        return 2
    except PermissionError as ex:
        print(f"mesh-node: {ex.filename}: permission denied (run it with sudo, or as an administrator)",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
