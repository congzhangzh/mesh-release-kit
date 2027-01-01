"""tdiag history: record what changes in a tinc mesh, not every frame (standard library only).

A state (the JSON of `tdiag snapshot --json`) is reduced to a *digest*: each host up/down, the
link kind of every observer→target pair, the set of findings. Only differences between digests
are written, as events, to an append-only JSONL file per day:

    <data>/diag/<net>/history/<YYYYMMDD>.jsonl

Records (each has "schema" and "t", the control point's epoch seconds):
    {"type": "start", "by": "web", "pid": 1234, "digest": {...}}   a recorder began: the full digest
    {"type": "host", "host": "lab2", "ok": false, "error": "..."}  a host's collection went down/up
    {"type": "link", "pair": "lab1>lab2", "from": "direct-udp", "to": "unreachable"}
    {"type": "finding", "op": "+", "id": "unreachable", "severity": "error", "hosts": [...], "message": "..."}
    {"type": "rtt", "pair": "lab2>lab4", "from": 0.6, "to": 30.8, "fast_rtt_ms": 10}   (schema 2; fast_rtt_ms is
                                                                    the pair's budget: its family pair line, else the global)
    {"type": "stop", "by": "web", "pid": 1234}                      the recorder ended cleanly

Several live views may run at once (web, TUI, watch); only the one holding an flock on
history/.lock writes, the others stay passive and take over when it ends. Any past moment can
be rebuilt (`state_at`): the last "start" before it, plus the events after that start.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import glob
import json
import os
import pathlib
import re
import threading
import time
import typing as T

# 1: hosts, links, findings. 2 (P1): link text carries the data path; rtt events. Schema-1 files replay as before.
HISTORY_SCHEMA = 2
# an rtt event: the value crosses fast_rtt_ms, or moves by more than max(fast_rtt_ms × RTT_MIN_MOVE_FAST,
# RTT_MIN_MOVE × the last recorded value). Not a fixed 2 ms: lab1↔lab4 jittered 0.2 ⇒ 2.8 ms (one tinc sample) six
# times in a 5-minute watch, far below the threshold (lab run 20261202-200036, M7).
RTT_MIN_MOVE_FAST = 0.5
RTT_MIN_MOVE = 0.5
Digest = T.Dict[str, T.Dict[str, T.Any]]
Event = T.Dict[str, T.Any]


def root_dir(diag_root: str, net: str) -> str:
    return os.path.join(diag_root, net, "history")


# --------------------------------------------------------------------------
# Digest and the difference between two


def link_text(info: T.Dict[str, T.Any]) -> str:
    text = info.get("kind", "unknown")
    if info.get("through"):
        text += f"({info['through']})"
    if info.get("pin"):
        text += f"+pin {info['pin']}" + ("" if info.get("pin_up") else " down")
    if info.get("data"):
        text += f" data={info['data']}"
    return text


def finding_key(f: T.Dict[str, T.Any]) -> str:
    return f"{f['id']}|{','.join(f['hosts'])}"


def digest(state: T.Dict[str, T.Any]) -> Digest:
    m = state.get("mesh", {}).get("matrix", {})
    return {
        "hosts": {lbl: {"ok": bool(h["ok"]), "error": h.get("error", "")} for lbl, h in state.get("hosts", {}).items()},
        "links": {f"{a}>{b}": link_text(info) for a in sorted(m) for b, info in sorted(m[a].items()) if a != b},
        "findings": {finding_key(f): {k: f[k] for k in ("id", "severity", "hosts", "message")}
                     for f in state.get("findings", [])},
        "rtt": {f"{a}>{b}": round(info["rtt_ms"], 1) for a in sorted(m) for b, info in sorted(m[a].items())
                if a != b and info.get("rtt_ms") is not None},
        "fast_rtt_ms": state.get("fast_rtt_ms") or 10.0,
        "fast_rtt_pairs": state.get("fast_rtt_pairs") or [],  # tdiag schema 4; an older digest has none
    }


def rtt_moved(a: T.Optional[float], b: T.Optional[float], fast: float) -> bool:
    """Worth an rtt event: appears, goes, crosses fast_rtt_ms, or moves by more than max(fast/2, 50 %)."""
    if a is None or b is None:
        return a != b
    if (a > fast) != (b > fast):
        return True
    return abs(b - a) > max(RTT_MIN_MOVE_FAST * fast, RTT_MIN_MOVE * a)


def pair_fast(d: Digest, pair: str) -> float:
    """The rtt budget of an 'a>b' pair in a digest: its fast_rtt_pairs entry, else the global (10 if none)."""
    a, _, b = pair.partition(">")
    for p in d.get("fast_rtt_pairs") or []:
        if {p.get("a"), p.get("b")} == {a, b}:
            return p.get("ms") or 10.0
    return d.get("fast_rtt_ms") or 10.0


def changes(prev: Digest, cur: Digest) -> T.List[Event]:
    out: T.List[Event] = []
    for lbl in sorted(set(prev["hosts"]) | set(cur["hosts"])):
        a, b = prev["hosts"].get(lbl), cur["hosts"].get(lbl)
        if b is None:
            continue
        if a is None or a["ok"] != b["ok"] or (not b["ok"] and a["error"] != b["error"]):
            out.append({"type": "host", "host": lbl, "ok": b["ok"], "error": b["error"]})
    for pair in sorted(set(prev["links"]) | set(cur["links"])):
        a, b = prev["links"].get(pair), cur["links"].get(pair)
        if a != b:
            out.append({"type": "link", "pair": pair, "from": a, "to": b})
    for key in sorted(set(prev["findings"]) - set(cur["findings"])):
        out.append({"type": "finding", "op": "-", **prev["findings"][key]})
    for key in sorted(set(cur["findings"]) - set(prev["findings"])):
        out.append({"type": "finding", "op": "+", **cur["findings"][key]})
    pr, cr = prev.get("rtt") or {}, cur.get("rtt") or {}
    for pair in sorted(set(pr) | set(cr)):
        fast = pair_fast(cur, pair)
        if rtt_moved(pr.get(pair), cr.get(pair), fast):
            out.append({"type": "rtt", "pair": pair, "from": pr.get(pair), "to": cr.get(pair), "fast_rtt_ms": fast})
    return out


def recorded(prev: Digest, cur: Digest, evs: T.List[Event]) -> Digest:
    """The digest as the history now holds it: cur, but an rtt that made no event keeps its last recorded value
    (so a slow drift still makes an event once it adds up)."""
    out = dict(cur)
    moved = {e["pair"] for e in evs if e["type"] == "rtt"}
    rtt = {p: v for p, v in (cur.get("rtt") or {}).items() if p in moved}
    for p, v in (prev.get("rtt") or {}).items():
        if p not in moved:
            rtt[p] = v
    out["rtt"] = rtt
    return out


def apply(d: Digest, ev: Event) -> Digest:
    """Advance a digest by one event (used to rebuild a past moment)."""
    if ev["type"] == "start":
        return json.loads(json.dumps(ev["digest"]))
    if ev["type"] == "host":
        d["hosts"][ev["host"]] = {"ok": ev["ok"], "error": ev.get("error", "")}
    elif ev["type"] == "link":
        if ev["to"] is None:
            d["links"].pop(ev["pair"], None)
        else:
            d["links"][ev["pair"]] = ev["to"]
    elif ev["type"] == "rtt":
        rtt = d.setdefault("rtt", {})
        if ev["to"] is None:
            rtt.pop(ev["pair"], None)
        else:
            rtt[ev["pair"]] = ev["to"]
    elif ev["type"] == "finding":
        key = finding_key(ev)
        if ev["op"] == "+":
            d["findings"][key] = {k: ev[k] for k in ("id", "severity", "hosts", "message")}
        else:
            d["findings"].pop(key, None)
    return d


def compare(a: Digest, b: Digest) -> T.List[Event]:
    """What changed from a to b, as events (no time)."""
    return changes(a, b)


# --------------------------------------------------------------------------
# Writing


class Recorder:
    """Feed it every live state; it writes the changes while it holds the history lock."""

    RETRY_LOCK_S = 30.0

    def __init__(self, diag_root: str, net: str, by: str):
        self.dir = root_dir(diag_root, net)
        self.by, self.pid = by, os.getpid()
        self.prev: T.Optional[Digest] = None
        self.lockf: T.Optional[T.IO[str]] = None
        self.next_try = 0.0
        self.mutex = threading.Lock()  # Live calls on_change from one thread per host
        self.last_t: T.Optional[float] = None  # time of the last state seen while recording

    def _take_lock(self) -> bool:
        if self.lockf:
            return True
        now = time.monotonic()
        if now < self.next_try:
            return False
        self.next_try = now + self.RETRY_LOCK_S
        for folder in [d for d in (*reversed(pathlib.Path(self.dir).parents), pathlib.Path(self.dir)) if not d.is_dir()]:
            folder.mkdir(mode=0o700, exist_ok=True)     # for this user alone, like tfam.make_private()
        f = open(os.path.join(self.dir, ".lock"), "a", encoding="utf-8")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self.lockf = f
        return True

    @property
    def active(self) -> bool:
        return self.lockf is not None

    def _write(self, t: float, recs: T.List[Event]) -> None:
        path = os.path.join(self.dir, dt.datetime.fromtimestamp(t).strftime("%Y%m%d") + ".jsonl")
        with open(path, "a", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps({"schema": HISTORY_SCHEMA, "t": round(t, 3), **r}, ensure_ascii=False) + "\n")

    def observe(self, state: T.Dict[str, T.Any]) -> T.List[Event]:
        """Record the state's changes; returns the events written (empty when passive)."""
        with self.mutex:
            return self._observe(state)

    def _observe(self, state: T.Dict[str, T.Any]) -> T.List[Event]:
        # Until every host has sent a real frame, the state is only "connecting…": not news.
        if any((not h["ok"]) and h.get("error", "").startswith("connecting") for h in state.get("hosts", {}).values()):
            return []
        if not self._take_lock():
            self.prev = None  # someone else records; start afresh when we take over
            return []
        cur = digest(state)
        t = float(state.get("time") or time.time())
        self.last_t = t
        if self.prev is None:
            self._write(t, [{"type": "start", "by": self.by, "pid": self.pid, "digest": cur}])
            self.prev = cur
            return []
        evs = changes(self.prev, cur)
        if evs:
            self._write(t, evs)
        self.prev = recorded(self.prev, cur, evs)
        return evs

    def close(self) -> None:
        with self.mutex:
            self._close()

    def _close(self) -> None:
        if self.lockf:
            try:
                # stamped with the last state seen: the record vouches for the mesh up to there
                self._write(self.last_t or time.time(), [{"type": "stop", "by": self.by, "pid": self.pid}])
            finally:
                fcntl.flock(self.lockf, fcntl.LOCK_UN)
                self.lockf.close()
                self.lockf = None


