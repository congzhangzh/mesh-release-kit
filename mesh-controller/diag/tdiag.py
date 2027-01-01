#!/usr/bin/env python3
"""tdiag: read-only diagnostics of a tinc mesh, from the control point.

Source: tinc's own control socket (`tinc dump nodes|edges|subnets|connections`) on each host,
run over ssh. One node already knows the whole mesh (tinc floods every edge), so one view is the
"current node" picture; all views together are the "cloud" picture, cross-checked into findings.

Input (ACCESS) is either a family file (family/*.family, see docs/MANUAL.md) or a three-column
access file:

    net        = lab                      # tinc network name (settings are optional)
    ssh_config = ~/.ssh/config
    # user   host          key (optional)
    root     tfam-lab-1
    admin    203.0.113.7   ~/.ssh/id_ed25519

Usage:
    mesh-controller snapshot ACCESS [--json] [--no-ping]  # one pass; writes <data>/diag/<net>/<time>/
    mesh-controller watch ACCESS [--interval S] [--ping-every S]  # live text view (records history, like web.py and tui.py)
    mesh-controller history ACCESS [--since 10m|2h|1d|07:00|ISO|epoch] [--until …] [--json]
    mesh-controller diff ACCESS A B [--json]   # A, B: a snapshot dir / snapshot.json, or a time (from history)
Per pair: the data path (UDP, UDP·pin, UDP via R, TCP, TCP via R, idle), the meta route, the rtt (tinc's
rtt of the path in use, else a 3-packet VPN ping to nodes without one), and the family's intent; findings slow-path
(rtt > the pair's budget: a family `fast_rtt_ms <a> <b> <ms>` line, else fast_rtt_ms, default 10), off-fast-path,
only-broken, knob-missing/-extra, knob-ignored (see intent.py).
Exit codes: 0 healthy (diff: no difference), 1 findings (diff: differences), 2 could not collect / read.
History: <data>/diag/<net>/history/<YYYYMMDD>.jsonl, changes only (see diag/history.py).
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import typing as T

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "family"))
sys.path.insert(0, HERE)
import history  # noqa: E402
import intent  # noqa: E402
import tfam  # noqa: E402

# 2: nodes carry datasuite/metasuite, connections carry proxy (null = old tincd)
# 3 (P1): cells carry meta/data/relay/intent/rtt_src; views carry ping and knobs; top level fast_rtt_ms, pinged
# 4: top level fast_rtt_pairs, [{"a", "b", "ms"}]: the family's per-pair rtt budgets (fast_rtt_ms stays the global)
SCHEMA = 4
DIAG_ROOT = tfam.data_dir("TDIAG_ROOT", "diag")

STATUS_BITS = [
    "unused_active", "validkey", "waitingforkey", "visited", "reachable", "indirect", "sptps",
    "udp_confirmed", "send_locally", "udppacket", "validkey_in", "has_address", "ping_sent",
    "udp_pinned",  # bit 13 (0x2000), mesh-tinc's UDPAddress: `at <host> port <port>` IS the pin
]
OPTION_BITS = {0x1: "indirect", 0x2: "tcponly", 0x4: "pmtu_discovery", 0x8: "clamp_mss"}

# --------------------------------------------------------------------------
# Access set


@dataclasses.dataclass
class Target:
    label: str
    ssh: str
    key: str = ""


@dataclasses.dataclass
class Access:
    path: str
    net: str
    ssh_config: str
    targets: T.List[Target]
    family: T.Optional[tfam.Family] = None
    fast_rtt_ms: float = 10.0  # a pair above it is on a slow path (family setting, or an access-file setting)
    ping_every: int = 30       # live views: VPN ping at most every N s (0 = never); snapshot pings once

    def fast_pair(self, a: str, b: str) -> T.Optional[float]:
        """The pair a↔b's own budget (a family `fast_rtt_ms <a> <b> <ms>` line), else None."""
        return self.family.fast_rtt_pair(a, b) if self.family else None

    def fast_for(self, a: str, b: str) -> float:
        """The rtt budget a → b is judged against: its pair line, else the global fast_rtt_ms."""
        ms = self.fast_pair(a, b)
        return self.fast_rtt_ms if ms is None else ms

    def fast_rtt_pairs(self) -> T.List[T.Dict[str, T.Any]]:
        """The pair budgets for the JSON state, in file order: [{"a", "b", "ms"}]."""
        if not self.family:
            return []
        return [{"a": b.a, "b": b.b, "ms": b.ms} for b in self.family.rtt_budgets
                if self.family.fast_rtt_lines.get(b.pair()) == b.line]

    def fast_peers(self, me: str) -> str:
        """For the remote side on me: 'mid=250,us=30', each peer with its own budget (the ping rule), '' if none."""
        if not self.family:
            return ""
        out = []
        for p in self.fast_rtt_pairs():
            if me in (p["a"], p["b"]):
                out.append(f"{p['b'] if p['a'] == me else p['a']}={p['ms']:g}")
        return ",".join(out)


def load_access(path: str) -> T.Tuple[Access, T.List[str]]:
    with open(path, "r", encoding="utf-8") as file:
        text = file.read()
    fam, errors = tfam.parse_family(path, text)
    if not errors:
        targets = [Target(h.name, h.ssh) for h in fam.hosts]
        return Access(path, fam.net, fam.ssh_config, targets, fam, fam.fast_rtt_ms), []

    settings: T.Dict[str, str] = {}
    targets = []
    errors = []
    for num, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "=":
            key, value = (p.strip() for p in line.split("=", 1))
            settings[key] = value
            continue
        if len(parts) not in (2, 3):
            errors.append(f"line {num}: want 'user host [key]', got {len(parts)} columns")
            continue
        user, host = parts[0], parts[1]
        key = os.path.expanduser(parts[2]) if len(parts) == 3 else ""
        targets.append(Target(host, f"{user}@{host}", key))
    for key in settings:
        if key not in ("net", "ssh_config", "fast_rtt_ms"):
            errors.append(f"unknown setting {key!r} (known: net, ssh_config, fast_rtt_ms)")
    if not targets:
        errors.append("no hosts")
    net = settings.get("net", "fam")
    fast = 10.0
    if "fast_rtt_ms" in settings:
        try:
            fast = float(settings["fast_rtt_ms"])
        except ValueError:
            fast = float("nan")
        if not 0 < fast < float("inf"):
            errors.append(f"fast_rtt_ms must be a number of milliseconds above 0, got {settings['fast_rtt_ms']!r}")
            fast = 10.0
    return Access(path, net, os.path.expanduser(settings.get("ssh_config", "")), targets, None, fast), errors


