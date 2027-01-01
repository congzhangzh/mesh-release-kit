"""Networks: the tinc networks on this machine, their real state, and one Connect / Disconnect switch
(Disconnect stays off after a reboot; one network at a time).

State comes from the OS service plus tinc's control socket. "Disconnected" means the service is DISABLED, read
exactly as the kit's deploy reads it (N7, shared with the kit): Linux ``systemctl is-enabled tfam-<net>`` =
disabled; macOS ``launchctl print-disabled system`` lists local.tfam.<net> as disabled (or true); Windows
StartType = Disabled. A switch from A to B writes its intent first, so a crash in the middle is never silent.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import getpass
import ipaddress
import json
import os
import platform
import re
import time
import typing as T

from . import core, tools

UP_WAIT = 60        # B must be up within this many seconds, or A comes back
BACK_WAIT = 30      # A must be back within this many seconds after a rollback
SESSION_PORTS = (22, 3389, 5900)   # ssh, RDP, VNC: a session that would be cut


# ---------------------------------------------------------------------------------------------
# The service, per OS


@dataclasses.dataclass
class Service:
    system: str
    net: str

    def _cmd(self, verb: str) -> T.List[T.List[str]]:
        tool = os.environ.get("MESH_NODE_SERVICE")   # tests and labs: one program, "<verb> <net>"
        if tool:
            return [[tool, verb, self.net]]
        n = self.net
        if self.system == "Windows":
            ps = {"is-active": f"(Get-Service -Name 'tinc.{n}').Status",
                  "is-enabled": f"(Get-Service -Name 'tinc.{n}').StartType",
                  "connect": f"Set-Service -Name 'tinc.{n}' -StartupType Automatic; Start-Service -Name 'tinc.{n}'",
                  "disconnect": f"Stop-Service -Name 'tinc.{n}' -Force; Set-Service -Name 'tinc.{n}' -StartupType Disabled"}
            return [["powershell", "-NoProfile", "-NonInteractive", "-Command", ps[verb]]]
        if self.system == "Darwin":
            label = f"system/local.tfam.{n}"
            plist = f"/Library/LaunchDaemons/local.tfam.{n}.plist"
            return {"is-active": [["launchctl", "print", label]],
                    "is-enabled": [["launchctl", "print-disabled", "system"]],
                    "connect": [["launchctl", "enable", label], ["launchctl", "bootstrap", "system", plist]],
                    "disconnect": [["launchctl", "bootout", label], ["launchctl", "disable", label]]}[verb]
        unit = f"tfam-{n}"
        return {"is-active": [["systemctl", "is-active", unit]], "is-enabled": [["systemctl", "is-enabled", unit]],
                "connect": [["systemctl", "enable", "--now", unit]],
                "disconnect": [["systemctl", "disable", "--now", unit]]}[verb]

    def _read(self, verb: str) -> str:
        rc, out = core._run(self._cmd(verb)[0], timeout=20)
        return out.strip()

    def active(self) -> str:
        """"active", "inactive" or "failed"."""
        out = self._read("is-active")
        if os.environ.get("MESH_NODE_SERVICE") or self.system == "Linux":
            word = out.splitlines()[-1].strip() if out else ""
            return word if word in ("active", "failed") else ("active" if word in ("activating", "reloading")
                                                              else "inactive")
        if self.system == "Darwin":
            m = re.search(r"^\s*state = (\S+)", out, re.M)
            return "active" if m and m.group(1) == "running" else "inactive"
        return "active" if out.lower() in ("running", "startpending") else "inactive"

    def enabled(self) -> bool:
        out = self._read("is-enabled")
        if os.environ.get("MESH_NODE_SERVICE") or self.system == "Linux":
            return (out.splitlines()[-1].strip() if out else "") in ("enabled", "enabled-runtime", "static", "alias")
        if self.system == "Darwin":
            # print-disabled lists only overrides: not listed = enabled, but only if the daemon exists at all
            # (its plist, as the kit's darwin.sh checks); a network with no daemon is not "on after a reboot"
            if not os.path.isfile(core._root() + f"/Library/LaunchDaemons/local.tfam.{self.net}.plist"):
                return False
            m = re.search(rf'"local\.tfam\.{re.escape(self.net)}"\s*=>\s*(\S+)', out)
            return not (m and m.group(1) in ("disabled", "true"))
        return out.strip().lower() not in ("disabled", "")

    def run(self, verb: str) -> T.Tuple[bool, str]:
        out_all = []
        for cmd in self._cmd(verb):
            rc, out = core._run(cmd, timeout=60)
            out_all.append(out.strip())
            # launchctl bootout of a service that is not loaded, or enable of an enabled one: not an error here
            if rc != 0 and not (self.system == "Darwin" and verb in ("disconnect", "connect")
                                and cmd[1] in ("bootout", "enable")):
                return False, f"{' '.join(cmd)} failed: {out.strip()[:300]}"
        return True, "\n".join(o for o in out_all if o)


# ---------------------------------------------------------------------------------------------
# State


STATE_WORDS = {
    "connected": "● connected",
    "disconnected": "○ disconnected",
    "failed": "⚠ failed",
    "no-permission": "● on, no permission to look inside",
    "no-permission-off": "no permission to look (and its service is not running)",
    "on-not-enabled": "⚠ on, but off after a reboot (Connect or Disconnect fixes it)",
    "off-but-enabled": "⚠ off, but on after a reboot (Connect or Disconnect fixes it)",
}


@dataclasses.dataclass
class NetState:
    net: str
    state: str           # a key of STATE_WORDS
    active: str
    enabled: bool
    answers: bool        # tinc's control socket answers
    peers: int           # reachable peers
    reason: str = ""     # why failed, in tinc's own words when it has some

    @property
    def words(self) -> str:
        return STATE_WORDS[self.state]

    @property
    def on(self) -> bool:
        return self.active == "active"


def _reachable(m: core.Machine) -> T.Tuple[bool, int, bool]:
    """(tinc answers, reachable peers, this user has no right to ask)."""
    rc, out = core._run(m.tinc + ["dump", "reachable", "nodes"], timeout=10)
    if rc != 0:
        return False, 0, core.denied(m, out)
    me = core.setting(core.read_lines(os.path.join(m.conf, "tinc.conf")), "Name")
    return True, sum(1 for l in out.splitlines() if l.split() and l.split()[0] != me), False


def peers_expected(m: core.Machine) -> bool:
    """A network with no ConnectTo and no peer Address only waits for others: no peer is expected."""
    if core.setting(core.read_lines(os.path.join(m.conf, "tinc.conf")), "ConnectTo"):
        return True
    me = core.setting(core.read_lines(os.path.join(m.conf, "tinc.conf")), "Name")
    hosts = os.path.join(m.conf, "hosts")
    return any(core.setting(core.read_lines(os.path.join(hosts, h)), "Address") for h in core._listdir(hosts) if h != me)


# mesh-node's own probes: each `tinc dump` on Windows leaves "Metadata socket read error for <control> … (10054)"
NOISE = re.compile(r"socket read error for <control>|Error while (reading|writing) .*<control>", re.I)


def last_errors(m: core.Machine, n: int = 3) -> str:
    """tinc's own last error lines for this network, for "why it failed"."""
    for path in tools.log_paths(m):
        try:
            text = tools._tail(path)
        except OSError:
            continue
        starts = [i for i, l in enumerate(text) if "starting, debug level" in l]
        text = text[starts[-1]:] if starts else text   # only the last start's words, not an older stop
        lines = [l for l in text if re.search(r"error|fail|cannot|could not", l, re.I) and not NOISE.search(l)]
        if lines:   # the first ones: the cause comes before what follows from it
            return " | ".join(l.strip() for l in lines[:n])
    if m.system == "Linux" and not os.environ.get("MESH_NODE_SERVICE"):
        rc, out = core._run(["journalctl", "-u", f"tfam-{m.net}", "-n", "30", "--no-pager", "-o", "cat"], timeout=10)
        lines = [l for l in out.splitlines() if re.search(r"error|fail|cannot|could not", l, re.I)]
        if lines:
            return " | ".join(lines[-n:])
    return ""