# --------------------------------------------------------------------------
# Reading


def read(diag_root: str, net: str, since: float = 0.0, until: float = float("inf")) -> T.List[Event]:
    """All records with since <= t <= until, oldest first (bad lines are skipped)."""
    out: T.List[Event] = []
    day0 = dt.datetime.fromtimestamp(max(since, 0)).strftime("%Y%m%d") if since > 0 else ""
    for path in sorted(glob.glob(os.path.join(root_dir(diag_root, net), "*.jsonl"))):
        if day0 and os.path.basename(path)[:8] < day0:
            continue
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and since <= r.get("t", 0) <= until:
                    out.append(r)
    out.sort(key=lambda r: r["t"])
    return out


def state_at(diag_root: str, net: str, t: float) -> T.Optional[Digest]:
    """The digest at time t: the last start before t plus the events after it; None if no record."""
    d: T.Optional[Digest] = None
    for ev in read(diag_root, net, 0.0, t):
        if ev["type"] == "start":
            d = apply({}, ev)  # type: ignore[arg-type]
        elif ev["type"] == "stop":
            continue
        elif d is not None:
            d = apply(d, ev)
    return d


def tail(diag_root: str, net: str, n: int = 50, days: int = 2) -> T.List[Event]:
    """The last n change events (no start/stop) of the last `days` days."""
    since = time.time() - days * 86400
    evs = [e for e in read(diag_root, net, since) if e["type"] not in ("start", "stop")]
    return evs[-n:]