# --------------------------------------------------------------------------
# Remote side: print tinc's dumps, once or in a loop. Read-only.

REMOTE = r"""
NET=$1 INTERVAL=$2 PING_EVERY=${3:-0} FAST=${4:-0} FAST_PEERS=${5:-}
C=/etc/tinc/$NET
if [ -x /opt/tinc-fam/sbin/tinc ] && [ -d "$C" ]; then
  T="/opt/tinc-fam/sbin/tinc -c $C --pidfile=/run/tfam-$NET.pid"
else
  T="tinc -n $NET"
fi
LAST_PING=0 LAST_WANT=
# who to ping: reachable or not (checked below), every node with no tinc rtt, or one above its budget: FAST ms, or
# the peer's own from FAST_PEERS (peer=ms,...: the family's fast_rtt_ms pair lines with this node). tinc's rtt is
# one probe sample; right after a session starts it can be far off: 410.9 ms against a ping's 0.6 ms on the lab
want() {
  echo "$1" | awk -v f="$FAST" -v fp="$FAST_PEERS" '
  BEGIN { n = split(fp, kv, ","); for (i = 1; i <= n; i++) { split(kv[i], x, "="); if (x[1] != "") b[x[1]] = x[2] } }
  $4 == "at" && $5 != "MYSELF" && $18 == "status" {
    r = ""; for (i = 20; i <= NF; i++) if ($i == "rtt") r = $(i + 1)
    g = ($1 in b) ? b[$1] : f
    if (r == "" || (g + 0 > 0 && r + 0 > g + 0)) print $1, $19 }'
}
knobs() {  # the receiving knobs in hosts/<peer>, whether it has an Address, and tinc.conf's ConnectTo lines
  echo "### knobs"
  [ -d "$C/hosts" ] || { echo nodir; return 0; }
  for f in "$C"/hosts/*; do
    [ -f "$f" ] || continue
    p=${f##*/}
    grep -iE '^[[:space:]]*(UDPPull|UDPPassive|TCPPull|TCPPassive|Address)[[:space:]]*=' "$f" 2>/dev/null |
      sed -E 's/^[[:space:]]*([A-Za-z]+)[[:space:]]*=[[:space:]]*([^[:space:]#]*).*/\1 \2/' |
      while read -r k v; do case $k in [Aa]ddress) echo "host $p Address" ;; *) echo "host $p $k $v" ;; esac; done
  done
  grep -iE '^[[:space:]]*ConnectTo[[:space:]]*=' "$C/tinc.conf" 2>/dev/null |
    sed -E 's/^[^=]*=[[:space:]]*([^[:space:]#]*).*/conf ConnectTo \1/'
  return 0
}
pings() {  # $1 the want list, $2 dump subnets: ping each reachable node on it at its VPN address
  echo "### ping"; echo "time=$(date +%s)"
  command -v ping >/dev/null 2>&1 || { echo "error=no ping command"; return 0; }
  echo "$1" | {
    while read -r n st; do
      [ $(( 0x$st & 16 )) -ne 0 ] || continue
      a=$(echo "$2" | awk -v n="$n" '$2 == "owner" && $3 == n {print $1}' | sed 's/#.*//' | grep -E '^[0-9.]+(/32)?$' | head -n 1)
      [ -n "$a" ] || a=$(echo "$2" | awk -v n="$n" '$2 == "owner" && $3 == n {print $1}' | sed 's/#.*//' | grep -E '^[0-9A-Fa-f:]+(/128)?$' | head -n 1)
      [ -n "$a" ] || { echo "$n - no host subnet"; continue; }
      a=${a%/*}
      ( r=$(ping -n -q -c 3 -i 0.2 -W 1 "$a" 2>&1 | grep -E 'transmitted|min/avg' | tr '\n' ' '); echo "$n $a $r" ) &
    done
    wait
  }
  return 0
}
frame() {
  echo "### meta"
  echo "hostname=$(hostname)"; echo "time=$(date +%s)"; echo "tinc=$($T --version 2>/dev/null | head -n 1)"
  B=/opt/tinc-fam/sbin/tincd; [ -x "$B" ] || B=$(command -v tincd 2>/dev/null)
  if [ -n "$B" ]; then echo "tincd_sha256=$(sha256sum "$B" 2>/dev/null | cut -d' ' -f1)"; fi
  N=$($T dump nodes 2>&1); S=$($T dump subnets 2>&1)
  echo "### nodes"; echo "$N"; echo "### edges"; $T dump edges 2>&1
  echo "### subnets"; echo "$S"; echo "### connections"; $T dump connections 2>&1
  knobs
  if [ "$PING_EVERY" != 0 ]; then
    now=$(date +%s); W=$(want "$N")
    if [ $((now - LAST_PING)) -ge "$PING_EVERY" ] || [ "$W" != "$LAST_WANT" ]; then
      LAST_PING=$now LAST_WANT=$W; [ -z "$W" ] || pings "$W" "$S"
    fi
  fi
  echo "### end"
}
if [ "$INTERVAL" = 0 ]; then frame; else while :; do frame || exit 0; sleep "$INTERVAL"; done; fi
"""


