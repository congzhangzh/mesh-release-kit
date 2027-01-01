# mesh-controller: the manual

For you, and for an AI agent that works with you. Every command runs on the **control point**
(the machine where mesh-controller is installed). Nothing here needs root locally.

The whole loop:

```
 write the family file ─► check ─► plan ─► (your go) ─► deploy ─► status ─► diagnose (snapshot / TUI / web)
        ▲                                                                        │
        └────────────── fix the file, or debug one host (§6) ◄───────────────────┘
```

## 1. Words you need

| Word | Meaning |
|---|---|
| **family** | all nodes deployed from one family file (`<name>.family`, anywhere you like) |
| **net** | tinc's network name; config in `/etc/tinc/<net>` on each host, interface `tf-<net>` |
| **first** | the center: every node dials it first; must have an `address` |
| **control point** | this machine: holds the family file and ssh access; never needs the VPN |
| **dist** | a versioned build: `<data>/dist/<version>/<os>-<arch>/{tincd,tinc,SOURCE_COMMIT,SHA256SUMS,BUILDINFO}` |
| **data folder**, `<data>` | `$XDG_DATA_HOME/mesh-controller`, by default `~/.local/share/mesh-controller`, for you alone (0700). `TFAM_DIST`, `TFAM_STATE` and `TDIAG_ROOT` move `dist`, `family` and `diag`; the folder they name must exist. `check` and `plan` print it |
| **link kind** | how node A reaches node B: `direct-udp` (best), `direct-tcp` (UDP blocked or off), `direct-pending` (UDP not confirmed yet), `forwarded` (through another node), `udp-relayed`, `unreachable` |
| **tfam**, **tdiag** | the two halves of mesh-controller, as its messages call them: tfam deploys, tdiag only looks |
| **finding** | a cross-check result with an id, a severity (`info`, `warn`, `error`), hosts and evidence |

## 2. Get the engine (a dist)

A dist is mesh-tinc, built for the systems of your machines. For Linux on x86_64 it is a package:

```bash
uv tool install mesh-tinc     # or: pipx install mesh-tinc
mesh-tinc unpack              # puts it into <data>/dist, starts nothing
```

For another processor, or to build it yourself, you need Docker, a clone of mesh-tinc and one of mesh-release-kit:

```bash
mesh-controller/tools/build-dist.sh ../mesh-tinc                      # what is checked out there, for x86_64
mesh-controller/tools/build-dist.sh ../mesh-tinc <version> --arch aarch64
```

Both give two programs that need no library of the machine they run on, in `<data>/dist` (or `TFAM_DIST`). What is there
already is never overwritten. The last line names the folder; its name is what `dist =` in the family file takes. Pin a dist
there for anything that matters. For macOS and Windows there is no script yet: build mesh-tinc there and fill the folder by hand.

## 3. Write the family file

```
net        = fam                 # tinc net name
first      = center              # the center; needs an address
ipv4       = 10.213.0.0/16       # VPN ranges: chosen to avoid Docker, LAN, k8s, Tailscale, ZeroTier
ipv6       = fd00:db8:1::/64
port       = 655
cipher     = aes-256-gcm         # preferred; every node accepts both suites (CipherSuites = all)
dist       = latest              # or a dist folder name: pin it for real families
ssh_config = ~/.ssh/config       # optional
fast_rtt_ms = 10                 # tdiag only: a pair with rtt above it is on a slow path (default 10)

# name    id  ssh             address           udp
center    1   root@center     203.0.113.10      on
laptop    2   admin@laptop    -                 auto
office    3   admin@office    -                 auto
```

| Column | Time | Rule |
|---|---|---|
| `name` | both | letters, digits, `_`; never rename a live node (it becomes a new node) |
| `id` | runtime | the host's VPN address = `ipv4`[id], `ipv6`[id]; never reuse an id |
| `ssh` | config | `user@host[:port]` or an ssh_config alias; root, or a user with passwordless `sudo -n` |
| `address` | runtime | what the **others** dial: `-` (dials out only) or `host[:port],...` |
| `udp` | runtime | `auto` and `on`: UDP where it gets through; `off` (`TCPOnly = yes`): never |

Rules of thumb:
- Give **at least two** nodes an address: with one center, dial-out-only nodes lose each other
  while it is down. Every node dials every node that has an address.
