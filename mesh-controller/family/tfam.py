#!/usr/bin/env python3
"""tfam: deploy a tinc family from one file, idempotently.

The family file holds a few settings and then one host per line:

    name  id  ssh  address  udp

and, after the hosts, optional pair lines (udp_pin needs mesh-tinc on <from>, addr on <on>):

    udp_pin  <from|*>  <to>  <address>[:<port>]  [--both-ways | --one-way] [--only]
    addr     <on>  <peer|*>  <tcp|udp|all>  <config|pull|passive>  <on|off>
    fast_rtt_ms  <a>  <b>  <ms>
    try_addr  <on>  <peer>  <address>[:<port>]
    tcp_only  <a>  <b>

udp_pin: "on <from>, send <to>'s UDP to this address" (a port forward on a router B, or another
route). tfam writes `UDPAddress = <address> [<port>]` into hosts/<to> on <from> only; `*` means
every other member that sends UDP, and a pair line wins over a `*` line. Without a port the host
is pinned and the port follows what tinc learns. Strict: when the pin does not answer, tinc falls
back to TCP over the meta connection, never to <to>'s other UDP addresses.
  --both-ways (the default) also means `addr <to> <from> udp pull off`; --one-way doesn't.
  --only: <from> reaches <to> only through the center: --both-ways plus `addr <from> <to> tcp
  config off`, `addr <from> <to> tcp pull off`, `addr <to> <from> tcp pull off` and `addr <to>
  <from> tcp passive off`. Never with the center `first` as <from> or <to>, nor with `*`.

addr: "on <on>, where <peer>'s address may come from". config = the family file, pull = what
other nodes say about <peer>, passive = <peer>'s own traffic (its UDP packets; for tcp, its
incoming meta connection). tfam writes `UDPPull`, `UDPPassive`, `TCPPull` or `TCPPassive = no`
into hosts/<peer> on <on> only; `tcp config off` drops every `Address` line there and
`ConnectTo = <peer>` from <on>'s tinc.conf (both, never one); `udp config` is a pin: use udp_pin.
`all` = udp and tcp. `*` = every member but <on> and the center `first` (never a tcp knob's peer); a
pair line wins over `*`, and an `on` line only undoes a `*` line (on is the default). The knobs a
pin implies merge with addr lines by the same rules; a line saying the opposite of one is refused.
check also refuses a knob that leaves a peer no UDP address (udp pull and passive off with no
pin, or with a host-only pin), udp pull off on both ends of an unpinned pair (neither would send
the first packet), two lines for one knob, and tcp passive off on the center for `*`.
check and plan show each pin and each knob on its own ◆ line.

Setting `fast_rtt_ms = 10` (the default) is for tdiag only: a pair whose rtt is above it is on a slow
path. tfam renders nothing from it. The pair line `fast_rtt_ms <a> <b> <ms>` (no `=`, four columns) gives
the pair a↔b its own budget, both directions, in place of the global value (a far pair: two continents apart is
~165 ms by distance). Also tdiag only, also rendered nowhere; check refuses an unknown host, a self pair,
ms not a number above 0, and a second line for the same pair (either order). check and plan show each
pair budget on its own ◆ line.

try_addr: "on <on>, try this address for <peer> first". tfam writes `Address = <address> <port>` into
hosts/<peer> on <on> only, before the shared Address lines from <peer>'s address column; tinc tries
them in order, so <on> reaches <peer> there when it can and falls back to the shared ones. For a mobile
member: `try_addr den mid [<mid's IPv6>]` makes den's meta connection to mid IPv6 when den's network has it,
so the edges carry den's IPv6 and the members learn it, while the other hosts keep mid's IPv4. Without
a port, <peer>'s port. A try_addr line implies `addr <on> <peer> tcp pull off` (TCPPull = no): without it
tinc dials the address that worked last (its address cache) and those other nodes report before any
Address line, so the order would never hold; the center may be its peer, as try_addr gives it an Address
line. check refuses an unknown host, <on> = <peer>, the same address twice for one pair
(or one already in <peer>'s address column), and a pair whose `tcp config` is off (no Address lines
there). check and plan show each one on its own ◆ line.

tcp_only: each of a and b sends its own data to the other over their meta connection (TCP), not UDP; every
other pair keeps UDP, and so does a packet either one relays for others. tfam writes `DataOverTCP = yes` into
hosts/<b> on a and hosts/<a> on b (mesh-tinc's DataOverTCP: local only, unlike a per-peer
TCPOnly it goes into no edge, so no other member changes how it reaches a or b; the UDP probes between a and b
go on). The pair needs a direct meta connection (the center, the host, a ConnectTo); without one nothing
changes. For a pair whose UDP the network on the way hurts: `tcp_only pod mid` gives pod TCP to mid,
while pod's other pairs stay direct UDP. deploy refuses a dist whose tincd lacks DataOverTCP (an older tincd
would ignore the line without a word). check refuses an unknown host, a = b, the same pair twice (either order),
a pair where either side is TCPOnly already (udp off) and a udp_pin between the two.

direct_path <a> <b> <udp|udp,tcp|tcp,udp|tcp>: the order in which a and b try a direct path to each other (mesh-tinc's
DirectPath): udp is tinc's own behaviour; udp,tcp punches a direct TCP connection when UDP
is not confirmed for 10 s; tcp,udp punches at once and sends the pair's own data over it; tcp sends the pair no
UDP at all. tfam writes `DirectPath = <order>` into hosts/<b> on a and hosts/<a> on b, and `TCPHolePunch = yes`
into the tinc.conf of both (a TCP hole punch needs it on both ends; Windows has no SO_REUSEPORT, tincd keeps it
off there). Local: no other member changes how it reaches a or b. deploy refuses a dist whose tincd lacks
DirectPath. check refuses an unknown host, a = b, the same pair twice, an unknown order, a pair that also has a
tcp_only line, and a pair where either side is TCPOnly already (udp off).

path_order <a> <b> <entries>: the address families and protocols a and b may use with each other (mesh-tinc's
PathOrder), a comma list of udp6, udp4, tcp6, tcp4 (each at most once, in order of
preference; the older names, ipv4-udp and the like, are refused). What is not listed is not used
between them: no address of an unlisted family, no UDP without a udp entry, none of their own data inside the meta
connection without a tcp entry (relayed traffic is never dropped). tfam writes `PathOrder = <entries>` into
hosts/<b> on a and hosts/<a> on b: the same list on both sides, a path between two machines is the same path both
ways. Local: no other member changes how it reaches a or b. The node-wide list is never tfam's (mesh-node writes
it into conf.d on that machine). deploy refuses a dist whose tincd lacks these names (`tincd --version` prints the
line "PathOrder names: udp6 udp4 tcp6 tcp4"). check refuses an unknown host, a = b, the same pair twice, a bad list,
a pair that also has a direct_path or tcp_only line (they set the same thing), and udp entries for a side that is
TCPOnly already (udp off).

Config time (how the control point reaches a host): ssh.
Runtime (how tinc runs there): address, udp.

Every run probes each host, compares what is there with what the file wants,
and changes only the difference: the binary when its checksum differs, the key
only when none exists (a key is never replaced), a config file only when its
content differs, and the service only when something changed or it is down.
Running it twice in a row changes nothing the second time.

Platforms: Linux is deployed. macOS (utun, launchd) and Windows (TAP-Windows, tincd's own
service) are EXPERIMENTAL: check/plan/status work on them; deploy refuses them unless
--experimental is given. The OS is detected first, as the ssh user, without root.
TFAM_SANDBOX=<path under the remote user's home> (macOS/Windows only) puts every remote path
under that folder and leaves services alone: the whole deploy path can be tried on a real host
without touching the system. Keys and logs of a sandbox run go to <state>/<net>-sandbox.

Usage:
    mesh-controller check   FAMILY [--probe]     (--probe: also ask each host its OS over ssh, no root)
    mesh-controller plan    FAMILY [--host NAME ...]
    mesh-controller deploy  FAMILY [--host NAME ...] [--restart] [--experimental]
    mesh-controller status  FAMILY [--host NAME ...]
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import dataclasses
import datetime as dt
import hashlib
import io
import ipaddress
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import typing as T

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir(variable: str, name: str) -> str:
    """The folder that the variable names, else <name> in our own data folder. A folder that is named and does not
    exist is an error: a typing mistake must not look like a mesh that has no state yet."""
    named = os.environ.get(variable)
    if named:
        path = os.path.abspath(os.path.expanduser(named))
        if not os.path.isdir(path):
            raise SystemExit(f"✗ {variable} names a folder that does not exist: {path}")
        return path
    base = os.environ.get("XDG_DATA_HOME", "")
    if not os.path.isabs(base):     # unset, empty or relative: the XDG rule says to ignore it
        base = os.path.expanduser("~/.local/share")
    return os.path.join(base, "mesh-controller", name)


def make_private(path: str) -> None:
    """Make the folder and what is missing above it for this user alone: keys and addresses are in there."""
    missing = []
    while not os.path.isdir(path):
        missing.append(path)
        path = os.path.dirname(path)
    for folder in reversed(missing):
        os.makedirs(folder, mode=0o700, exist_ok=True)


DIST_ROOT = data_dir("TFAM_DIST", "dist")
STATE_ROOT = data_dir("TFAM_STATE", "family")
PREFIX = "/opt/tinc-fam"
REMOTE_DIR = os.path.join(KIT, "family", "remote")
TMP_ROOT = os.path.expanduser(os.environ.get("TFAM_TMP", "~/tmp/tfam"))
SANDBOX = os.environ.get("TFAM_SANDBOX", "").strip().strip("/\\")
# Our folder in the user's home on a Windows host. Every action brings all its files, so nothing in it is needed later.
WIN_HOME_DIR = "mesh-controller/tfam"
SUITES = ("aes-256-gcm", "chacha20-poly1305")
NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")
NET_RE = re.compile(r"^[a-z0-9_]{1,10}$")
HOSTNAME_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
PIN_WORD = "udp_pin"
ADDR_WORD = "addr"
TCPONLY_WORD = "tcp_only"   # the pair line `tcp_only <a> <b>`: that pair over TCP only
DIRECT_WORD = "direct_path"  # the pair line `direct_path <a> <b> <order>`: mesh-tinc's DirectPath on both sides
DIRECT_ORDERS = ("udp", "udp,tcp", "tcp,udp", "tcp")
PATH_WORD = "path_order"    # the pair line `path_order <a> <b> <entries>`: mesh-tinc's PathOrder on both sides
PATH_ENTRIES = ("udp6", "udp4", "tcp6", "tcp4")
TRY_WORD = "try_addr"       # the pair line `try_addr <on> <peer> <address>[:<port>]`
FAST_WORD = "fast_rtt_ms"   # the global setting `fast_rtt_ms = <ms>`, and the pair line `fast_rtt_ms <a> <b> <ms>`
TRANSPORTS = ("tcp", "udp", "all")
SOURCES = ("config", "pull", "passive")
STATES = ("on", "off")
PIN_FLAGS = ("--both-ways", "--one-way", "--only")
# The order of a viewer's knobs for one peer, in plan lines and in hosts/<peer>.
KNOB_ORDER = (("udp", "pull"), ("udp", "passive"), ("tcp", "config"), ("tcp", "pull"), ("tcp", "passive"))
# The tincd option each knob writes (`<option> = no`); tcp config has none: it is the Address and ConnectTo lines.
KNOB_OPTION = {("udp", "pull"): "UDPPull", ("udp", "passive"): "UDPPassive",
               ("tcp", "pull"): "TCPPull", ("tcp", "passive"): "TCPPassive"}

Log = T.Callable[[str], None]


def _print(line: str) -> None:
    print(line, flush=True)


# --------------------------------------------------------------------------
# The family file


@dataclasses.dataclass
class Host:
    name: str
    id: int
    ssh: str
    addresses: T.List[T.Tuple[str, T.Optional[int]]]
    udp: bool
    line: int


@dataclasses.dataclass
class Pin:
    """udp_pin <src|*> <dst> <host>[:<port>]: on src, dst's UDP goes to host (and port)."""
    src: str            # a host name, or "*"
    dst: str
    host: str
    port: T.Optional[int]
    line: int
    both: bool = True   # --both-ways (the default): on dst, `addr dst src udp pull off`
    only: bool = False  # --only: the "src reaches dst only through the center" profile

    def flag(self) -> str:
        return "--only" if self.only else ("--both-ways" if self.both else "--one-way")

    def address(self) -> str:
        h = f"[{self.host}]" if ":" in self.host else self.host
        return f"{h}:{self.port}" if self.port else h

    def tinc_line(self) -> str:
        return f"UDPAddress = {self.host} {self.port}" if self.port else f"UDPAddress = {self.host}"


@dataclasses.dataclass
class Knob:
    """addr <on> <peer|*> <tcp|udp> <config|pull|passive> <on|off>: on <on>, where <peer>'s address may come
    from. An addr line with `all` becomes two knobs (udp and tcp); a udp_pin or try_addr line implies some (`via`)."""
    on: str
    peer: str           # a host name, or "*" (every member but <on> and the center `first`)
    transport: str      # udp | tcp
    source: str         # config | pull | passive
    state: str          # on | off
    line: int
    text: str = ""      # the line as written, for messages
    via: str = ""       # "" for an addr line; "udp_pin line N --flag" or "try_addr line N" for an implied knob
    star: bool = False  # *-level: an addr * line, or implied by a udp_pin * line; a pair-level knob wins

    def what(self) -> str:
        return f"{self.transport} {self.source} {self.state}"

    def origin(self) -> str:
        if self.via:
            return f"from {self.via}"
        return f"{ADDR_WORD} line {self.line}" + (" for *" if self.star else "")

    def where(self) -> str:
        """The start of an error message: the line number and the line, like the pin checks."""
        return f"line {self.line}: {self.text}"


@dataclasses.dataclass
class RttBudget:
    """fast_rtt_ms <a> <b> <ms>: tdiag judges the pair a↔b (both directions) against ms, not the global value."""
    a: str
    b: str
    ms: float
    line: int

    def pair(self) -> T.FrozenSet[str]:
        return frozenset((self.a, self.b))


@dataclasses.dataclass
class TcpOnlyPair:
    """tcp_only <a> <b>: each side's own data to the other over their meta connection (DataOverTCP = yes in its copy of the other)."""
    a: str
    b: str
    line: int

    def other(self, name: str) -> str:
        return self.b if name == self.a else self.a