def state(net: str, system: T.Optional[str] = None) -> NetState:
    m = core.machine(net, system)
    svc = Service(m.system, net)
    active, enabled = svc.active(), svc.enabled()
    answers, peers, denied = _reachable(m) if active == "active" else (False, 0, False)
    if denied:
        st = "no-permission"
    elif active == "failed" or (active == "active" and not answers):
        st = "failed"
    elif active == "active":
        st = "connected" if enabled else "on-not-enabled"
    else:
        st = "off-but-enabled" if enabled else "disconnected"
    reason = last_errors(m) if st == "failed" else (core.rights_hint(m, "nets") if denied else "")
    return NetState(net, st, active, enabled, answers, peers, reason)


def is_up(net: str, system: T.Optional[str] = None) -> bool:
    """Up = the service is active, tinc answers, and a peer is reachable (or none is expected)."""
    s = state(net, system)
    if not (s.on and s.answers):
        return False
    return s.peers > 0 or not peers_expected(core.machine(net, system))


def _closed_state(net: str, system: str) -> NetState:
    """A network whose config folder is closed to this user: the OS service still says whether it is on."""
    svc = Service(system, net)
    active, enabled = svc.active(), svc.enabled()
    return NetState(net, "no-permission" if active == "active" else "no-permission-off", active, enabled, False, 0,
                    core.rights_hint(core.Machine(system, "", "", [], []), "nets"))