- GCM changes the wire protocol (SPTPS version 1): **nodes with the original tinc 1.1 can't join**. Deploy the
  whole family with mesh-tinc.

**UDP pins (they need mesh-tinc on `<from>`; the original tinc ignores them).** A pair line after the hosts says "on `<from>`,
send `<to>`'s UDP to this address", e.g. through a router B that forwards a port to `<to>`:

```
# udp_pin  from|*  to    address[:port]
udp_pin    lab2    lab4  10.214.98.3         # host only (the default): the port follows what tinc learns
udp_pin    lab2    lab4  10.214.98.3:655     # host and port fixed (B forwards one known port)
udp_pin    *       lab4  198.51.100.7        # every other member that sends UDP; a pair line wins
```

- tfam writes `UDPAddress = <host> [<port>]` into `hosts/<to>` on `<from>` only. `<to>` changes nothing (it is
  passive), so its tinc need not know pins.
- **Strict:** when the pin stops answering, `<from>` sends `<to>`'s traffic over TCP on the meta connection,
  never to `<to>`'s other UDP addresses. tincd never moves a pinned host (the host-only form lets the port follow).
- One pin per pair. `check` refuses unknown names, `from = to`, a bad host or port, a second pin for a pair, an
  end that sends no UDP (`udp off`), and a pin on another member's own address
  (with a port: the same host and port; host only: the same host when `<to>` uses that member's port), because
  `<from>` would then take `<to>`'s packets for that member's. It warns for a host-only pin on a member's address
  with a different port, and tincd logs a warning when two nodes end up at the same address:port. When B is a
  family member, forward a different port on B (e.g. B:6655 → C:655).
- ⚠️ **After (re-)adding the forward on B, flush B's UDP flows to the pin:** `conntrack -D -p udp --orig-dst <B-ip>`.
  A probe sent while the forward was missing leaves an un-NATed conntrack entry, NAT rules only see a flow's
  first packet, and tinc's fixed 655↔655 probes keep that entry alive forever, so UDP would stay on TCP.

**Address knobs (they need mesh-tinc on `<on>`).** A peer's address has three
sources: **config** (the family file), **pull** (what other nodes say about the peer) and **passive** (the
peer's own traffic: its UDP packets, or for TCP its incoming meta connection). An `addr` line switches one of
them off on one node, for one peer; a pin can imply some. "den reaches host only through mid" (mid = the
center, which forwards `:55334` to host) is one line:

```
# addr  on    peer|*  tcp|udp|all  config|pull|passive  on|off
addr    host  den     udp          pull                 off
# udp_pin  from  to    address[:port]       [--both-ways (default) | --one-way] [--only]
udp_pin    den   host  198.51.100.7:55334   --only
```

(the `addr` line here says again what `--only` implies: allowed, the same knob said the same way.)

- tfam writes `UDPPull`, `UDPPassive`, `TCPPull` or `TCPPassive = no` into `hosts/<peer>` **on `<on>` only**.
  `tcp config off` drops every `Address` line there **and** `ConnectTo = <peer>` from `<on>`'s `tinc.conf`
  (both: a `ConnectTo` without an `Address` retries forever). `udp config` is a pin: write a `udp_pin` line.
- `all` = the udp and the tcp knob. `*` = every member but `<on>` and the center `first`, which is never a
  tcp knob's peer (the meta graph keeps its path through it; udp knobs about it are fine). A pair line wins over `*`; an `on` line only undoes
  a `*` line (on is the default).
- `udp_pin` flags: `--both-ways` (the default) adds `addr <to> <from> udp pull off`, so `<to>` stops probing
  `<from>`'s real address; `--one-way` is the pin alone. `--only` adds `addr <from> <to> tcp config off`, `addr <from> <to> tcp pull off`,
  `addr <to> <from> tcp pull off` and `addr <to> <from> tcp passive off`: no direct meta link either way, so
  while the forward is down their traffic goes over TCP through the center. Strict: if the center is down
  too, they can't reach each other. Not with `first` as `<from>` or `<to>`, nor with `*`.
- A tincd that does not know the knobs (the original tinc) reads `UDPPull = no` and the others
  **without a word** and does nothing. So `plan` warns (`!`) and `deploy` stops (`✗`) when a host's knobs
  need another dist than the family's `dist`. `tcp config off` works with any tincd (it only leaves lines out).
- An `addr` line saying the opposite of a knob a pin implies is refused.
- `check` also refuses unknown words or names, `on = peer`, two lines for one knob, `tcp passive off` on the
  center for `*` (everyone dials it), udp pull **and** passive off for a peer with no pin (no UDP address
  ever) or with a host-only pin (nothing sets the port), and udp pull off on **both** ends of a pair with no
  pin either way (neither sends the first UDP packet: TCP for good).

**A pair's own rtt budget (tdiag only).** `fast_rtt_ms = 10` is the budget for every pair; a pair line after
the hosts (no `=`, four columns) gives one pair its own, both directions, order does not matter, for a pair that
is far by distance (two continents apart is ~165 ms and would always be `slow-path`). tfam renders nothing from it; `check`
refuses an unknown host, a self pair, a budget that is not a number above 0, and a second line for the same pair;
`check` and `plan` show each one on a ◆ line. tdiag judges that pair (cell `*`, `slow-path`, which nodes the
remote side pings, history `rtt` events) against it, and the finding names the budget it used.

```
fast_rtt_ms  host  mid  250
```

## 4. Plan and execute (deploy)

Two stages, always in this order:

1. **Check and dry run** (changes nothing): `check` parses the file, `check --probe` also reaches every host over ssh; `plan`
   probes each host and lists what would change there (binary, key, config files, service).
2. **Apply**: `deploy` copies the binaries, makes the key on the host, writes the config, prepares the service
   and starts it, only where something differs. Then `status` checks it runs and pings across the VPN, and the
   diagnostics take over (§5). `plan`/`deploy`/`status` print the next command to run.
   A lost ssh session does not stop a deploy half way on Linux, except where systemd-logind ends every program of a session
   (`KillUserProcesses=yes`): run the deploy again there.

```bash
mesh-controller check  fam.family --probe     # parse + reach every host (read-only)
mesh-controller plan   fam.family             # what deploy WOULD change, per host (read-only)
mesh-controller deploy fam.family             # apply the plan (needs your go on real hosts)
mesh-controller deploy fam.family --host laptop        # one host only
mesh-controller deploy fam.family --restart            # restart tincd even with no change
mesh-controller status fam.family             # running? VPN pings to every other node
mesh-controller window fam.family                # the same four buttons in a Tk window
```

What `deploy` does on each host, and only where something differs:
1. installs `tincd` + `tinc` to `/opt/tinc-fam/sbin/` when the checksum differs;
2. makes the node's Ed25519 key **on the host** if none exists (never replaced; the public half is
   cached in `<data>/family/<net>/keys/`);
3. writes `/etc/tinc/<net>/{tinc.conf,tinc-up,tinc-down,hosts/*}` whose content differs, removes
   `hosts/*` files it wrote before that the family no longer has;
4. installs the systemd unit `tfam-<net>` (or runs a plain daemon, pid `/run/tfam-<net>.pid`, where there is
   no systemd) and restarts it only if something changed or it is down.

A pin is shown on its own line in `check` and `plan` (`[lab2] ◆ UDP to lab4 pinned at 10.214.98.3:655 (…)`),
never hidden in a host-file diff; it changes only `hosts/<to>` on `<from>`, so `deploy` restarts only that node.
So is every knob in effect, one line each, with the line it comes from:

```
[den] ◆ UDP to host pinned at 198.51.100.7:55334 (host and port fixed; from udp_pin line 22)
[den] ◆ host: tcp config off (no Address, no ConnectTo; from udp_pin line 22 --only)
[den] ◆ host: tcp pull off (TCPPull = no; from udp_pin line 22 --only)
[host] ◆ den: udp pull off (UDPPull = no; addr line 20)
[host] ◆ den: tcp pull off (TCPPull = no; from udp_pin line 22 --only)
[host] ◆ den: tcp passive off (TCPPassive = no; from udp_pin line 22 --only)
```

A knob changes only `<on>`'s files; removing its line gives the option back (and `Address`/`ConnectTo`, for
`tcp config off`) on that node only. The comment tfam writes above each option quotes the family line, not its
number, so moving lines around changes no file.

