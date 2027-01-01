"""The shared core of mesh-node and mesh-node-cli: this machine's tinc only.

Everything about the machine is found at run time: the tinc network under the config root, the tinc
binary and the service as the kit's installer (tfam) lays them out. Nothing here names a machine.

Settings mesh-node owns live in ``<conf>/conf.d/mesh-node.conf``, a file the installer never
writes and never removes. Every change first saves the file it replaces as a numbered version under
``<conf>/mesh-node/history/``, with one line per change in ``history.log``; nothing is deleted.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import difflib
import json
import os
import platform
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
import typing as T

OWN_FILE = "mesh-node.conf"
FAMILIES = ("ipv4", "ipv6", "any")
# PathOrder (mesh-tinc): one list of address family x protocol. Shown in this order.
# Names: protocol then family; the old ipv4-udp names are
# refused, no aliases.
ENTRIES = ("udp6", "udp4", "tcp6", "tcp4")
ENTRY_WORDS = {"udp6": "UDP over IPv6", "udp4": "UDP over IPv4", "tcp6": "TCP over IPv6", "tcp4": "TCP over IPv4"}
# tinc's words in an older mesh-tinc's dump (display only, never accepted as input)
OLD_TINC_WORDS = {"ipv6-udp": "udp6", "ipv4-udp": "udp4", "ipv6-tcp": "tcp6", "ipv4-tcp": "tcp4"}
# printed by `tincd --version` when its PathOrder reads today's names ; without it mesh-node
# writes no PathOrder: an older tincd would ignore "udp4" as a bad list
NAMES_LINE = "PathOrder names: udp6 udp4 tcp6 tcp4"
# The default when nothing is set: UDP over IPv6 first. Stage 1 tinc obeys the
# set, not the order, so this is the same set tinc has always used; shown as "tinc's default".
DEFAULT_ORDER = ("udp6", "udp4", "tcp6", "tcp4")
DEFAULT_LABEL = "tinc's default"
# in every tincd that knows PathOrder: one of its log lines (tfam's dist gate looks for the same bytes)
PATH_MARK = b"PathOrder replaces"
NO_TCP_WARNING = "without TCP, a network that blocks UDP cuts the link"
OLD_TINC_FAMILY_WARNING = ("{fam} only for listening; this tinc may still connect to peers over {other} "
                           "(it has no PathOrder)")

# node status bits, as tinc's src/node.h lays them out
ST_REACHABLE = 0x10
ST_UDP_CONFIRMED = 0x80


class MeshNodeError(Exception):
    """A problem the user can act on; the CLI prints it without a traceback."""


class NoPermission(MeshNodeError):
    """tinc, its config or its log is there, but only an administrator may look at it. ``hint``: how to start it with
    rights, when the place that raises knows the command; else ``explain`` adds it where the error is shown."""

    def __init__(self, text: str, hint: str = "") -> None:
        super().__init__(f"{text}. {hint}" if hint else text)
        self.hinted = bool(hint)


@dataclasses.dataclass
class Machine:
    """Where tinc lives on this machine, and how to talk to it."""

    system: str            # Linux, Darwin or Windows
    net: str
    conf: str              # the network's config folder
    tinc: T.List[str]      # the tinc control command with its options, ready for subcommands
    restart: T.List[str]   # the OS command that restarts this network's tincd

    @property
    def own_file(self) -> str:
        return os.path.join(self.conf, "conf.d", OWN_FILE)

    @property
    def state_dir(self) -> str:
        return os.path.join(self.conf, "mesh-node")


def _root() -> str:
    """A prefix for every system path; empty on a real machine, a folder in tests."""
    return os.environ.get("MESH_NODE_ROOT", "")


def _conf_base(system: str) -> str:
    if system == "Windows":
        return _root() + os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "tinc-fam")
    return _root() + "/etc/tinc"


STATE_FOLDER = "mesh-node"   # beside the networks, under the config root: never a network


NET_NAME = re.compile(r"[a-z0-9_]{1,10}")   # what tfam takes as a network's name (its NET_RE)


def _folders(system: str) -> T.List[str]:
    """Every folder under the config root."""
    base = _conf_base(system)
    try:
        return sorted(n for n in os.listdir(base) if os.path.isdir(os.path.join(base, n)))
    except PermissionError:
        raise NoPermission(f"no permission to look in {base}")
    except OSError:
        return []


def _names(system: str) -> T.List[str]:
    """The folders under the config root that can be a network by their name. A copy beside it (mesh.bak-20261216) is none."""
    return [n for n in _folders(system) if NET_NAME.fullmatch(n)]


def find_nets(system: T.Optional[str] = None) -> T.List[str]:
    """The tinc networks this user may read: folders with a tinc.conf under the config root. The folders that are
    closed to this user are in ``closed_nets``; whoever says "no network" must ask both."""
    system = system or platform.system()
    base = _conf_base(system)
    return [n for n in _names(system) if os.path.isfile(os.path.join(base, n, "tinc.conf"))]


def _closed(folder: str) -> bool:
    """May this user not see whether the folder has a tinc.conf? (The kit closes it: the private key is in it.)"""
    conf = os.path.join(folder, "tinc.conf")
    try:
        os.stat(conf)
        return False
    except PermissionError:
        return True
    except OSError:
        pass
    try:
        os.listdir(folder)
    except PermissionError:
        return True
    except OSError:
        pass
    return False


def closed_nets(system: T.Optional[str] = None) -> T.List[str]:
    """The folders beside them that this user may not look into: most likely networks too."""
    system = system or platform.system()
    return [n for n in _names(system) if _closed(os.path.join(_conf_base(system), n))]


def left_out(system: T.Optional[str] = None) -> T.List[str]:
    """The tinc folders that are no network of ours by their name: a copy, or a network set up by other means
    (Office). A closed one counts: nobody can say that it is none."""
    system = system or platform.system()
    base = _conf_base(system)
    return [n for n in _folders(system) if not NET_NAME.fullmatch(n) and n != STATE_FOLDER
            and (os.path.isfile(os.path.join(base, n, "tinc.conf")) or _closed(os.path.join(base, n)))]


def left_out_words(names: T.List[str]) -> str:
    """The one sentence about them, the same in `nets` and where one is asked for."""
    return "Not shown, not set up by mesh-controller: " + ", ".join(
        "".join(c if c.isprintable() else "?" for c in n) for n in names)


def require_ours(net: str, system: T.Optional[str] = None) -> None:
    """Refuse a name that is none of ours before anything in that folder is read or written."""
    system = system or platform.system()
    ours = NET_NAME.fullmatch(net) is not None
    try:
        others = left_out(system)
        # Windows and macOS open the folder "Mesh" for "mesh" too
        same = [n for n in others if n == net or (system != "Linux" and n.lower() == net.lower() and net not in _names(system))]
    except NoPermission:
        if not ours:
            raise
        return   # the config root is closed, the network in it may be open
    if same:
        raise MeshNodeError(left_out_words(same))
    if not ours:
        raise MeshNodeError(f"no tinc network {net!r} on this machine")


def require_open(system: str) -> None:
    """For a change that depends on every network of this machine: refuse while one of them cannot be read."""
    closed = closed_nets(system)
    if closed:
        raise NoPermission("no permission to look in " + ", ".join(os.path.join(_conf_base(system), n) for n in closed))


def machine(net: T.Optional[str] = None, system: T.Optional[str] = None) -> Machine:
    """This machine's tinc network ``net`` (or the only one there is)."""
    system = system or platform.system()
    if not net:
        nets = find_nets(system)
        if not nets:
            require_open(system)
            others = left_out(system)
            raise MeshNodeError(f"no tinc network found under {_conf_base(system)}"
                                  + (f". {left_out_words(others)}" if others else ""))
        nets = sorted(nets + closed_nets(system))
        if len(nets) > 1:
            raise MeshNodeError(f"several tinc networks ({', '.join(nets)}): choose one with --net")
        net = nets[0]
    else:
        require_ours(net, system)
    conf = os.path.join(_conf_base(system), net)
    if not os.path.isfile(os.path.join(conf, "tinc.conf")):
        if net in _names(system) and _closed(conf):   # _names: the config root itself may be the closed one
            raise NoPermission(f"no permission to look in {conf}")
        raise MeshNodeError(f"no tinc network {net!r} ({conf} has no tinc.conf)")
    if system == "Windows":
        prog = _root() + os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "tinc-fam", "tinc.exe")
        tinc = [prog, "-c", conf]
        restart = ["powershell", "-NoProfile", "-Command", f"Restart-Service -Name 'tinc.{net}' -Force"]
    elif system == "Darwin":
        tinc = [_root() + "/opt/tinc-fam/sbin/tinc", f"--config={conf}", f"--pidfile={_root()}/var/run/tfam-{net}.pid"]
        restart = ["launchctl", "kickstart", "-k", f"system/local.tfam.{net}"]
    else:
        tinc = [_root() + "/opt/tinc-fam/sbin/tinc", f"--config={conf}", f"--pidfile={_root()}/run/tfam-{net}.pid"]
        restart = ["systemctl", "restart", f"tfam-{net}"]
    if os.environ.get("MESH_NODE_TINC"):          # tests: a fake tinc
        tinc = [os.environ["MESH_NODE_TINC"], f"--config={conf}"]
    if os.environ.get("MESH_NODE_RESTART"):       # tests: a fake restart
        restart = [os.environ["MESH_NODE_RESTART"]]
    return Machine(system, net, conf, tinc, restart)