# --------------------------------------------------------------------------
# Time specs and text


def parse_when(spec: str, now: T.Optional[float] = None) -> float:
    """'10m', '2h', '30s', '1d' ago; 'now'; an epoch; '2026-11-28T07:00[:SS]'; '07:00' (today)."""
    now = time.time() if now is None else now
    s = spec.strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd])", s)
    if m:
        return now - float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    if s == "now":
        return now
    if re.fullmatch(r"\d{9,}(?:\.\d+)?", s):
        return float(s)
    if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", s):
        day = dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        return dt.datetime.fromisoformat(f"{day}T{s}").timestamp()
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        raise ValueError(f"cannot read time {spec!r}: use 10m, 2h, 1d, now, an epoch, 07:00 or 2026-11-28T07:00")


def event_text(ev: Event, with_date: bool = False) -> str:
    when = dt.datetime.fromtimestamp(ev["t"]).strftime("%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S")
    typ = ev["type"]
    if typ == "start":
        d = ev["digest"]
        down = [h for h, x in d["hosts"].items() if not x["ok"]]
        bad = [f for f in d["findings"].values() if f["severity"] in ("error", "warn")]
        return (f"{when}  · recorder started ({ev['by']} pid {ev['pid']}): {len(d['hosts'])} hosts"
                + (f", down: {' '.join(down)}" if down else "") + f", {len(bad)} warn/error findings")
    if typ == "stop":
        return f"{when}  · recorder stopped ({ev['by']} pid {ev['pid']})"
    if typ == "host":
        return f"{when}  {'✓' if ev['ok'] else '✗'} {ev['host']} " + ("collected again" if ev["ok"] else f"down: {ev['error']}")
    if typ == "link":
        return f"{when}  ↔ {ev['pair'].replace('>', ' → ')}: {ev['from'] or '(none)'} ⇒ {ev['to'] or '(gone)'}"
    if typ == "rtt":
        def ms(x: T.Optional[float]) -> str:
            return "-" if x is None else f"{x:.1f}"
        slow = ev.get("to") is not None and ev["to"] > (ev.get("fast_rtt_ms") or 10.0)
        return (f"{when}  ⏱ {ev['pair'].replace('>', ' → ')}: rtt {ms(ev['from'])} ⇒ {ms(ev['to'])} ms"
                + ("  (slow)" if slow else ""))
    if typ == "finding":
        mark = "+" if ev["op"] == "+" else "−"
        return f"{when}  {mark} {ev['severity']} [{ev['id']}] {ev['message']}" + ("" if ev["op"] == "+" else "  (cleared)")
    return f"{when}  ? {json.dumps(ev, ensure_ascii=False)}"