def ssh_argv(acc: Access, tgt: Target, interval: float, ping_every: int = 0) -> T.Tuple[T.List[str], T.Dict[str, str]]:
    """ping_every: 0 = no VPN ping; N = ping (the nodes without a tinc rtt) at most every N seconds (snapshot: once)."""
    # -n and stdin=DEVNULL: ssh must never read the terminal (in the TUI it stole the keys)
    cmd = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10",
           "-o", "ServerAliveCountMax=3"]
    env = dict(os.environ)
    if acc.ssh_config:
        cmd += ["-F", acc.ssh_config]
    if tgt.key:
        cmd += ["-i", tgt.key, "-o", "IdentitiesOnly=yes"]
    target = tgt.ssh
    m = re.match(r"^(.*?):(\d+)$", target)
    if m and "[" not in target:
        target = m.group(1)
        cmd += ["-p", m.group(2)]
    import base64
    script = base64.b64encode(REMOTE.encode("utf-8")).decode("ascii")
    args = (f"{shlex.quote(acc.net)} {shlex.quote(str(interval))} {int(ping_every)} {acc.fast_rtt_ms:g} "
            f"{shlex.quote(acc.fast_peers(tgt.label))}")
    inner = (f'S=$(echo {script} | base64 -d); '
             f'if [ "$(id -u)" = 0 ]; then /bin/sh -c "$S" tdiag {args}; '
             f'else sudo -n /bin/sh -c "$S" tdiag {args}; fi')
    cmd += [target, "/bin/sh -c " + shlex.quote(inner)]
    return cmd, env


# --------------------------------------------------------------------------
# Parsing one frame

NODE_RE = re.compile(
    r"^(?P<name>\S+) id (?P<id>\S+) at (?P<host>\S+) port (?P<port>\S+) cipher (?P<cipher>-?\d+) "
    r"digest (?P<digest>-?\d+) maclength (?P<maclength>-?\d+) compression (?P<compression>-?\d+) "
    r"options (?P<options>[0-9a-f]+) status (?P<status>[0-9a-f]+) nexthop (?P<nexthop>\S+) "
    r"via (?P<via>\S+) distance (?P<distance>-?\d+) pmtu (?P<pmtu>\d+) \(min (?P<minmtu>\d+) "
    r"max (?P<maxmtu>\d+)\) rx (?P<rx_packets>\d+) (?P<rx_bytes>\d+) tx (?P<tx_packets>\d+) "
    r"(?P<tx_bytes>\d+)(?: rtt (?P<rtt>[\d.]+))?"
    r"(?: datasuite (?P<datasuite>\S+) metasuite (?P<metasuite>\S+))?"
    r"(?: path (?P<order>\S+) using (?P<using>\S+))?(?P<extra>(?: \S+)*)$")
EDGE_RE = re.compile(
    r"^(?P<from>\S+) to (?P<to>\S+) at (?P<host>\S+) port (?P<port>\S+) local (?P<local_host>\S+) "
    r"port (?P<local_port>\S+) options (?P<options>[0-9a-f]+) weight (?P<weight>-?\d+)$")
SUBNET_RE = re.compile(r"^(?P<subnet>\S+) owner (?P<owner>.+)$")
CONN_RE = re.compile(
    r"^(?P<name>\S+) at (?P<host>.+?) port (?P<port>\S+) options (?P<options>[0-9a-f]+) "
    r"socket (?P<socket>-?\d+) status (?P<status>[0-9a-f]+)(?: proxy (?P<proxy>\S+))?(?P<extra>(?: \S+)*)$")


def failed_view(label: str, error: str) -> T.Dict[str, T.Any]:
    """A view for a host we could not read: same keys as parse_frame()."""
    return {"label": label, "ok": False, "error": error, "hostname": "", "time": int(time.time()), "tinc": "",
            "tincd_sha256": "", "self": "", "nodes": {}, "edges": [], "subnets": [], "connections": [], "unparsed": [],
            "ping": None, "knobs": None}


def decode_bits(value: int, names: T.Sequence[str]) -> T.List[str]:
    return [n for i, n in enumerate(names) if value & (1 << i) and not n.startswith("unused")]


def decode_options(value: int) -> T.List[str]:
    return [n for bit, n in OPTION_BITS.items() if value & bit] + [f"protocol_minor_{value >> 24}"]


def parse_frame(label: str, text: str) -> T.Dict[str, T.Any]:
    sections: T.Dict[str, T.List[str]] = {}
    cur = None
    for line in text.splitlines():
        if line.startswith("### "):
            cur = line[4:].strip()
            sections[cur] = []
        elif cur:
            sections[cur].append(line)
    meta = dict(l.split("=", 1) for l in sections.get("meta", []) if "=" in l)
    view: T.Dict[str, T.Any] = {
        "label": label, "ok": True, "error": "", "hostname": meta.get("hostname", ""),
        "time": int(meta.get("time", "0") or 0), "tinc": meta.get("tinc", ""), "self": "",
        "tincd_sha256": meta.get("tincd_sha256", ""),
        "nodes": {}, "edges": [], "subnets": [], "connections": [], "unparsed": [],
        # None = not in this frame (an older tdiag, --no-ping, or a live frame between two pings)
        "ping": intent.parse_ping(sections["ping"]) if "ping" in sections else None,
        "knobs": intent.parse_knobs(sections["knobs"]) if "knobs" in sections else None,
    }
    for line in sections.get("nodes", []):
        m = NODE_RE.match(line)
        if not m:
            if line.strip():
                view["unparsed"].append(line)
            continue
        d = m.groupdict()
        status, options = int(d["status"], 16), int(d["options"], 16)
        node = {
            "name": d["name"], "id": d["id"], "address": d["host"], "port": d["port"],
            "status": d["status"], "flags": decode_bits(status, STATUS_BITS),
            "options": d["options"], "option_flags": decode_options(options),
            "nexthop": d["nexthop"], "via": d["via"], "distance": int(d["distance"]),
            "pmtu": int(d["pmtu"]), "minmtu": int(d["minmtu"]), "maxmtu": int(d["maxmtu"]),
            "rx_packets": int(d["rx_packets"]), "rx_bytes": int(d["rx_bytes"]),
            "tx_packets": int(d["tx_packets"]), "tx_bytes": int(d["tx_bytes"]),
            "rtt_ms": float(d["rtt"]) if d["rtt"] else None,
            # mesh-tinc's fields: None = old tincd (not printed); "-" = known: no SPTPS session
            "datasuite": d["datasuite"], "metasuite": d["metasuite"],
            # the path in use: udp4, tcp6, proxy, relay:<node>, none
            "using": d["using"],
        }
        if d["extra"]:
            view["unparsed"].append(line)  # newer tincd: fields we don't know yet; the rest still parsed
        if d["host"] == "MYSELF":
            view["self"] = d["name"]
        view["nodes"][d["name"]] = node
    for line in sections.get("edges", []):
        m = EDGE_RE.match(line)
        if m:
            e = m.groupdict()
            e["weight"] = int(e["weight"])
            view["edges"].append(e)
        elif line.strip():
            view["unparsed"].append(line)
    for line in sections.get("subnets", []):
        m = SUBNET_RE.match(line)
        if m and not m.group("owner").startswith("("):
            view["subnets"].append(m.groupdict())
    for line in sections.get("connections", []):
        m = CONN_RE.match(line)
        if m and m.group("name") != "<control>":
            c = m.groupdict()
            if c.pop("extra"):
                view["unparsed"].append(line)
            view["connections"].append(c)  # proxy: None = old tincd, "-" = no proxy
    if "end" not in sections:
        view.update(ok=False, error="incomplete output")
    elif not view["nodes"]:
        errs = [l for l in sections.get("nodes", []) if l.strip()]
        view.update(ok=False, error=(errs[0] if errs else "tincd returned no nodes") + " (tincd not running?)")
    return view