def _run(cmd: T.List[str], timeout: int = 20, env: T.Optional[T.Dict[str, str]] = None) -> T.Tuple[int, str]:
    # On Windows a windowed program (the Tk window runs under pythonw) that starts a console program
    # gets a new console window for each run: tinc.exe every few seconds flashed one. Ask for none.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env=dict(os.environ, PYTHONUTF8="1", **(env or {})), creationflags=flags)
    except FileNotFoundError:
        return 127, f"not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout} s: {' '.join(cmd)}"
    return proc.returncode, proc.stdout


# ---------------------------------------------------------------------------------------------
# The right to look: tinc's control file is readable by root / administrators only, so without that right every
# `tinc dump` fails although tincd runs. That is not "not running".


def denied(m: Machine, output: str) -> bool:
    """Did a tinc control command fail because this user may not look? tinc says so, or its pid file is there and
    cannot be read."""
    if re.search(r"permission denied|access is denied", output, re.I):
        return True
    for arg in m.tinc[1:]:
        if arg.startswith("--pidfile="):
            path = arg.split("=", 1)[1]
            return os.path.exists(path) and not os.access(path, os.R_OK)
    return False


def rights_hint(m: Machine, command: str = "") -> str:
    """How to start this same program with rights, ready to copy. ``command``: the mesh-node-cli command; "" in
    the window."""
    if m.system == "Windows":
        return ("Open a terminal with 'Run as administrator' and start "
                + (f"mesh-node-cli {command}" if command else "mesh-node") + " there")
    prog = "mesh-node-cli" if command else "mesh-node"
    here = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if os.path.basename(here) in ("mesh-node", "mesh-node-cli"):   # not python -m …: both sit in one folder
        prog = os.path.join(os.path.dirname(here), prog)   # the full path: sudo does not search the user's own PATH
    # no .pyc files owned by root in the user's install: they would block its next update
    return (f"Start it with rights: sudo env PYTHONDONTWRITEBYTECODE=1 {shlex.quote(prog)}"
            + (f" --net {shlex.quote(m.net)}" if m.net else "") + (f" {command}" if command else ""))


