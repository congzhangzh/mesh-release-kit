"""The tools: ping a peer, tinc's log and its export, retry now.

All of it reads, or starts harmless traffic: nothing here writes a setting or restarts tinc. Ping needs no right to
ask tinc, only to read the config folder (the peers' addresses are in hosts/), which the kit closes to everyone but
administrators.
"""
from __future__ import annotations

import concurrent.futures
import dataclasses
import datetime as dt
import ipaddress
import os
import re
import time
import typing as T

from . import __version__, core

PING_COUNT = 4       # with the system's own one second between them, as ping does on Windows by default
LOG_LINES = 200
LOG_BYTES = 256 * 1024   # the most that is read from the end of a log file

# ---------------------------------------------------------------------------------------------
# Ping: the system's own ping, so the number is the one the user would get by hand


@dataclasses.dataclass
class Ping:
    peer: str
    address: str           # "" when there was nothing to ping
    sent: int = 0
    received: int = 0
    rtts_ms: T.List[float] = dataclasses.field(default_factory=list)
    below: bool = False    # Windows said "time<1ms": the best is under that, not equal to it
    reason: str = ""       # why not every ping was answered

    @property
    def ok(self) -> bool:
        return self.sent > 0 and self.received == self.sent

    @property
    def family(self) -> str:
        return "v6" if ":" in self.address else "v4"

    @property
    def text(self) -> str:
        """In words: "v4 4/4 21.3 ms" (the best), then the reason if some were lost."""
        if not self.address:
            return self.reason
        best = f" {'<' if self.below else ''}{min(self.rtts_ms):.1f} ms" if self.rtts_ms else ""
        return f"{self.family} {self.received}/{self.sent}{best}" + (f" ({self.reason})" if self.reason else "")


def known_peers(m: core.Machine) -> T.List[str]:
    """Every other node this machine has a host file for, reachable or not."""
    me = core.setting(core.read_lines(os.path.join(m.conf, "tinc.conf")), "Name")
    return [n for n in core._listdir(os.path.join(m.conf, "hosts")) if re.match(r"^\w+$", n) and n != me]


def mesh_addresses(m: core.Machine, peer: str) -> T.List[str]:
    """The peer's own addresses in the mesh: its one-address Subnets (/32, /128), IPv4 first. Wider subnets (a
    whole network), MAC subnets and malformed lines are left out."""
    out = []
    for line in core.read_lines(os.path.join(m.conf, "hosts", peer)):
        value = core.setting([line], "Subnet")
        if not value:
            continue
        try:
            net = ipaddress.ip_network(value.split("#")[0].strip())
        except ValueError:
            continue
        if net.num_addresses == 1 and str(net.network_address) not in out:
            out.append(str(net.network_address))
    return [a for a in out if ":" not in a] + [a for a in out if ":" in a]


def ping_command(system: str, address: str, count: int) -> T.List[str]:
    v6 = ":" in address
    if system == "Windows":   # the full path: never a ping.exe from the current folder
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "ping.exe")
        return [exe, "-6" if v6 else "-4", "-n", str(count), "-w", "2000", address]
    if system == "Darwin":    # ping6 has no -W; it gives up by itself about 10 s after the last one
        return (["/sbin/ping6", "-n", "-c", str(count), address] if v6
                else ["/sbin/ping", "-n", "-c", str(count), "-W", "2000", address])
    return ["ping", "-6" if v6 else "-4", "-n", "-c", str(count), "-W", "2", address]


# a reply's own time, in any language: "time=0.03 ms", "时间=12ms", "temps<1ms". The summary lines ("Minimum = 12ms",
# "min/avg/max = 1/2/3 ms") have a space before the number or no unit after it.
_REPLY = re.compile(r"(?<=\S)([=<])(\d+(?:\.\d+)?)\s*ms")


def parse_ping(output: str) -> T.Tuple[T.List[float], bool, str]:
    """(reply times in ms, best is "below", the tool's own error) from the system ping's output."""
    rtts, below, error = [], False, ""
    for line in output.splitlines():
        hit = _REPLY.search(line)
        if hit and "DUP!" not in line:
            rtts.append(float(hit.group(2)))
            below = below or hit.group(1) == "<"
        said = re.match(r"^ping6?: (.+)$", line) or re.match(r"^From \S+ icmp_seq=\d+ (.+)$", line)
        if said and not error:
            error = said.group(1).strip()
    return rtts, below, error


