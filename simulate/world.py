"""The show: five computers and three home routers, each a network of its own inside one container.

    server   198.51.100.2 on the internet, the only one that can be reached from everywhere
    desk     at home, 192.168.50.10          nas    at home, 192.168.50.11
    laptop   in a cafe, 10.20.0.10          office behind a firewall that lets no UDP out, 172.16.5.10

In the mesh they are 10.9.0.1 to 10.9.0.5. Everybody knows only the server; the direct ways they find themselves."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import typing as T

COMPUTERS = ["server", "desk", "nas", "laptop", "office"]
MESH = {name: f"10.9.0.{i}" for i, name in enumerate(COMPUTERS, 1)}
ETC = "/etc/mesh"
UDP_CONFIRMED = 0x80  # tinc's status bits
REACHABLE = 0x10


def sh(cmd: str, check: bool = True, stdin: T.Optional[str] = None) -> str:
    r = subprocess.run(["sh", "-c", cmd], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise SystemExit(f"This step failed: {cmd}\n{r.stdout}")
    return r.stdout


def at(place: str) -> T.List[str]:
    """Run what follows in the network of this computer. (Not "ip netns exec": it mounts /sys, which podman does not allow.)"""
    return ["nsenter", f"--net=/run/netns/{place}"]


def on(place: str, cmd: str, check: bool = True, stdin: T.Optional[str] = None) -> str:
    return sh(f"{' '.join(at(place))} sh -c '{cmd}'", check, stdin)


def cable(a: str, dev_a: str, addr_a: str, b: str, dev_b: str, addr_b: str, ms: int = 0) -> None:
    sh(f"ip link add {dev_a} netns {a} type veth peer name {dev_b} netns {b}")
    for place, dev, addr in ((a, dev_a, addr_a), (b, dev_b, addr_b)):
        if addr:
            on(place, f"ip addr add {addr} dev {dev}")
        on(place, f"ip link set {dev} up")
        if ms:
            on(place, f"tc qdisc add dev {dev} root netem delay {ms}ms")


def router(name: str, outside: str, internet: str, inside: str, more_rules: str = "") -> None:
    """A home router as most are: its computers get out under its one address, nobody gets in uninvited."""
    cable(name, "out", f"{outside}/30", "internet", f"to-{name}", f"{internet}/30", ms=5)
    on(name, f"ip route add default via {internet}; ip link add lan type bridge; ip addr add {inside}/24 dev lan; ip link set lan up")
    on(
        name,
        "nft -f -",
        stdin=f"""
        table ip router {{
          chain out {{ type nat hook postrouting priority 100; oifname "out" masquerade; }}
          chain through {{ type filter hook forward priority 0; {more_rules} iifname "out" ct state established,related accept; iifname "out" drop; }}
          chain own {{ type filter hook input priority 0; iifname "out" ct state established,related accept; iifname "out" drop; }}
          chain extra {{ type filter hook forward priority -1; }}
        }}""",
    )


def at_home_of(name: str, dev: str, where: str, addr: str, gateway: str) -> None:
    cable(name, dev, "", where, f"{name}-{dev}", "")
    on(where, f"ip link set {name}-{dev} master lan")
    if addr:
        on(name, f"ip addr add {addr}/24 dev {dev}; ip route add default via {gateway}")


def build() -> None:
    for place in ["internet", "home", "cafe", "firewall", *COMPUTERS]:
        sh(f"ip netns add {place}")
        on(place, f"ip link set lo up; echo {int(place not in COMPUTERS)} > /proc/sys/net/ipv4/ip_forward")
    cable("server", "eth0", "198.51.100.2/24", "internet", "to-server", "198.51.100.1/24", ms=5)
    on("server", "ip route add default via 198.51.100.1")
    router("home", "203.0.113.2", "203.0.113.1", "192.168.50.1")
    router("cafe", "203.0.113.6", "203.0.113.5", "10.20.0.1")
    router("firewall", "203.0.113.10", "203.0.113.9", "172.16.5.1", more_rules="meta l4proto udp drop;")
    at_home_of("desk", "eth0", "home", "192.168.50.10", "192.168.50.1")
    at_home_of("nas", "eth0", "home", "192.168.50.11", "192.168.50.1")
    at_home_of("laptop", "eth0", "cafe", "10.20.0.10", "10.20.0.1")
    at_home_of("laptop", "wifi", "home", "", "")
    at_home_of("office", "eth0", "firewall", "172.16.5.10", "172.16.5.1")


def start() -> None:
    for name in COMPUTERS:
        sh(f"mkdir -p {ETC}; tinc -c {ETC}/{name} init {name}")
        with open(f"{ETC}/{name}/hosts/{name}", encoding="utf-8") as f:
            key = [line for line in f if line.startswith("Ed25519PublicKey")]
        with open(f"{ETC}/{name}/hosts/{name}", "w", encoding="utf-8") as f:
            f.writelines(["Port = 655\n", f"Subnet = {MESH[name]}/32\n", *(["Address = 198.51.100.2\n"] if name == "server" else []), *key])
        with open(f"{ETC}/{name}/tinc.conf", "w", encoding="utf-8") as f:
            f.write(
                f"Name = {name}\nInterface = mesh\nDeviceType = tun\nAutoConnect = no\n"
                + ("" if name == "server" else "ConnectTo = server\n")
            )
        with open(f"{ETC}/{name}/tinc-up", "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nip link set mesh up\nip addr add {MESH[name]}/24 dev mesh\n")
        os.chmod(f"{ETC}/{name}/tinc-up", 0o755)
    for a in COMPUTERS:  # everybody gets everybody's public key
        for b in COMPUTERS:
            if a != b:
                sh(f"cp {ETC}/{a}/hosts/{a} {ETC}/{b}/hosts/{a}")
    for name in COMPUTERS:
        on(name, f"tincd -c {ETC}/{name} --pidfile=/run/{name}.pid --logfile=/var/log/{name}.log")


def links(name: str) -> T.Dict[str, str]:
    """How this computer's data reaches each other one, in tinc's own words made short."""
    out = {}
    for line in sh(f"tinc -c {ETC}/{name} --pidfile=/run/{name}.pid dump nodes").splitlines():
        m = re.match(r"(\S+) id .* status ([0-9a-f]+) nexthop (\S+) via (\S+) ", line)
        if m and m[1] != name:
            bits = int(m[2], 16)
            out[m[1]] = (
                "away"
                if not bits & REACHABLE
                else "direct, UDP" if bits & UDP_CONFIRMED else "direct, TCP" if m[3] == m[1] else f"over {m[3]}"
            )
    return out


def pings(names: T.Iterable[str] = COMPUTERS) -> T.Dict[T.Tuple[str, str], T.Optional[float]]:
    """One ping from each of them to each other one, all at the same time: ms, or None."""
    run = {
        (a, b): subprocess.Popen(
            [*at(a), "ping", "-n", "-c", "1", "-W", "1", MESH[b]], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8"
        )
        for a in names
        for b in COMPUTERS
        if a != b
    }
    found = {pair: re.search(r"time=([\d.]+)", p.communicate()[0]) for pair, p in run.items()}
    return {pair: float(m[1]) if m else None for pair, m in found.items()}


def table(title: str) -> None:
    ms = pings()
    print(f"\n{title}\n  {'from / to':10}" + "".join(f"{b:22}" for b in COMPUTERS))
    for a in COMPUTERS:
        how = links(a)
        cells = [
            "-" if a == b else f"{how.get(b, 'away')}" + (f", {ms[a, b]:.0f} ms" if ms[a, b] is not None else ", silent") for b in COMPUTERS
        ]
        print(f"  {a:10}" + "".join(f"{c:22}" for c in cells))
    print(flush=True)


def until(what: T.Callable[[], bool], limit: float) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.5)
    return False


class Watch:
    """Ten pings a second from one computer to another while something goes wrong."""

    def __init__(self, a: str, b: str):
        self.a, self.path = a, "/tmp/watch"
        self.out = open(self.path, "w", encoding="utf-8")
        self.p = subprocess.Popen([*at(a), "ping", "-D", "-n", "-i", "0.1", MESH[b]], stdout=self.out, stderr=subprocess.DEVNULL)
        time.sleep(2)

    def answers(self) -> T.List[float]:
        with open(self.path, encoding="utf-8") as f:
            return [float(x) for x in re.findall(r"^\[([\d.]+)\] \d+ bytes from", f.read(), re.M)]

    def silence(self, since: float, limit: float = 60) -> T.Optional[float]:
        """The longest time without an answer; None when it never came back for good (3 s of answers)."""

        def back() -> bool:
            return time.time() - since > 8 and len([x for x in self.answers() if x > time.time() - 3]) >= 25

        ok = until(back, limit)
        end = time.time()
        self.p.terminate()
        self.p.wait()
        self.out.close()
        times = [since] + [x for x in self.answers() if x > since] + [end]
        return max(b - a for a, b in zip(times, times[1:])) if ok else None


def main() -> int:
    good = True
    print(
        "\nFive computers: server (internet), desk and nas (home), laptop (cafe), office (a firewall that lets no UDP out).\n"
        "Each knows the address of the server only.\n\n"
        "Scene 1 shows that they find each other, and the shortest way that each network allows.",
        flush=True,
    )
    build()
    t0 = time.monotonic()
    start()
    if not until(lambda: all(x is not None for x in pings().values()), 40):
        table("Not everybody answers after 40 s:")
        return 1
    print(f"Everybody reaches everybody {time.monotonic() - t0:.0f} s after the start. They now look for direct ways ...", flush=True)
    until(
        lambda: all(x is not None for x in pings().values())
        and links("laptop").get("desk") == links("desk").get("laptop") == "direct, UDP",
        20,
    )
    table('The mesh ("over server": no direct way, so the server passes the data on, still encrypted from end to end):')

    print("Scene 2 shows that a computer can change its network: the laptop leaves the cafe and comes home ...", flush=True)
    w = Watch("laptop", "server")
    t = time.time()
    on(
        "laptop",
        "ip addr del 10.20.0.10/24 dev eth0; ip link set eth0 down; ip addr add 192.168.50.20/24 dev wifi; ip route add default via 192.168.50.1",
    )
    quiet = w.silence(t)
    good &= quiet is not None
    print(
        "   It did not come back within 60 s."
        if quiet is None
        else f"   Healed: the laptop heard nothing from the server for {quiet:.1f} s."
    )
    until(
        lambda: all(x is not None for x in pings(["laptop"]).values())
        and {links("laptop").get(b) for b in ("desk", "nas")} == {"direct, UDP"},
        20,
    )
    table("The mesh now, with the laptop at home (it reaches desk and nas without the internet):")

    print(
        "Scene 3 shows that a strict network does not stop it: the router at home lets no more UDP out, as many hotels do ...", flush=True
    )
    w = Watch("laptop", "server")
    t = time.time()
    on("home", "nft add rule ip router extra oifname out meta l4proto udp drop")
    quiet = w.silence(t)
    good &= quiet is not None
    print(
        "   It did not come back within 60 s."
        if quiet is None
        else f"   Healed: the laptop heard nothing from the server for {quiet:.1f} s, then its data went over TCP."
    )
    until(lambda: all(x is not None for x in pings().values()), 40)
    table("The mesh now, without UDP between home and the internet:")
    print("All of it healed by itself." if good else "Not all of it healed.", flush=True)
    return 0 if good else 1


if __name__ == "__main__":
    code = main()
    if os.environ.get("SHOW_SHELL") == "1":
        with open("/usr/local/bin/on", "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\n# on <computer> <command>\nn=$1; shift; exec nsenter --net="/run/netns/$n" "$@"\n')
        os.chmod("/usr/local/bin/on", 0o755)
        with open("/etc/hosts", "a", encoding="utf-8") as f:
            f.writelines(f"{ip} {name}\n" for name, ip in MESH.items())
        print("\nYour turn: on laptop ping desk | on laptop ip addr | cat /var/log/laptop.log | exit (removes everything)", flush=True)
        subprocess.run(["sh"])
    sys.exit(code)
