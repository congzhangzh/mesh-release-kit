# mesh-node

**Light, fast mesh: all your computers as one home network, for you and your AI.**

mesh-node is your seat at one computer of the mesh. It shows who is connected and how, and how fast; it pings, tries again,
chooses the paths, connects or disconnects, and goes back to an older setting. It looks after **only the machine it runs on**.

- `mesh-node`: a small window (it needs Python's Tk).
- `mesh-node-cli`: the same functions from the command line; `status` and `speed` also give their answer as data (`--json`).

The mesh itself is set up by mesh-controller. Start at the whole project:
<https://github.com/congzhangzh/mesh-release-kit>

```bash
uv tool install mesh-node                     # or: pipx install mesh-node
sudo "$(command -v mesh-node-cli)" status     # tinc's settings are closed to other users, so it needs rights to look
```

A hobby project by one person: no promise of support. Linux is what is tested most.

## What it does

| Function | CLI |
|---|---|
| Status: is tinc up, its version, the address family, and per peer the path in use now (UDP direct, TCP, or through a relay), the delay tinc measures and the cipher | `mesh-node-cli status` |
| Ping a peer, or every peer, at its mesh addresses, with the system's own ping; says why when there is no answer. Needs the right to read tinc's config folder, where the addresses are | `mesh-node-cli ping [PEER]` |
| tinc's last log lines; or status, pings and log as one new UTF-8 text file. No private key in it, but your peers' addresses are: share it with care | `mesh-node-cli log [-n N]`, `log --export FILE [--ping]` |
| Speed and traffic: upload and download per computer and for all of them, over the last 5 s, 1 min and 5 min, the fastest, and the total since tinc started. Live in a terminal until Ctrl-C; one table when the output goes elsewhere. It asks tinc once a second, only while it is open; see below for what is counted. The window shows the speeds in its table of computers, beside the ping, with a last row for all of them; minimized, it does not ask | `mesh-node-cli speed [--json]` |
| Try the missing connections now instead of at tinc's next timer: no restart, live connections stay up | `mesh-node-cli retry` |
| IPv4 only, IPv6 only, or both: written to `conf.d/mesh-node.conf`, then tinc restarts. It writes `PathOrder = udp4, tcp4` (or the two with 6): tinc then listens **and** dials in that family only | `mesh-node-cli af ipv4\|ipv6\|any` |
| The paths tinc may use (PathOrder): any of `udp6`, `udp4`, `tcp6`, `tcp4` (UDP or TCP over IPv6 or IPv4; the default `udp6, udp4, tcp6, tcp4`, shown as tinc's default); the window shows them as a list of ticks that light up until applied | `mesh-node-cli order udp4,tcp4` (no entries: show it) |
| Restart tinc through the OS service, then check that the peers come back | `mesh-node-cli restart` |
| History: every apply first saves the file it replaces as a numbered version; nothing is ever deleted | `mesh-node-cli history` |
| Diff: one version against the current file, or two versions against each other | `mesh-node-cli diff [A [B]]` |
| Restore a version, after two confirmations | `mesh-node-cli restore A` |

### Speed and traffic: what is counted

Whole packets between this computer and the one in the row, without tinc's own wrapping, so your line carries a little more.
Speed is in Mbit/s, totals in MB or GB (millions and billions of bytes). A window shows `-` until that much time has passed.
On a very busy computer the 5 s value can be some percent off.

- Upload is what was handed to tinc for sending, also when it is lost on the way.
- What two other computers send each other through this one, sealed for each other, is counted nowhere here.
- When tinc is restarted, every row starts again; the fastest value since the table was opened stays. After a pause of more than
  5 s without a look (the window minimized, the computer asleep) the windows of time start again; the totals go on.

mesh-node's settings sit on the first lines of its file: when tinc.conf sets the same key, tinc keeps the
lowest line number (PathOrder: the conf.d line wins). If another file would still win, `af`, `order` and
`restore` refuse and change nothing.

A delay of `-` in the status means that tinc gives no measure for this peer (it measures only with UDP probes of its own,
and not for every peer). It is not a fault: use `ping`.

Without administrator rights tinc may not be looked at, and tfam closes the config folder too (the private key is in
it). Every command and the window then say "no permission to look" and how to start them with rights, never "no
network" or "NOT running". `nets` still shows whether the service is on. `ping` works without rights only where the
config folder may be read.

mesh-node is only for networks set up by mesh-controller: a tinc folder with any other name than 1 to 10 of `a-z`, `0-9` and `_`
(`Office`, or a copy such as `mesh.bak-20261216`) is named in the last line of `nets`, and `--net` refuses it.

Pair settings that the mesh admin sets (DataOverTCP, DirectPath, hole punching) are shown read-only.
Deploying, family files and other machines are out of scope.

Update: `uv tool upgrade mesh-node`. Remove: `uv tool uninstall mesh-node`; the mesh goes on without it.

## Licence

GPL, version 2 or later (COPYING).
