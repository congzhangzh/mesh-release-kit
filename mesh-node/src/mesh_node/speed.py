"""How fast the mesh is now: upload and download per computer, worked out from tinc's own counters.

The numbers come from ``tinc dump nodes``, one short look a second and only while a table is open. ``Table`` is the
arithmetic, without any I/O: it is given looks and answers with rows. The command and the window only draw them.
"""
from __future__ import annotations

import collections
import dataclasses
import os
import re
import time
import typing as T

from . import core

WINDOWS = (5, 60, 300)                      # seconds; the first one is "now"
WINDOW_WORDS = {5: "5 s", 60: "1 min", 300: "5 min"}
EVERY = 1.0                                 # seconds between two looks, never less
MAX_GAP = 5.0                               # a longer silence between two looks: what was in it is not known
EARLY = 0.25                                # a window counts as full this much early: looks are not exact to the second
ETHERNET = 14                               # tincd counts this header of its own in every packet
ALL = "all"

HELP = """\
Upload and download of this computer inside the mesh, one row per other computer and one for all of them, every second
until Ctrl-C. Speed in Mbit/s (millions of bits a second) over the last 5 s, 1 min and 5 min; "-" until that much time
has passed. "fastest" is the highest 5 s value since the table was opened, "total" counts since tinc started.

What is counted: whole packets between this computer and the one in the row, without tinc's own wrapping, so your line
carries a little more. Upload is what was handed to tinc for sending, also when it is lost on the way.
  - What two other computers send each other through this one, sealed for each other, is counted nowhere here.
The row "all" adds up the rows that have a number; "up + down" is both directions together.
On a very busy computer the 5 s value can be some percent off."""

# found by their names, never by position: the fields around them differ between versions of tinc
_NODE = re.compile(r"^(\S+) id \S+ at (\S+) port .*? status ([0-9a-fA-F]+) .* rx (\d+) (\d+) tx (\d+) (\d+)(?: |$)")


class Counters(T.NamedTuple):
    """tinc's four counters of one computer, as it prints them."""
    rx_packets: int
    rx_bytes: int
    tx_packets: int
    tx_bytes: int

    @property
    def up(self) -> int:
        """Bytes of whole IP packets sent to it."""
        return self.tx_bytes - ETHERNET * self.tx_packets

    @property
    def down(self) -> int:
        return self.rx_bytes - ETHERNET * self.rx_packets


@dataclasses.dataclass
class Look:
    """What tinc said at one moment."""
    clock: float
    process: str                                    # tincd's process number: another one = its counters began again
    nodes: T.Dict[str, T.Tuple[Counters, bool]]     # the other computers: (counters, reachable)


class Speed(T.NamedTuple):
    """Bits a second."""
    up: float
    down: float


@dataclasses.dataclass
class Row:
    name: str
    away: bool
    speeds: T.Dict[int, T.Optional[Speed]]      # per window; None = not that much time yet
    fastest: T.Optional[Speed]                  # each direction on its own
    up_total: int                               # bytes
    down_total: int
    both: T.Dict[int, T.Optional[float]] = dataclasses.field(default_factory=dict)   # only in the row "all"
    both_fastest: T.Optional[float] = None


class _History:
    """One computer's counters over the last five minutes."""

    def __init__(self, now: Counters, fastest: T.Optional[Speed] = None) -> None:
        self.last = now
        self.looks: T.Deque[T.Tuple[float, Counters]] = collections.deque()
        self.away = False
        self.fastest = fastest

    def add(self, clock: float, now: Counters) -> None:
        if any(new < old for new, old in zip(now, self.last)):
            self.looks.clear()   # tinc forgot this computer and met it again: only this row starts again
        self.last = now
        self.looks.append((clock, now))
        while len(self.looks) > 1 and self.looks[1][0] <= clock - WINDOWS[-1]:
            self.looks.popleft()   # one look that old stays: the five minutes are measured from it

    def speed(self, seconds: int) -> T.Optional[Speed]:
        """The difference of two looks by the time really between them; None while there is no look that old."""
        end, now = self.looks[-1]
        for start, then in reversed(self.looks):
            if end - start >= seconds - EARLY:
                return Speed((now.up - then.up) * 8 / (end - start), (now.down - then.down) * 8 / (end - start))
        return None


def _faster(a: T.Optional[Speed], b: T.Optional[Speed]) -> T.Optional[Speed]:
    if a is None or b is None:
        return a or b
    return Speed(max(a.up, b.up), max(a.down, b.down))


