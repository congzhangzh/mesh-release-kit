"""tdiag P1: intent vs fact per pair (D1 to D6 below are its parts). Standard library only; pure functions over parsed views.

Per observer → target cell:
    meta    "direct" | "via <nexthop>"                       the meta (TCP) route
    data    "UDP" | "UDP·pin" | "UDP via R" | "TCP" | "TCP via R" | "idle"
    relay   R, or the target itself
    rtt_ms  tinc's rtt of the path in use (rtt_src "udp", or "tcp": a PING on the meta connection), else the VPN ping's avg (rtt_src "ping", ping_loss, rtt_age_s)
    intent  "UDP·pin" | "TCP" | "UDP" (from the family file), only = a `udp_pin … --only` pair

The data rule is tincd's own (send_sptps_data, net_packet.c):
    relay = via   when via != me and via's UDP works (minmtu > 0), else the nexthop
    TCP   when TCPOnly is set on me or the relay, or the relay's UDP doesn't work; else UDP to the relay
`minmtu > 0` is tincd's test; udp_confirmed is checked too: tincd clears both together (net_packet.c:131-135).
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
import typing as T

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "family"))
import tfam  # noqa: E402

TCPONLY = 0x2
KNOB_NAMES = {v.lower(): v for v in tfam.KNOB_OPTION.values()}  # udppull → UDPPull …
FALSE = ("no", "false", "off", "0")


# --------------------------------------------------------------------------
# Remote sections: ### ping and ### knobs (parse)


def parse_ping(lines: T.List[str]) -> T.Dict[str, T.Any]:
    """`### ping`: time=<epoch>, [error=…], then `<node> <addr> <ping summary>` per target pinged."""
    out: T.Dict[str, T.Any] = {"time": 0, "error": "", "results": {}}
    for line in lines:
        if line.startswith("time="):
            out["time"] = int(line[5:] or 0)
            continue
        if line.startswith("error="):
            out["error"] = line[6:]
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        name, addr, rest = parts[0], parts[1], parts[2] if len(parts) > 2 else ""
        sent = re.search(r"(\d+) packets transmitted", rest)
        recv = re.search(r"(\d+) (?:packets )?received", rest)
        avg = re.search(r"min/avg/max(?:/mdev)? = [\d.]+/([\d.]+)/", rest)
        n_sent, n_recv = (int(sent.group(1)) if sent else 0), (int(recv.group(1)) if recv else 0)
        out["results"][name] = {
            "addr": None if addr == "-" else addr, "sent": n_sent, "recv": n_recv,
            "loss": round(100.0 * (n_sent - n_recv) / n_sent, 1) if n_sent else None,
            "avg_ms": float(avg.group(1)) if avg and n_recv else None,
            "note": rest.strip() if not sent else "",
        }
    return out


def parse_knobs(lines: T.List[str]) -> T.Dict[str, T.Any]:
    """`### knobs`: `host <peer> Address`, `host <peer> <Knob> <value>`, `conf ConnectTo <peer>`, or `nodir`."""
    out: T.Dict[str, T.Any] = {"readable": True, "hosts": {}, "connect_to": []}
    for line in lines:
        parts = line.split()
        if parts == ["nodir"]:
            out["readable"] = False
        elif len(parts) >= 3 and parts[0] == "host":
            h = out["hosts"].setdefault(parts[1], {"address": False, "off": []})
            if parts[2].lower() == "address":
                h["address"] = True
            elif parts[2].lower() in KNOB_NAMES and len(parts) >= 4 and parts[3].lower() in FALSE:
                h["off"].append(KNOB_NAMES[parts[2].lower()])
        elif len(parts) >= 3 and parts[0] == "conf" and parts[1].lower() == "connectto":
            out["connect_to"].append(parts[2])
    return out


# --------------------------------------------------------------------------
# The path of one cell (D1) and its rtt (D2)


def _udp_works(nd: T.Optional[T.Dict[str, T.Any]]) -> bool:
    return bool(nd) and nd["minmtu"] > 0 and "udp_confirmed" in nd["flags"]  # type: ignore[index]


def data_path(view: T.Dict[str, T.Any], target: str) -> T.Dict[str, T.Any]:
    """meta, data and relay of observer → target; {} for self, unknown and unreachable targets."""
    me, nodes = view["self"], view["nodes"]
    nd = nodes.get(target)
    if nd is None or target == me or "reachable" not in nd["flags"]:
        return {}
    nexthop, via = nd["nexthop"], nd["via"]
    meta = "direct" if nexthop == target else f"via {nexthop}"
    relay = via if via not in (me, "-") and _udp_works(nodes.get(via)) else nexthop
    rnd = nodes.get(relay)
    my_opts = int(nodes[me]["options"], 16) if me in nodes else 0
    tcponly = bool((my_opts | (int(rnd["options"], 16) if rnd else 0)) & TCPONLY)
    tcp = tcponly or not _udp_works(rnd)
    if "validkey" not in nd["flags"] and not (tcponly and nexthop == target):
        data = "idle"  # no SPTPS session yet: tincd starts one on the first packet
    elif relay == target:
        data = "TCP" if tcp else ("UDP·pin" if "udp_pinned" in nd["flags"] else "UDP")
    else:
        data = f"{'TCP' if tcp else 'UDP'} via {relay}"
    return {"meta": meta, "data": data, "relay": relay}


def rtt_of(view: T.Dict[str, T.Any], target: str, fast_rtt_ms: T.Optional[float] = None) -> T.Dict[str, T.Any]:
    """rtt_ms + rtt_src: tinc's rtt of the path in use, else the last VPN ping of this view (its age in rtt_age_s).

    tinc's rtt is one probe sample (net_packet.c:183-187: the time since our last probe, at the next probe reply);
    right after a session starts it can be far off (410.9 ms against a ping's 0.6 ms, lab run 20261202-195221). So a
    tinc rtt above fast_rtt_ms is checked: the remote side pings such a node too, and a ping with replies wins
    (tinc's value stays in rtt_tinc)."""
    nd = view["nodes"].get(target) or {}
    tinc = nd.get("rtt_ms")
    ping = view.get("ping") or {}
    res = (ping.get("results") or {}).get(target)
    suspect = tinc is not None and fast_rtt_ms is not None and tinc > fast_rtt_ms
    if tinc is not None and not (suspect and res and res["avg_ms"] is not None):
        # unchecked: a high tinc sample no ping looked at (--no-ping, or between two pings of a live view)
        # "path … using …" is not printed for a TCPOnly node; without a confirmed UDP address it cannot be UDP's rtt
        using = str(nd.get("using") or ("udp" if "udp_confirmed" in nd["flags"] else "tcp"))
        src = "tcp" if using.startswith(("tcp", "proxy")) else "udp"
        return {"rtt_ms": tinc, "rtt_src": src, **({"rtt_unchecked": True} if suspect and not res else {})}
    if not res:
        return {"rtt_ms": None, "rtt_src": None}
    out: T.Dict[str, T.Any] = {"rtt_ms": res["avg_ms"], "rtt_src": "ping", "ping_loss": res["loss"],
                               "rtt_age_s": max(0, int(view.get("time") or 0) - int(ping.get("time") or 0))}
    if tinc is not None:
        out["rtt_tinc"] = tinc
    return out


# --------------------------------------------------------------------------
# Intent (D3)


def only_pin(fam: tfam.Family, a: str, b: str) -> T.Optional[tfam.Pin]:
    """The `--only` pin in effect between a and b, either direction."""
    for src, dst in ((a, b), (b, a)):
        pin = fam.pin_for(src, dst)
        if pin is not None and pin.only:
            return pin
    return None


def intent_of(fam: tfam.Family, a: str, b: str) -> T.Optional[T.Dict[str, T.Any]]:
    """What the family wants for a → b's data; None when a or b is not in the family."""
    try:
        ha, hb = fam.host(a), fam.host(b)
    except KeyError:
        return None
    pin = fam.pin_for(a, b)
    only = only_pin(fam, a, b)
    if pin is not None:
        want = "UDP·pin"
    elif not ha.udp or not hb.udp:
        want = "TCP"
    elif fam.knob_off(a, b, "udp", "pull") and fam.knob_off(a, b, "udp", "passive"):
        want = "TCP"  # a never gets b's UDP address (tfam warns about it)
    else:
        want = "UDP"
    out: T.Dict[str, T.Any] = {"intent": want}
    if only is not None:
        out["only"] = f"{tfam.PIN_WORD} line {only.line} --only"
    return out


# --------------------------------------------------------------------------
# Cell text (text report, TUI)


def cell_text(info: T.Dict[str, T.Any], fast_rtt_ms: T.Optional[float] = None) -> str:
    kind = info.get("kind", "unknown")
    if kind == "self":
        return "·"
    if kind == "unreachable":
        return "DOWN"
    if kind == "unknown" or "data" not in info:
        return "?" if kind == "unknown" else kind
    text = info["data"]
    if info.get("pin") and not info.get("pin_up"):
        text += " pin✗"
    rtt = info.get("rtt_ms")
    if rtt is not None:
        text += f" {rtt:.1f}" + ("p" if info.get("rtt_src") == "ping" else "")
        if fast_rtt_ms is not None and rtt > fast_rtt_ms:
            text += "*"
    return text


def fast_for(state: T.Dict[str, T.Any], a: str, b: str) -> T.Optional[float]:
    """The rtt budget of a → b in a state (or a history digest): its `fast_rtt_pairs` entry (schema 4: a family
    `fast_rtt_ms <a> <b> <ms>` line, either order), else the global `fast_rtt_ms` (None when the state has none)."""
    for p in state.get("fast_rtt_pairs") or []:
        if {p.get("a"), p.get("b")} == {a, b}:
            return p.get("ms")
    return state.get("fast_rtt_ms")


def pair_budgets_text(state: T.Dict[str, T.Any]) -> str:
    """'; pairs: host↔mid 250' for a legend, '' when the state has no pair budgets."""
    pairs = state.get("fast_rtt_pairs") or []
    return ("; pairs: " + ", ".join(f"{p['a']}↔{p['b']} {p['ms']:g}" for p in pairs)) if pairs else ""


def is_slow(info: T.Dict[str, T.Any], fast_rtt_ms: float) -> bool:
    """rtt above the threshold (checked or not: slow-path's severity says which)."""
    return info.get("rtt_ms") is not None and info["rtt_ms"] > fast_rtt_ms


# --------------------------------------------------------------------------
# Findings (D4, D5)


def _norm(host: str) -> str:
    h = host.strip("[]")
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        return h.lower()


NOT_AN_ADDRESS = ("unknown", "unspec", "myself", "-", "")


def own_addresses(fam: tfam.Family, good: T.List[T.Dict[str, T.Any]], name: str) -> T.Set[str]:
    """Where `name` itself lives: its family Address hosts, the `at` of edges to it, the `local` of edges from it."""
    out: T.Set[str] = set()
    try:
        out |= {_norm(a) for a, _ in fam.host(name).addresses}
    except KeyError:
        pass
    for v in good:
        for e in v["edges"]:
            if e["to"] == name and e["host"].lower() not in NOT_AN_ADDRESS:
                out.add(_norm(e["host"]))
            if e["from"] == name and e["local_host"].lower() not in NOT_AN_ADDRESS:
                out.add(_norm(e["local_host"]))
    return out


Add = T.Callable[[str, str, T.List[str], str, T.List[str]], None]


def only_findings(fam: tfam.Family, good: T.List[T.Dict[str, T.Any]], add: Add) -> None:
    """`only-broken` (error), one per `--only` pair: F1 a direct meta link, F2 the far end holds a direct address."""
    for pin in fam.pins:
        if not pin.only or pin.src == "*" or fam.pin_for(pin.src, pin.dst) is not pin:
            continue
        a, c = pin.src, pin.dst
        facts, evidence = [], []
        seen_by = sorted({v["self"] for v in good for e in v["edges"] if {e["from"], e["to"]} == {a, c}}
                         | {v["self"] for v in good for cn in v["connections"]
                            if (v["self"], cn["name"]) in ((a, c), (c, a))})
        if seen_by:
            facts.append(f"a direct meta link {a}↔{c} (seen by {', '.join(seen_by)})")
            for v in good:
                for e in v["edges"]:
                    if {e["from"], e["to"]} == {a, c}:
                        evidence.append(f"{v['self']}: edge {e['from']} to {e['to']} at {e['host']} port {e['port']}")
        mine = own_addresses(fam, good, a)
        pin_host = _norm(pin.host)
        for v in good:
            if v["self"] != c:
                continue
            nd = v["nodes"].get(a)
            if not nd or "reachable" not in nd["flags"] or nd["address"].lower() in NOT_AN_ADDRESS:
                continue  # unreachable: its own finding (and a stale address says nothing)
            at = _norm(nd["address"])
            if at in mine and at != pin_host:
                facts.append(f"{c} holds {a}'s own address {nd['address']} (not the pin host {pin.host})")
                evidence.append(f"{c}: {a} at {nd['address']} port {nd['port']}")
        if facts:
            add("only-broken", "error", sorted((a, c)),
                f"{a}–{c} ({tfam.PIN_WORD} line {pin.line} --only: only through {fam.first}): " + "; ".join(facts),
                evidence)


def knob_findings(fam: tfam.Family, good: T.List[T.Dict[str, T.Any]], add: Add) -> None:
    """F5: `knob-missing` (the family's `= no` is not on the host) and `knob-extra` (a `= no` the family doesn't want)."""
    implied = fam.implied_knobs()
    names = [h.name for h in fam.hosts]
    for v in good:
        kn = v.get("knobs")
        viewer = v["self"]
        if not kn or not kn.get("readable") or viewer not in names:
            continue
        for peer in names:
            if peer == viewer:
                continue
            have = (kn["hosts"].get(peer) or {"address": False, "off": []})
            missing, extra, origins = [], [], []
            for transport, source in tfam.KNOB_ORDER:
                knob = fam.knob_for(viewer, peer, transport, source, implied)
                want_off = knob is not None and knob.state == "off"
                if (transport, source) == ("tcp", "config"):
                    still = (["Address"] if have["address"] else []) + \
                            (["ConnectTo"] if peer in kn["connect_to"] else [])
                    if want_off and still:
                        missing.append(f"tcp config off ({' and '.join(still)} still there)")
                        origins.append(knob.origin())  # type: ignore[union-attr]
                    continue
                opt = tfam.KNOB_OPTION[transport, source]
                on_host = opt in have["off"]
                if want_off and not on_host:
                    missing.append(f"{opt} = no")
                    origins.append(knob.origin())  # type: ignore[union-attr]
                elif on_host and not want_off:
                    extra.append(f"{opt} = no")
            ev = [f"{viewer}: hosts/{peer} has " + (", ".join(f"{o} = no" for o in have["off"]) or "no knob")
                  + (", an Address" if have["address"] else "")]
            if missing:
                add("knob-missing", "warn", [viewer, peer],
                    f"{viewer}: hosts/{peer} lacks {', '.join(missing)} (family: {', '.join(sorted(set(origins)))}); "
                    f"not deployed, or a hand edit", ev)
            if extra:
                add("knob-extra", "warn", [viewer, peer],
                    f"{viewer}: hosts/{peer} has {', '.join(extra)}, which the family doesn't say (hand edit? "
                    f"deploy rewrites it)", ev)


_KNOWS_KNOBS: T.Dict[str, T.Optional[bool]] = {}


def knows_knobs(build: T.Optional[T.Dict[str, str]], sha: str) -> T.Optional[bool]:
    """Does this dist's tincd know the knobs (tfam.KNOB_MARK in its bytes)? None = not one of our dists / unreadable."""
    if not build or not sha:
        return None
    if sha not in _KNOWS_KNOBS:
        _KNOWS_KNOBS[sha] = None
        d = os.path.join(tfam.DIST_ROOT, build["dist"], build["platform"])
        for name in ("tincd", "tincd.exe"):
            try:
                with open(os.path.join(d, name), "rb") as f:
                    _KNOWS_KNOBS[sha] = tfam.KNOB_MARK in f.read()
                break
            except OSError:
                continue
    return _KNOWS_KNOBS[sha]


def dist_findings(fam: tfam.Family, good: T.List[T.Dict[str, T.Any]],
                  build_of: T.Callable[[str], T.Optional[T.Dict[str, str]]], add: Add) -> None:
    """F6: `knob-ignored` (error): the host's tincd predates the knobs the family gives it (V12, seen from the monitor)."""
    for v in good:
        sha = v.get("tincd_sha256") or ""
        build = build_of(sha)
        knows = knows_knobs(build, sha)
        if knows is None or v["self"] not in [h.name for h in fam.hosts]:
            continue
        problem = tfam.knob_dist_problem(fam, v["self"], tfam.KNOB_MARK if knows else b"", build["dist"])  # type: ignore[index]
        if problem:
            add("knob-ignored", "error", [v["self"]], f"{v['self']}: {problem}",
                [f"tincd sha256 {sha[:12]} = dist {build['dist']}/{build['platform']}"])  # type: ignore[index]