# --------------------------------------------------------------------------
# How does an observer reach each node?


def link_kind(view: T.Dict[str, T.Any], target: str) -> T.Dict[str, T.Any]:
    me = view["self"]
    node = view["nodes"].get(target)
    if node is None:
        return {"kind": "unknown"}
    if target == me:
        return {"kind": "self"}
    flags = node["flags"]
    if "reachable" not in flags:
        return {"kind": "unreachable"}
    res: T.Dict[str, T.Any] = {"rtt_ms": node["rtt_ms"], "pmtu": node["pmtu"]}
    if node["nexthop"] != target:
        res.update(kind="forwarded", through=node["nexthop"])
    elif node["via"] not in (target, me):
        res.update(kind="udp-relayed", through=node["via"])
    elif node["via"] == me or "indirect" in flags:
        res.update(kind="direct-tcp")
    elif "udp_confirmed" in flags:
        res.update(kind="direct-udp")
    else:
        res.update(kind="direct-pending")  # UDP being probed; traffic goes over TCP until confirmed
    if "udp_pinned" in flags:  # strict: UDP goes only to the pin; unconfirmed = the pin is not answering, TCP runs
        res["pin"] = f"{node['address']} port {node['port']}"
        res["pin_up"] = "udp_confirmed" in flags
    return res


# --------------------------------------------------------------------------
# Mesh + findings from all views


def build_mesh(acc: Access, views: T.Dict[str, T.Dict[str, T.Any]]) -> T.Dict[str, T.Any]:
    good = {lbl: v for lbl, v in views.items() if v["ok"]}
    nodes: T.Dict[str, T.Dict[str, T.Any]] = {}
    for v in good.values():
        for name, n in v["nodes"].items():
            entry = nodes.setdefault(name, {"name": name, "subnets": [], "addresses": [], "observed_by": []})
            entry["observed_by"].append(v["self"])
        for s in v["subnets"]:
            if s["owner"] in nodes and s["subnet"] not in nodes[s["owner"]]["subnets"]:
                nodes[s["owner"]]["subnets"].append(s["subnet"])
        for e in v["edges"]:
            addr = f'{e["host"]}:{e["port"]}'
            if e["to"] in nodes and addr not in nodes[e["to"]]["addresses"]:
                nodes[e["to"]]["addresses"].append(addr)
    self_of = {lbl: v["self"] for lbl, v in good.items()}
    for name, entry in nodes.items():
        entry["access"] = next((lbl for lbl, s in self_of.items() if s == name), None)
        entry["first"] = bool(acc.family and acc.family.first == name)
        if acc.family:
            try:
                h = acc.family.host(name)
                entry["udp"] = h.udp
                # what the family file says others dial ("public"); [] = dial-out only (any direct link was learned)
                entry["family_addresses"] = [f"{a}:{p}" if p else a for a, p in h.addresses]
            except KeyError:
                pass

    # undirected mesh links (meta connections), union over all views
    links: T.Dict[str, T.Dict[str, T.Any]] = {}
    for v in good.values():
        for e in v["edges"]:
            a, b = sorted((e["from"], e["to"]))
            links.setdefault(f"{a}|{b}", {"a": a, "b": b, "seen_by": set()})["seen_by"].add(v["self"])
    for lk in links.values():
        lk["seen_by"] = sorted(lk["seen_by"])

    # observer -> target matrix
    matrix: T.Dict[str, T.Dict[str, T.Any]] = {}
    for v in good.values():
        row = {}
        for target in v["nodes"]:
            info = link_kind(v, target)
            path = intent.data_path(v, target)
            if path:
                info.update(path)
                info.update(intent.rtt_of(v, target, acc.fast_for(v["self"], target)))
            if acc.family and target != v["self"]:
                want = intent.intent_of(acc.family, v["self"], target)
                if want:
                    info.update(want)
            row[target] = info
        matrix[v["self"]] = row
    return {"nodes": nodes, "links": list(links.values()), "matrix": matrix}