def explain(ex: Exception, command: str = "", net: str = "") -> str:
    """An error's text where it is shown. A closed config folder gets how to start this very command with rights."""
    if isinstance(ex, NoPermission) and not ex.hinted:
        return f"{ex}. {rights_hint(Machine(platform.system(), net, '', [], []), command)}"
    return str(ex)


def look_error(m: Machine, output: str, command: str) -> MeshNodeError:
    """The error for a tinc control command that failed: no right to look, or tinc's own words."""
    if denied(m, output):
        return NoPermission("no permission to look at tinc", rights_hint(m, command))
    return MeshNodeError(f"tinc does not answer: {output.strip()[:300]}")


# ---------------------------------------------------------------------------------------------
# Status


@dataclasses.dataclass
class Peer:
    name: str
    path: str          # in the list's words: "IPv4 · UDP", "IPv6 · TCP", "via <node>" or "none"
    address: str       # where tinc reaches it now ("-" if unknown)
    status: str        # tinc's status word, hex
    rtt_ms: T.Optional[float]
    settings: T.Dict[str, str]   # pair settings from hosts/<name>, read-only here
    path_list: str = ""          # tinc's list in effect for this peer ("node:udp4,tcp4"), "" if not said
    using: str = ""              # tinc's own word for the path ("udp4", "relay:hub"), "" from an older tincd
    cipher: str = ""             # the cipher suite data to this peer uses, "" if tinc does not say

    @property
    def delay(self) -> str:
        """tinc's own measure of the round trip (its UDP probes), "-" when there is none (TCP, or via a node)."""
        return f"{self.rtt_ms:.1f} ms" if self.rtt_ms is not None else "-"


@dataclasses.dataclass
class Status:
    net: str
    running: bool
    version: str
    family: str        # the AddressFamily in effect
    family_from: str   # which file sets it, or "tinc's default"
    me: str
    peers: T.List[Peer]
    error: str = ""
    order: T.List[str] = dataclasses.field(default_factory=list)   # the node-wide PathOrder in effect, [] = none
    order_from: str = ""
    warnings: T.List[str] = dataclasses.field(default_factory=list)
    denied: bool = False   # tinc may be running: this user has no right to look


PAIR_KEYS = ("DataOverTCP", "DirectPath", "TCPOnly", "UDPKeepalive", "PathOrder")


def _fields(line: str) -> T.Dict[str, str]:
    """``dump`` lines are 'name key value key value ...' with a few bare words; take the pairs we know."""
    words = line.split()
    out = {"name": words[0]} if words else {}
    rest = words[1:]   # after the name: a node may be called like a key
    for key in ("id", "at", "port", "status", "nexthop", "via", "distance", "pmtu", "rtt", "options", "path",
                "using", "datasuite"):
        if key in rest:
            i = rest.index(key)
            if i + 1 < len(rest):
                out[key] = rest[i + 1]
    return out


def entry_family(entry: str) -> str:
    """udp6 -> ipv6."""
    return "ipv" + entry[-1]


def entry_of(proto: str, family: str) -> str:
    """("udp", "ipv4") -> udp4."""
    return proto + family[-1]