def ping_address(m: core.Machine, peer: str, address: str, count: int = PING_COUNT) -> Ping:
    rc, out = core._run(ping_command(m.system, address, count), timeout=count * 2 + 14, env={"LC_ALL": "C"})
    rtts, below, error = parse_ping(out)
    rtts = rtts[:count]
    r = Ping(peer, address, count, len(rtts), rtts, below)
    if not r.ok:
        if rc == 127:
            r.sent, r.reason = 0, f"no ping program on this machine ({out.strip()})"
        elif error:
            r.reason = error
        elif not rtts:
            r.reason = "no answer: the peer is off the mesh, or its firewall drops ping"
        else:
            r.reason = f"{count - len(rtts)} lost"
    return r


def ping(m: core.Machine, peers: T.Iterable[str], reachable: T.Optional[T.Set[str]] = None,
         count: int = PING_COUNT) -> T.List[Ping]:
    """Ping every mesh address of every peer, all at once. ``reachable``: the peers tinc has a path to now, None if
    tinc could not be asked; a peer tinc has no path to is not pinged, the reason says so at once."""
    jobs: T.List[T.Union[Ping, T.Tuple[str, str]]] = []
    for p in peers:
        addresses = mesh_addresses(m, p)
        if not addresses:
            jobs.append(Ping(p, "", reason=f"no mesh address: hosts/{p} has no one-address Subnet"))
        elif reachable is not None and p not in reachable:
            jobs.append(Ping(p, "", reason="not reachable: tinc has no path to it now"))
        else:
            jobs += [(p, a) for a in addresses]
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as pool:
        waits = [j if isinstance(j, Ping) else pool.submit(ping_address, m, j[0], j[1], count) for j in jobs]
        return [w if isinstance(w, Ping) else w.result() for w in waits]


# ---------------------------------------------------------------------------------------------
# The log


def log_paths(m: core.Machine) -> T.List[str]:
    return [os.path.join(m.conf, "tinc.log"), core._root() + f"/var/log/tfam-{m.net}.log"]


def _tail(path: str) -> T.List[str]:
    """The end of a log file. tincd may write the system's own words in another encoding (a Chinese Windows), so a
    byte that is not UTF-8 is replaced, never an error."""
    with open(path, "rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(max(0, size - LOG_BYTES))
        lines = file.read().decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > LOG_BYTES else lines   # the first one is cut in the middle


def log_tail(m: core.Machine, lines: int = LOG_LINES) -> T.Tuple[str, T.List[str]]:
    """(where it was read, tinc's last log lines). Raises when there is none, or no right to read it."""
    for path in log_paths(m):
        try:
            return path, _tail(path)[-lines:]
        except FileNotFoundError:
            continue
        except PermissionError:
            raise core.NoPermission(f"no permission to read {path}", core.rights_hint(m, "log"))
    if m.system != "Linux":
        raise core.MeshNodeError(f"no log yet ({' and '.join(log_paths(m))} do not exist)")
    unit = f"tfam-{m.net}"
    rc, out = core._run(["journalctl", "-q", "-u", unit, "-n", str(lines), "--no-pager", "-o", "short-iso"], timeout=20)
    got = out.splitlines()
    if rc == 0 and got:
        return f"journalctl -u {unit}", got
    if hasattr(os, "geteuid") and os.geteuid() != 0:   # -q: the journal does not say that it hides the lines
        raise core.NoPermission(f"no permission to read the journal of {unit}", core.rights_hint(m, "log"))
    raise core.MeshNodeError(f"no log lines for {unit}" + (f": {out.strip()[:200]}" if rc else ""))


_KEY_BLOCK = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)", re.S)