def findings(acc: Access, views: T.Dict[str, T.Dict[str, T.Any]], mesh: T.Dict[str, T.Any]) -> T.List[T.Dict[str, T.Any]]:
    out: T.List[T.Dict[str, T.Any]] = []

    def add(fid: str, sev: str, hosts: T.List[str], msg: str, evidence: T.List[str]) -> None:
        out.append({"id": fid, "severity": sev, "hosts": hosts, "message": msg, "evidence": evidence})

    for lbl, v in views.items():
        if not v["ok"]:
            add("collect-failed", "error", [lbl], f"{lbl}: {v['error']}", [v["error"]])
    good = [v for v in views.values() if v["ok"]]
    family_names = [h.name for h in acc.family.hosts] if acc.family else []

    for v in good:
        for name in family_names:
            if name not in v["nodes"]:
                add("missing-node", "error", [v["self"], name], f"{v['self']} does not know {name} at all", [])
        for target, info in mesh["matrix"][v["self"]].items():
            me = v["self"]
            nd = v["nodes"].get(target) or {}
            rtt = (f"rtt {info['rtt_ms']:.1f} ms ({info.get('rtt_src')})" if info.get("rtt_ms") is not None
                   else "no rtt")
            # P1: the family wants UDP for this pair, but its data rides TCP (the generic findings stay quiet then)
            off = info.get("intent") == "UDP" and str(info.get("data", "")).startswith("TCP")
            if off:
                add("off-fast-path", "warn", [me, target],
                    f"{me} → {target}: data {info['data']} (meta {info['meta']}), the family wants UDP; {rtt}",
                    [f"nexthop {nd.get('nexthop')} via {nd.get('via')}, status {nd.get('status')} "
                     f"({' '.join(nd.get('flags', []))})"])
            fast = acc.fast_for(me, target)  # the pair's own budget, else the global
            budget = f"fast_rtt_ms {fast:g}" + (f" (pair {me}↔{target})" if acc.fast_pair(me, target) is not None else "")
            if intent.is_slow(info, fast):
                # a high tinc sample that no ping checked is only info: right after a session starts tinc's one
                # probe sample can be seconds (1432 ms seen; the ping said 0.3 ms)
                unchecked = bool(info.get("rtt_unchecked"))
                add("slow-path", "info" if unchecked else "warn", [me, target],
                    f"{me} → {target}: {rtt} > {budget}, data {info.get('data')}, "
                    f"meta {info.get('meta')}" + (" (unchecked: tinc's one probe sample, no ping)" if unchecked else ""),
                    [f"rtt_src {info.get('rtt_src')}" + (f", ping loss {info['ping_loss']} %, {info['rtt_age_s']} s old"
                                                         if info.get("rtt_src") == "ping" else "")])
            if info["kind"] == "unreachable":
                strict = f" ({info['only']}, strict: the center is the only path)" if info.get("only") else ""
                add("unreachable", "error", [me, target], f"{me} cannot reach {target}{strict}",
                    [f"status {nd['status']} ({' '.join(nd['flags'])})"])
            elif info["kind"] in ("forwarded", "udp-relayed") and not off and not info.get("only"):
                add("not-direct", "info", [me, target],
                    f"{me} reaches {target} {info['kind']} through {info['through']}"
                    + (f" (data {info['data']})" if info.get("data") else ""),
                    [f"nexthop {nd['nexthop']} via {nd['via']}"])
            elif info["kind"] == "direct-pending" and not info.get("pin") and not off:
                # pinned: udp-pin-down says it better; intent UDP: off-fast-path does
                add("udp-unconfirmed", "warn", [me, target],
                    f"{me} → {target}: direct, but UDP not confirmed (UDP blocked?)",
                    [f"status {nd['status']} ({' '.join(nd['flags'])})"])

    # cipher suite: the family asks for `cipher`; a newer tincd says which suite each session got
    if acc.family:
        want_suite = acc.family.cipher
        for v in good:
            for name in family_names:
                nd = v["nodes"].get(name)
                if not nd or name == v["self"] or nd.get("datasuite") is None:
                    continue  # unknown node, itself, or an older tincd that does not print suites
                data, meta = nd["datasuite"], nd["metasuite"]
                bad = [f"{what} {got}" for what, got in (("data", data), ("meta", meta)) if got not in ("-", want_suite)]
                if bad:
                    add("suite-mismatch", "warn" if data not in ("-", want_suite) else "info", [v["self"], name],
                        f"{v['self']} → {name}: {', '.join(bad)}, family wants {want_suite}",
                        [f"datasuite {data} metasuite {meta}"])

    # UDP pins (family `udp_pin` lines) against what each viewer's tincd reports
    if acc.family:
        for v in good:
            viewer = v["self"]
            for name, nd in v["nodes"].items():
                if name == viewer or "reachable" not in nd["flags"]:
                    continue  # unreachable is its own finding
                pin = acc.family.pin_for(viewer, name)
                pinned = "udp_pinned" in nd["flags"]
                at = f"{nd['address']} port {nd['port']}"
                ev = [f"status {nd['status']} ({' '.join(nd['flags'])})", f"at {at}"]
                if pin is None:
                    if pinned:
                        add("udp-pin-mismatch", "error", [viewer, name],
                            f"{viewer} pins {name}'s UDP at {at}, but the family has no pin for this pair (hand edit?)", ev)
                    continue
                want = pin.address()
                if not pinned:
                    add("udp-pin-missing", "warn", [viewer, name],
                        f"{viewer} → {name}: the family pins UDP at {want}, but {viewer}'s tincd has no pin "
                        f"(old tincd, or not deployed); it sends to {at}", ev)
                    continue
                same = tfam._same_host(pin.host, nd["address"])
                port_ok = pin.port is None or str(pin.port) == nd["port"]
                if same is False or not port_ok:
                    add("udp-pin-mismatch", "error", [viewer, name],
                        f"{viewer} → {name}: pinned at {at}, the family wants {want} (hand edit? deploy rewrites it)", ev)
                elif "udp_confirmed" not in nd["flags"] and "validkey" in nd["flags"]:
                    # without a key nothing was sent yet (data "idle"): tinc has not tried the pin
                    add("udp-pin-down", "warn", [viewer, name],
                        f"{viewer} → {name}: UDP pin {at} not answering; traffic runs over TCP (strict: no other UDP address)",
                        ev)

    # P1: --only pairs (F1 link, F2 address), the knobs on the hosts (F5), a tincd that ignores them (F6)
    if acc.family:
        intent.only_findings(acc.family, good, add)
        intent.knob_findings(acc.family, good, add)
        intent.dist_findings(acc.family, good, build_of, add)

    # asymmetry: A->B and B->A classified differently
    m = mesh["matrix"]
    seen = set()
    for a in m:
        for b, info in m[a].items():
            if b == a or (b, a) in seen or b not in m or a not in m[b]:
                continue
            seen.add((a, b))
            k1, k2 = info["kind"], m[b][a]["kind"]
            if k1 != k2:
                add("asymmetric", "warn", [a, b], f"{a} → {b} is {k1}, but {b} → {a} is {k2}", [])

    # do the views agree on the mesh?
    if len(good) > 1:
        reach = {v["self"]: sorted(n for n, x in v["nodes"].items() if "reachable" in x["flags"] or n == v["self"])
                 for v in good}
        groups: T.Dict[str, T.List[str]] = {}
        for obs, names in reach.items():
            groups.setdefault(" ".join(names), []).append(obs)
        if len(groups) > 1:
            add("views-disagree", "error", sorted(reach),
                "nodes disagree on who is reachable (partition or still converging)",
                [f"{', '.join(obs)} see: {names}" for names, obs in groups.items()])
        edge_sets = {v["self"]: frozenset((e["from"], e["to"]) for e in v["edges"]) for v in good}
        if len(set(edge_sets.values())) > 1:
            add("edges-disagree", "warn", sorted(edge_sets), "nodes hold different edge lists (still converging?)",
                [f"{o}: {len(s)} edges" for o, s in edge_sets.items()])
    sev_rank = {"error": 0, "warn": 1, "info": 2}
    out.sort(key=lambda f: (sev_rank[f["severity"]], f["id"]))
    return out