def _family_digit(addr: T.Optional[str]) -> str:
    if not addr or addr in ("-", "unknown", "MYSELF"):
        return "?"
    return "6" if ":" in addr else "4"


def from_tinc(word: str) -> str:
    """An entry as tinc printed it, in today's names (an older mesh-tinc prints ipv4-udp)."""
    return OLD_TINC_WORDS.get(word, word)


def path_words(using: str) -> str:
    """tinc's entry in use, in the list's words: udp4 -> "udp4", relay:hub -> "via hub", none -> "none"."""
    if using.startswith("relay:"):
        return f"via {using[6:]}"
    m = re.match(r"^(ipv4|ipv6|proxy)-(udp|tcp)$", using)   # an older mesh-tinc's words
    if m:
        return OLD_TINC_WORDS.get(using, f"{m.group(2)} via proxy")
    return using   # today's names (udp4 …), none, or a word mesh-node does not know: as tinc said it


def classify(name: str, f: T.Dict[str, str], conn_addr: T.Optional[str], me: str = "") -> str:
    """The path data to this peer takes now, for a tincd that does not say it (no PathOrder): the same
    reading as mesh-tinc's path_order_status, in the list's words."""
    try:
        status = int(f.get("status", "0"), 16)
    except ValueError:
        status = 0
    if status & ST_UDP_CONFIRMED:
        return f"udp{_family_digit(f.get('at'))}"
    if conn_addr is not None or f.get("nexthop") == name:
        return f"tcp{_family_digit(conn_addr or f.get('at'))}"
    via = f.get("via")
    relay = via if via not in (None, me) else f.get("nexthop")
    if relay in (None, name):
        relay = f.get("nexthop", "?")
    return f"via {relay}"


def read_text(path: str) -> str:
    """A config file's text. One that this user may not read is an error, never an empty file: "no setting", "no
    peer" and "no session to cut" would all be wrong answers."""
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except PermissionError:
        raise NoPermission(f"no permission to read {path}")


def read_lines(path: str) -> T.List[str]:
    """Its lines; [] when there is no such file."""
    try:
        return read_text(path).splitlines()
    except OSError:
        return []


def setting(lines: T.Iterable[str], key: str) -> T.Optional[str]:
    """The first ``key = value`` in lines (tinc keys are case-insensitive)."""
    pat = re.compile(rf"^\s*{re.escape(key)}\s*[=\s]\s*(\S.*?)\s*$", re.I)
    for line in lines:
        m = pat.match(line)
        if m:
            return m.group(1)
    return None


def _config_files(m: Machine, own: T.Optional[str] = None) -> T.List[T.Tuple[str, T.List[str]]]:
    """The server config files as tincd reads them (conf.c read_server_config): tinc.conf, then every
    ``conf.d/*.conf``; with ``own``, mesh-node's file as if it held that text."""
    files = [os.path.join(m.conf, "tinc.conf")]
    confd = os.path.join(m.conf, "conf.d")
    files += [os.path.join(confd, n) for n in _listdir(confd) if len(n) > 5 and n.endswith(".conf")]
    if own is not None and m.own_file not in files:
        files.append(m.own_file)
    return [(f, own.splitlines() if own is not None and f == m.own_file else read_lines(f)) for f in files]


def winner(m: Machine, key: str, own: T.Optional[str] = None) -> T.Optional[T.Tuple[str, str, int]]:
    """The ``key`` tincd will use: (value, file relative to the config folder, line). When several files set
    one key, tinc keeps the entry with the LOWEST LINE NUMBER, and on equal lines the smaller path
    (conf.c config_compare: line, then strcmp of the file names); only the first entry of a file counts.
    None: no file sets it (tinc's default)."""
    found = []
    for path, lines in _config_files(m, own):
        for i, line in enumerate(lines, 1):
            v = setting([line], key)
            if v:
                found.append((i, path, v))
                break
    if not found:
        return None
    i, path, v = min(found, key=lambda x: (x[0], x[1]))
    return v, os.path.relpath(path, m.conf), i


def order_winner(m: Machine, own: T.Optional[str] = None, key: str = "PathOrder") -> T.Optional[T.Tuple[str, str, int]]:
    """The node-wide PathOrder tincd will use. mesh-tinc has its own rule for this key: a conf.d line wins over tinc.conf, and between two conf.d files the later file name;
    line numbers do not count."""
    found = []
    for path, lines in _config_files(m, own):
        for i, line in enumerate(lines, 1):
            v = setting([line], key)
            if v:
                found.append((path, i, v))
                break
    if not found:
        return None
    tinc_conf = os.path.join(m.conf, "tinc.conf")
    path, i, v = max(found, key=lambda x: (x[0] != tinc_conf, x[0]))
    return v, os.path.relpath(path, m.conf), i