@dataclasses.dataclass
class DirectPathPair:
    """direct_path <a> <b> <order>: DirectPath = <order> in each side's copy of the other, TCPHolePunch on both."""
    a: str
    b: str
    order: str
    line: int

    def other(self, name: str) -> str:
        return self.b if name == self.a else self.a


@dataclasses.dataclass
class PathOrderPair:
    """path_order <a> <b> <entries>: PathOrder = <entries> in each side's copy of the other."""
    a: str
    b: str
    entries: T.List[str]
    line: int

    def other(self, name: str) -> str:
        return self.b if name == self.a else self.a

    def value(self) -> str:
        return ", ".join(self.entries)


@dataclasses.dataclass
class TryAddr:
    """try_addr <on> <peer> <address>[:<port>]: on <on>, hosts/<peer> tries this address before the shared ones."""
    on: str
    peer: str
    host: str
    port: T.Optional[int]
    line: int

    def address(self) -> str:
        h = f"[{self.host}]" if ":" in self.host else self.host
        return f"{h}:{self.port}" if self.port else h


@dataclasses.dataclass
class Family:
    path: str
    net: str = "fam"
    first: str = ""
    ipv4: T.Optional[ipaddress.IPv4Network] = None
    ipv6: T.Optional[ipaddress.IPv6Network] = None
    port: int = 655
    cipher: str = "aes-256-gcm"
    dist: str = "latest"
    ssh_config: str = ""
    fast_rtt_ms: float = 10.0  # tdiag only: a pair whose rtt is above it is on a slow path (tfam renders nothing)
    mtu: int = 0               # setting `mtu`: the mesh interface's MTU on every member (0 = the OS default)
    keepalive: int = 0         # setting `keepalive`: UDPKeepalive seconds in every host file (0 = none; mesh-tinc)
    max_timeout: int = 0       # setting `max_timeout`: tinc's MaxTimeout, the longest wait between redials of a lost
    #                            ConnectTo peer (0 = tinc's default 900 s; 60 is a good value)
    log_level: int = -1        # setting `log_level`: tinc's LogLevel on every member (-1 = unset, tinc's 0; 2 shows
    #                            connections: dials, 'Already connected', autodisconnects)
    hosts: T.List[Host] = dataclasses.field(default_factory=list)
    pins: T.List[Pin] = dataclasses.field(default_factory=list)
    knobs: T.List[Knob] = dataclasses.field(default_factory=list)       # the addr lines (`all` split in two)
    rtt_budgets: T.List[RttBudget] = dataclasses.field(default_factory=list)  # the fast_rtt_ms pair lines, file order
    try_addrs: T.List[TryAddr] = dataclasses.field(default_factory=list)      # the try_addr lines, file order
    tcp_only_pairs: T.List[TcpOnlyPair] = dataclasses.field(default_factory=list)  # the tcp_only lines, file order
    direct_pairs: T.List[DirectPathPair] = dataclasses.field(default_factory=list)  # the direct_path lines, file order
    path_pairs: T.List[PathOrderPair] = dataclasses.field(default_factory=list)  # the path_order lines, file order
    # tdiag only, like fast_rtt_ms: the checked pair budgets (a pair line that check refused is not here)
    fast_rtt_pairs: T.Dict[T.FrozenSet[str], float] = dataclasses.field(default_factory=dict)
    fast_rtt_lines: T.Dict[T.FrozenSet[str], int] = dataclasses.field(default_factory=dict)  # each pair's line
    warnings: T.List[str] = dataclasses.field(default_factory=list)

    def pin_for(self, viewer: str, dst: str) -> T.Optional[Pin]:
        """The pin viewer uses for dst: its own pair line, else a `*` line (not for itself, and
        not on a viewer that sends no UDP)."""
        if viewer == dst:
            return None
        star = None
        for pin in self.pins:
            if pin.dst != dst:
                continue
            if pin.src == viewer:
                return pin
            if pin.src == "*":
                star = pin
        if star is not None:
            try:
                if not self.host(viewer).udp:
                    return None
            except KeyError:
                return None
        return star

    def fast_rtt_pair(self, a: str, b: str) -> T.Optional[float]:
        """The pair a↔b's own rtt budget (a fast_rtt_ms pair line, either order), else None."""
        return self.fast_rtt_pairs.get(frozenset((a, b)))

    def fast_rtt_for(self, a: str, b: str) -> float:
        """The rtt budget tdiag judges a → b against: the pair's fast_rtt_ms line, else the global fast_rtt_ms."""
        ms = self.fast_rtt_pair(a, b)
        return self.fast_rtt_ms if ms is None else ms

    def pins_of(self, viewer: str) -> T.List[Pin]:
        """Every pin in effect on viewer, by destination order in the file."""
        out = []
        for host in self.hosts:
            pin = self.pin_for(viewer, host.name)
            if pin is not None:
                out.append(pin)
        return out

    def implied_knobs(self) -> T.List[Knob]:
        """The knobs the udp_pin lines imply, from each pin in effect (a pair pin wins over a `*` pin):
        --both-ways: on <to>, `<from> udp pull off`; --only adds on <from>, `<to> tcp config off` and
        `tcp pull off`, and on <to>, `<from> tcp pull off` and `tcp passive off`. A `*` pin implies *-level
        knobs and, like an `addr <on> * ...` line, never one about the center `first`."""
        out: T.List[Knob] = []
        for pin in self.pins:
            if pin.src == "*":
                srcs = [h.name for h in self.hosts if h.name != self.first and self.pin_for(h.name, pin.dst) is pin]
            else:
                srcs = [pin.src] if self.pin_for(pin.src, pin.dst) is pin else []
            via = f"{PIN_WORD} line {pin.line} {pin.flag()}"
            text = f"{PIN_WORD} {pin.src} {pin.dst} {pin.address()} {pin.flag()}"
            for src in srcs:
                want: T.List[T.Tuple[str, str, str, str]] = []
                if pin.both or pin.only:
                    want.append((pin.dst, src, "udp", "pull"))
                if pin.only:
                    want += [(src, pin.dst, "tcp", "config"), (src, pin.dst, "tcp", "pull"),
                             (pin.dst, src, "tcp", "pull"), (pin.dst, src, "tcp", "passive")]
                for on, peer, transport, source in want:
                    out.append(Knob(on, peer, transport, source, "off", pin.line, text, via, pin.src == "*"))
        for t in self.try_addrs:      # tinc's cache and the edges would come before the Address lines
            out.append(Knob(t.on, t.peer, "tcp", "pull", "off", t.line, f"{TRY_WORD} {t.on} {t.peer} {t.address()}",
                            f"{TRY_WORD} line {t.line}", False))
        return out

    def knob_for(self, viewer: str, peer: str, transport: str, source: str,
                 implied: T.Optional[T.List[Knob]] = None) -> T.Optional[Knob]:
        """The knob in effect on viewer for peer: a pair-level knob (an addr pair line first, then one a pair
        pin implies) wins over a *-level one. `*` never covers viewer itself nor the center `first`."""
        if viewer == peer:
            return None
        pair = star = None
        for knob in self.knobs + (self.implied_knobs() if implied is None else implied):
            if knob.on != viewer or knob.transport != transport or knob.source != source:
                continue
            if knob.star:
                if star is None and (knob.peer == peer or (knob.peer == "*" and peer != self.first)):
                    star = knob
            elif pair is None and knob.peer == peer:
                pair = knob
        return pair or star

    def knobs_of(self, viewer: str) -> T.List[Knob]:
        """Every knob in effect on viewer (on and off), by peer in file order, then KNOB_ORDER; a `*` knob
        comes back once per peer it covers, with that peer's name."""
        implied = self.implied_knobs()
        out = []
        for host in self.hosts:
            for transport, source in KNOB_ORDER:
                knob = self.knob_for(viewer, host.name, transport, source, implied)
                if knob is not None:
                    out.append(dataclasses.replace(knob, peer=host.name) if knob.peer == "*" else knob)
        return out

    def knob_off(self, viewer: str, peer: str, transport: str, source: str,
                 implied: T.Optional[T.List[Knob]] = None) -> bool:
        knob = self.knob_for(viewer, peer, transport, source, implied)
        return knob is not None and knob.state == "off"

    def direct_of(self, viewer: str) -> T.List[DirectPathPair]:
        """The direct_path lines viewer is one side of."""
        return [d for d in self.direct_pairs if viewer in (d.a, d.b)]

    def path_of(self, viewer: str) -> T.List[PathOrderPair]:
        """The path_order lines viewer is one side of."""
        return [p for p in self.path_pairs if viewer in (p.a, p.b)]

    def tcp_only_of(self, viewer: str) -> T.List[TcpOnlyPair]:
        """The tcp_only lines naming viewer, in file order."""
        return [t for t in self.tcp_only_pairs if viewer in (t.a, t.b)]

    def try_addrs_of(self, viewer: str) -> T.List[TryAddr]:
        """The try_addr lines on viewer, in file order (the order tinc tries them)."""
        return [t for t in self.try_addrs if t.on == viewer]

    def host(self, name: str) -> Host:
        for host in self.hosts:
            if host.name == name:
                return host
        raise KeyError(name)

    @property
    def iface(self) -> str:
        return f"tf-{self.net}"[:15]

    def vpn_ipv4(self, host: Host) -> T.Optional[ipaddress.IPv4Address]:
        return self.ipv4[host.id] if self.ipv4 else None

    def vpn_ipv6(self, host: Host) -> T.Optional[ipaddress.IPv6Address]:
        return self.ipv6[host.id] if self.ipv6 else None

    def port_of(self, host: Host) -> int:
        for _, port in host.addresses:
            if port:
                return port
        return self.port


def _parse_address(text: str) -> T.Tuple[str, T.Optional[int]]:
    """host, host:port, [v6]:port, or a bare IPv6 address."""
    m = re.match(r"^\[([0-9A-Fa-f:.]+)\](?::(\d+))?$", text)
    if m:
        return m.group(1), int(m.group(2)) if m.group(2) else None
    if text.count(":") > 1:
        ipaddress.IPv6Address(text)
        return text, None
    if ":" in text:
        host, port = text.rsplit(":", 1)
        return host, int(port)
    return text, None


def _parse_pin_address(text: str) -> T.Tuple[str, T.Optional[int]]:
    """host, host:port, [v6]:port or a bare IPv6 address; the host is an IP or a DNS name."""
    try:
        host, port = _parse_address(text)
    except ValueError:
        raise ValueError("not host[:port], [v6]:port or a bare IPv6 address") from None
    if port is not None and not 0 < port < 65536:
        raise ValueError(f"port {port} is not 1-65535")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not HOSTNAME_RE.match(host):
            raise ValueError(f"{host!r} is neither an IP address nor a DNS name") from None
    return host, port


def check_pins(fam: Family) -> T.List[str]:
    """The udp_pin rules: known names, from != to, both ends send UDP, one pin per pair."""
    errors: T.List[str] = []
    names = {h.name: h for h in fam.hosts}
    seen: T.Dict[T.Tuple[str, str], int] = {}
    for pin in fam.pins:
        where = f"line {pin.line}: {PIN_WORD} {pin.src} {pin.dst}"
        bad = False
        for role, name in (("from", pin.src), ("to", pin.dst)):
            if name == "*" and role == "from":
                continue
            if name not in names:
                errors.append(f"{where}: no host named {name!r} ({role})")
                bad = True
        if bad:
            continue
        if pin.src == pin.dst:
            errors.append(f"{where}: from and to are the same host")
            continue
        dst = names[pin.dst]
        if not dst.udp:
            errors.append(f"{where}: {pin.dst} sends no UDP (it has udp off, TCPOnly): the pin would be dead")
        if pin.src != "*" and not names[pin.src].udp:
            errors.append(f"{where}: {pin.src} sends no UDP (it has udp off, TCPOnly): the pin would be dead")
        # A pin on another member's own address: A would take that member's packets for <to>'s.
        for member in fam.hosts:
            if member.name == pin.dst:
                continue          # pinning <to> to its own address takes nothing from anyone
            for addr, mport in member.addresses:
                if addr.lower() != pin.host.lower():
                    continue
                mport = mport or fam.port_of(member)
                if pin.port is not None and pin.port == mport:
                    errors.append(f"{where}: {pin.address()} is {member.name}'s own address: "
                                  f"its packets would be taken for {pin.dst}'s")
                elif pin.port is None and fam.port_of(dst) == mport:
                    errors.append(f"{where}: host-only pin {pin.host} is {member.name}'s address and "
                                  f"{pin.dst} uses the same port {mport}: its packets would be taken for "
                                  f"{pin.dst}'s (give the pin a port)")
                elif pin.port is None:
                    fam.warnings.append(f"{where}: host-only pin {pin.host} is {member.name}'s address "
                                        f"(port {mport}); if {pin.dst}'s port becomes {mport} they collide")
        key = (pin.src, pin.dst)
        if key in seen:
            errors.append(f"{where}: this pair is already pinned on line {seen[key]}")
        else:
            seen[key] = pin.line
    return errors


def check_rtt_budgets(fam: Family) -> T.List[str]:
    """The fast_rtt_ms pair lines: known names, a != b, one line per pair (either order). Fills fam.fast_rtt_pairs
    with the lines that pass."""
    errors: T.List[str] = []
    names = {h.name for h in fam.hosts}
    fam.fast_rtt_pairs, fam.fast_rtt_lines = {}, {}
    seen: T.Dict[T.FrozenSet[str], int] = {}
    for budget in fam.rtt_budgets:
        where = f"line {budget.line}: {FAST_WORD} {budget.a} {budget.b}"
        unknown = [name for name in (budget.a, budget.b) if name not in names]
        if unknown:
            errors += [f"{where}: no host named {name!r}" for name in dict.fromkeys(unknown)]
            continue
        if budget.a == budget.b:
            errors.append(f"{where}: a pair needs two hosts, {budget.a} is both")
            continue
        key = budget.pair()
        if key in seen:
            errors.append(f"{where}: this pair already has a budget on line {seen[key]} (order does not matter)")
            continue
        seen[key] = budget.line
        fam.fast_rtt_pairs[key] = budget.ms
        fam.fast_rtt_lines[key] = budget.line
    return errors