def summarize(acc: Access, views: T.Dict[str, T.Dict[str, T.Any]]) -> T.Dict[str, T.Any]:
    mesh = build_mesh(acc, views)
    found = findings(acc, views, mesh)
    for v in views.values():
        v.pop("_raw", None)
    return {
        "schema": SCHEMA, "net": acc.net, "time": int(time.time()), "access": acc.path,
        "first": acc.family.first if acc.family else None, "fast_rtt_ms": acc.fast_rtt_ms,
        "fast_rtt_pairs": acc.fast_rtt_pairs(),
        # which VPN pings this state's rtts come from: {observer: {"time": epoch, "to": [targets]}}
        "pinged": {v["self"]: {"time": v["ping"]["time"], "to": sorted(v["ping"]["results"]),
                               "error": v["ping"]["error"]}
                   for v in views.values() if v.get("ok") and v.get("ping")},
        "hosts": {lbl: dict({k: v.get(k, "") for k in ("ok", "error", "self", "hostname", "tinc", "time", "tincd_sha256")},
                            build=build_of(v.get("tincd_sha256", ""))) for lbl, v in views.items()},
        "kit": kit_commit(),
        "views": views, "mesh": mesh, "findings": found,
    }


# --------------------------------------------------------------------------
# One pass


def collect_once(acc: Access, tgt: Target, ping: bool = True) -> T.Tuple[T.Dict[str, T.Any], str]:
    cmd, env = ssh_argv(acc, tgt, 0, 1 if ping else 0)
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=60)
    except subprocess.TimeoutExpired:
        return failed_view(tgt.label, "ssh timed out after 60 s"), ""
    raw = proc.stdout.decode("utf-8", errors="replace")
    if proc.returncode != 0 and "### end" not in raw:
        err = (proc.stderr.decode("utf-8", errors="replace").strip().splitlines() or [f"exit {proc.returncode}"])[-1]
        return failed_view(tgt.label, f"ssh: {err}"), raw
    return parse_frame(tgt.label, raw), raw


def snapshot(acc: Access, ping: bool = True) -> T.Tuple[T.Dict[str, T.Any], str]:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    tfam.make_private(os.path.join(DIAG_ROOT, acc.net))
    outdir = os.path.join(DIAG_ROOT, acc.net, stamp)
    for n in range(2, 1000):  # two snapshots in one second: <stamp>-2, -3, … (never overwrite)
        try:
            os.mkdir(outdir)
            break
        except FileExistsError:
            outdir = os.path.join(DIAG_ROOT, acc.net, f"{stamp}-{n}")
    else:
        raise FileExistsError(f"no free snapshot directory for {stamp}")
    os.makedirs(os.path.join(outdir, "raw"))
    views: T.Dict[str, T.Dict[str, T.Any]] = {}
    lock = threading.Lock()

    def one(tgt: Target) -> None:
        view, raw = collect_once(acc, tgt, ping)
        with open(os.path.join(outdir, "raw", f"{tgt.label}.txt"), "w", encoding="utf-8") as file:
            file.write(raw)
        with lock:
            views[tgt.label] = view

    threads = [threading.Thread(target=one, args=(t,)) for t in acc.targets]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    state = summarize(acc, dict(sorted(views.items())))
    for name, data in (("snapshot.json", state), ("findings.json", state["findings"])):
        with open(os.path.join(outdir, name), "w", encoding="utf-8") as file:
            json.dump(data, file, indent=1, ensure_ascii=False)
    return state, outdir


# --------------------------------------------------------------------------
# Live: one long-running ssh per host, a frame every INTERVAL seconds