def parse_order(text: str) -> T.List[str]:
    """A PathOrder value as tinc reads it: entries separated by commas and/or spaces, case ignored, each at
    most once, at least one."""
    entries = [e.lower() for e in re.split(r"[,\s]+", text.strip()) if e]
    bad = [e for e in entries if e not in ENTRIES]
    if bad:
        hint = "; ".join(f"{b} is now {OLD_TINC_WORDS[b.lower()]}" for b in bad if b.lower() in OLD_TINC_WORDS)
        raise MeshNodeError(f"not a PathOrder entry: {', '.join(bad)} (entries: {', '.join(ENTRIES)}"
                              + (f"; {hint}" if hint else "") + ")")
    if not entries:
        raise MeshNodeError("PathOrder needs at least one entry")
    if len(set(entries)) != len(entries):
        raise MeshNodeError("each PathOrder entry at most once")
    return entries


def shown_order(s: "Status") -> T.Tuple[T.List[str], str]:
    """The list to show and what it is: the PathOrder set; else tinc's own words when it reports its default
    ("default:<entries>" in dump nodes, mesh-tinc's L7); else the default, cut to the AddressFamily in force.
    An early mesh-tinc reports "legacy:" with IPv4 first (its pre-v1.2 wording): not shown, it would contradict the
    default while naming the same set."""
    if s.order:
        return list(s.order), f"set in {s.order_from}"
    for p in s.peers:
        src, _, rest = p.path_list.partition(":")
        if src == "default" and rest:
            return [from_tinc(e) for e in rest.split("!")[0].split(",")], f"{DEFAULT_LABEL}, as tinc reports it"
    if s.family in ("ipv4", "ipv6"):
        return [e for e in DEFAULT_ORDER if entry_family(e) == s.family], \
            f"{DEFAULT_LABEL} for AddressFamily = {s.family} in {s.family_from}"
    return list(DEFAULT_ORDER), DEFAULT_LABEL


def order_families(entries: T.Iterable[str]) -> str:
    fams = {entry_family(e) for e in entries}
    return "any" if fams == {"ipv4", "ipv6"} else (fams.pop() if fams else "any")


def family_in_effect(m: Machine) -> T.Tuple[str, str]:
    """AddressFamily as tincd will read it, and from which file."""
    w = winner(m, "AddressFamily")
    if not w:
        return "any", "tinc's default"
    return w[0].lower(), w[1]


def bind_trap(m: Machine, new: str) -> str:
    """AddressFamily = ipv4 (or ipv6) with a BindToAddress / ListenAddress of the other family: tincd cannot
    resolve that address in the family it is allowed and stops at start ("getaddrinfo failed", then
    "Terminating"; seen on Windows, 2026-12-13). PathOrder skips such an address instead. "" = no trap."""
    fam = next((v.lower() for k, v in own_settings(new).items() if k.lower() == "addressfamily"), "")
    if fam not in ("ipv4", "ipv6"):
        return ""
    for path, lines in _config_files(m, new):
        for i, line in enumerate(lines, 1):
            for key in ("BindToAddress", "ListenAddress"):
                v = setting([line], key)
                addr = (v or "").split()[0] if v else ""
                if addr and addr != "*" and (":" in addr) == (fam == "ipv4"):
                    return (f"{os.path.relpath(path, m.conf)} line {i} has {key} = {v}, an address tinc cannot use "
                            f"with AddressFamily = {fam}: tinc would not start")
    return ""


def own_settings(text: str) -> T.Dict[str, str]:
    """``key = value`` lines of a mesh-node file, keys as written."""
    out: T.Dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z][A-Za-z0-9]*)\s*[=\s]\s*(\S.*?)\s*$", line)
        if m and not line.lstrip().startswith("#"):
            out.setdefault(m.group(1), m.group(2))
    return out


def shadowed(m: Machine, new: str) -> T.List[str]:
    """The settings of ``new`` that another file would beat once ``new`` is written: one line each,
    naming that file and line. Empty: every setting of ``new`` is the one tincd will use."""
    out = []
    own_rel = os.path.relpath(m.own_file, m.conf)
    for key, value in own_settings(new).items():
        if key.lower() == "pathorder":
            w = order_winner(m, own=new)
            if w and w[1] != own_rel:
                out.append(f"{w[1]} sets PathOrder = {w[0]}, and tinc takes a later conf.d file over "
                           f"mesh-node's, so its PathOrder = {value} would have no effect")
            continue
        w = winner(m, key, own=new)
        if w and w[1] != own_rel:
            out.append(f"{w[1]} line {w[2]} sets {key} = {w[0]}, and tinc keeps the lowest line number, "
                       f"so mesh-node's {key} = {value} would have no effect")
    return out


def _listdir(path: str) -> T.List[str]:
    try:
        return sorted(os.listdir(path))
    except PermissionError:
        raise NoPermission(f"no permission to look in {path}")
    except OSError:
        return []