class Table:
    """Looks go in, rows come out. ``max_gap``: see MAX_GAP; None when there are only two looks, far apart on purpose."""

    def __init__(self, max_gap: T.Optional[float] = MAX_GAP) -> None:
        self.max_gap = max_gap
        self.clock: T.Optional[float] = None
        self.process = ""
        self.computers: T.Dict[str, _History] = {}
        self.fastest: T.Optional[Speed] = None      # of "all": the highest sums seen, not the sum of the fastest
        self.both_fastest: T.Optional[float] = None

    def add(self, look: Look) -> None:
        if self.clock is not None and look.process != self.process:
            # tinc was restarted: no difference is ever taken across that. What was measured before stays true.
            self.computers = {n: _History(c, self.computers[n].fastest if n in self.computers else None)
                              for n, (c, _) in look.nodes.items()}
        elif self.clock is not None and self.max_gap is not None and look.clock - self.clock > self.max_gap:
            for h in self.computers.values():
                h.looks.clear()
        self.clock, self.process = look.clock, look.process
        for name, (counters, reachable) in look.nodes.items():
            h = self.computers.setdefault(name, _History(counters))
            h.add(look.clock, counters)
            h.away = not reachable
        for name, h in self.computers.items():
            if name not in look.nodes:   # tinc does not name it any more: its total stays, its speed runs out to 0
                h.add(look.clock, h.last)
                h.away = True
            h.fastest = _faster(h.fastest, h.speed(WINDOWS[0]))
        now = self._sum(WINDOWS[0])
        self.fastest = _faster(self.fastest, now)
        if now is not None:
            self.both_fastest = max(self.both_fastest or 0.0, now.up + now.down)

    def _sum(self, seconds: int) -> T.Optional[Speed]:
        """The sum of the rows' speeds, never the difference of two sums: one row that starts again would be a hole."""
        got = [s for s in (h.speed(seconds) for h in self.computers.values()) if s is not None]
        return Speed(sum(s.up for s in got), sum(s.down for s in got)) if got else None

    def rows(self) -> T.List[Row]:
        """One per computer, by name, and the one for all of them last."""
        rows = [Row(name, h.away, {w: h.speed(w) for w in WINDOWS}, h.fastest, h.last.up, h.last.down)
                for name, h in sorted(self.computers.items())]
        sums = {w: self._sum(w) for w in WINDOWS}
        rows.append(Row(ALL, False, sums, self.fastest, sum(r.up_total for r in rows), sum(r.down_total for r in rows),
                        {w: s.up + s.down if s else None for w, s in sums.items()}, self.both_fastest))
        return rows

    def measured(self) -> float:
        """The seconds between the oldest look and the newest one that a speed can use."""
        return max((h.looks[-1][0] - h.looks[0][0] for h in self.computers.values() if h.looks), default=0.0)

    def waits(self) -> str:
        """Which windows are not full yet, and for how long: "1 min: in 40 s, 5 min: in 4 min 40 s"."""
        there = self.measured()
        return ", ".join(f"{WINDOW_WORDS[w]}: in {_time(w - there)}" for w in WINDOWS if there < w - EARLY)


# ---------------------------------------------------------------------------------------------
# Asking tinc


def clock() -> float:
    """Seconds that go on while the machine sleeps, so that a sleep is seen as the gap it is."""
    which = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_MONOTONIC", None))
    return time.monotonic() if which is None else time.clock_gettime(which)


def _process(m: core.Machine) -> str:
    """tincd's process number, the first word of its pid file (the second is its password: never kept or shown)."""
    path = next((a.split("=", 1)[1] for a in m.tinc if a.startswith("--pidfile=")), os.path.join(m.conf, "pid"))
    try:
        with open(path, encoding="utf-8", errors="replace") as file:
            return (file.read(4096).split() or [""])[0]
    except OSError:
        return ""


def parse(text: str) -> T.Dict[str, T.Tuple[Counters, bool]]:
    """The other computers in what ``tinc dump nodes`` printed; this computer's own line ("at MYSELF") is left out."""
    out = {}
    for line in text.splitlines():
        f = _NODE.match(line)
        if f and f.group(2) != "MYSELF":
            rx_packets, rx_bytes, tx_packets, tx_bytes = (int(x) for x in f.groups()[3:])
            out[f.group(1)] = (Counters(rx_packets, rx_bytes, tx_packets, tx_bytes),
                               bool(int(f.group(3), 16) & core.ST_REACHABLE))
    if not out and any(" id " in line and not _NODE.match(line) for line in text.splitlines()):
        raise core.MeshNodeError("this tinc does not say how much it sent and received: update tinc")
    return out


def look(m: core.Machine, command: str = "") -> Look:
    """Ask tinc once. ``command``: for the hint, as in ``core.look_error``."""
    for _ in range(2):
        before, start = _process(m), clock()
        rc, text = core._run(m.tinc + ["dump", "nodes"], timeout=4)
        end = clock()
        if rc != 0:
            raise core.look_error(m, text, command)
        if _process(m) == before:
            break   # else tinc was restarted in between: nobody can say whose numbers these are
    else:
        raise core.MeshNodeError("tinc does not answer: it is being restarted")
    return Look((start + end) / 2, before, parse(text))