def check_direct_path(fam: Family) -> T.List[str]:
    """The direct_path lines: known names, a != b, one line per pair, a known order, no tcp_only on the pair, no udp-off side."""
    errors: T.List[str] = []
    names = {h.name for h in fam.hosts}
    seen: T.Dict[T.FrozenSet[str], int] = {}
    for d in fam.direct_pairs:
        where = f"line {d.line}: {DIRECT_WORD} {d.a} {d.b} {d.order}"
        unknown = [name for name in (d.a, d.b) if name not in names]
        if unknown:
            errors += [f"{where}: no host named {name!r}" for name in dict.fromkeys(unknown)]
            continue
        if d.a == d.b:
            errors.append(f"{where}: a pair needs two hosts")
            continue
        if d.order not in DIRECT_ORDERS:
            errors.append(f"{where}: the order must be one of {', '.join(DIRECT_ORDERS)}")
            continue
        key = frozenset((d.a, d.b))
        if key in seen:
            errors.append(f"{where}: this pair is already on line {seen[key]}")
            continue
        seen[key] = d.line
        both = [t for t in fam.tcp_only_pairs if {t.a, t.b} == {d.a, d.b}]
        if both:
            errors.append(f"{where}: the {TCPONLY_WORD} line {both[0].line} sets this pair's data path too; keep one")
            continue
        whole = [n for n in (d.a, d.b) if not fam.host(n).udp]
        if whole:
            errors.append(f"{where}: {whole[0]} is TCPOnly for every peer already (udp off); drop the line")
    return errors


def check_path_order(fam: Family) -> T.List[str]:
    """The path_order lines: known names, a != b, one line per pair, a good list, no direct_path or tcp_only on the
    pair, no udp entries for a udp-off side."""
    errors: T.List[str] = []
    names = {h.name for h in fam.hosts}
    seen: T.Dict[T.FrozenSet[str], int] = {}
    for p in fam.path_pairs:
        where = f"line {p.line}: {PATH_WORD} {p.a} {p.b} {','.join(p.entries)}"
        unknown = [name for name in (p.a, p.b) if name not in names]
        if unknown:
            errors += [f"{where}: no host named {name!r}" for name in dict.fromkeys(unknown)]
            continue
        if p.a == p.b:
            errors.append(f"{where}: a pair needs two hosts")
            continue
        if not p.entries or any(e not in PATH_ENTRIES for e in p.entries) or len(set(p.entries)) != len(p.entries):
            errors.append(f"{where}: the entries must be some of {', '.join(PATH_ENTRIES)}, each at most once")
            continue
        key = frozenset((p.a, p.b))
        if key in seen:
            errors.append(f"{where}: this pair is already on line {seen[key]}")
            continue
        seen[key] = p.line
        same = ([(DIRECT_WORD, d.line) for d in fam.direct_pairs if {d.a, d.b} == {p.a, p.b}]
                + [(TCPONLY_WORD, t.line) for t in fam.tcp_only_pairs if {t.a, t.b} == {p.a, p.b}])
        if same:
            errors.append(f"{where}: the {same[0][0]} line {same[0][1]} sets this pair's paths too; keep one")
            continue
        whole = [n for n in (p.a, p.b) if not fam.host(n).udp]
        if whole and any(e.startswith("udp") for e in p.entries):
            errors.append(f"{where}: {whole[0]} is TCPOnly for every peer already (udp off); list tcp entries only")
    return errors


def check_tcp_only(fam: Family) -> T.List[str]:
    """The tcp_only lines: known names, a != b, one line per pair, neither side TCPOnly already, no udp_pin between."""
    errors: T.List[str] = []
    names = {h.name for h in fam.hosts}
    seen: T.Dict[T.FrozenSet[str], int] = {}
    for t in fam.tcp_only_pairs:
        where = f"line {t.line}: {TCPONLY_WORD} {t.a} {t.b}"
        unknown = [name for name in (t.a, t.b) if name not in names]
        if unknown:
            errors += [f"{where}: no host named {name!r}" for name in dict.fromkeys(unknown)]
            continue
        if t.a == t.b:
            errors.append(f"{where}: a pair needs two hosts")
            continue
        key = frozenset((t.a, t.b))
        if key in seen:
            errors.append(f"{where}: this pair is already on line {seen[key]}")
            continue
        seen[key] = t.line
        whole = [n for n in (t.a, t.b) if not fam.host(n).udp]
        if whole:
            errors.append(f"{where}: {whole[0]} is TCPOnly for every peer already (udp off); drop the line")
            continue
        pinned = [p for p in fam.pins if {p.src, p.dst} == {t.a, t.b}]
        if pinned:
            errors.append(f"{where}: the udp_pin on line {pinned[0].line} sends UDP between them; drop one of the two")
    return errors


def check_try_addrs(fam: Family, effective: bool = True) -> T.List[str]:
    """The try_addr lines: known names, on != peer, one line per (on, peer, address), not an address the peer's
    column already gives, and (when the knobs are sound) not a pair whose tcp config is off on <on>."""
    errors: T.List[str] = []
    names = {h.name for h in fam.hosts}
    seen: T.Dict[T.Tuple[str, str, str, T.Optional[int]], int] = {}
    implied = fam.implied_knobs() if effective else []
    for t in fam.try_addrs:
        where = f"line {t.line}: {TRY_WORD} {t.on} {t.peer} {t.address()}"
        unknown = [name for name in (t.on, t.peer) if name not in names]
        if unknown:
            errors += [f"{where}: no host named {name!r}" for name in dict.fromkeys(unknown)]
            continue
        if t.on == t.peer:
            errors.append(f"{where}: a host does not connect to itself")
            continue
        peer = fam.host(t.peer)
        port = t.port or fam.port_of(peer)
        key = (t.on, t.peer, t.host, port)
        if key in seen:
            errors.append(f"{where}: the same address for this pair is already on line {seen[key]}")
            continue
        seen[key] = t.line
        if any(a == t.host and (p or fam.port_of(peer)) == port for a, p in peer.addresses):
            errors.append(f"{where}: {t.peer}'s address column already gives it (line {peer.line}); "
                          f"try_addr is for an address only some hosts should use")
            continue
        if effective and fam.knob_off(t.on, t.peer, "tcp", "config", implied):
            errors.append(f"{where}: tcp config is off for {t.peer} on {t.on}, so hosts/{t.peer} has no "
                          f"Address lines there; drop one of the two lines")
    return errors


def _lines(*knobs: Knob) -> str:
    """'line 12 (addr ...) and line 13 (...)': the lines that set these knobs, each once."""
    seen: T.List[T.Tuple[int, str]] = []
    for knob in knobs:
        if (knob.line, knob.text) not in seen:
            seen.append((knob.line, knob.text))
    return " and ".join(f"line {line} ({text})" for line, text in seen)


def check_knobs(fam: Family, effective: bool = True) -> T.List[str]:
    """The addr rules (V8): each line on its own, the udp_pin flags, explicit lines
    against the knobs the pins imply, then what is in effect per viewer and peer (skipped while a line
    or a pin is wrong, so one mistake gives one message)."""
    errors: T.List[str] = []
    names = {h.name for h in fam.hosts}
    center = f"the center (first = {fam.first})"

    # 1. each addr line on its own (an `all` line is two knobs: one message per line)
    good: T.List[Knob] = []
    seen: T.Dict[T.Tuple[str, str, str, str], int] = {}
    for knob in fam.knobs:
        where = knob.where()
        bad = []
        if knob.on not in names:
            bad.append(f"no host named {knob.on!r} (on)" + (": <on> is one host, never *" if knob.on == "*" else ""))
        if knob.peer != "*" and knob.peer not in names:
            bad.append(f"no host named {knob.peer!r} (peer)")
        if knob.transport not in TRANSPORTS:
            bad.append(f"unknown transport {knob.transport!r} (want tcp, udp or all)")
        if knob.source not in SOURCES:
            bad.append(f"unknown source {knob.source!r} (want config, pull or passive)")
        if knob.state not in STATES:
            bad.append(f"unknown state {knob.state!r} (want on or off)")
        if bad:
            errors += [f"{where}: {b}" for b in bad]
            continue
        if knob.on == knob.peer:
            errors.append(f"{where}: on and peer are the same host")
        elif knob.transport == "udp" and knob.source == "config":
            errors.append(f"{where}: udp config is not a knob: a UDP address from config is a pin, "
                          f"write a {PIN_WORD} line")
        elif knob.peer == fam.first and knob.transport == "tcp":
            errors.append(f"{where}: {center} is never a tcp knob's peer: the meta graph must keep its path "
                          f"through it (udp knobs about it are fine)")
        elif (knob.on == fam.first and knob.star and knob.transport == "tcp" and knob.source == "passive"
              and knob.state == "off"):
            errors.append(f"{where}: tcp passive off on {center} for *: every member dials it, it would "
                          f"refuse them all")
        elif knob.star and knob.state == "on":
            errors.append(f"{where}: an on line only undoes a * line; on is the default, a * line can "
                          f"only say off")
        else:
            key = (knob.on, knob.peer, knob.transport, knob.source)
            if key in seen:
                if seen[key] != knob.line:
                    errors.append(f"{where}: {knob.on} {knob.peer} {knob.transport} {knob.source} is already "
                                  f"set on line {seen[key]}")
                continue
            seen[key] = knob.line
            good.append(knob)

    # 2. the udp_pin flags
    for pin in fam.pins:
        where = f"line {pin.line}: {PIN_WORD} {pin.src} {pin.dst}"
        if pin.only and pin.src == "*":
            errors.append(f"{where}: --only needs a named <from>: * would cover {center} too")
        elif pin.only and fam.first in (pin.src, pin.dst):
            errors.append(f"{where}: --only when <from> or <to> is {center}: the profile reaches "
                          f"<to> only through the center")

    if errors or not effective:
        return list(dict.fromkeys(errors))

    # 3. an addr line against a knob a pin implies for the same (on, peer, transport, source)
    implied = fam.implied_knobs()
    for knob in good:
        for imp in implied:
            if (imp.on, imp.peer, imp.transport, imp.source, imp.star) == (
                    knob.on, knob.peer, knob.transport, knob.source, knob.star) and imp.state != knob.state:
                errors.append(f"{knob.where()}: conflicts with {imp.via} (line {imp.line}), which sets "
                              f"{imp.on} {imp.peer} {imp.what()}: keep one")
    # an on line undoes a *-level knob (an addr * line, or one a udp_pin * line implies), nothing else
    for knob in good:
        if knob.state != "on" or knob.star:
            continue
        under = [k for k in fam.knobs + implied
                 if k.star and k.state == "off" and (k.on, k.transport, k.source) == (knob.on, knob.transport, knob.source)
                 and k.peer in ("*", knob.peer)]
        if not under:
            errors.append(f"{knob.where()}: an on line only undoes a * line, and no * line sets "
                          f"{knob.on} * {knob.transport} {knob.source} off (on is the default)")
    if errors:
        return list(dict.fromkeys(errors))

    # 4. what is in effect, per viewer and peer
    hosts = [h.name for h in fam.hosts]
    for i, viewer in enumerate(hosts):
        for j, peer in enumerate(hosts):
            if viewer == peer:
                continue
            pull = fam.knob_for(viewer, peer, "udp", "pull", implied)
            passive = fam.knob_for(viewer, peer, "udp", "passive", implied)
            pin = fam.pin_for(viewer, peer)
            if pull and passive and pull.state == passive.state == "off":
                if pin is None:
                    errors.append(f"{_lines(pull, passive)}: on {viewer} for {peer}, udp pull off and udp passive "
                                  f"off with no {PIN_WORD}: {viewer} would never have a UDP address for {peer} "
                                  f"(a confusing TCPOnly; tincd warns)")
                elif pin.port is None:
                    errors.append(f"{_lines(pull, passive)}: on {viewer} for {peer}, udp pull off and udp passive "
                                  f"off with the host-only {PIN_WORD} on line {pin.line} ({pin.address()}): nothing "
                                  f"could set the port (give the pin a port; tincd would not pin it)")
            if j < i:
                continue        # the deadlock: each pair once
            back = fam.knob_for(peer, viewer, "udp", "pull", implied)
            if (pull and back and pull.state == back.state == "off"
                    and fam.pin_for(viewer, peer) is None and fam.pin_for(peer, viewer) is None):
                errors.append(f"{_lines(pull, back)}: udp pull off on both {viewer} (for {peer}) and {peer} "
                              f"(for {viewer}) with no {PIN_WORD} either way: neither sends the first UDP "
                              f"packet, the pair would stay on TCP for good")
    return list(dict.fromkeys(errors))