def status(m: Machine) -> Status:
    family, family_from = family_in_effect(m)
    order, order_from, warnings = [], "", []
    ow = order_winner(m)
    if ow:
        try:
            order, order_from = parse_order(ow[0]), ow[1]
            family, family_from = order_families(order), f"PathOrder in {ow[1]}"
        except MeshNodeError as ex:
            warnings.append(f"PathOrder in {ow[1]} is not a valid list, tinc ignores it: {ex}")
    elif family in ("ipv4", "ipv6") and pathorder_supported(m) is False:
        warnings.append(OLD_TINC_FAMILY_WARNING.format(fam=family.replace("ipv", "IPv"),
                                                       other="IPv6" if family == "ipv4" else "IPv4"))
    me = setting(read_lines(os.path.join(m.conf, "tinc.conf")), "Name") or "?"
    rc, ver = _run(m.tinc[:1] + ["--version"], timeout=10)
    version = ver.splitlines()[0].strip() if rc == 0 and ver else "?"
    rc, nodes = _run(m.tinc + ["dump", "reachable", "nodes"])
    if rc != 0:
        return Status(m.net, False, version, family, family_from, me, [], error=nodes.strip()[:300], order=order,
                      order_from=order_from, warnings=warnings, denied=denied(m, nodes))
    _, conns = _run(m.tinc + ["dump", "connections"])
    connected = {}   # peer -> the address of our direct meta connection with it
    for line in conns.splitlines():
        w = line.split()
        if len(w) >= 3 and not line.startswith("<") and w[1] == "at":
            connected[w[0]] = w[2]
    peers = []
    for line in nodes.splitlines():
        f = _fields(line)
        name = f.get("name")
        if not name or name == me:
            continue
        rtt = float(f["rtt"]) if re.match(r"^\d+(\.\d+)?$", f.get("rtt", "")) else None   # tinc prints ms
        cipher = f.get("datasuite", "")
        host = read_lines(os.path.join(m.conf, "hosts", name))
        pair = {k: v for k in PAIR_KEYS if (v := setting(host, k))}
        addr = f"{f['at']} port {f['port']}" if f.get("at") and f.get("at") != "unknown" else "-"
        using = f.get("using", "")   # tinc's own word first
        path = path_words(using) if using else classify(name, f, connected.get(name), me)
        peers.append(Peer(name, path, addr, f.get("status", "?"), rtt, pair, f.get("path", ""), using,
                          "" if cipher in ("-", "none") else cipher))
    return Status(m.net, True, version, family, family_from, me, sorted(peers, key=lambda p: p.name), order=order,
                  order_from=order_from, warnings=warnings)


def status_dict(s: Status) -> T.Dict[str, T.Any]:
    return dataclasses.asdict(s)


# ---------------------------------------------------------------------------------------------
# Own settings, history, diff, restore


def own_text(m: Machine) -> str:
    try:
        return read_text(m.own_file)
    except FileNotFoundError:
        return ""


OWN_COMMENT = "# written by mesh-node, settings first (tinc keeps the lowest line); history in ../mesh-node\n"


def render_settings(settings: T.Dict[str, str]) -> str:
    """The settings come first and the comment last: tinc keeps the entry with the lowest line number when
    tinc.conf sets the same key, so line 1 beats anything but a line 1 there (and on equal lines conf.d's
    path sorts before tinc.conf). No settings: an empty file, tinc's defaults."""
    return "".join(f"{k} = {v}\n" for k, v in settings.items()) + OWN_COMMENT if settings else ""


def render_own(family: str) -> str:
    """AddressFamily only: for a tinc without PathOrder (see render_af)."""
    if family not in FAMILIES:
        raise MeshNodeError(f"address family must be one of {', '.join(FAMILIES)}")
    return render_settings({"AddressFamily": family})


def render_order(entries: T.List[str]) -> str:
    return render_settings({"PathOrder": ", ".join(parse_order(" ".join(entries)))})


def render_af(m: Machine, family: str) -> str:
    """What ``af`` writes: on a tinc with PathOrder the families as a list, which also
    stops tinc dialling the other family (AddressFamily only filters the listeners); ``any`` = no line.
    On an older tinc, AddressFamily as before."""
    if family not in FAMILIES:
        raise MeshNodeError(f"address family must be one of {', '.join(FAMILIES)}")
    if pathorder_supported(m):
        if family == "any":
            return ""
        return render_order([entry_of("udp", family), entry_of("tcp", family)])
    return render_own(family)


def af_warning(m: Machine, family: str) -> str:
    """The plain warning an older tinc needs after ``af ipv4|ipv6``; "" when there is nothing to say."""
    if family in ("ipv4", "ipv6") and pathorder_supported(m) is False:
        return OLD_TINC_FAMILY_WARNING.format(fam=family.replace("ipv", "IPv"),
                                              other="IPv6" if family == "ipv4" else "IPv4")
    return ""


def tincd_path(m: Machine) -> str:
    """tincd beside the tinc control program (tfam installs both in one folder)."""
    d = os.path.dirname(os.path.realpath(m.tinc[0]))
    return os.path.join(d, "tincd.exe" if m.system == "Windows" else "tincd")