A second `deploy` right after the first prints `✓ config up to date` for every host. That is the test of
idempotency: if it doesn't, something on the host drifts (§6).

Logs of every run: `<data>/family/<net>/<action>-<time>.log`.

**Remove a node:** delete its line, then a full `deploy` (no `--host`): every remaining host drops
`hosts/<name>` and restarts. The removed host keeps running; stop it there by hand
(`systemctl disable --now tfam-<net>`). tinc 1.1 has no revocation list: a `hosts/<name>` left on any
node lets the key back in.

**macOS / Windows (EXPERIMENTAL):** `deploy` refuses them unless you add `--experimental`
(the console never adds it). macOS: utun, launchd daemon `local.tfam.<net>`, needs root via `sudo -n`.
Windows: an existing **TAP-Windows** adapter named `tf-<net>` (tinc 1.1 has no Wintun), tincd's own service
`tinc.<net>`, config in `C:\ProgramData\tinc-fam\<net>`; deploy stops if the adapter is missing; how to install TAP-Windows (and undo it): [WINDOWS.md](WINDOWS.md). `plan` on
such a family is read-only and lists what deploy would do on each. `TFAM_SANDBOX=<dir>` runs the whole
deploy path inside that folder on a Mac/Windows host with services untouched (for tests).

## 5. Diagnose