def parse_family(path: str, text: T.Optional[str] = None) -> T.Tuple[Family, T.List[str]]:
    """Parse a family file. Returns the family and a list of errors (empty = OK)."""
    if text is None:
        with open(path, "r", encoding="utf-8") as file:
            text = file.read()
    fam = Family(path=path)
    errors: T.List[str] = []
    settings: T.Dict[str, str] = {}

    for num, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" in line and len(line.split()) <= 3 and line.split()[1:2] == ["="]:
            key, value = (part.strip() for part in line.split("=", 1))
            settings[key] = value
            continue
        cols = line.split()
        if cols[0] == FAST_WORD:
            # the setting `fast_rtt_ms = <ms>` was taken above; a line with `=` that got here is neither form
            if "=" in line:
                errors.append(f"line {num}: the setting is '{FAST_WORD} = <ms>', the pair line "
                              f"'{FAST_WORD} <a> <b> <ms>' (no '=')")
                continue
            if len(cols) != 4:
                errors.append(f"line {num}: want '{FAST_WORD} <a> <b> <ms>', got {len(cols)} columns")
                continue
            try:
                ms = float(cols[3])
            except ValueError:
                ms = float("nan")
            if not 0 < ms < float("inf"):
                errors.append(f"line {num}: {FAST_WORD} must be a number of milliseconds above 0, got {cols[3]!r}")
                continue
            fam.rtt_budgets.append(RttBudget(cols[1], cols[2], ms, num))
            continue
        if cols[0] == PIN_WORD:
            if not 4 <= len(cols) <= 6:
                errors.append(f"line {num}: want '{PIN_WORD} <from|*> <to> <address>[:<port>] "
                              f"[--both-ways|--one-way] [--only]', got {len(cols)} columns")
                continue
            try:
                host, port = _parse_pin_address(cols[3])
            except ValueError as ex:
                errors.append(f"line {num}: {PIN_WORD} address {cols[3]!r}: {ex}")
                continue
            flags = cols[4:]
            bad = [f for f in flags if f not in PIN_FLAGS]
            if bad:
                errors.append(f"line {num}: {PIN_WORD} flag {bad[0]!r}: want --both-ways, --one-way or --only")
                continue
            if len(set(flags)) != len(flags) or {"--both-ways", "--one-way"} <= set(flags):
                errors.append(f"line {num}: {PIN_WORD}: give each flag once, and --both-ways or --one-way, not both")
                continue
            if "--only" in flags and "--one-way" in flags:
                errors.append(f"line {num}: {PIN_WORD}: --only includes --both-ways, it cannot be --one-way")
                continue
            fam.pins.append(Pin(cols[1], cols[2], host, port, num,
                                both="--one-way" not in flags, only="--only" in flags))
            continue
        if cols[0] == DIRECT_WORD:
            if len(cols) != 4:
                errors.append(f"line {num}: want '{DIRECT_WORD} <a> <b> <{'|'.join(DIRECT_ORDERS)}>', got {len(cols)} columns")
                continue
            fam.direct_pairs.append(DirectPathPair(cols[1], cols[2], cols[3].lower(), num))
            continue
        if cols[0] == PATH_WORD:
            if len(cols) < 4:
                errors.append(f"line {num}: want '{PATH_WORD} <a> <b> <entries>', got {len(cols)} columns")
                continue
            entries = [e.lower() for e in ",".join(cols[3:]).split(",") if e]
            fam.path_pairs.append(PathOrderPair(cols[1], cols[2], entries, num))
            continue
        if cols[0] == TCPONLY_WORD:
            if len(cols) != 3:
                errors.append(f"line {num}: want '{TCPONLY_WORD} <a> <b>', got {len(cols)} columns")
                continue
            fam.tcp_only_pairs.append(TcpOnlyPair(cols[1], cols[2], num))
            continue
        if cols[0] == TRY_WORD:
            if len(cols) != 4:
                errors.append(f"line {num}: want '{TRY_WORD} <on> <peer> <address>[:<port>]', got {len(cols)} columns")
                continue
            try:
                host, port = _parse_pin_address(cols[3])
            except ValueError as ex:
                errors.append(f"line {num}: {TRY_WORD} address {cols[3]!r}: {ex}")
                continue
            if port is not None and not 0 < port < 65536:
                errors.append(f"line {num}: {TRY_WORD} port {port} is not 1-65535")
                continue
            fam.try_addrs.append(TryAddr(cols[1], cols[2], host, port, num))
            continue
        if cols[0] == ADDR_WORD:
            if len(cols) != 6:
                errors.append(f"line {num}: want '{ADDR_WORD} <on> <peer|*> <tcp|udp|all> <config|pull|passive> "
                              f"<on|off>', got {len(cols)} columns")
                continue
            _, on, peer, transport, source, state = cols
            text = " ".join(cols)
            for transport_one in (("udp", "tcp") if transport == "all" else (transport,)):
                fam.knobs.append(Knob(on, peer, transport_one, source, state, num, text, star=peer == "*"))
            continue
        if len(cols) not in (4, 5):
            errors.append(f"line {num}: want 'name id ssh address [udp]', got {len(cols)} columns")
            continue
        name, hid, ssh, address = cols[:4]
        udp = cols[4] if len(cols) == 5 else "auto"
        try:
            if not NAME_RE.match(name):
                raise ValueError(f"name {name!r}: tinc allows only letters, digits and _")
            if name in (PIN_WORD, ADDR_WORD, FAST_WORD, TRY_WORD, TCPONLY_WORD, DIRECT_WORD, PATH_WORD):
                raise ValueError(f"name {name!r} is reserved for pair lines")
            host = Host(
                name=name,
                id=int(hid),
                ssh=ssh,
                addresses=[] if address == "-" else [_parse_address(a) for a in address.split(",")],
                udp=udp != "off",
                line=num,
            )
            if udp not in ("auto", "on", "off"):
                raise ValueError(f"udp must be auto, on or off, got {udp!r}")
            fam.hosts.append(host)
        except ValueError as ex:
            errors.append(f"line {num}: {ex}")

    known = {"net", "first", "ipv4", "ipv6", "port", "cipher", "dist", "ssh_config", "fast_rtt_ms", "mtu",
             "keepalive", "max_timeout", "log_level"}
    for key in settings:
        if key not in known:
            errors.append(f"unknown setting {key!r} (known: {', '.join(sorted(known))})")
    try:
        fam.net = settings.get("net", fam.net)
        if not NET_RE.match(fam.net):
            errors.append(f"net {fam.net!r}: use 1-10 of a-z 0-9 _")
        fam.first = settings.get("first", "")
        if "mtu" in settings:
            fam.mtu = int(settings["mtu"])
            if not 1280 <= fam.mtu <= 1500:
                errors.append(f"mtu {fam.mtu}: use 1280-1500 (IPv6 needs at least 1280)")
        if "keepalive" in settings:
            fam.keepalive = int(settings["keepalive"])
            if not 0 <= fam.keepalive <= 300:
                errors.append(f"keepalive {fam.keepalive}: use 0 (off) to 300 seconds")
        if "log_level" in settings:
            fam.log_level = int(settings["log_level"])
            if not 0 <= fam.log_level <= 5:
                errors.append(f"log_level {fam.log_level}: use 0-5 (2 = connections)")
        if "max_timeout" in settings:
            fam.max_timeout = int(settings["max_timeout"])
            if fam.max_timeout and not 10 <= fam.max_timeout <= 900:
                errors.append(f"max_timeout {fam.max_timeout}: use 0 (tinc's default 900) or 10-900 seconds")
        if "ipv4" in settings and settings["ipv4"] != "-":
            fam.ipv4 = ipaddress.IPv4Network(settings["ipv4"])
        if "ipv6" in settings and settings["ipv6"] != "-":
            fam.ipv6 = ipaddress.IPv6Network(settings["ipv6"])
        fam.port = int(settings.get("port", fam.port))
        fam.cipher = settings.get("cipher", fam.cipher)
        fam.dist = settings.get("dist", fam.dist)
        fam.ssh_config = os.path.expanduser(settings.get("ssh_config", ""))
        if "fast_rtt_ms" in settings:
            try:
                fast = float(settings["fast_rtt_ms"])
            except ValueError:
                fast = float("nan")
            if not 0 < fast < float("inf"):
                raise ValueError(f"fast_rtt_ms must be a number of milliseconds above 0, got {settings['fast_rtt_ms']!r}")
            fam.fast_rtt_ms = fast
    except ValueError as ex:
        errors.append(f"settings: {ex}")

    if fam.cipher not in SUITES:
        errors.append(f"cipher must be one of {', '.join(SUITES)}")
    if not fam.ipv4 and not fam.ipv6:
        errors.append("set at least one of ipv4 / ipv6")
    if not fam.hosts:
        errors.append("no hosts")

    seen_names: T.Dict[str, int] = {}
    seen_ids: T.Dict[int, int] = {}
    for host in fam.hosts:
        if host.name in seen_names:
            errors.append(f"line {host.line}: name {host.name} already on line {seen_names[host.name]}")
        if host.id in seen_ids:
            errors.append(f"line {host.line}: id {host.id} already on line {seen_ids[host.id]}")
        seen_names[host.name] = host.line
        seen_ids[host.id] = host.line
        for net in (fam.ipv4, fam.ipv6):
            if net is not None and not 0 < host.id < net.num_addresses - 1:
                errors.append(f"line {host.line}: id {host.id} does not fit in {net}")

    if not fam.first:
        errors.append("set 'first = <name>': the node everyone connects to")
    elif fam.first not in seen_names:
        errors.append(f"first = {fam.first}: no such host")
    elif not fam.host(fam.first).addresses:
        errors.append(f"first = {fam.first}: it needs an address, the others must be able to reach it")
    pin_errors = check_pins(fam)
    errors += pin_errors
    errors += check_rtt_budgets(fam)
    knob_errors = check_knobs(fam, effective=not pin_errors)
    errors += knob_errors
    errors += check_try_addrs(fam, effective=not pin_errors and not knob_errors)
    errors += check_tcp_only(fam)
    errors += check_direct_path(fam)
    errors += check_path_order(fam)
    return fam, errors


# --------------------------------------------------------------------------
# What each host should have


def render(fam: Family, keys: T.Dict[str, str], oses: T.Optional[T.Dict[str, str]] = None) -> T.Dict[str, T.Dict[str, bytes]]:
    """Files per host (paths relative to the config dir, plus '_unit' for the service file).

    oses maps a host name to its OS (Linux when absent): macOS gets a utun device, ifconfig/route
    scripts and a launchd plist; Windows a TAP adapter by name and netsh .bat scripts."""
    oses = oses or {}
    files: T.Dict[str, T.Dict[str, bytes]] = {}
    host_files: T.Dict[str, bytes] = {}
    for host in fam.hosts:
        if host.name not in keys:
            continue
        lines = [f"# {host.name}: written by tfam, edit the family file instead"]
        for addr, port in host.addresses:
            lines.append(f"Address = {addr} {port or fam.port_of(host)}")
        lines.append(f"Port = {fam.port_of(host)}")
        if fam.ipv4:
            lines.append(f"Subnet = {fam.vpn_ipv4(host)}/32")
        if fam.ipv6:
            lines.append(f"Subnet = {fam.vpn_ipv6(host)}/128")
        if fam.keepalive:
            # mesh-tinc's UDPKeepalive (net_packet.c udp_keepalive_all): each member probes this host's UDP path when
            # idle that long, so a NAT keeps the mapping for pairs with no meta connection (pod<->den at home).
            lines.append(f"UDPKeepalive = {fam.keepalive}")
        lines.append(keys[host.name])
        host_files[f"hosts/{host.name}"] = ("\n".join(lines) + "\n").encode("utf-8")

    reachable = [h for h in fam.hosts if h.addresses and h.name in keys]
    implied = fam.implied_knobs()
    for host in fam.hosts:
        if host.name not in keys:
            continue
        osn = oses.get(host.name, "Linux")
        if osn == "Darwin":
            device = ["DeviceType = utun"]          # macOS names it utunN; tinc-up gets $INTERFACE
        elif osn == "Windows":
            device = [f"Interface = {fam.iface}"]   # the TAP-Windows adapter of that name
        else:
            device = ["DeviceType = tun", f"Interface = {fam.iface}"]
        conf = [
            "# written by tfam; edit the family file instead",
            f"Name = {host.name}",
            "Mode = router",
            *device,
            # No AddressFamily: "any" is tinc's default, and mesh-node sets it in conf.d
            # (a second line for the same key would have to win by line number).
            # Only the ConnectTo lines below: tinc's AutoConnect (on by default) dials members at addresses it
            # learned, and a member reached through a relay's forward shows the relay's address, so it dials
            # the relay under the member's name ("Peer ... is mid instead of den") and leaves stray connections.
            "AutoConnect = no",
            # A lost ConnectTo peer is redialled with a growing wait capped by MaxTimeout (tinc: 900 s).
            *([f"MaxTimeout = {fam.max_timeout}"] if fam.max_timeout else []),
            *([f"LogLevel = {fam.log_level}"] if fam.log_level >= 0 else []),
            f"Port = {fam.port_of(host)}",
            "CipherSuites = all",
            f"PreferredCipherSuite = {fam.cipher}",
        ]
        targets = [fam.first] + [h.name for h in reachable if h.name != fam.first]
        conf += [f"ConnectTo = {t}" for t in targets if t != host.name and t in keys
                 and not fam.knob_off(host.name, t, "tcp", "config", implied)]     # tcp config off: no ConnectTo
        if not host.udp:
            conf.append("TCPOnly = yes")
        if any(d.order != "udp" for d in fam.direct_of(host.name)):
            conf.append("TCPHolePunch = yes")   # direct_path: a TCP hole punch needs it on both ends

        mtu = f" mtu {fam.mtu}" if fam.mtu else ""
        up = ["#!/bin/sh", "# written by tfam", f'ip link set dev "$INTERFACE"{mtu} up']
        if fam.ipv4:
            up.append(f'ip addr replace {fam.vpn_ipv4(host)}/{fam.ipv4.prefixlen} dev "$INTERFACE"')
        if fam.ipv6:
            up.append(f'ip -6 addr replace {fam.vpn_ipv6(host)}/{fam.ipv6.prefixlen} dev "$INTERFACE"')
        down = ["#!/bin/sh", "# written by tfam", 'ip link set dev "$INTERFACE" down']

        unit = f"""[Unit]
Description=tinc family network {fam.net} (tfam)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart={PREFIX}/sbin/tincd -c /etc/tinc/{fam.net} -D --pidfile=/run/tfam-{fam.net}.pid
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
        if osn == "Darwin":
            files[host.name] = {
                "tinc.conf": ("\n".join(conf) + "\n").encode("utf-8"),
                **_darwin_scripts(fam, host),
                **_viewer_host_files(fam, host, host_files),
            }
            continue
        if osn == "Windows":
            files[host.name] = {
                "tinc.conf": ("\n".join(conf) + "\n").encode("utf-8"),
                **_windows_scripts(fam, host),
                **_viewer_host_files(fam, host, host_files),
            }
            continue
        files[host.name] = {
            "tinc.conf": ("\n".join(conf) + "\n").encode("utf-8"),
            "tinc-up": ("\n".join(up) + "\n").encode("utf-8"),
            "tinc-down": ("\n".join(down) + "\n").encode("utf-8"),
            "_unit": unit.encode("utf-8"),
            **_viewer_host_files(fam, host, host_files),
        }
    return files


def _viewer_host_files(fam: Family, viewer: Host, host_files: T.Dict[str, bytes]) -> T.Dict[str, bytes]:
    """The host files as viewer sees them: the shared ones, plus a UDPAddress line in hosts/<to> for
    each pin in effect on viewer, and in hosts/<peer> a `<option> = no` line for each knob off on viewer
    (tcp config off: no Address lines there instead). Without pins and knobs off this is host_files
    itself (byte-identical)."""
    pins = fam.pins_of(viewer.name)
    knobs = [k for k in fam.knobs_of(viewer.name) if k.state == "off"]
    tries = fam.try_addrs_of(viewer.name)
    tcp_only = fam.tcp_only_of(viewer.name)
    directs = fam.direct_of(viewer.name)
    paths = fam.path_of(viewer.name)
    if not pins and not knobs and not tries and not tcp_only and not directs and not paths:
        return host_files
    out = dict(host_files)

    for t in tries:           # first: before the shared Address lines, and in file order among themselves
        path = f"hosts/{t.peer}"
        if path not in out:
            continue
        lines = out[path].decode("utf-8").splitlines()
        done = [i for i, l in enumerate(lines) if l.startswith(f"# {TRY_WORD} line ")]
        at = (done[-1] + 2) if done else next(
            (i for i, l in enumerate(lines) if l.startswith(("Address = ", "Port = "))), len(lines))
        lines[at:at] = [f"# {TRY_WORD} line {t.line}: on {viewer.name}, try this address for {t.peer} first",
                        f"Address = {t.host} {t.port or fam.port_of(fam.host(t.peer))}"]
        out[path] = ("\n".join(lines) + "\n").encode("utf-8")

    def insert(path: str, new: T.List[str], drop_address: bool = False) -> None:
        lines = out[path].decode("utf-8").splitlines()
        if drop_address:
            lines = [l for l in lines if not l.startswith("Address = ")]
        at = next((i for i, l in enumerate(lines) if l.startswith("Ed25519PublicKey")), len(lines))
        lines[at:at] = new
        out[path] = ("\n".join(lines) + "\n").encode("utf-8")

    for pin in pins:
        path = f"hosts/{pin.dst}"
        if path not in out:
            continue          # no key known for dst yet: its file is left out anyway
        insert(path, [f"# udp_pin line {pin.line}: on {viewer.name}, {pin.dst}'s UDP goes here (strict)",
                      pin.tinc_line()])
    for knob in knobs:
        path = f"hosts/{knob.peer}"
        if path not in out:
            continue
        # The comment quotes the line, not its number: moving or removing another line changes no file.
        if (knob.transport, knob.source) == ("tcp", "config"):
            insert(path, [f"# {knob.what()} ({knob.text}): no Address here, no ConnectTo in tinc.conf"],
                   drop_address=True)
        else:
            insert(path, [f"# {knob.what()} ({knob.text})", f"{KNOB_OPTION[knob.transport, knob.source]} = no"])
    for t in tcp_only:
        path = f"hosts/{t.other(viewer.name)}"
        if path not in out:
            continue
        insert(path, [f"# {TCPONLY_WORD} line {t.line}: {t.a} <-> {t.b}: own data over their meta connection (TCP), not UDP",
                      "DataOverTCP = yes"])
    for d in directs:
        path = f"hosts/{d.other(viewer.name)}"
        if path not in out:
            continue
        insert(path, [f"# {DIRECT_WORD} line {d.line}: {d.a} <-> {d.b}: direct paths in the order {d.order}",
                      f"DirectPath = {d.order}"])
    for p in paths:
        path = f"hosts/{p.other(viewer.name)}"
        if path not in out:
            continue
        insert(path, [f"# {PATH_WORD} line {p.line}: {p.a} <-> {p.b}: only these families and protocols",
                      f"PathOrder = {p.value()}"])
    return out


DATA_TCP_MARK = b"DataOverTCP"   # in every tincd that knows DataOverTCP
DIRECT_MARK = b"DirectPath"      # in every tincd that knows DirectPath and TCPHolePunch
PATH_MARK = b"PathOrder names: udp6 udp4 tcp6 tcp4"  # its --version line, in every tincd that knows these names
KNOB_MARK = b"UDPPull"      # in every tincd that knows the knobs; absent before


def knob_dist_problem(fam: Family, viewer: str, tincd: bytes, version: str) -> T.Optional[str]:
    """Why viewer's knobs would do nothing, or None. A tincd older than the knobs reads `UDPPull = no` and the
    others without a word (tested: no warning even at -d5), so a family that sets them with such a dist would
    look right and change nothing. `tcp config off` needs no tincd support: it only leaves lines out."""
    need = sorted({KNOB_OPTION[k.transport, k.source] for k in fam.knobs_of(viewer)
                   if k.state == "off" and (k.transport, k.source) != ("tcp", "config")})
    if not need or KNOB_MARK in tincd:
        return None
    return (f"dist {version} predates the knobs: its tincd would ignore {', '.join(need)} without a word; "
            f"use a dist of a newer mesh-tinc, or drop those lines "
            f"(udp_pin --one-way, no addr pull/passive lines)")


def data_tcp_dist_problem(fam: Family, viewer: str, tincd: bytes, version: str) -> T.Optional[str]:
    """Why viewer's tcp_only lines would do nothing, or None: an older tincd ignores `DataOverTCP = yes` silently."""
    if not fam.tcp_only_of(viewer) or DATA_TCP_MARK in tincd:
        return None
    return (f"dist {version} predates DataOverTCP: its tincd would ignore the {TCPONLY_WORD} line without a word; "
            f"use a dist of a newer mesh-tinc, or drop the line")