def all_states(system: T.Optional[str] = None) -> T.List[NetState]:
    system = system or platform.system()
    return sorted([state(n, system) for n in core.find_nets(system)]
                  + [_closed_state(n, system) for n in core.closed_nets(system)], key=lambda s: s.net)


def running_words(m: core.Machine, s: core.Status) -> str:
    """Is tinc running, for status and the window. Without the right to ask tinc, the OS service says it."""
    if s.running or not s.denied:
        return "running" if s.running else "NOT running"
    if Service(m.system, m.net).active() == "active":
        return "running, but no permission to look inside"
    return "no permission to look (and its service is not running)"


def two_on_line(states: T.List[NetState]) -> str:
    on = [s.net for s in states if s.on]
    if len(on) > 1:
        return f"{len(on)} networks are on ({', '.join(on)}); mesh-node keeps one at a time from the next Connect"
    return ""


# ---------------------------------------------------------------------------------------------
# The branch you sit on


def own_addresses(m: core.Machine) -> T.Set[str]:
    """This machine's addresses on the network: the Subnet lines of hosts/<me> (what tfam writes, the VPN /32 and
    /128) plus the live addresses of the network's interface where the OS tells them."""
    me = core.setting(core.read_lines(os.path.join(m.conf, "tinc.conf")), "Name") or ""
    out = set()
    for line in core.read_lines(os.path.join(m.conf, "hosts", me)):
        v = core.setting([line], "Subnet")
        if v:
            try:
                out.add(str(ipaddress.ip_interface(v.split("#")[0].strip()).ip))
            except ValueError:
                pass
    iface = core.setting(core.read_lines(os.path.join(m.conf, "tinc.conf")), "Interface")
    if iface and m.system == "Linux" and not os.environ.get("MESH_NODE_SERVICE"):
        rc, text = core._run(["ip", "-o", "addr", "show", "dev", iface], timeout=5)
        out |= {a.split("/")[0] for a in re.findall(r"inet6? (\S+)", text)} if rc == 0 else set()
    return out


def _established() -> T.List[T.Tuple[str, int, str]]:
    """Established inbound TCP connections: (local address, local port, remote address)."""
    if os.environ.get("MESH_NODE_SESSIONS") is not None:   # tests: "local:port>remote;..."
        rows = []
        for item in filter(None, os.environ["MESH_NODE_SESSIONS"].split(";")):
            local, remote = item.split(">")
            addr, port = local.rsplit(":", 1)
            rows.append((addr.strip("[]"), int(port), remote))
        return rows
    system = platform.system()
    rows = []
    if system == "Windows":
        rc, out = core._run(["powershell", "-NoProfile", "-Command",
                             "Get-NetTCPConnection -State Established | ForEach-Object "
                             "{ $_.LocalAddress + ' ' + $_.LocalPort + ' ' + $_.RemoteAddress }"], timeout=20)
        for l in out.splitlines():
            w = l.split()
            if len(w) == 3 and w[1].isdigit():
                rows.append((w[0], int(w[1]), w[2]))
    elif system == "Darwin":
        rc, out = core._run(["netstat", "-an", "-p", "tcp"], timeout=20)
        for l in out.splitlines():
            w = l.split()
            if len(w) >= 6 and w[-1] == "ESTABLISHED":
                la, lp = w[3].rsplit(".", 1)
                rows.append((la, int(lp), w[4].rsplit(".", 1)[0]))
    else:
        rc, out = core._run(["ss", "-Htn", "state", "established"], timeout=20)
        for l in out.splitlines():
            w = l.split()
            if len(w) >= 4:
                la, lp = w[2].rsplit(":", 1)
                rows.append((la.strip("[]").split("%")[0], int(lp), w[3].rsplit(":", 1)[0].strip("[]")))
    return rows