def scrub(m: core.Machine, text: str) -> str:
    """tincd never logs a private key; the export makes sure of it: any PEM private key block, and any line of this
    machine's own key files, is taken out."""
    text = _KEY_BLOCK.sub("[private key removed]", text)
    try:
        names = [n for n in core._listdir(m.conf) if n.endswith(".priv")]
    except core.NoPermission:
        return text
    for name in names:
        try:
            lines = core.read_lines(os.path.join(m.conf, name))
        except core.NoPermission:   # the usual case for a plain user: the key is closed, as it should be
            continue
        for line in lines:
            if len(line.strip()) >= 16 and not line.startswith("-----"):
                text = text.replace(line.strip(), "[private key removed]")
    return text


def export_text(m: core.Machine, s: core.Status, pings: T.Iterable[Ping] = (), now: T.Optional[dt.datetime] = None) -> str:
    """One text with what a check needs: when, versions, every peer's path, the pings,
    then tinc's log."""
    when = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = "running" if s.running else ("no permission to look" if s.denied else "NOT running")
    out = ["tinc mesh export", f"when: {when}", f"app: mesh-node {__version__} ({m.system})",
           f"me: {s.me}  network: {s.net}  tinc: {state}, {s.version}"]
    if s.error:
        out.append(f"status error: {s.error}")
    by_peer: T.Dict[str, T.List[Ping]] = {}
    for p in pings:
        by_peer.setdefault(p.peer, []).append(p)
    if s.peers:
        out.append("peers (name  path now  address  delay  cipher):")
    for peer in s.peers:
        out.append(f"  {peer.name}  {peer.path}  {peer.address}  {peer.delay}  {peer.cipher or '-'}")
        out += [f"    ping {r.text}  {r.address}" for r in by_peer.pop(peer.name, [])]
    out += [f"  {name}  ping {r.text}  {r.address}" for name, rs in sorted(by_peer.items()) for r in rs]
    try:
        where, lines = log_tail(m, 2000)
        out.append(f"--- tincd log (last part; {where}) ---")
        out += lines
    except core.MeshNodeError as ex:
        out.append(f"--- tincd log: {ex}")
    return scrub(m, "\n".join(out) + "\n")


def export(m: core.Machine, path: str, s: core.Status, pings: T.Iterable[Ping] = ()) -> str:
    """Write the export as a NEW UTF-8 file. On Windows with a byte order mark: PowerShell 5 and older editors take a
    file without one for the system's code page."""
    path = os.path.abspath(os.path.expanduser(path))
    text = export_text(m, s, pings)
    try:
        with open(path, "x", encoding="utf-8-sig" if m.system == "Windows" else "utf-8") as file:
            file.write(text)
    except FileExistsError:
        raise core.MeshNodeError(f"{path} exists already; choose another name")
    except OSError as ex:
        raise core.MeshNodeError(f"cannot write {path}: {ex.strerror}")
    return path


# ---------------------------------------------------------------------------------------------
# Retry


def _live(m: core.Machine) -> T.Dict[str, str]:
    """Our live connections: peer -> its dump line up to the socket number, which a new connection changes."""
    rc, out = core._run(m.tinc + ["dump", "connections"], timeout=10)
    if rc != 0:
        raise core.look_error(m, out, "retry")
    live = {}
    for line in out.splitlines():
        w = line.split()
        if len(w) >= 3 and w[1] == "at" and not line.startswith("<"):
            live[w[0]] = line.split(" status ")[0]
    return live


def retry(m: core.Machine) -> T.Tuple[bool, str]:
    """Ask the running tincd to try its missing connections now instead of at its next timer (up to 15 minutes
    away). No restart. Live connections stay up, and this checks it."""
    before = _live(m)
    rc, out = core._run(m.tinc + ["retry"], timeout=10)
    if rc != 0:
        raise core.look_error(m, out, "retry")
    time.sleep(2)
    after = _live(m)
    kept = [n for n, line in before.items() if after.get(n) == line]
    changed = sorted(set(before) - set(kept))
    new = sorted(set(after) - set(before))
    text = f"tinc retries its missing connections now; {len(kept)} of {len(before)} live connection(s) kept"
    if new:
        text += f"; new: {', '.join(new)}"
    if changed:
        text += f"; changed meanwhile: {', '.join(changed)}"
    return not changed, text