class Live:
    """Keeps one streaming ssh per host; calls on_change(state) whenever a frame arrives."""

    def __init__(self, acc: Access, interval: float, on_change: T.Callable[[T.Dict[str, T.Any]], None]):
        self.acc, self.interval, self.on_change = acc, interval, on_change
        self.views: T.Dict[str, T.Dict[str, T.Any]] = {
            t.label: failed_view(t.label, "connecting…") for t in acc.targets}
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.procs: T.List[subprocess.Popen] = []

    def start(self) -> None:
        for tgt in self.acc.targets:
            threading.Thread(target=self._run, args=(tgt,), daemon=True).start()

    def close(self) -> None:
        self.stop.set()
        for p in self.procs:
            p.terminate()

    def state(self) -> T.Dict[str, T.Any]:
        with self.lock:
            views = json.loads(json.dumps(self.views))
        return summarize(self.acc, dict(sorted(views.items())))

    def _set(self, label: str, view: T.Dict[str, T.Any]) -> None:
        with self.lock:
            old = self.views.get(label) or {}
            if view.get("ok") and view.get("ping") is None and old.get("ping"):
                view["ping"] = old["ping"]  # frames between two pings keep the last one (rtt_age_s says how old)
            self.views[label] = view
        self.on_change(self.state())

    def _run(self, tgt: Target) -> None:
        while not self.stop.is_set():
            cmd, env = ssh_argv(self.acc, tgt, self.interval, self.acc.ping_every)
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=env)
            self.procs.append(proc)
            buf: T.List[str] = []
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip("\n")
                buf.append(line)
                if line == "### end":
                    self._set(tgt.label, parse_frame(tgt.label, "\n".join(buf)))
                    buf = []
            proc.wait()
            if self.stop.is_set():
                return
            err = (proc.stderr.read().decode("utf-8", errors="replace").strip().splitlines()  # type: ignore[union-attr]
                   or [f"stream ended (exit {proc.returncode})"])[-1]
            self._set(tgt.label, failed_view(tgt.label, f"ssh: {err}"))
            self.stop.wait(5)  # retry


# --------------------------------------------------------------------------
# Text output


# --------------------------------------------------------------------------
# Build fingerprint: which dist (and mesh-tinc commit) a host's tincd came from, by its sha256.

_BUILDS: T.Dict[str, T.Optional[T.Dict[str, str]]] = {}


def build_of(sha: str) -> T.Optional[T.Dict[str, str]]:
    """Match a tincd sha256 against every dist's SHA256SUMS; None = not a build of ours (or not reported)."""
    if not sha:
        return None
    if sha not in _BUILDS:
        _BUILDS[sha] = None
        root = tfam.DIST_ROOT
        for version in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            if ".replaced-" in version:
                continue
            for plat in sorted(os.listdir(os.path.join(root, version))):
                d = os.path.join(root, version, plat)
                try:
                    with open(os.path.join(d, "SHA256SUMS"), encoding="utf-8") as f:
                        sums = dict(reversed(l.split(None, 1)) for l in f.read().split("\n") if l.strip())
                except OSError:
                    continue
                if sums.get("tincd", sums.get("tincd.exe", "")).strip() != sha:
                    continue
                info = {"dist": version, "platform": plat, "source_commit": "", "built": ""}
                try:
                    with open(os.path.join(d, "BUILDINFO"), encoding="utf-8") as f:
                        bi = dict(l.split("=", 1) for l in f.read().splitlines() if "=" in l)
                    info.update(source_commit=bi.get("sha", ""), built=bi.get("date", ""))
                except OSError:
                    pass
                _BUILDS[sha] = info
    return _BUILDS[sha]


