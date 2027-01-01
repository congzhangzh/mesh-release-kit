#!/usr/bin/env python3
"""tdiag TUI: live tables of a tinc mesh in the terminal (curses, standard library only).

    mesh-controller tui ACCESS [--interval 2]     # live; ←/→ (or h/l) observer, H history, q (or Esc) quit
    mesh-controller tui ACCESS --once             # one snapshot as plain text (scripts, AI)

Tables: NODES (as seen by the selected observer), MACHINES (one row per access entry),
MATRIX (observer → target), FINDINGS, HISTORY (the last recorded changes; H = full screen).
Read-only on the hosts; records the history (diag/history.py) while it holds the history lock.
"""

from __future__ import annotations

import argparse
import curses
import datetime as dt
import os
import sys
import threading
import time
import typing as T

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import history  # noqa: E402
import intent  # noqa: E402
import tdiag  # noqa: E402

SHORT = {"direct-udp": "UDP", "direct-tcp": "TCP", "direct-pending": "udp?", "forwarded": "fwd",
         "udp-relayed": "relay", "unreachable": "DOWN", "self": "self", "unknown": "?"}
Line = T.Tuple[str, str]  # (text, style)
TICK_MS = 300  # screen refresh / key wait
HISTORY_ROWS = 8  # changes shown under FINDINGS


def kind_text(info: T.Dict[str, T.Any], fast_rtt_ms: T.Optional[float] = None) -> T.Tuple[str, str]:
    """A matrix cell: the data path and rtt (P1, schema 3), styled by the data path; slow = the warn colour."""
    kind = info.get("kind", "unknown")
    if "data" in info:
        data = info["data"]
        style = ("direct-udp" if data.startswith("UDP") and " via " not in data else
                 "udp-relayed" if data.startswith("UDP") else
                 "direct-tcp" if data == "TCP" else "forwarded" if data.startswith("TCP") else "dim")
        if (info.get("pin") and not info.get("pin_up")) or (fast_rtt_ms is not None and intent.is_slow(info, fast_rtt_ms)):
            style = "direct-pending"
        return intent.cell_text(info, fast_rtt_ms), style
    text = SHORT.get(kind, kind)
    style = kind
    if info.get("through"):
        text += f"→{info['through']}"
    if info.get("pin"):  # UDP pinned (strict): "UDP·pin" = answering, "TCP·pin✗" = the pin is not answering
        text, style = ("UDP·pin", "direct-udp") if info.get("pin_up") else ("TCP·pin✗", "direct-pending")
    return text, style


SUITE = {"aes-256-gcm": "gcm", "chacha20-poly1305": "chacha", "unknown": "unknown", "-": "-"}


def suite_text(nd: T.Dict[str, T.Any]) -> str:
    """data/meta SPTPS suite of a node as the observer sees it; "?" = older tincd (not reported)."""
    if not nd or nd.get("datasuite") is None:
        return "?"
    d, m = (SUITE.get(nd.get(k) or "", nd.get(k) or "?") for k in ("datasuite", "metasuite"))
    return d if d == m else f"{d}/{m}"


def human(n: T.Optional[int]) -> str:
    if n is None:
        return "-"
    for unit in ("B", "K", "M", "G"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f}T"


def table(headers: T.List[str], rows: T.List[T.List[T.Tuple[str, str]]]) -> T.List[T.List[T.Tuple[str, str]]]:
    """Pad cells to column width; returns rows of (cell, style) with the header first."""
    widths = [len(h) for h in headers]
    for r in rows:
        for i, (c, _) in enumerate(r):
            widths[i] = max(widths[i], len(c))
    out = [[(h.ljust(widths[i]) + "  ", "head") for i, h in enumerate(headers)]]
    for r in rows:
        out.append([(c.ljust(widths[i]) + "  ", s) for i, (c, s) in enumerate(r)])
    return out