_pathorder_cache: T.Dict[T.Tuple[str, float], bool] = {}
_version_cache: T.Dict[T.Tuple[str, float], T.List[str]] = {}


def _tincd_key(m: Machine) -> T.Optional[T.Tuple[str, float]]:
    path = tincd_path(m)
    try:
        return path, os.stat(path).st_mtime
    except OSError:
        return None


def pathorder_supported(m: Machine) -> T.Optional[bool]:
    """Does this machine's tincd know PathOrder? Its binary carries the marker line, as tfam's gate checks.
    None: tincd could not be read."""
    if os.environ.get("MESH_NODE_PATHORDER") in ("0", "1"):   # tests
        return os.environ["MESH_NODE_PATHORDER"] == "1"
    key = _tincd_key(m)
    if key is None:
        return None
    if key not in _pathorder_cache:
        try:
            with open(key[0], "rb") as file:
                _pathorder_cache[key] = PATH_MARK in file.read()
        except OSError:
            return None
    return _pathorder_cache[key]


def pathorder_names_ok(m: Machine) -> bool:
    """Does this tincd read PathOrder in today's names? Only if `tincd --version` prints NAMES_LINE."""
    if os.environ.get("MESH_NODE_PATHORDER_NAMES") in ("0", "1"):   # tests
        return os.environ["MESH_NODE_PATHORDER_NAMES"] == "1"
    if os.environ.get("MESH_NODE_PATHORDER") in ("0", "1"):
        return True
    return any(l.strip() == NAMES_LINE for l in _tincd_version(m))


def _tincd_version(m: Machine) -> T.List[str]:
    """The lines of `tincd --version`; [] when it cannot be run."""
    key = _tincd_key(m)
    if key is None:
        return []
    if key not in _version_cache:
        rc, out = _run([key[0], "--version"], timeout=10)
        if rc != 0:
            return []   # asked again next time: a busy machine is no old tinc
        _version_cache[key] = out.splitlines()
    return _version_cache[key]


def pathorder_obeys_order(m: Machine) -> bool:
    """Does this tinc obey the ORDER of the list (PathOrder stage 2), not only the set? Only then does the window
    offer up/down arrows (no control that does nothing). Stage 2 and the udp6 names ship in one release, so the
    names line says it; one place to change if mesh-tinc gets its own stage-2 line."""
    if os.environ.get("MESH_NODE_PATHORDER_ORDER") in ("0", "1"):   # tests
        return os.environ["MESH_NODE_PATHORDER_ORDER"] == "1"
    return bool(pathorder_supported(m)) and pathorder_names_ok(m)


def order_rows(shown: T.Iterable[str]) -> T.List[str]:
    """The list's rows: the entries in force (or the default) in their order, then the others, unticked."""
    first = [e for e in shown if e in ENTRIES]
    return first + [e for e in ENTRIES if e not in first]


def move(rows: T.List[str], entry: str, delta: int) -> T.List[str]:
    """``entry`` one row up (delta -1) or down (+1); at the edge, unchanged."""
    out = list(rows)
    i = out.index(entry)
    j = i + delta
    if 0 <= j < len(out):
        out[i], out[j] = out[j], out[i]
    return out


def require_pathorder(m: Machine) -> None:
    ok = pathorder_supported(m)
    if ok is None:
        raise MeshNodeError(f"could not read {tincd_path(m)} to check that it knows PathOrder; nothing changed")
    if not ok:
        raise MeshNodeError("this machine's tinc has no PathOrder yet: update tinc first; nothing changed")
    if not pathorder_names_ok(m):
        raise MeshNodeError("this machine's tinc does not say it reads the path names udp6, udp4, tcp6, tcp4 (an "
                              "older tinc would ignore them): update tinc first; nothing changed")


@dataclasses.dataclass
class Version:
    number: int
    when: str
    command: str
    change: str
    path: str     # the saved file: the content BEFORE this change (history/0007-20261213T101500Z.conf)


def _history_dir(m: Machine) -> str:
    return os.path.join(m.state_dir, "history")


def history(m: Machine) -> T.List[Version]:
    out = []
    for line in read_lines(os.path.join(m.state_dir, "history.log")):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        name = rec.get("file") or f"{rec['n']:04d}.conf"   # the first builds named it by number only
        out.append(Version(rec["n"], rec["when"], rec["command"], rec["change"], os.path.join(_history_dir(m), name)))
    return out


def version_text(m: Machine, number: int) -> str:
    for v in history(m):
        if v.number == number:
            return read_text(v.path)
    raise MeshNodeError(f"no version {number} (see: history)")


def _summary(before: str, after: str) -> str:
    """One line naming each setting that changed, e.g. ``AddressFamily any -> ipv4``."""
    b, a = own_settings(before), own_settings(after)
    keys = list(dict.fromkeys(list(b) + list(a)))
    parts = [f"{k} {b.get(k, 'default')} -> {a.get(k, 'default')}" for k in keys if b.get(k) != a.get(k)]
    return "; ".join(parts) or "no setting changed"