def direct_dist_problem(fam: Family, viewer: str, tincd: bytes, version: str) -> T.Optional[str]:
    """Why viewer's direct_path lines would do nothing, or None: an older tincd ignores DirectPath silently."""
    if not fam.direct_of(viewer) or DIRECT_MARK in tincd:
        return None
    return (f"dist {version} predates DirectPath: its tincd would ignore the {DIRECT_WORD} line without a word; "
            f"use a dist of a newer mesh-tinc, or drop the line")


def path_dist_problem(fam: Family, viewer: str, tincd: bytes, version: str) -> T.Optional[str]:
    """Why viewer's path_order lines would do nothing, or None: an older tincd ignores PathOrder silently."""
    if not fam.path_of(viewer) or PATH_MARK in tincd:
        return None
    return (f"dist {version} predates the PathOrder names udp6, udp4, tcp6, tcp4: its tincd would ignore the "
            f"{PATH_WORD} line; use a dist of a newer mesh-tinc, or drop the line")


def describe_path(p: PathOrderPair, viewer: str) -> str:
    """One path_order line, for the ◆ lines of check and plan."""
    return f"{p.other(viewer)}: paths {','.join(p.entries)} only, PathOrder ({PATH_WORD} line {p.line})"


def describe_direct(d: DirectPathPair, viewer: str) -> str:
    """One direct_path line, for the ◆ lines of check and plan: 'den: direct paths udp,tcp, TCPHolePunch (direct_path line 50)'."""
    return f"{d.other(viewer)}: direct paths {d.order}, DirectPath + TCPHolePunch ({DIRECT_WORD} line {d.line})"


def describe_knob(knob: Knob) -> str:
    """One knob in effect, for the ◆ lines of check and plan: '<peer>: udp pull off (from udp_pin line 22 ...)'."""
    if knob.state == "on":
        return f"{knob.peer}: {knob.what()} (the default again; {knob.origin()} undoes a * line)"
    if (knob.transport, knob.source) == ("tcp", "config"):
        return f"{knob.peer}: {knob.what()} (no Address, no ConnectTo; {knob.origin()})"
    return f"{knob.peer}: {knob.what()} ({KNOB_OPTION[knob.transport, knob.source]} = no; {knob.origin()})"


def describe_rtt_budget(budget: RttBudget) -> str:
    """One pair budget, for the ◆ lines of check and plan: 'host ↔ mid: rtt budget 250 ms (fast_rtt_ms line 25)'."""
    return f"{budget.a} ↔ {budget.b}: rtt budget {budget.ms:g} ms ({FAST_WORD} line {budget.line})"


def describe_tcp_only(t: TcpOnlyPair, viewer: str) -> str:
    """One tcp_only line, for the ◆ lines of check and plan: 'mid: own data over TCP, DataOverTCP (tcp_only line 30)'."""
    return f"{t.other(viewer)}: own data over TCP, DataOverTCP ({TCPONLY_WORD} line {t.line})"


def describe_try_addr(t: TryAddr, port: int) -> str:
    """One try_addr line, for the ◆ lines of check and plan: 'mid: tries [2001:db8::1]:655 first (try_addr line 30)'."""
    h = f"[{t.host}]" if ":" in t.host else t.host
    return f"{t.peer}: tries {h}:{t.port or port} first, then its shared addresses ({TRY_WORD} line {t.line})"


def describe_pin(pin: Pin) -> str:
    how = "host and port fixed" if pin.port else "host fixed, the port follows what tinc learns"
    return f"UDP to {pin.dst} pinned at {pin.address()} ({how}; from {PIN_WORD} line {pin.line})"


def _darwin_scripts(fam: Family, host: Host) -> T.Dict[str, bytes]:
    """macOS: utun is point-to-point, so the address goes on with itself as the peer and the
    VPN prefix gets an explicit route to the interface (v4 and v6); a launchd daemon runs tincd."""
    up = ["#!/bin/sh", "# written by tfam (macOS, EXPERIMENTAL)"]
    down = ["#!/bin/sh", "# written by tfam (macOS, EXPERIMENTAL)"]
    if fam.ipv4:
        ip4 = fam.vpn_ipv4(host)
        up.append(f'ifconfig "$INTERFACE" inet {ip4} {ip4} netmask 255.255.255.255 up')
        up.append(f'route -q -n add -inet {fam.ipv4} -interface "$INTERFACE"')
        down.append(f'route -q -n delete -inet {fam.ipv4} -interface "$INTERFACE" 2>/dev/null || true')
    if fam.ipv6:
        up.append(f'ifconfig "$INTERFACE" inet6 {fam.vpn_ipv6(host)} prefixlen 128 alias')
        up.append(f'route -q -n add -inet6 {fam.ipv6} -interface "$INTERFACE"')
        down.append(f'route -q -n delete -inet6 {fam.ipv6} -interface "$INTERFACE" 2>/dev/null || true')
    if fam.mtu:
        up.append(f'ifconfig "$INTERFACE" mtu {fam.mtu}')
    down.append('ifconfig "$INTERFACE" down')
    label = f"local.tfam.{fam.net}"
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- written by tfam (macOS, EXPERIMENTAL): tinc family network {fam.net} -->
<plist version="1.0">
<dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{PREFIX}/sbin/tincd</string>
    <string>-c</string><string>/etc/tinc/{fam.net}</string>
    <string>-D</string>
    <string>--pidfile=/var/run/tfam-{fam.net}.pid</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/var/log/tfam-{fam.net}.log</string>