def history_style(ev: T.Dict[str, T.Any]) -> str:
    if ev["type"] == "host":
        return "direct-udp" if ev["ok"] else "unreachable"
    if ev["type"] == "link":
        return "unreachable" if ev["to"] == "unreachable" else "direct-udp" if ev["from"] == "unreachable" else "dim"
    if ev["type"] == "rtt":
        return "direct-pending" if (ev.get("to") or 0) > (ev.get("fast_rtt_ms") or 10.0) else "direct-udp"
    if ev["type"] == "finding":
        if ev["op"] == "-":
            return "direct-udp"
        return {"error": "unreachable", "warn": "direct-pending"}.get(ev["severity"], "dim")
    return "dim"


def history_rows(events: T.List[T.Dict[str, T.Any]], title: str) -> T.List[T.List[T.Tuple[str, str]]]:
    rows: T.List[T.List[T.Tuple[str, str]]] = [[(title, "section")]]
    if not events:
        rows.append([("(no changes recorded yet)", "dim")])
    for ev in reversed(events):  # newest first
        rows.append([(history.event_text(ev), history_style(ev))])
    return rows


def render_history(state: T.Dict[str, T.Any], events: T.List[T.Dict[str, T.Any]]) -> T.List[T.List[T.Tuple[str, str]]]:
    when = dt.datetime.fromtimestamp(state["time"]).strftime("%H:%M:%S")
    return [[(f"tinc mesh '{state['net']}'  {when}   HISTORY (newest first)", "title"),
             ("   H back · q quit", "dim")], []] + history_rows(events, "HISTORY  (changes of hosts, link kinds, findings)")


def render(state: T.Dict[str, T.Any], observer: str,
           events: T.Optional[T.List[T.Dict[str, T.Any]]] = None) -> T.List[T.List[T.Tuple[str, str]]]:
    """The whole screen as rows of styled cells."""
    mesh, m = state["mesh"], state["mesh"]["matrix"]
    names = sorted(mesh["nodes"])
    observers = sorted(m)
    if observer not in observers and observers:
        observer = observers[0]
    when = dt.datetime.fromtimestamp(state["time"]).strftime("%H:%M:%S")
    rows: T.List[T.List[T.Tuple[str, str]]] = [[
        (f"tinc mesh '{state['net']}'  {when}   observer: ", "title"),
        *[((f"[{o}]" if o == observer else f" {o} ") + " ", "sel" if o == observer else "dim") for o in observers],
        ("   ←/→ observer · H history · q quit", "dim")], []]

    # NODES, as seen by the observer
    view = next((v for v in state["views"].values() if v.get("self") == observer), None)
    rows.append([(f"NODES  (as seen by {observer})", "section")])
    nrows = []
    for name in names:
        node = mesh["nodes"][name]
        nd = (view or {}).get("nodes", {}).get(name, {})
        info = m.get(observer, {}).get(name, {"kind": "unknown"})
        fast = intent.fast_for(state, observer, name)
        path, style = kind_text({k: v for k, v in info.items() if k != "rtt_ms"}, fast)
        meta = info.get("meta", "-") + (f" ({info['only']})" if info.get("only") else "")
        v4 = next((s for s in node["subnets"] if ":" not in s), "-")
        v6 = next((s for s in node["subnets"] if ":" in s), "-")
        addr = ",".join(node["addresses"]) or "-"
        nrows.append([
            (("★ " if node.get("first") else "") + name, "bold"), (v4, ""), (v6, ""), (addr, "dim"), (path, style),
            ((f"{info['rtt_ms']:.1f}" + (" ping" if info.get("rtt_src") == "ping" else ""))
             if info.get("rtt_ms") is not None else "-",
             "direct-pending" if intent.is_slow(info, fast or 10.0) else ""),
            (meta, "dim"), (info.get("intent", "-"), "dim"),
            (str(nd.get("pmtu", "-")), ""), (human(nd.get("rx_bytes")), ""), (human(nd.get("tx_bytes")), ""),
            (suite_text(nd), "dim" if not nd.get("datasuite") else ""),
            (" ".join(f for f in nd.get("flags", []) if f not in ("visited", "sptps")), "dim"),
        ])
    rows += table(["node", "VPN v4", "VPN v6", "address", "data", "rtt ms", "meta", "intent", "pmtu", "rx", "tx",
                   "suite", "status"], nrows)
    rows.append([])

    # MACHINES
    rows.append([("MACHINES  (from the control point)", "section")])
    mrows = []
    now = time.time()
    for lbl, host in sorted(state["hosts"].items()):
        v = state["views"].get(lbl, {})
        age = f"{now - host['time']:.0f}s" if host.get("time") else "-"
        node = mesh["nodes"].get(host.get("self") or "", {})
        mrows.append([
            (lbl, "bold"), (host.get("hostname") or "-", ""), (host.get("self") or "-", ""),
            ("✓ up" if host["ok"] else "✗ " + host["error"][:60], "direct-udp" if host["ok"] else "unreachable"),
            ((host.get("tinc") or "-").replace("tinc version ", ""), "dim"),
            (str(len(v.get("connections", []))) if host["ok"] else "-", ""),
            ({True: "on", False: "off"}.get(node.get("udp"), "-"), ""),
            ((host.get("build") or {}).get("dist") or ((host.get("tincd_sha256") or "")[:8] + "?" if host.get("tincd_sha256") else "-"),
             "dim" if host.get("build") else "direct-pending"),
            (age, "dim"),
        ])
    rows += table(["access", "hostname", "tinc node", "tincd", "tinc version", "conns", "udp", "build", "frame age"], mrows)
    rows.append([])

    # MATRIX
    rows.append([("MATRIX  (row reaches column)", "section")])
    xrows = []
    for obs in observers:
        xrows.append([(obs, "bold")] + [kind_text(m[obs].get(n, {"kind": "unknown"}), intent.fast_for(state, obs, n))
                                         for n in names])
    rows += table(["↓ sees →"] + names, xrows)
    rows.append([("data path + rtt ms (p = VPN ping, * = above fast_rtt_ms "
                  f"{state.get('fast_rtt_ms') or 10:g}{intent.pair_budgets_text(state)}); NODES shows the meta route "
                  "and the family's intent", "dim")])
    rows.append([])

    # FINDINGS
    rows.append([("FINDINGS", "section")])
    if not state["findings"]:
        rows.append([("✓ none", "direct-udp")])
    for f in state["findings"]:
        style = {"error": "unreachable", "warn": "direct-pending", "info": "dim"}[f["severity"]]
        rows.append([(f"{f['severity']:<5} [{f['id']}] {f['message']}", style)])
        for ev in f["evidence"][:3]:
            rows.append([(f"        {ev}", "dim")])
    if events is not None:
        rows.append([])
        rows += history_rows(events[-HISTORY_ROWS:], f"HISTORY  (last {HISTORY_ROWS} changes, newest first; H = all)")
    return rows