All diagnostics are **read-only**: they run `tinc dump …` over ssh, read the knob lines in `hosts/*`, and send a
3-packet VPN ping to nodes that have no tinc rtt (`--no-ping` turns it off; live views ping every `--ping-every` 30 s).

```bash
mesh-controller snapshot fam.family            # one pass: text report + findings
mesh-controller snapshot fam.family --json     # the same as JSON (schema 4), for scripts/AI
mesh-controller watch    fam.family            # live text, every 2 s
mesh-controller tui  fam.family                      # live tables: ←/→ (h/l) observer, q quit
mesh-controller tui  fam.family --once [--observer lab2]   # one screen as plain text
mesh-controller web  fam.family --port 8790          # live page: http://127.0.0.1:8790/
                                                            #  ?view=<node> one observer, ?once no live stream
```

- Exit codes (snapshot): `0` healthy, `1` warn/error findings, `2` no host could be read.

Build fingerprint (what really runs where):

```bash
mesh-controller buildinfo fam.family [--json]   # rc 0: every host runs one of your dists; 1: some unknown
curl -s http://127.0.0.1:8790/buildinfo                     # the same from the live web view
```

Each host reports the sha256 of its installed `tincd`; tdiag matches it against every dist's `SHA256SUMS` and
names the dist, platform, mesh-tinc's commit (`BUILDINFO sha=`) and build time; mesh-controller's own commit is shown too
(`+dirty` when its tree has changes). `tincd --version` alone can't tell mesh-tinc from the original 1.1pre18.
The TUI's MACHINES table has the same `build` column (`<sha8>?` = none of your dists).

History: changes only (link kinds, findings, hosts up/down), recorded by whichever of web / TUI / watch
runs first (one writer, the others take over when it stops), in `<data>/diag/<net>/history/<YYYYMMDD>.jsonl`:

```bash
mesh-controller history fam.family --since 2h        # also 10m, 1d, 07:00, 2026-11-28T07:00, epoch; --until, --json
mesh-controller diff fam.family 07:00 now             # what changed since 07:00 (rc 0 same, 1 differ)
mesh-controller diff fam.family <snapshot dir> <state.json>   # any two snapshots / fault-test states
```

The web page has a "History" section (`/api/history?since=1d`); the TUI shows the last 8 under FINDINGS,
and `H` toggles a full-screen history.
- The TUI NODES table has a `suite` column; the web details show "cipher suite (data / meta)" (`?` / "not reported" with an
  older tincd).
- Every snapshot is kept: `<data>/diag/<net>/<time>/{raw/,snapshot.json,findings.json}`.
  Compare two by eye or with `diff <(jq .mesh.matrix a/snapshot.json) <(jq .mesh.matrix b/snapshot.json)`.
- Instead of a family file you can give a three-column **access file** (`user host [key]`, plus optional
  `net =` and `ssh_config =` lines). It's useful when the family file is elsewhere or you only have logins.
- Web: the **cloud** view draws every node and every link as all nodes see it (a link drawn half-and-half
  means the two ends disagree); the **observer** view draws what one node sees, with arrows for forwarded
  paths. Never expose the port beyond 127.0.0.1; use `ssh -L 8790:127.0.0.1:8790 <control point>`.

Reading the findings:

| Finding | Severity | Usually means |
|---|---|---|
| `suite-mismatch` | warn / info | a node's data (warn) or meta (info) session uses another suite than the family's `cipher` |
| `collect-failed` | error | ssh to that host failed (down, key, `sudo -n` refused) or tincd isn't running |
| `missing-node` | error | a node doesn't know another at all: its host file or key is missing, or it never connected |
| `unreachable` | error | known but no path: the peer is down, or the only path (center) is down |
| `views-disagree` | error | nodes disagree on who is reachable; often converging, else a split mesh |
| `udp-unconfirmed` | warn | TCP works, UDP doesn't get through (firewall, NAT, `udp off` on one end) |
| `asymmetric` | warn | A→B and B→A use different kinds: one side's UDP is blocked |
| `edges-disagree` | warn | edge lists differ: normal for seconds after a change |
| `not-direct` | info | the path is forwarded: normal between two dial-out-only nodes; give one an address to make it direct |
| `udp-pin-missing` | warn | the family pins `<from>`→`<to>`, but `<from>`'s tincd has no pin (an older tincd that ignores `UDPAddress`, or not deployed) |
| `udp-pin-down` | warn | pinned, and there is traffic, but UDP to the pin isn't confirmed: it runs over TCP (B's forward down, or a stale conntrack entry on B: §3) |
| `udp-pin-mismatch` | error | pinned at another address than the family says (a hand edit on the host), or pinned with no pin in the family |
| `slow-path` | warn | the pair's rtt is above its budget: a `fast_rtt_ms <a> <b> <ms>` pair line, else `fast_rtt_ms` (family setting, default 10): the path works but is slow |
| `off-fast-path` | warn | the family wants UDP for the pair (both ends send UDP, no pin), but its data rides TCP (replaces `udp-unconfirmed` / `not-direct` for that pair) |
| `only-broken` | error | a `udp_pin … --only` pair has a direct meta link (seen in any node's edges) or the far end holds the near end's own address: "only through the center" is broken |
| `knob-missing` | warn | the family switches a knob off (`addr … off`, or one a `udp_pin` implies), but `hosts/<peer>` on that node lacks it (not deployed, a hand edit) |
| `knob-extra` | warn | `hosts/<peer>` has a `… = no` knob the family doesn't say (a hand edit; deploy rewrites it) |
| `knob-ignored` | error | the node's tincd (by its sha256 → dist) predates the knobs the family gives it: it ignores them without a word |

Paths and rtt: each cell shows the **data path** and its rtt, the way tincd sends a packet
(`send_sptps_data`): `UDP`, `UDP·pin`, `UDP via R` (UDP to a relay R, often the center), `TCP`, `TCP via R`, or
`idle` (no session yet: tinc starts one on the first packet, as with `--only`). The rtt is tinc's own, of the path in
use (over UDP, or over the TCP connection), or
(`p`, "ping") the avg of the VPN ping; `*` / shaded = above `fast_rtt_ms`. tinc's rtt is one probe sample and
can be seconds right after a session starts, so a tinc rtt above
`fast_rtt_ms` is checked with the ping and the ping wins (`rtt_tinc` keeps tinc's); one no ping checked
(`--no-ping`) gives `slow-path` as info, "unchecked". The NODES table (TUI) and the web details
add the **meta** route (`direct` / `via N`) and the family's **intent** (`UDP·pin`, `UDP`, `TCP`; `--only`).
History records an `rtt` event when a pair's rtt crosses `fast_rtt_ms` or moves by more than
max(`fast_rtt_ms` / 2, 50 %); a pair with its own budget (§3) uses that budget. The JSON (schema 4) keeps the
global `fast_rtt_ms` and lists the pair budgets in `fast_rtt_pairs` (`[{"a", "b", "ms"}]`).

UDP pins: a pinned node has status bit 13 (`0x2000`, `udp_pinned`) in `tinc dump nodes`, and its
`at <host> port <port>` **is** the pin; `tinc info <node>` lists `udp_pinned` in its Status line. tdiag shows it as:

| Where | Pin working | Pin not answering |
|---|---|---|
| web, L2 "how" | `UDP to static <host> port <port>` | `TCP (UDP pin <host> port <port> not answering)` |
| TUI path | `UDP·pin` | `TCP pin✗` or `UDP via <nexthop> pin✗` (where the data really goes) |
| `mesh-controller status` (on `<from>`) | `✓ UDP pin to <to> at …: pinned, UDP confirmed` | `✗ … pinned but not answering (traffic runs over TCP)` |

`mesh-controller status` also prints `✗ wanted at …, but not pinned` (an old tincd / not deployed), `✗ pinned at …, the family
wants …` (a hand edit), and `✗ <to> is not reachable from here`; any ✗ makes status fail (rc 1).

Fields that mesh-tinc adds: `tinc dump nodes` ends in `datasuite <suite> metasuite <suite>`
(`aes-256-gcm`, `chacha20-poly1305`, `-` = no SPTPS session); `tinc info <node>` shows `Cipher suite: data …, meta …`.
The snapshot has them as `datasuite` / `metasuite` (`null` = an older tincd that doesn't print them).

## 6. Debug tips

Start from the picture, then go to the host:

1. `mesh-controller snapshot` → which finding, from which observer? Look at the MATRIX in `mesh-controller tui --once`: a
   row of `DOWN` means one observer is cut off; a column of `DOWN` means one target is.
2. `mesh-controller status` → is tincd running on each host, and do the VPN pings pass?
3. On the host (via `ssh`; the paths are fixed by tfam):

```bash
sudo /opt/tinc-fam/sbin/tinc -c /etc/tinc/<net> --pidfile=/run/tfam-<net>.pid dump nodes
sudo /opt/tinc-fam/sbin/tinc -c /etc/tinc/<net> --pidfile=/run/tfam-<net>.pid dump connections
sudo /opt/tinc-fam/sbin/tinc -c /etc/tinc/<net> --pidfile=/run/tfam-<net>.pid info <node>
sudo /opt/tinc-fam/sbin/tinc -c /etc/tinc/<net> --pidfile=/run/tfam-<net>.pid log 5    # live debug log; Ctrl-C
journalctl -u tfam-<net> -n 100                    # systemd hosts
sudo tail -n 100 /var/log/tfam-<net>.log           # hosts without systemd (plain daemon)
ip addr show tf-<net>; ip -6 addr show tf-<net>    # the VPN interface and its addresses
```

Symptoms and causes:

| Symptom | Look at | Likely cause → fix |
|---|---|---|
| `collect-failed: permission denied` | `ssh <host> sudo -n true` | the user needs passwordless sudo, or log in as root |
| node never connects, log says `Peer … had unknown identity` or `Bogus data` | both nodes' `hosts/` | one side has a stale host file (key changed?). A full `deploy` rewrites both |
| `Peer … uses an unknown SPTPS version` / connection drops at once | `tincd --version` on both | one node runs the original tinc 1.1, whose protocol does not fit: deploy mesh-tinc there |
| `direct-pending` / `udp-unconfirmed` forever | `log 5` for `UDP probe`; firewalls | UDP 655 blocked or NAT not punching; works over TCP anyway. Open UDP 655 on the node with an address, or set `udp off` to stop probing |
| two dial-out nodes `forwarded` | `not-direct` info | expected: neither has an address; give one an address for a direct link |
| everything `unreachable` after the center goes down | addresses in the file | only the center has an address: add a second always-on node with an address |
| deploy changes something every run | the `plan` diff | a hand edit on the host, or a host-made file in `/etc/tinc/<net>`; edit the family file, not the host |
| cipher not what you expect | `info <node>` `Cipher suite:` line, or the daemon log `uses cipher suite` | the peer prefers the other suite: both nodes need `PreferredCipherSuite`; the lowest common preference wins |
| interface has no address | `tinc-up` in `/etc/tinc/<net>` | `ip` missing in a minimal container, or the id collides; read the daemon log right after start |

For a mesh you can't explain, run the daemon in the foreground on one host, stopping its service first:
`sudo /opt/tinc-fam/sbin/tincd -c /etc/tinc/<net> -D -d5` (Ctrl-C, then `deploy --host <name>`, or
`systemctl start tfam-<net>`).

## 7. Working with an AI session

- Give it the JSON: `mesh-controller snapshot … --json` and the snapshot folder; it needs nothing else to reason.
- It may run `check`, `plan`, `status`, `snapshot` freely; `deploy` to a real host only after you say go.
- Ask "why is X forwarded?" with the snapshot path; ask for a fix as a family-file diff plus the `plan` output.
- mesh-controller and mesh-node have one version number; `versions.txt` in mesh-release-kit names the mesh-tinc tested with it.