</dict>
</plist>
"""
    return {
        "tinc-up": ("\n".join(up) + "\n").encode("utf-8"),
        "tinc-down": ("\n".join(down) + "\n").encode("utf-8"),
        "_unit": plist.encode("utf-8"),
    }


def _windows_scripts(fam: Family, host: Host) -> T.Dict[str, bytes]:
    """Windows: netsh on the TAP adapter tinc passes as %INTERFACE%. The v4 set is idempotent;
    v6 is deleted then added, so a restart does not fail on an address that is already there.
    CRLF line ends: cmd.exe mis-parses some LF-only batch files. tincd installs its own service."""
    up = ["@echo off", "rem written by tfam (Windows, EXPERIMENTAL)"]
    if fam.ipv4:
        up.append(f'netsh interface ip set address "%INTERFACE%" static {fam.vpn_ipv4(host)} {fam.ipv4.netmask}')
    if fam.ipv6:
        ip6 = fam.vpn_ipv6(host)
        up.append(f'netsh interface ipv6 delete address "%INTERFACE%" {ip6} >nul 2>&1')
        up.append(f'netsh interface ipv6 add address "%INTERFACE%" {ip6}/{fam.ipv6.prefixlen}')
    if fam.mtu:
        for v in ("ipv4", "ipv6") if fam.ipv6 else ("ipv4",):
            up.append(f'netsh interface {v} set subinterface "%INTERFACE%" mtu={fam.mtu} store=persistent')
    down = ["@echo off", "rem written by tfam (Windows, EXPERIMENTAL)"]
    if fam.ipv6:
        down.append(f'netsh interface ipv6 delete address "%INTERFACE%" {fam.vpn_ipv6(host)} >nul 2>&1')
    return {
        "tinc-up.bat": ("\r\n".join(up) + "\r\n").encode("utf-8"),
        "tinc-down.bat": ("\r\n".join(down) + "\r\n").encode("utf-8"),
    }


# --------------------------------------------------------------------------
# The remote side: one POSIX sh script, run as root, one action per call.

REMOTE = r"""
set -u
ACTION=$1 NET=$2 NAME=$3 IFACE=$4
PREFIX=/opt/tinc-fam
CONF=/etc/tinc/$NET
PID=/run/tfam-$NET.pid
UNIT=/etc/systemd/system/tfam-$NET.service
LOG=/var/log/tfam-$NET.log
sha() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
has_systemd() { [ -d /run/systemd/system ]; }
running() {
  if has_systemd && systemctl is-active --quiet "tfam-$NET"; then return 0; fi
  [ -f "$PID" ] && kill -0 "$(cut -d' ' -f1 "$PID")" 2>/dev/null
}
# Disconnected on this machine (mesh-node's Disconnect): the unit exists and is disabled. A deploy then
# updates files and binary but never enables or starts it. Without systemd there is no such state.
disconnected() { has_systemd && [ -f "$UNIT" ] && [ "$(systemctl is-enabled "tfam-$NET" 2>/dev/null)" = disabled ]; }
stop() {
  if has_systemd; then systemctl stop "tfam-$NET"; return; fi
  "$PREFIX/sbin/tinc" -c "$CONF" --pidfile="$PID" stop >/dev/null 2>&1 || true
  i=0; while running && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done
}
restart() {
  if has_systemd; then
    systemctl daemon-reload; systemctl enable --quiet "tfam-$NET"; systemctl restart "tfam-$NET"
  else
    stop
    "$PREFIX/sbin/tincd" -c "$CONF" --pidfile="$PID" --logfile="$LOG"
  fi
}
case $ACTION in
probe)
  echo "os=$(uname -s)"; echo "arch=$(uname -m)"
  if has_systemd; then echo systemd=1; else echo systemd=0; fi
  if [ -x "$PREFIX/sbin/tincd" ]; then echo "bin=$(sha "$PREFIX/sbin/tincd"):$(sha "$PREFIX/sbin/tinc" 2>/dev/null)"; else echo bin=-; fi
  if [ -s "$CONF/ed25519_key.priv" ] && [ -s "$CONF/ed25519_key.pub" ]; then echo "key=$(cat "$CONF/ed25519_key.pub")"; else echo key=-; fi
  if running; then echo running=1; else echo running=0; fi
  if disconnected; then echo disconnected=1; else echo disconnected=0; fi
  if [ -d "$CONF" ]; then
    (cd "$CONF" && for f in tinc.conf tinc-up tinc-down hosts/*; do [ -f "$f" ] && echo "file:$f=$(sha "$f")"; done)
  fi
  [ -f "$UNIT" ] && echo "file:_unit=$(sha "$UNIT")"
  [ -f "$CONF/.tfam-managed" ] && sed 's/^/managed:/' "$CONF/.tfam-managed"
  exit 0 ;;
install)
  T=$(mktemp -d)
  # a cut-off upload must never be installed: tar must succeed and every file must match its checksum
  if ! tar -xf - -C "$T"; then rm -rf "$T"; echo "error=upload incomplete (tar failed), nothing installed"; exit 1; fi
  if [ -f "$T/SHA256SUMS" ]; then
    while read -r want f; do
      if [ "$(sha "$T/$f")" != "$want" ]; then rm -rf "$T"; echo "error=upload incomplete ($f checksum), nothing installed"; exit 1; fi
    done < "$T/SHA256SUMS"
  fi
  for b in tincd tinc; do [ -s "$T/$b" ] || { rm -rf "$T"; echo "error=upload has no $b, nothing installed"; exit 1; }; done
  mkdir -p "$PREFIX/sbin"
  for b in tincd tinc; do install -m 0755 "$T/$b" "$PREFIX/sbin/$b.new" && mv -f "$PREFIX/sbin/$b.new" "$PREFIX/sbin/$b"; done
  rm -rf "$T"; echo "bin=$(sha "$PREFIX/sbin/tincd"):$(sha "$PREFIX/sbin/tinc")" ;;
genkey)
  mkdir -p "$CONF/hosts"; chmod 0700 "$CONF"
  [ -f "$CONF/tinc.conf" ] || echo "Name = $NAME" > "$CONF/tinc.conf"
  if [ ! -s "$CONF/ed25519_key.priv" ]; then
    "$PREFIX/sbin/tinc" -c "$CONF" -b generate-ed25519-keys </dev/null >/dev/null 2>&1 || { echo "error=key generation failed"; exit 1; }
  fi
  if [ ! -s "$CONF/ed25519_key.pub" ]; then
    grep -h '^Ed25519PublicKey' "$CONF/hosts/$NAME" | tail -n 1 > "$CONF/ed25519_key.pub"
  fi
  [ -s "$CONF/ed25519_key.pub" ] || { echo "error=no public key in $CONF/hosts/$NAME"; exit 1; }
  echo "key=$(cat "$CONF/ed25519_key.pub")" ;;
apply)
  DISC=0; disconnected && DISC=1   # read before anything is written: a new unit is "disabled" until enabled
  T=$(mktemp -d)
  # $5: how many files were sent. tar takes an upload cut off between two files for a whole one.
  if ! tar -xf - -C "$T" || [ "$(find "$T" -type f | wc -l)" -ne "${5:-0}" ]; then
    rm -rf "$T"; echo "error=upload incomplete, nothing changed"; exit 1
  fi
  # From here on it goes to its end, also when the ssh session is gone: the session may run through the very tincd that
  # stops below, and then the next echo would end this shell and leave tinc stopped.
  trap '' HUP PIPE
  mkdir -p "$CONF/hosts"; chmod 0700 "$CONF"
  changed=0
  for f in $(cd "$T" && find . -type f ! -name _unit | sed 's|^\./||'); do
    if [ ! -f "$CONF/$f" ] || [ "$(sha "$T/$f")" != "$(sha "$CONF/$f")" ]; then
      cp "$T/$f" "$CONF/$f.tfam-new" && mv -f "$CONF/$f.tfam-new" "$CONF/$f"; changed=$((changed+1)); echo "wrote=$f"
    fi
  done
  chmod 0755 "$CONF/tinc-up" "$CONF/tinc-down"
  if [ -f "$CONF/.tfam-managed" ]; then
    while read -r f; do
      if [ -n "$f" ] && [ ! -f "$T/$f" ] && [ -f "$CONF/$f" ]; then rm -f "$CONF/$f"; changed=$((changed+1)); echo "removed=$f"; fi
    done < "$CONF/.tfam-managed"
  fi
  (cd "$T" && find . -type f ! -name _unit | sed 's|^\./||' | sort) > "$CONF/.tfam-managed"
  if has_systemd && { [ ! -f "$UNIT" ] || [ "$(sha "$T/_unit")" != "$(sha "$UNIT")" ]; }; then
    cp "$T/_unit" "$UNIT"; changed=$((changed+1)); echo "wrote=_unit"
  fi
  rm -rf "$T"
  if [ "$DISC" = 1 ]; then
    systemctl daemon-reload; echo disconnected=1; echo restarted=0
  elif [ "$changed" -gt 0 ] || [ "${TFAM_RESTART:-0}" = 1 ] || ! running; then restart; echo restarted=1; else echo restarted=0; fi
  echo "changed=$changed" ;;
status)
  if running; then echo running=1; else echo running=0; fi
  "$PREFIX/sbin/tinc" -c "$CONF" --pidfile="$PID" dump reachable nodes 2>&1 | sed 's/^/node:/'
  ip -br addr show dev "$IFACE" 2>&1 | sed 's/^/iface:/' ;;
ping)
  # Count a reply only when the route to that address goes through tinc's interface: another
  # tunnel (or a default route) may answer for any address.
  if ! running; then echo "ping:skipped=not running"; exit 0; fi
  for ip in $5; do
    case $ip in *:*) p="ping -6"; r="ip -6 route get";; *) p="ping"; r="ip route get";; esac
    if ! $r "$ip" 2>/dev/null | grep -q " dev $IFACE "; then echo "ping:$ip=offvpn"; continue; fi
    if $p -c 1 -W 3 "$ip" >/dev/null 2>&1; then echo "ping:$ip=ok"; else echo "ping:$ip=fail"; fi
  done ;;
*) echo "error=unknown action $ACTION"; exit 2 ;;
esac
"""


@dataclasses.dataclass
class Result:
    rc: int
    out: str
    err: str

    def kv(self) -> T.Dict[str, str]:
        res: T.Dict[str, str] = {}
        for line in self.out.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                res[k] = v
        return res

    def lines(self, prefix: str) -> T.List[str]:
        return [l[len(prefix):] for l in self.out.splitlines() if l.startswith(prefix)]


def ssh_command(fam: Family, host: Host) -> T.Tuple[T.List[str], T.Dict[str, str]]:
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10"]
    env = dict(os.environ)
    if fam.ssh_config:
        cmd += ["-F", fam.ssh_config]
    target = host.ssh
    m = re.match(r"^(.*?):(\d+)$", target)
    if m and "[" not in target:
        target = m.group(1)
        cmd += ["-p", m.group(2)]
    cmd.append(target)
    return cmd, env


def _remote_script(name: str) -> str:
    with open(os.path.join(REMOTE_DIR, name), "r", encoding="utf-8") as file:
        return file.read()


def remote(fam: Family, host: Host, action: str, data: bytes = b"", extra: str = "", restart: bool = False,
           plat: str = "Linux") -> Result:
    """Run one action of the remote script on a host. plat picks the script: Linux (below),
    Darwin (family/remote/darwin.sh) or Windows (family/remote/windows.ps1)."""
    if plat == "Darwin":
        return _remote_darwin(fam, host, action, data, extra, restart)
    if plat == "Windows":
        return _remote_windows(fam, host, action, data, extra, restart)
    script = base64.b64encode(REMOTE.encode("utf-8")).decode("ascii")
    args = " ".join(shlex.quote(a) for a in (action, fam.net, host.name, fam.iface, extra))
    envset = "TFAM_RESTART=1 " if restart else ""
    inner = (
        f'S=$(echo {script} | base64 -d); '
        f'if [ "$(id -u)" = 0 ]; then {envset}/bin/sh -c "$S" tfam {args}; '
        f'else sudo -n env {envset}/bin/sh -c "$S" tfam {args}; fi'
    )
    cmd, env = ssh_command(fam, host)
    cmd.append("/bin/sh -c " + shlex.quote(inner))
    limit = transfer_timeout(data)
    try:
        proc = subprocess.run(cmd, input=data, capture_output=True, env=env, timeout=limit)
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {limit} s")
    return Result(
        proc.returncode,
        proc.stdout.decode("utf-8", errors="replace"),
        proc.stderr.decode("utf-8", errors="replace"),
    )


def _run(cmd: T.List[str], env: T.Dict[str, str], data: bytes = b"", timeout: int = 120) -> Result:
    try:
        proc = subprocess.run(cmd, input=data, capture_output=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout} s")
    return Result(proc.returncode, proc.stdout.decode("utf-8", errors="replace"),
                  proc.stderr.decode("utf-8", errors="replace"))


def _remote_darwin(fam: Family, host: Host, action: str, data: bytes, extra: str, restart: bool) -> Result:
    """macOS: root through sudo -n. Without it a probe still runs as the ssh user (TFAM_NOROOT=1,
    read-only) and any other action stops with error=needs root. A sandbox runs as the ssh user."""
    script = base64.b64encode(_remote_script("darwin.sh").encode("utf-8")).decode("ascii")
    args = " ".join(shlex.quote(a) for a in (action, fam.net, host.name, fam.iface, extra))
    envset = ("TFAM_RESTART=1 " if restart else "")
    run = f'/bin/sh -c "$S" tfam {args}'
    if SANDBOX:
        inner = f'S=$(echo {script} | base64 -D); TFAM_SANDBOX="$HOME"/{shlex.quote(SANDBOX)} {envset}{run}'
    else:
        inner = (
            f'S=$(echo {script} | base64 -D); '
            f'if [ "$(id -u)" = 0 ]; then {envset}{run}; '
            f'elif sudo -n true 2>/dev/null; then sudo -n env {envset}{run}; '
            f'elif [ {shlex.quote(action)} = probe ]; then TFAM_NOROOT=1 {run}; '
            f'else echo "error=needs root: sudo -n is not allowed for $(id -un) here"; exit 3; fi'
        )
    cmd, env = ssh_command(fam, host)
    cmd.append("/bin/sh -c " + shlex.quote(inner))
    return _run(cmd, env, data, timeout=transfer_timeout(data))


def scp_command(fam: Family, host: Host, sources: T.List[str], dest: str) -> T.Tuple[T.List[str], T.Dict[str, str]]:
    """scp with the same options as ssh_command (config, port)."""
    ssh, env = ssh_command(fam, host)
    target = ssh[-1]
    opts = ssh[1:-1]
    cmd = ["scp", "-q", "-r"]
    i = 0
    while i < len(opts):
        if opts[i] == "-p":
            cmd += ["-P", opts[i + 1]]
            i += 2
        else:
            cmd.append(opts[i])
            i += 1
    return cmd + sources + [f"{target}:{dest}"], env


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _ps_encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _remote_windows(fam: Family, host: Host, action: str, data: bytes, extra: str, restart: bool) -> Result:
    """Windows: the script and this action's files go by scp into our own folder under the
    ssh user's profile (mesh-controller/tfam/<net>/<name>/), then a short -EncodedCommand
    launcher runs the script as a scriptblock (works whether OpenSSH starts PowerShell or cmd,
    and the execution policy never applies). Binaries/config arrive as a tar from plan(), which
    is unpacked here into the stage: tincd.exe/tinc.exe -> bin/, everything else -> files/."""
    rdir = f"{WIN_HOME_DIR}/{fam.net}/{host.name}"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    os.makedirs(TMP_ROOT, exist_ok=True)
    local = tempfile.mkdtemp(prefix=f"win-{host.name}-", dir=TMP_ROOT)
    stage_name = f"stage-{stamp}-{action}"
    stage = os.path.join(local, stage_name)
    os.makedirs(os.path.join(stage, "files"))
    os.makedirs(os.path.join(stage, "bin"))
    if data:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r") as tar:
            for member in tar.getmembers():
                if not member.isfile() or member.name.startswith(("/", "..")) or "/../" in member.name:
                    continue
                sub = "bin" if member.name in ("tincd.exe", "tinc.exe") else "files"
                path = os.path.join(stage, sub, *member.name.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as out:
                    out.write(tar.extractfile(member).read())
    with open(os.path.join(local, "windows.ps1"), "w", encoding="utf-8-sig", newline="\r\n") as file:
        file.write(_remote_script("windows.ps1"))

    cmd, env = ssh_command(fam, host)
    mk = (f"$ProgressPreference='SilentlyContinue'; New-Item -ItemType Directory -Force "
          f"(Join-Path $env:USERPROFILE {_ps_quote(rdir)}) | Out-Null")
    res = _run(cmd + [f"powershell -NoProfile -NonInteractive -EncodedCommand {_ps_encoded(mk)}"], env, timeout=60)
    if res.rc != 0:
        return Result(res.rc, res.out, f"mkdir on the host failed: {res.err.strip()}")
    scmd, senv = scp_command(fam, host, [os.path.join(local, "windows.ps1"), stage], rdir + "/")
    res = _run(scmd, senv, timeout=max(300, transfer_timeout(data)))
    if res.rc != 0:
        return Result(res.rc, res.out, f"scp to the host failed: {res.err.strip()}")
    launcher = (
        "$ProgressPreference='SilentlyContinue'; "
        f"$d = Join-Path $env:USERPROFILE {_ps_quote(rdir)}; "
        "$s = [scriptblock]::Create([IO.File]::ReadAllText((Join-Path $d 'windows.ps1'))); "
        f"& $s -Action {_ps_quote(action)} -Net {_ps_quote(fam.net)} -Name {_ps_quote(host.name)} "
        f"-Iface {_ps_quote(fam.iface)} -Stage (Join-Path $d {_ps_quote(stage_name)}) -Extra {_ps_quote(extra)} "
        f"-Restart {1 if restart else 0} -Sandbox {_ps_quote(SANDBOX.replace('/', chr(92)))}"
    )
    res = _run(cmd + [f"powershell -NoProfile -NonInteractive -EncodedCommand {_ps_encoded(launcher)}"], env)
    # PowerShell writes progress and errors to stderr as CLIXML; keep only the error text.
    errs = re.findall(r'<S S="Error">([^<]*)', res.err)
    err = "".join(errs).replace("_x000D__x000A_", "\n").strip() if errs else res.err.strip()
    out = res.out.replace("\r\n", "\n")
    rc = res.rc
    if rc == 0 and "error=" in out and action != "probe":
        rc = 1
    return Result(rc, out, err)


def transfer_timeout(data: bytes) -> int:
    """Seconds an action may take: 120, plus one per 16 KiB it uploads (a slow line
    moved ~27-74 KiB/s; a 9 MB binary upload hit the old flat 120 s)."""
    return 120 + len(data) // 16384


def make_tar(files: T.Dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o755 if name in ("tinc-up", "tinc-down", "tincd", "tinc", "tincd.exe", "tinc.exe") else 0o644
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------
# Dist: the central local build output


PLATFORM_NAMES = {"linux": "linux", "darwin": "macos", "windows": "windows"}
ARCH_NAMES = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "aarch64", "arm64": "arm64"}


def platform_of(os_name: str, arch: str) -> str:
    """dist folder name: linux-x86_64, macos-arm64, windows-x86_64."""
    osn = PLATFORM_NAMES.get(os_name.lower(), os_name.lower())
    return f"{osn}-{ARCH_NAMES.get(arch.lower(), arch)}"


def binaries_of(os_name: str) -> T.Tuple[str, str]:
    return ("tincd.exe", "tinc.exe") if os_name.lower() == "windows" else ("tincd", "tinc")


def _dist_order(path: str, version: str) -> T.Tuple[T.Tuple[int, ...], float]:
    """Sort key for `dist = latest`: the version's date tag, then the build time.

    A version is <YYYYMMDD>.<N> (the package mesh-tinc) or <YYYYMMDD>-<sha8> (build-dist.sh), so two such builds on one day must not be ordered by their SHA
    (that is random). The build time is BUILDINFO's date= line; without one, the dir's mtime."""
    when = None
    try:
        with open(os.path.join(path, "BUILDINFO"), "r", encoding="utf-8") as file:
            for line in file:
                if line.startswith("date="):
                    when = dt.datetime.strptime(line[5:].strip(), "%Y-%m-%dT%H:%M:%S%z").timestamp()
                    break
    except (OSError, ValueError):
        when = None
    if when is None:
        when = os.path.getmtime(path)
    return tuple(int(n) for n in re.findall(r"\d+", version.split("-", 1)[0])), when


def dist_dir(fam: Family, os_name: str, arch: str) -> str:
    plat = platform_of(os_name, arch)
    if fam.dist == "latest":
        if not os.path.isdir(DIST_ROOT):
            raise FileNotFoundError(f"no dist at {DIST_ROOT}; put a build of mesh-tinc there, or name its folder in TFAM_DIST")
        versions = [v for v in os.listdir(DIST_ROOT) if os.path.isdir(os.path.join(DIST_ROOT, v, plat))]
        if not versions:
            raise FileNotFoundError(f"no dist for {plat} under {DIST_ROOT}")
        version = max(versions, key=lambda v: _dist_order(os.path.join(DIST_ROOT, v, plat), v))
    else:
        version = fam.dist
    path = os.path.join(DIST_ROOT, version, plat)
    for binary in binaries_of(os_name):
        if not os.path.isfile(os.path.join(path, binary)):
            raise FileNotFoundError(f"{path}/{binary} missing")
    return path


# --------------------------------------------------------------------------
# State kept on the controlling machine


def state_dir(fam: Family) -> str:
    path = os.path.join(STATE_ROOT, fam.net + ("-sandbox" if SANDBOX else ""))
    make_private(os.path.join(path, "keys"))
    return path


def where_it_is(fam: Family) -> str:
    return f"(state: {os.path.join(STATE_ROOT, fam.net)}, dist: {DIST_ROOT})"


def cached_keys(fam: Family) -> T.Dict[str, str]:
    keys = {}
    kdir = os.path.join(state_dir(fam), "keys")
    for host in fam.hosts:
        path = os.path.join(kdir, host.name + ".pub")
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as file:
                keys[host.name] = file.read().strip()
    return keys


def remember_key(fam: Family, name: str, key: str) -> None:
    path = os.path.join(state_dir(fam), "keys", name + ".pub")
    with open(path, "w", encoding="utf-8") as file:
        file.write(key + "\n")


# --------------------------------------------------------------------------
# plan / deploy / status


@dataclasses.dataclass
class Probe:
    host: Host
    ok: bool
    error: str = ""
    os: str = ""
    arch: str = ""
    bin: str = "-"
    key: str = "-"
    running: bool = False
    systemd: bool = False
    files: T.Dict[str, str] = dataclasses.field(default_factory=dict)
    root: bool = True          # the probe ran as root (macOS without sudo -n: False)
    tap: str = ""              # Windows: present | missing | wrong:<adapter description>
    service: str = ""          # systemd/plain (Linux), launchd, windows
    disconnected: bool = False # mesh-node's Disconnect: the service is disabled; a deploy never starts it
    managed: T.FrozenSet[str] = frozenset()   # the files the last deploy wrote: only these does "apply" remove


def stale_files(pr: Probe, want: T.Container[str]) -> T.Tuple[T.List[str], T.List[str]]:
    """Files on the host that the family no longer has: (written by a deploy: apply removes them and restarts,
    put in hosts/ by somebody else: apply leaves them, so they are no change)."""
    extra = [f for f in pr.files if not f.startswith("_") and f not in want]   # _unit, _bin_changed: not files there
    return [f for f in extra if f in pr.managed], [f for f in extra if f not in pr.managed]


DEPLOYABLE = ("Linux", "Darwin", "Windows")
EXPERIMENTAL = ("Darwin", "Windows")
OS_LABELS = {"Darwin": "macOS", "Windows": "Windows"}


@dataclasses.dataclass
class OSInfo:
    ok: bool
    os: str = ""
    arch: str = ""
    detail: str = ""
    error: str = ""


def _ssh_plain(fam: Family, host: Host, command: str, timeout: int = 30) -> Result:
    cmd, env = ssh_command(fam, host)
    cmd.append(command)
    try:
        proc = subprocess.run(cmd, capture_output=True, env=env, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Result(124, "", f"timed out after {timeout} s")
    return Result(proc.returncode, proc.stdout.decode("utf-8", errors="replace"),
                  proc.stderr.decode("utf-8", errors="replace"))


def detect_os(fam: Family, host: Host) -> OSInfo:
    """Which OS a host runs, as the ssh user (no root, no sudo, changes nothing).

    POSIX hosts answer `uname -sm`. Windows' OpenSSH runs PowerShell or cmd, where uname
    does not exist; `cmd /c ver` works under both and names Windows."""
    res = _ssh_plain(fam, host, "uname -srm")
    words = res.out.split()
    if res.rc == 0 and len(words) >= 3 and words[0] in ("Linux", "Darwin", "FreeBSD", "OpenBSD", "NetBSD"):
        return OSInfo(True, words[0], words[-1], " ".join(words))
    if res.rc == 255:
        why = (res.err.strip().splitlines() or ["exit 255"])[-1]
        return OSInfo(False, error=why)
    win = _ssh_plain(fam, host, "cmd /c ver")
    if win.rc == 0 and "Windows" in win.out:
        arch = _ssh_plain(fam, host, "cmd /c echo %PROCESSOR_ARCHITECTURE%").out.strip() or "?"
        ver = re.search(r"(\d+\.\d+\.\d+(?:\.\d+)?)", win.out)
        return OSInfo(True, "Windows", ARCH_NAMES.get(arch.lower(), arch), f"Windows {ver.group(1) if ver else ''}".strip())
    why = (res.err.strip().splitlines() or win.err.strip().splitlines() or [f"exit {res.rc}"])[-1]
    return OSInfo(False, error=f"cannot tell the OS: {why}")


def describe_platform(fam: Family, name: str, info: OSInfo) -> str:
    """One line: the OS, the dist that fits it, and whether tfam can deploy it."""
    label = OS_LABELS.get(info.os, info.os)
    try:
        dist = dist_dir(fam, info.os, info.arch)
        where = f"dist {os.path.relpath(dist, DIST_ROOT)}"
    except FileNotFoundError as ex:
        where = f"no dist: {ex}"
    if info.os in EXPERIMENTAL:
        return (f"[{name}] ✓ {label} {info.arch} ({info.detail}); {where}; "
                f"deploy is EXPERIMENTAL (needs --experimental)")
    if info.os in DEPLOYABLE:
        return f"[{name}] ✓ {label} {info.arch} ({info.detail}); {where}"
    return (f"[{name}] ✗ {label} {info.arch} ({info.detail}): tfam does not deploy this OS; "
            f"{where}; nothing was changed")


def probe(fam: Family, host: Host, plat: str = "Linux") -> Probe:
    res = remote(fam, host, "probe", plat=plat)
    if res.rc != 0:
        why = (res.err.strip().splitlines() or [f"exit {res.rc}"])[-1]
        return Probe(host, False, error=why)
    kv = res.kv()
    files = {}
    for line in res.lines("file:"):
        name, digest = line.rsplit("=", 1)
        files[name] = digest
    return Probe(
        host, True, os=kv.get("os", ""), arch=kv.get("arch", ""), bin=kv.get("bin", "-"),
        key=kv.get("key", "-"), running=kv.get("running") == "1", systemd=kv.get("systemd") == "1",
        files=files, root=kv.get("root", "1") == "1", tap=kv.get("tap", ""), service=kv.get("service", ""),
        managed=frozenset(res.lines("managed:")),
        disconnected=kv.get("disconnected") == "1",
    )


def selected(fam: Family, names: T.Optional[T.List[str]]) -> T.List[Host]:
    if not names:
        return list(fam.hosts)
    return [fam.host(n) for n in names]


def _parallel(fn: T.Callable[[Host], T.Any], hosts: T.List[Host]) -> T.Dict[str, T.Any]:
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {h.name: pool.submit(fn, h) for h in hosts}
        return {name: fut.result() for name, fut in futures.items()}


def plan(fam: Family, names: T.Optional[T.List[str]] = None, log: Log = _print, apply: bool = False,
         restart: bool = False, experimental: bool = False) -> bool:
    """Probe, show what would change; with apply=True also make the changes."""
    hosts = selected(fam, names)
    verb = "deploy" if apply else "plan"
    log(f"== {verb} {fam.net}: {len(hosts)} host(s), first node {fam.first}, cipher {fam.cipher}")
    ok = True
    for warning in fam.warnings:
        log(f"! {warning}")
    for budget in fam.rtt_budgets:
        log(f"◆ {describe_rtt_budget(budget)}")
    if SANDBOX:
        log(f"== SANDBOX: every remote path under ~/{SANDBOX} on each host, services untouched")
    infos: T.Dict[str, OSInfo] = _parallel(lambda h: detect_os(fam, h), hosts)
    targets = []
    for host in hosts:
        info = infos[host.name]
        if not info.ok:
            log(f"[{host.name}] ✗ unreachable over ssh: {info.error}")
            ok = False
        elif info.os not in DEPLOYABLE:
            log(describe_platform(fam, host.name, info))
            ok = False
        elif SANDBOX and info.os not in EXPERIMENTAL:
            log(f"[{host.name}] ✗ TFAM_SANDBOX is for macOS/Windows hosts; {info.os} skipped")
            ok = False
        elif apply and info.os in EXPERIMENTAL and not experimental and not SANDBOX:
            log(f"[{host.name}] ✗ {OS_LABELS[info.os]} deploy is EXPERIMENTAL: pass --experimental; "
                f"nothing was changed")
            ok = False
        else:
            if info.os in EXPERIMENTAL:
                log(f"[{host.name}] ! {OS_LABELS[info.os]} {info.arch}: EXPERIMENTAL platform")
            targets.append(host)
    probes: T.Dict[str, Probe] = _parallel(lambda h: probe(fam, h, infos[h.name].os), targets)
    oses = {name: infos[name].os for name in probes}
    keys = cached_keys(fam)

    # 1. reach, platform, binary
    usable: T.List[Probe] = []
    for name, pr in probes.items():
        if not pr.ok:
            log(f"[{name}] ✗ unreachable over ssh: {pr.error}")
            ok = False
            continue
        plat = oses[name]
        if plat == "Darwin" and not pr.root:
            if apply:
                log(f"[{name}] ✗ needs root: sudo -n is not allowed for the ssh user; nothing was changed")
                ok = False
                continue
            log(f"[{name}] ! probed as the ssh user (no sudo -n): files only root can read count as "
                f"missing; deploy will need root")
        if plat == "Windows" and pr.tap != "present" and not SANDBOX:
            msg = (f"no TAP-Windows adapter named {fam.iface} ({pr.tap or 'unknown'}): tinc on Windows needs one; "
                   f"installing TAP-Windows needs your go")
            if apply:
                log(f"[{name}] ✗ {msg}; nothing was changed")
                ok = False
                continue
            log(f"[{name}] ! {msg}; deploy would stop here")
        try:
            ddir = dist_dir(fam, pr.os or plat, infos[name].arch)
        except FileNotFoundError as ex:
            log(f"[{name}] ✗ {ex}")
            ok = False
            continue
        bins = binaries_of(plat)
        with open(os.path.join(ddir, bins[0]), "rb") as file:
            tincd = file.read()
        with open(os.path.join(ddir, bins[1]), "rb") as file:
            want_bin = f"{sha256(tincd)}:{sha256(file.read())}"   # tincd AND tinc: a half install is not "up to date"
        problem = (knob_dist_problem(fam, name, tincd, os.path.basename(os.path.dirname(ddir)))
                   or data_tcp_dist_problem(fam, name, tincd, os.path.basename(os.path.dirname(ddir)))
                   or direct_dist_problem(fam, name, tincd, os.path.basename(os.path.dirname(ddir)))
                   or path_dist_problem(fam, name, tincd, os.path.basename(os.path.dirname(ddir))))
        if problem and apply:
            log(f"[{name}] ✗ {problem}; nothing was changed")
            ok = False
            continue
        if problem:
            log(f"[{name}] ! {problem}; deploy would stop here")
        if pr.bin == want_bin:
            log(f"[{name}] ✓ binary up to date ({os.path.basename(os.path.dirname(ddir))})")
        else:
            log(f"[{name}] → binary {'install' if pr.bin == '-' else 'update'} from {ddir}")
            if not apply:
                pr.files["_bin_changed"] = "1"   # the plan then says "will restart", as the deploy does
            if apply:
                files = {}
                for binary in bins:
                    with open(os.path.join(ddir, binary), "rb") as file:
                        files[binary] = file.read()
                # checked on the host before anything is installed (a cut-off upload left a truncated tincd)
                files["SHA256SUMS"] = "".join(f"{sha256(c)} {n}\n" for n, c in sorted(files.items())).encode()
                res = remote(fam, pr.host, "install", make_tar(files), plat=plat)
                if res.rc != 0 or res.kv().get("bin") != want_bin:
                    log(f"[{name}] ✗ install failed: {res.err.strip() or res.out.strip()}")
                    ok = False
                    continue
                pr.bin = want_bin
                pr.files["_bin_changed"] = "1"
        usable.append(pr)

    # 2. keys: generate only where none exists, never replace one
    for pr in usable:
        name = pr.host.name
        if pr.key != "-":
            if keys.get(name) not in (None, pr.key):
                log(f"[{name}] ! key on the host differs from the copy here; the host's key wins")
            keys[name] = pr.key
            remember_key(fam, name, pr.key)
            log(f"[{name}] ✓ key present")
        elif apply:
            res = remote(fam, pr.host, "genkey", plat=oses[name])
            key = res.kv().get("key", "")
            if res.rc != 0 or not key.startswith("Ed25519PublicKey"):
                log(f"[{name}] ✗ key generation failed: {res.kv().get('error') or res.err.strip()}")
                ok = False
                continue
            keys[name] = key
            remember_key(fam, name, key)
            log(f"[{name}] → key generated on the host (the private key never leaves it)")
        else:
            keys.setdefault(name, f"Ed25519PublicKey = <generated on {name} at deploy>")
            log(f"[{name}] → key will be generated on the host")

    missing = [h.name for h in fam.hosts if h.name not in keys]
    for name in missing:
        log(f"[{name}] ! no key known yet: left out of the other hosts' files until it is deployed")

    # 3. config files and service
    rendered = render(fam, keys, oses)
    for pr in usable:
        name = pr.host.name
        if name not in rendered:
            continue
        want = rendered[name]
        diff = [f for f, content in want.items()
                if pr.files.get(f) != sha256(content) and (f != "_unit" or pr.systemd or oses[name] == "Darwin")]
        stale, foreign = stale_files(pr, want)
        changed = diff + [f"-{f}" for f in stale]
        need_restart = bool(changed) or bool(pr.files.get("_bin_changed")) or not pr.running or restart
        for pin in fam.pins_of(name):
            log(f"[{name}] ◆ {describe_pin(pin)}")
        for knob in fam.knobs_of(name):
            log(f"[{name}] ◆ {describe_knob(knob)}")
        for t in fam.try_addrs_of(name):
            log(f"[{name}] ◆ {describe_try_addr(t, fam.port_of(fam.host(t.peer)))}")
        for t in fam.tcp_only_of(name):
            log(f"[{name}] ◆ {describe_tcp_only(t, name)}")
        for d in fam.direct_of(name):
            log(f"[{name}] ◆ {describe_direct(d, name)}")
        for p in fam.path_of(name):
            log(f"[{name}] ◆ {describe_path(p, name)}")
        if not changed:
            log(f"[{name}] ✓ config up to date")
        else:
            log(f"[{name}] → config: {', '.join(changed)}")
        if foreign:
            log(f"[{name}] • not from tfam, left alone: {', '.join(foreign)}")
        if not apply:
            if pr.disconnected:
                log(f"[{name}] ◇ disconnected on this machine (mesh-node): files would be updated, not started")
            elif need_restart:
                log(f"[{name}] → service will {'start' if not pr.running else 'restart'}")
            else:
                log(f"[{name}] ✓ service running, nothing to do")
            continue
        res = remote(fam, pr.host, "apply", make_tar(want), extra=str(len(want)),
                     restart=restart or bool(pr.files.get("_bin_changed")), plat=oses[name])
        kv = res.kv()
        if res.rc != 0:
            log(f"[{name}] ✗ apply failed: {res.err.strip() or res.out.strip()}")
            ok = False
            continue
        if kv.get("disconnected") == "1":
            log(f"[{name}] ◇ disconnected on this machine (mesh-node): files updated, not started"
                f" ({kv.get('changed', '?')} file(s) changed)")
            continue
        if kv.get("restart") == "detached":
            log(f"[{name}] → restart detached (the ssh session runs over the mesh); waiting for the service")
            back = wait_running(fam, pr.host, oses[name])
            if back is None:
                log(f"[{name}] ✗ service not running {DETACHED_WAIT[-1]} s after the detached restart")
                ok = False
                continue
            log(f"[{name}] → service restarted, running again after {back} s"
                f" ({kv.get('changed', '?')} file(s) changed)")
            continue
        log(f"[{name}] {'→ service restarted' if kv.get('restarted') == '1' else '✓ service running, untouched'}"
            f" ({kv.get('changed', '?')} file(s) changed)")

    log(f"== {verb} {'done' if ok else 'finished with errors'}")
    return ok


# After a detached restart (Windows over the mesh): ask for the service at these seconds after the apply.
DETACHED_WAIT = (8, 15, 25, 40, 60)


def wait_running(fam: Family, host: Host, plat: str, sleep=time.sleep) -> T.Optional[int]:
    """Seconds until the status action says running=1 after a detached restart, or None. A probe in the
    restart's own gap fails (ssh over the mesh is down for a moment): that only means ask again."""
    waited = 0
    for at in DETACHED_WAIT:
        sleep(at - waited)
        waited = at
        res = remote(fam, host, "status", plat=plat)
        if res.rc == 0 and res.kv().get("running") == "1":
            return at
    return None


UDP_CONFIRMED = 0x80      # node status bit 7 (src/node.h)
UDP_PINNED = 0x2000       # node status bit 13, set by mesh-tinc
DUMP_NODE_RE = re.compile(r"^(?P<name>\S+) id \S+ at (?P<host>\S+) port (?P<port>\S+) .*?\bstatus (?P<status>[0-9a-fA-F]+)\b")


def _same_host(a: str, b: str) -> T.Optional[bool]:
    """True/False for two IP addresses; None when one is a DNS name (not compared here)."""
    try:
        return ipaddress.ip_address(a.strip("[]")) == ipaddress.ip_address(b.strip("[]"))
    except ValueError:
        return None


def pin_report(fam: Family, viewer: str, node_lines: T.List[str]) -> T.List[T.Tuple[bool, str]]:
    """Each pin in effect on viewer against its `dump nodes`: (good, text) per pin."""
    nodes = {}
    for line in node_lines:
        m = DUMP_NODE_RE.match(line.strip())
        if m:
            nodes[m.group("name")] = m
    out: T.List[T.Tuple[bool, str]] = []
    for pin in fam.pins_of(viewer):
        want = pin.address()
        m = nodes.get(pin.dst)
        if m is None:
            out.append((False, f"✗ UDP pin to {pin.dst} ({want}): {pin.dst} is not reachable from here"))
            continue
        bits = int(m.group("status"), 16)
        at = f"{m.group('host')} port {m.group('port')}"
        if not bits & UDP_PINNED:
            out.append((False, f"✗ UDP pin to {pin.dst} wanted at {want}, but not pinned (status {bits:04x}: "
                               f"an old tincd, or not deployed); tinc sends to {at}"))
            continue
        same = _same_host(pin.host, m.group("host"))
        port_ok = pin.port is None or str(pin.port) == m.group("port")
        if same is False or not port_ok:
            out.append((False, f"✗ UDP pin to {pin.dst}: pinned at {at}, the family wants {want} "
                               f"(a hand edit on the host? deploy rewrites it)"))
            continue
        note = "" if same else f" (the family names {pin.host}; not compared)"
        if not bits & UDP_CONFIRMED:
            out.append((False, f"✗ UDP pin to {pin.dst} at {at}: pinned but not answering (UDP not confirmed; "
                               f"traffic runs over TCP){note}"))
            continue
        out.append((True, f"✓ UDP pin to {pin.dst} at {at}: pinned, UDP confirmed{note}"))
    return out


def status(fam: Family, names: T.Optional[T.List[str]] = None, log: Log = _print) -> bool:
    hosts = selected(fam, names)
    targets = []
    for h in fam.hosts:
        for ip in (fam.vpn_ipv4(h), fam.vpn_ipv6(h)):
            if ip is not None:
                targets.append((h.name, str(ip)))
    ok = True
    infos: T.Dict[str, OSInfo] = _parallel(lambda h: detect_os(fam, h), hosts)
    for host in list(hosts):
        info = infos[host.name]
        if not info.ok or info.os not in DEPLOYABLE:
            log(describe_platform(fam, host.name, info) if info.ok
                else f"[{host.name}] ✗ unreachable over ssh: {info.error}")
            hosts.remove(host)
            ok = False
    plat = {h.name: infos[h.name].os for h in hosts}
    results = _parallel(lambda h: remote(fam, h, "status", plat=plat[h.name]), hosts)
    # Ping only from a running node: with no tincd a reply can only come from another tunnel.
    live = [h for h in hosts if results[h.name].rc == 0 and results[h.name].kv().get("running") == "1"]

    def ping_extra(h: Host) -> str:
        others = " ".join(ip for n, ip in targets if n != h.name)
        if plat[h.name] == "Darwin":
            # macOS names the tun utunN: the script finds it by this node's own VPN addresses.
            own = ",".join(str(ip) for ip in (fam.vpn_ipv4(h), fam.vpn_ipv6(h)) if ip is not None)
            return f"self={own} {others}"
        return others
    pings = _parallel(lambda h: remote(fam, h, "ping", extra=ping_extra(h), plat=plat[h.name]), live)
    for name, res in results.items():
        if res.rc != 0:
            log(f"[{name}] ✗ {res.err.strip() or res.out.strip()}")
            ok = False
            continue
        nodes = sorted(l.split()[0] for l in res.lines("node:") if l.strip() and not l.startswith("Could"))
        running = res.kv().get("running") == "1"
        log(f"[{name}] {'✓ running' if running else '✗ not running'}; sees {len(nodes)} node(s): {' '.join(nodes)}")
        if running:
            for good, text in pin_report(fam, name, res.lines("node:")):
                log(f"[{name}]   {text}")
                ok &= good
        if name not in pings:
            log(f"[{name}]   ping over the VPN: not tried (tincd not running)")
            ok = False
            continue
        lines = pings[name].lines("ping:")
        good = [l for l in lines if l.endswith("=ok")]
        bad = [l.split("=")[0] for l in lines if l.endswith("=fail")]
        off = [l.split("=")[0] for l in lines if l.endswith("=offvpn")]
        ok &= running and not bad and not off
        log(f"[{name}]   ping over the VPN: {len(good)} ok" + (f", FAILED: {' '.join(bad)}" if bad else "")
            + (f", NOT ROUTED through {fam.iface}: {' '.join(off)}" if off else ""))
    return ok


def _shown(path: str) -> str:
    """The path as a person would type it here: short when it lies below this folder."""
    full, here = os.path.abspath(path), os.path.abspath(os.getcwd())
    return shlex.quote(os.path.relpath(full, here) if full.startswith(here.rstrip(os.sep) + os.sep) else full)


def next_steps(action: str, family_path: str, good: bool) -> T.List[str]:
    """What to run next, printed after plan / a good deploy / a good status."""
    fam_arg = _shown(family_path)
    # A folder that a variable names belongs to the command: without it the next one would find an empty mesh.
    named = "".join(f"{v}={shlex.quote(os.environ[v])} " for v in ("TFAM_DIST", "TFAM_STATE", "TDIAG_ROOT") if os.environ.get(v))
    do = f"{named}mesh-controller"
    if action == "plan":
        return [f"dry run only; apply with: {do} deploy {fam_arg}"]
    if action in ("deploy", "status") and good:
        rows = [
            (f"{do} snapshot {fam_arg}", "# one pass, findings"),
            (f"{do} tui {fam_arg}", "# live tables (←/→ observer, H history, q quit)"),
            (f"{do} web {fam_arg}", "# http://127.0.0.1:8790/  (L3/L2, history, /buildinfo)"),
            (f"{do} buildinfo {fam_arg}", "# which build runs where"),
        ]
        width = max(len(cmd) for cmd, _ in rows) + 2
        return ["next: watch it"] + [f"  {cmd.ljust(width)}{note}" for cmd, note in rows]
    return []


def main(argv: T.Optional[T.List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("check", "plan", "deploy", "status"))
    ap.add_argument("family")
    ap.add_argument("--host", action="append", help="only this host (repeat for more)")
    ap.add_argument("--restart", action="store_true", help="restart the service even if nothing changed")
    ap.add_argument("--probe", action="store_true", help="check: also ask each host its OS over ssh (no root)")
    ap.add_argument("--experimental", action="store_true",
                    help="deploy: allow macOS and Windows hosts (EXPERIMENTAL)")
    args = ap.parse_args(argv)

    fam, errors = parse_family(args.family)
    for err in errors:
        print(f"✗ {err}")
    if errors:
        return 2
    if args.action in ("check", "plan"):
        print(where_it_is(fam))
    if args.action == "check":
        for h in fam.hosts:
            print(f"✓ {h.name:12} id {h.id:<4} vpn {fam.vpn_ipv4(h) or '-'} {fam.vpn_ipv6(h) or '-'}"
                  f"  ssh {h.ssh}"
                  f"  addr {','.join(a for a, _ in h.addresses) or '-'}"
                  f"  udp {'on' if h.udp else 'off'}")
        for h in fam.hosts:
            for pin in fam.pins_of(h.name):
                print(f"◆ {h.name:12} {describe_pin(pin)}")
            for knob in fam.knobs_of(h.name):
                print(f"◆ {h.name:12} {describe_knob(knob)}")
            for t in fam.try_addrs_of(h.name):
                print(f"◆ {h.name:12} {describe_try_addr(t, fam.port_of(fam.host(t.peer)))}")
            for t in fam.tcp_only_of(h.name):
                print(f"◆ {h.name:12} {describe_tcp_only(t, h.name)}")
            for d in fam.direct_of(h.name):
                print(f"◆ {h.name:12} {describe_direct(d, h.name)}")
            for p in fam.path_of(h.name):
                print(f"◆ {h.name:12} {describe_path(p, h.name)}")
        for budget in fam.rtt_budgets:
            print(f"◆ {describe_rtt_budget(budget)}")
        for warning in fam.warnings:
            print(f"! {warning}")
        if not args.probe:
            return 0
        hosts = selected(fam, args.host)
        infos = _parallel(lambda h: detect_os(fam, h), hosts)
        good = True
        for h in hosts:
            info = infos[h.name]
            if info.ok:
                print(describe_platform(fam, h.name, info))
            else:
                print(f"[{h.name}] ✗ unreachable over ssh: {info.error}")
            good &= info.ok
        return 0 if good else 1
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    logpath = os.path.join(state_dir(fam), f"{args.action}-{stamp}.log")
    with open(logpath, "w", encoding="utf-8") as logfile:
        def log(line: str) -> None:
            print(line, flush=True)
            logfile.write(line + "\n")
            logfile.flush()
        if args.action == "status":
            good = status(fam, args.host, log)
        else:
            good = plan(fam, args.host, log, apply=args.action == "deploy", restart=args.restart,
                        experimental=args.experimental)
    print(f"(log: {logpath})")
    for line in next_steps(args.action, args.family, good):
        print(line)
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