def sessions_over(net: str, system: T.Optional[str] = None) -> T.List[str]:
    """Sessions that come over ``net`` and would be cut: this process's own ssh session (SSH_CONNECTION's server
    address is one of the network's), and any inbound ssh / RDP / VNC connection to one of its addresses."""
    m = core.machine(net, system)
    mine = own_addresses(m)
    if not mine:
        return []
    out = []
    sc = os.environ.get("SSH_CONNECTION", "").split()
    if len(sc) == 4 and sc[2].split("%")[0] in mine:
        out.append(f"this ssh session from {sc[0]} comes over {net} (to {sc[2]})")
    for local, port, remote in _established():
        if port in SESSION_PORTS and local in mine:
            line = f"a {dict(zip(SESSION_PORTS, ('ssh', 'RDP', 'VNC')))[port]} session from {remote} comes over {net}"
            if not any(remote in o for o in out):
                out.append(line)
    return out


# ---------------------------------------------------------------------------------------------
# Switching, with its intent file and history


def _state_dir(system: T.Optional[str] = None) -> str:
    return os.path.join(core._conf_base(system or platform.system()), core.STATE_FOLDER)


def _intent_path(system: T.Optional[str] = None) -> str:
    return os.path.join(_state_dir(system), "switch.json")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _who() -> str:
    try:
        user = getpass.getuser()
    except Exception:   # noqa: BLE001 - no user name in some service contexts
        user = "?"
    if os.environ.get("SUDO_USER") and user == "root":   # the person, not root (seen on a Mac)
        user = f"{os.environ['SUDO_USER']} (sudo)"
    sc = os.environ.get("SSH_CONNECTION", "").split()
    return f"{user} (ssh from {sc[0]})" if sc else user


def log(command: str, frm: str, to: str, result: str, reason: str = "",
        system: T.Optional[str] = None) -> None:
    rec = {"when": _now(), "who": _who(), "command": command, "from": frm, "to": to, "result": result,
           "reason": reason}
    os.makedirs(_state_dir(system), exist_ok=True)
    with open(os.path.join(_state_dir(system), "networks.log"), "a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(rec) + "\n")


def history(system: T.Optional[str] = None) -> T.List[T.Dict[str, str]]:
    out = []
    for line in core.read_lines(os.path.join(_state_dir(system), "networks.log")):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def unfinished(system: T.Optional[str] = None) -> T.Optional[T.Dict[str, T.Any]]:
    try:
        return json.loads(core.read_text(_intent_path(system)))
    except (OSError, ValueError):
        return None


def _write_intent(rec: T.Optional[T.Dict[str, T.Any]], system: T.Optional[str] = None) -> None:
    if rec is None:
        try:
            os.remove(_intent_path(system))
        except FileNotFoundError:
            pass
        return
    core._write_atomic(_intent_path(system), json.dumps(rec) + "\n")


def _wait(pred: T.Callable[[], bool], secs: float, step: float = 2.0) -> bool:
    step = min(step, max(secs / 4, 0.1))
    deadline = time.monotonic() + secs
    while True:
        if pred():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)


Progress = T.Callable[[str], None]


def disconnect(net: str, force: bool = False, system: T.Optional[str] = None,
               say: Progress = lambda s: None) -> T.Tuple[bool, str]:
    """Stop and disable ``net``: it stays off after a reboot."""
    cut = sessions_over(net, system)
    if cut and not force:
        raise core.MeshNodeError("; ".join(cut) + ": disconnecting would cut it. Nothing changed "
                                   "(--force, from a session that does not come over it, asks twice)")
    m = core.machine(net, system)
    say(f"disconnecting {net} …")
    ok, out = Service(m.system, net).run("disconnect")
    log("disconnect" + (" --force" if force else ""), net, "-", "ok" if ok else "failed", "" if ok else out, system)
    return ok, f"{net} disconnected (stopped, off after a reboot)" if ok else out