def kit_commit() -> str:
    """mesh-controller's own fingerprint: short SHA, '+dirty' when the work tree has changes."""
    kit = os.path.dirname(HERE)
    if os.path.exists(os.path.join(kit, "__init__.py")):   # installed as a package: it has a version, no git
        with open(os.path.join(kit, "__init__.py"), encoding="utf-8") as file:
            return next((line.split('"')[1] for line in file if line.startswith("__version__")), "")
    try:
        sha = subprocess.run(["git", "-C", kit, "rev-parse", "--short", "HEAD"], capture_output=True,
                             encoding="utf-8", errors="replace", timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "-C", kit, "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, encoding="utf-8", errors="replace", timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return sha + ("+dirty" if dirty else "")


def buildinfo(state: T.Dict[str, T.Any]) -> T.Dict[str, T.Any]:
    """The fingerprint of what runs: the mesh-controller commit (key "kit", as in older snapshots), and per host its tincd and the dist it came from."""
    return {"schema": 1, "net": state["net"], "time": state["time"], "kit": state.get("kit", ""),
            "hosts": {lbl: {k: h.get(k) for k in ("self", "hostname", "tinc", "tincd_sha256", "build")}
                      for lbl, h in sorted(state["hosts"].items())}}


def buildinfo_text(bi: T.Dict[str, T.Any]) -> str:
    lines = [f"mesh-controller {bi['kit'] or '?'}   net {bi['net']}"]
    for lbl, h in bi["hosts"].items():
        b = h.get("build")
        where = (f"dist {b['dist']}/{b['platform']}  mesh-tinc {b['source_commit'][:8]}  built {b['built']}" if b
                 else "none of your dists" if h.get("tincd_sha256") else "not reported")
        lines.append(f"{lbl:<12} {h.get('tinc') or '-':<28} tincd {(h.get('tincd_sha256') or '-')[:12]}  {where}")
    return "\n".join(lines)


def text_report(state: T.Dict[str, T.Any]) -> str:
    lines = [f"tinc mesh '{state['net']}'  {dt.datetime.fromtimestamp(state['time']):%Y-%m-%d %H:%M:%S}"]
    m = state["mesh"]["matrix"]
    names = sorted(state["mesh"]["nodes"])
    fast = state.get("fast_rtt_ms")
    text = {obs: {n: intent.cell_text(m[obs].get(n, {"kind": "unknown"}), intent.fast_for(state, obs, n))
                  for n in names} for obs in m}
    w = max([len(n) for n in names] + [len(c) for row in text.values() for c in row.values()] + [8]) + 2
    lines.append("observer → " + "".join(n.ljust(w) for n in names))
    for obs in sorted(m):
        lines.append(f"{obs:<10} " + "".join(text[obs][n].ljust(w) for n in names))
    lines.append(f"(data path, rtt ms; p = from the VPN ping, * = above fast_rtt_ms {fast:g}"
                 f"{intent.pair_budgets_text(state)})" if fast else "(data path, rtt ms; p = from the VPN ping)")
    pinged = state.get("pinged") or {}
    if pinged:
        sent = [f"{o} → {', '.join(x['to'])}" for o, x in sorted(pinged.items()) if x["to"]]
        errs = [f"{o}: {x['error']}" for o, x in sorted(pinged.items()) if x.get("error")]
        lines.append("ping sent: " + ("; ".join(sent) if sent else "none needed (every pair has a tinc rtt)")
                     + (f" ({'; '.join(errs)})" if errs else ""))
    else:
        lines.append("ping: none (--no-ping, or no ping in this frame)")
    for lbl, h in state["hosts"].items():
        if not h["ok"]:
            lines.append(f"✗ {lbl}: {h['error']}")
    for f in state["findings"]:
        mark = {"error": "✗", "warn": "!", "info": "·"}[f["severity"]]
        lines.append(f"{mark} [{f['id']}] {f['message']}")
    if not state["findings"]:
        lines.append("✓ no findings")
    return "\n".join(lines)


def exit_code(state: T.Dict[str, T.Any]) -> int:
    if not any(h["ok"] for h in state["hosts"].values()):
        return 2
    return 1 if any(f["severity"] in ("error", "warn") for f in state["findings"]) else 0


def main(argv: T.Optional[T.List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("snapshot", "watch", "history", "diff", "buildinfo"))
    ap.add_argument("access")
    ap.add_argument("points", nargs="*", metavar="A B", help="diff: two snapshots (dir or snapshot.json) or times")
    ap.add_argument("--json", action="store_true", help="print JSON instead of text")
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--no-ping", action="store_true", help="snapshot: no VPN ping (pairs without a tinc rtt get none)")
    ap.add_argument("--ping-every", type=int, default=30, help="watch: VPN ping at most every N s (0 = never)")
    ap.add_argument("--since", default="1d", help="history: from (default 1d ago)")
    ap.add_argument("--until", default="now", help="history: to (default now)")
    args = ap.parse_args(argv)
    acc, errors = load_access(args.access)
    for e in errors:
        print(f"✗ {e}", file=sys.stderr)
    if errors:
        return 2
    acc.ping_every = max(0, args.ping_every)
    if args.action == "history":
        return cmd_history(acc, args.since, args.until, args.json)
    if args.action == "diff":
        if len(args.points) != 2:
            print("✗ diff takes two points: A B (snapshot dir/file or time)", file=sys.stderr)
            return 2
        return cmd_diff(acc, args.points[0], args.points[1], args.json)
    if args.points:
        print(f"✗ {args.action} takes no extra arguments", file=sys.stderr)
        return 2
    if args.action == "buildinfo":
        state, outdir = snapshot(acc)
        bi = buildinfo(state)
        print(json.dumps(bi, indent=1, ensure_ascii=False) if args.json else buildinfo_text(bi))
        return 0 if all(h.get("build") for h in bi["hosts"].values()) else 1
    if args.action == "snapshot":
        state, outdir = snapshot(acc, ping=not args.no_ping)
        print(json.dumps(state, indent=1, ensure_ascii=False) if args.json else text_report(state))
        print(f"(snapshot: {outdir})", file=sys.stderr)
        return exit_code(state)
    last = [""]

    def show(state: T.Dict[str, T.Any]) -> None:
        report = text_report(state)
        body = report.split("\n", 1)[1]
        if body != last[0]:
            last[0] = body
            print("\033[2J\033[H" + report, flush=True)

    rec = history.Recorder(DIAG_ROOT, acc.net, "watch")

    def on_change(state: T.Dict[str, T.Any]) -> None:
        rec.observe(state)
        show(state)

    live = Live(acc, args.interval, on_change)
    live.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        live.close()
    finally:
        rec.close()
    return 0


# --------------------------------------------------------------------------
# history / diff


def cmd_history(acc: Access, since: str, until: str, as_json: bool) -> int:
    try:
        t0, t1 = history.parse_when(since), history.parse_when(until)
    except ValueError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    evs = history.read(DIAG_ROOT, acc.net, t0, t1)
    if as_json:
        print(json.dumps({"schema": history.HISTORY_SCHEMA, "net": acc.net, "since": t0, "until": t1, "events": evs},
                         indent=1, ensure_ascii=False))
        return 0
    long_range = t1 - t0 > 86400 or dt.date.fromtimestamp(t0) != dt.date.fromtimestamp(min(t1, time.time()))
    for ev in evs:
        print(history.event_text(ev, with_date=long_range))
    if not evs:
        print(f"(no history for '{acc.net}' between {dt.datetime.fromtimestamp(t0):%Y-%m-%d %H:%M:%S} and "
              f"{dt.datetime.fromtimestamp(t1):%Y-%m-%d %H:%M:%S}; recorded by web.py, tui.py and watch)")
    return 0


def resolve_point(acc: Access, spec: str) -> T.Tuple[history.Digest, str]:
    """A diff point: a snapshot dir or snapshot.json, else a time rebuilt from history."""
    path = os.path.expanduser(spec)
    if os.path.isdir(path):
        path = os.path.join(path, "snapshot.json")
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as file:
            state = json.load(file)
        return history.digest(state), f"snapshot {path} ({dt.datetime.fromtimestamp(state['time']):%Y-%m-%d %H:%M:%S})"
    t = history.parse_when(spec)
    d = history.state_at(DIAG_ROOT, acc.net, t)
    if d is None:
        raise ValueError(f"no history for '{acc.net}' at or before {dt.datetime.fromtimestamp(t):%Y-%m-%d %H:%M:%S}")
    return d, f"history at {dt.datetime.fromtimestamp(t):%Y-%m-%d %H:%M:%S}"


def cmd_diff(acc: Access, a: str, b: str, as_json: bool) -> int:
    try:
        (da, wa), (db, wb) = resolve_point(acc, a), resolve_point(acc, b)
    except (ValueError, OSError, KeyError) as e:
        print(f"✗ {e}", file=sys.stderr)
        return 2
    evs = history.compare(da, db)
    if as_json:
        print(json.dumps({"schema": history.HISTORY_SCHEMA, "a": wa, "b": wb, "changes": evs}, indent=1, ensure_ascii=False))
    else:
        print(f"A: {wa}\nB: {wb}")
        for ev in evs:
            print(history.event_text({**ev, "t": 0}).split("  ", 1)[1])
        if not evs:
            print("✓ no difference (hosts, link kinds, findings)")
    return 1 if evs else 0


if __name__ == "__main__":
    sys.exit(main())