def plain(rows: T.List[T.List[T.Tuple[str, str]]]) -> str:
    return "\n".join("".join(c for c, _ in r).rstrip() for r in rows)


def escape_key(scr: "curses.window", timeout_ms: int) -> int:
    """After ESC: an arrow sequence that curses did not decode (ESC [ C / ESC O C, sent by
    terminals that ignore keypad mode) becomes KEY_RIGHT/KEY_LEFT; a lone ESC stays ESC (quit)."""
    scr.nodelay(True)
    try:
        seq = []
        for _ in range(8):
            ch = scr.getch()
            if ch == -1:
                break
            seq.append(ch)
            if 0x40 <= ch <= 0x7E and len(seq) > 1:  # final byte of a CSI / SS3 sequence
                break
    finally:
        scr.timeout(timeout_ms)  # back to the refresh tick (nodelay(False) would block forever)
    if not seq:
        return 27
    if seq[0] in (ord("["), ord("O")):
        final = chr(seq[-1])
        return {"C": curses.KEY_RIGHT, "D": curses.KEY_LEFT}.get(final, -1)
    return -1  # Alt+key or some other sequence: ignore, never quit on it


def run_curses(scr: "curses.window", acc: tdiag.Access, interval: float) -> None:
    try:
        curses.curs_set(0)  # some terminals (vt100, serial consoles) cannot hide the cursor
    except curses.error:
        pass
    colors = curses.has_colors()
    if colors:
        try:
            curses.use_default_colors()
        except curses.error:
            pass
    pairs = {"direct-udp": curses.COLOR_GREEN, "direct-tcp": curses.COLOR_BLUE,
             "direct-pending": curses.COLOR_YELLOW, "forwarded": curses.COLOR_MAGENTA,
             "udp-relayed": curses.COLOR_MAGENTA, "unreachable": curses.COLOR_RED, "section": curses.COLOR_CYAN}
    attr: T.Dict[str, int] = {"": 0, "bold": curses.A_BOLD, "dim": curses.A_DIM, "head": curses.A_UNDERLINE,
                              "title": curses.A_BOLD, "sel": curses.A_REVERSE | curses.A_BOLD, "self": curses.A_DIM,
                              "unknown": curses.A_DIM}
    for i, (name, color) in enumerate(pairs.items(), 1):
        if not colors:  # monochrome terminal: bold for what matters, plain for the rest
            attr[name] = curses.A_BOLD if name in ("unreachable", "section") else 0
            continue
        try:
            curses.init_pair(i, color, -1)
        except curses.error:  # no default background (-1): use black
            curses.init_pair(i, color, curses.COLOR_BLACK)
        attr[name] = curses.color_pair(i) | (curses.A_BOLD if name in ("unreachable", "section") else 0)

    latest: T.Dict[str, T.Any] = {}
    lock = threading.Lock()

    rec = history.Recorder(tdiag.DIAG_ROOT, acc.net, "tui")

    def on_change(state: T.Dict[str, T.Any]) -> None:
        rec.observe(state)
        with lock:
            latest["state"] = state

    live = tdiag.Live(acc, interval, on_change)
    on_change(live.state())
    live.start()
    observer = ""
    show_history = False
    events: T.List[T.Dict[str, T.Any]] = []
    next_read = 0.0
    scr.timeout(TICK_MS)
    try:
        while True:
            with lock:
                state = latest["state"]
            observers = sorted(state["mesh"]["matrix"])
            if observer not in observers:
                observer = observers[0] if observers else ""
            if time.monotonic() >= next_read:  # the history file, read every 2 s (not every tick)
                events = history.tail(tdiag.DIAG_ROOT, acc.net, 500)
                next_read = time.monotonic() + 2.0
            scr.erase()
            h, w = scr.getmaxyx()
            screen = render_history(state, events) if show_history else render(state, observer, events)
            for y, row in enumerate(screen[: h - 1]):
                x = 0
                for text, style in row:
                    if x >= w - 1:
                        break
                    scr.addnstr(y, x, text, w - 1 - x, attr.get(style, 0))
                    x += len(text)
            scr.refresh()
            key = scr.getch()
            if key == 27:
                key = escape_key(scr, TICK_MS)
            if key in (ord("q"), 27):
                break
            if key in (ord("H"),):
                show_history = not show_history
            if observers and key in (curses.KEY_RIGHT, ord("l"), curses.KEY_LEFT, ord("h")):
                step = 1 if key in (curses.KEY_RIGHT, ord("l")) else -1
                observer = observers[(observers.index(observer) + step) % len(observers)]
    finally:
        live.close()
        rec.close()


def main(argv: T.Optional[T.List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("access")
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--ping-every", type=int, default=30, help="VPN ping at most every N s (0 = never)")
    ap.add_argument("--once", action="store_true", help="one snapshot, plain text, then exit")
    ap.add_argument("--observer", default="", help="whose view the NODES table shows")
    args = ap.parse_args(argv)
    acc, errors = tdiag.load_access(args.access)
    for e in errors:
        print(f"✗ {e}", file=sys.stderr)
    if errors:
        return 2
    acc.ping_every = max(0, args.ping_every)
    if args.once:
        state, outdir = tdiag.snapshot(acc)
        print(plain(render(state, args.observer, history.tail(tdiag.DIAG_ROOT, acc.net, HISTORY_ROWS))))
        print(f"(snapshot: {outdir})", file=sys.stderr)
        return tdiag.exit_code(state)
    curses.wrapper(run_curses, acc, args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