def once(m: core.Machine, command: str = "", sleep: T.Callable[[float], None] = time.sleep) -> Table:
    """Two looks, 5 s apart."""
    table = Table(max_gap=None)
    table.add(look(m, command))
    sleep(WINDOWS[0])
    table.add(look(m, command))
    return table


# ---------------------------------------------------------------------------------------------
# Words


def _time(seconds: float) -> str:
    n = max(1, round(seconds))
    return f"{n} s" if n < 60 else f"{n // 60} min" + (f" {n % 60} s" if n % 60 else "")


def _digits(x: float) -> str:
    return f"{x:.2f}" if x < 9.995 else f"{x:.1f}" if x < 99.95 else f"{x:.0f}"


def mbit(bits: T.Optional[float]) -> str:
    """Mbit/s, "-" when not known; a trickle is never shown as nothing."""
    if bits is None:
        return "-"
    return "0" if bits <= 0 else "<0.01" if bits < 5000 else _digits(bits / 1e6)


def size(count: int) -> str:
    if count < 999.5e6:
        return "0 MB" if count <= 0 else "<0.01 MB" if count < 5000 else f"{_digits(count / 1e6)} MB"
    return f"{_digits(count / 1e9)} GB"


def cells(row: Row) -> T.List[str]:
    """A row's words: up and down for each window, for the fastest, and for the total."""
    out = []
    for s in [row.speeds[w] for w in WINDOWS] + [row.fastest]:
        out += [mbit(s.up if s else None), mbit(s.down if s else None)]
    return out + [size(row.up_total), size(row.down_total)]


def both_cells(row: Row) -> T.List[str]:
    """The row "all", upload and download together."""
    return [mbit(row.both[w]) for w in WINDOWS] + [mbit(row.both_fastest), size(row.up_total + row.down_total)]


def silent(ex: T.Union[Exception, str]) -> str:
    """tinc gave no answer while a table is open (a restart, say): the table stays and says what it shows."""
    return f"{str(ex).splitlines()[0]} (the numbers above are from its last answer)"


def lines(table: Table, columns: int = 0) -> T.List[str]:
    """The table as text, 79 columns wide with names of up to 9 letters. ``columns``: the room there is (0: any); in
    less room whole columns are left out, and the last line says which: a number is never cut."""
    rows = table.rows()
    names = [r.name + "*" * r.away for r in rows] + ["up + down"]
    width = max(len(n) for n in names)
    heads = [WINDOW_WORDS[w] for w in WINDOWS] + ["fastest", "total"]
    sizes = [(6, 6)] * 4 + [(8, 9)]                           # the width of the two numbers of each pair
    show = list(range(len(heads)))
    for i in (1, 2, 3):
        if columns and width + sum(1 + sum(sizes[k]) for k in show) > columns:
            show.remove(i)

    def text(name: str, pairs: T.Callable[[int], T.Tuple[str, str]]) -> str:
        return f"{name:{width}}" + "".join(f" {pairs(i)[0]:>{sizes[i][0]}}{pairs(i)[1]:>{sizes[i][1]}}" for i in show)

    out = [(" " * width + "".join(f" {heads[i]:^{sum(sizes[i])}}" for i in show)).rstrip(), text("", lambda i: ("up", "down"))]
    for name, r in zip(names, rows):
        c = cells(r)
        out.append(text(name, lambda i: (c[2 * i], c[2 * i + 1])))
    both = both_cells(rows[-1])
    out.append(text(names[-1], lambda i: ("", both[i])))
    if any(r.away for r in rows):
        out.append("* away")
    if len(show) < len(heads):
        out.append("a wider terminal also shows: " + ", ".join(h for i, h in enumerate(heads) if i not in show))
    return out


def as_dict(table: Table) -> T.Dict[str, T.Any]:
    """For --json: speeds in Mbit/s, null for a window that is not full; totals in bytes."""
    def speeds(pick: T.Callable[[int], T.Optional[float]]) -> T.Dict[str, T.Optional[float]]:
        return {WINDOW_WORDS[w].replace(" ", ""): None if pick(w) is None else round(pick(w) / 1e6, 6) for w in WINDOWS}

    def one(r: Row) -> T.Dict[str, T.Any]:
        return {"up_mbit_s": speeds(lambda w: r.speeds[w].up if r.speeds[w] else None),
                "down_mbit_s": speeds(lambda w: r.speeds[w].down if r.speeds[w] else None),
                "up_total_bytes": r.up_total, "down_total_bytes": r.down_total}
    *rows, everyone = table.rows()
    return {"seconds": round(table.measured(), 3),
            "computers": [{"name": r.name, "away": r.away, **one(r)} for r in rows],
            ALL: {**one(everyone), "both_mbit_s": speeds(lambda w: everyone.both[w]),
                  "both_total_bytes": everyone.up_total + everyone.down_total}}