def _write_atomic(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".mesh-node-new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
    os.replace(tmp, path)


def confd_supported(m: Machine) -> T.Optional[bool]:
    """Can this machine's tinc read a conf.d folder? tinc before the conf.d fix refuses to start
    when the folder exists at all (conf.c read_server_config fails when opendir SUCCEEDS). ``tinc
    fsck`` reads the config through that same function, so run it on a throwaway folder: the old
    tinc prints "Failed to read `.../conf.d'". None: tinc could not be run."""
    d = tempfile.mkdtemp(prefix="mesh-node-probe-")
    try:
        os.makedirs(os.path.join(d, "conf.d"))
        os.makedirs(os.path.join(d, "hosts"))
        _write_atomic(os.path.join(d, "tinc.conf"), "Name = probe\n")
        _write_atomic(os.path.join(d, "conf.d", "probe.conf"), "# probe\n")
        rc, out = _run([m.tinc[0], "-c", d, "fsck"], timeout=20)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    if rc in (124, 127):
        return None
    return not re.search(r"Failed to read \S*conf\.d", out)


def require_confd(m: Machine) -> None:
    """Refuse to write conf.d where tinc would then fail to start."""
    ok = confd_supported(m)
    if ok is None:
        raise MeshNodeError("could not run tinc to check that it reads conf.d; nothing changed")
    if not ok:
        raise MeshNodeError("this machine's tinc cannot read a conf.d folder yet: with one, tinc would not "
                              "start. Update tinc (the release with the conf.d fix) first; nothing changed")


def apply_text(m: Machine, new: str, command: str) -> Version:
    """Save the current own file as the next version, log it, then write ``new`` in its place."""
    require_confd(m)
    trap = bind_trap(m, new)
    if trap:
        raise MeshNodeError(trap + "; nothing changed")
    lists = [v for k, v in own_settings(new).items() if k.lower() == "pathorder"]   # tinc keys ignore case
    if lists:
        require_pathorder(m)
        parse_order(lists[0])
    blocked = shadowed(m, new)
    if blocked:
        raise MeshNodeError("; ".join(blocked) + ". Ask the mesh admin to drop that line; nothing changed")
    old = own_text(m)
    os.makedirs(_history_dir(m), exist_ok=True)
    number = max([v.number for v in history(m)] + [0]) + 1
    if any(n.startswith(f"{number:04d}") for n in _listdir(_history_dir(m))):
        raise MeshNodeError(f"history version {number} already exists; nothing changed")
    now = dt.datetime.now(dt.timezone.utc)
    when = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    name = f"{number:04d}-{now.strftime('%Y%m%dT%H%M%SZ')}.conf"   # no colons: Windows forbids them
    saved = os.path.join(_history_dir(m), name)
    _write_atomic(saved, old)
    rec = {"n": number, "when": when, "command": command, "change": _summary(old, new), "file": name}
    with open(os.path.join(m.state_dir, "history.log"), "a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(rec) + "\n")
    _write_atomic(m.own_file, new)
    return Version(number, when, command, rec["change"], saved)


def diff(m: Machine, a: T.Optional[int] = None, b: T.Optional[int] = None) -> str:
    """No version: the last saved version against the current file. One: it against the current
    file. Two: between them."""
    if a is None:
        hist = history(m)
        if not hist:
            return ""
        a = hist[-1].number
    left, lname = version_text(m, a), f"version {a}"
    if b is None:
        right, rname = own_text(m), "current"
    else:
        right, rname = version_text(m, b), f"version {b}"
    return "".join(difflib.unified_diff(left.splitlines(True), right.splitlines(True), lname, rname))


def restore_preview(m: Machine, number: int) -> str:
    """What a restore of ``number`` would change: current -> that version."""
    return "".join(difflib.unified_diff(own_text(m).splitlines(True), version_text(m, number).splitlines(True),
                                        "current", f"version {number}"))


def restore(m: Machine, number: int) -> Version:
    return apply_text(m, version_text(m, number), f"restore {number}")


# ---------------------------------------------------------------------------------------------
# Restart


def restart(m: Machine, wait: int = 60) -> T.Tuple[bool, str]:
    """Restart this network's tincd through the OS service, then wait until it answers and the peers
    that were reachable before are reachable again (or ``wait`` seconds pass)."""
    before = {p.name for p in status(m).peers}
    rc, out = _run(m.restart, timeout=60)
    if rc != 0:
        return False, f"restart failed ({' '.join(m.restart)}): {out.strip()[:300]}"
    deadline = time.monotonic() + wait
    seen: T.Set[str] = set()
    while time.monotonic() < deadline:
        s = status(m)
        seen = {p.name for p in s.peers}
        if s.running and before <= seen:
            return True, f"tinc is back; {len(seen)} peer(s) reachable"
        time.sleep(2)
    missing = sorted(before - seen)
    return False, f"tinc restarted, but not back yet: {', '.join(missing) or 'no answer'} after {wait} s"