def connect(net: str, force: bool = False, system: T.Optional[str] = None, say: Progress = lambda s: None,
            up_wait: int = UP_WAIT, back_wait: int = BACK_WAIT) -> T.Tuple[bool, str]:
    """Connect ``net``, one network at a time: any other network that is on is disconnected first, and comes
    back if ``net`` is not up within ``up_wait`` seconds (never left with nothing)."""
    system = system or platform.system()
    core.require_open(system)   # or the session guard below would not know what it cuts
    if net not in core.find_nets(system):
        raise core.MeshNodeError(f"no tinc network {net!r} on this machine")
    others = [s for s in all_states(system) if s.net != net and (s.on or s.enabled)]
    cut = [line for s in others for line in sessions_over(s.net, system)]
    if cut and not force:
        raise core.MeshNodeError("; ".join(cut) + f": connecting {net} would disconnect it and cut the session. "
                                   "Nothing changed (--force asks twice)")
    frm = ",".join(s.net for s in others) or "-"
    intent = {"when": _now(), "from": [dataclasses.asdict(s) for s in others], "to": net, "step": "start"}
    _write_intent(intent, system)
    for s in others:
        say(f"disconnecting {s.net} …")
        ok, out = Service(core.machine(s.net, system).system, s.net).run("disconnect")
        if not ok:
            log("connect", frm, net, "failed", f"could not disconnect {s.net}: {out}", system)
            _write_intent(None, system)
            return False, f"could not disconnect {s.net}, nothing else changed: {out}"
    intent["step"] = "others off"
    _write_intent(intent, system)
    say(f"connecting {net} …")
    ok, out = Service(core.machine(net, system).system, net).run("connect")
    if ok and _wait(lambda: is_up(net, system), up_wait):
        log("connect" + (" --force" if force else ""), frm, net, "ok", "", system)
        _write_intent(None, system)
        return True, f"{net} connected" + (f"; {frm} disconnected" if others else "")
    # tinc's own words first; the service tool's error (e.g. Start-Service's) only when tinc said nothing
    reason = last_errors(core.machine(net, system)) or (out if not ok else f"{net} not up within {up_wait} s")
    if not others:
        # nothing to go back to: B stays on, enabled, retrying
        log("connect", frm, net, "failed", reason, system)
        _write_intent(None, system)
        return False, f"{net} did not come up in {up_wait} s, left on and retrying: {reason}"
    say(f"{net} did not come up; bringing back {frm} …")
    Service(core.machine(net, system).system, net).run("disconnect")
    back = [s.net for s in others if s.on]   # the ones that were on come back; one only enabled stays off
    for b in back:
        Service(core.machine(b, system).system, b).run("connect")
    returned = _wait(lambda: all(is_up(b, system) for b in back), back_wait)
    log("connect", frm, net, "failed, rolled back" if returned else "failed, rollback NOT up",
        reason + ("" if returned else f"; {frm} not back within {back_wait} s"), system)
    _write_intent(None, system)
    return False, (f"{net} did not come up ({reason}); {frm} is back" if returned
                   else f"{net} did not come up ({reason}); {frm} NOT back within {back_wait} s, check it")


def resolve_unfinished(action: str, system: T.Optional[str] = None) -> str:
    """After a crash mid-switch: ``finish`` (connect the target again) or ``rollback`` (connect the ones that were
    on before). Nothing happens without one of the two words."""
    rec = unfinished(system)
    if not rec:
        return "no unfinished switch"
    if action == "finish":
        ok, msg = connect(rec["to"], force=True, system=system)
    elif action == "rollback":
        Service(core.machine(rec["to"], system).system, rec["to"]).run("disconnect")
        for s in rec["from"]:
            Service(core.machine(s["net"], system).system, s["net"]).run("connect")
        log("rollback (unfinished switch)", rec["to"], ",".join(s["net"] for s in rec["from"]), "ok", "", system)
        ok, msg = True, "rolled back"
    else:
        raise core.MeshNodeError("finish or rollback")
    _write_intent(None, system)
    return msg
