# mesh-release-kit

**Light, fast mesh: all your computers as one home network, for you and your AI.**

Your computers find each other wherever they are: directly at home, directly over the internet where the networks allow it, and
through one of your own computers where they do not. All of it is encrypted from end to end. A person, or an AI agent working for
them, reaches every computer by plain ssh and reads the state of the network as data.

Everything but the engine is in this one place:

| | What it does | Install |
|---|---|---|
| [mesh-controller](mesh-controller) | The control desk: describe all computers in one file, see what would change, apply it, then watch every link. The network goes on without it. | `uv tool install mesh-controller` |
| [mesh-node](mesh-node) | Your seat at one computer: see who is connected, how and how fast; choose the paths; go back to an older setting. Window and command line. | `uv tool install mesh-node` |
| [mesh-tinc](https://github.com/congzhangzh/mesh-tinc) | The engine, with its own source: a changed version of [tinc](https://www.tinc-vpn.org) 1.1, not the official one. | `uv tool install mesh-tinc` |
| [simulate.sh](simulate.sh) | A small mesh of five pretend computers, to look at before you install anything. | |

(`pipx install …` does the same as `uv tool install …`.)

**The user manual**, a booklet of a few pages to read or print: English, 日本語, Français, 简体中文, 繁體中文, each as a PDF with
[the newest release](https://github.com/congzhangzh/mesh-release-kit/releases/latest).

A hobby project by one person: no promise of support. Linux is what is tested most.

## 1. See it, on one computer, in about a minute

You need Linux, git, and docker or podman.

```bash
git clone https://github.com/congzhangzh/mesh-release-kit && cd mesh-release-kit
./simulate.sh
```

It builds the engine and starts five pretend computers inside one container, with three routers between them: a server on
the internet, two computers at home, a laptop in a cafe, and an office whose firewall lets no UDP out. Three scenes follow:

1. they find each other, and the shortest way that each network allows;
2. the laptop leaves the cafe and comes home; there it reaches the other two without the internet;
3. the router at home stops letting UDP out; the traffic goes on over TCP.

After each scene a table says how every computer reaches every other one, and how fast. This is the laptop's row before and
after scene 2, from one run:

```
  from / to server                desk                  nas                   office
  laptop    direct, UDP, 20 ms    direct, UDP, 21 ms    over server, 41 ms    over server, 41 ms
  laptop    direct, UDP, 23 ms    direct, UDP, 0 ms     direct, UDP, 0 ms     over server, 45 ms
```

"Over server" means: these two networks allow no direct way, so the server passes the data on. It cannot read it: the
traffic is encrypted from end to end.

At the end the container is removed, and so is Alpine's image if you did not have it before. The last line says what is left on your
computer.

**Before you start it with docker:** to make its networks, the container needs rights that, with docker, are close to being
root on your computer (the head of `simulate.sh` lists them). It gets none of your folders, and it runs only this project's
scripts, the engine and Alpine's packages. If you have podman, use it without root: there the container can never do more
than your own user can.

| Option | What it does |
|---|---|
| `--shell` | stay among the five computers afterwards: `on laptop ping desk`; `exit` removes everything |
| `--engine <folder>` | use your own clone of mesh-tinc, at the commit that is checked out |
| `CONTAINER_TOOL=podman ./simulate.sh` | podman, though docker is there as well: the more careful choice, as your normal user |

## 2. Connect two real computers

You need two Linux computers, or more. One of them must be reachable from the internet on one port, UDP and TCP (a rented
server, or a forwarded port at home). You reach each by ssh as root, or as a user with `sudo` without a password. Each has
`ip` (iproute2), `ping` and `tar`, as almost every Linux has. Where you type, on one of the two or on a third one, you need
Python 3.9 or newer, and [uv](https://docs.astral.sh/uv/) or pipx:

```bash
uv tool install mesh-controller
uv tool install mesh-tinc
mesh-tinc unpack                       # puts the engine where mesh-controller looks; starts nothing
```

The package holds the engine for Linux on x86_64. For another processor, [build it](mesh-controller/docs/MANUAL.md#2-get-the-engine-a-dist).

Describe the two in a file, `my.family`:

```
net     = my
first   = server
ipv4    = 10.213.0.0/16
ipv6    = fd00:db8:1::/64
port    = 655
cipher  = aes-256-gcm
dist    = latest

# name   id  ssh            address        udp
server   1   root@server    203.0.113.10   on
laptop   2   admin@laptop   -              auto
```

```bash
mesh-controller check  my.family --probe  # changes nothing: is the file right, is every computer reached?
mesh-controller plan   my.family          # changes nothing: what would be done on each?
mesh-controller deploy my.family          # do it
mesh-controller status my.family       # does it run, and do they answer each other?
```

Now `ping 10.213.0.2` on the server reaches the laptop, wherever it is, and `ssh 10.213.0.1` on the laptop reaches the server.
The mesh carries what your computers send each other, and nothing else: no firewall rule is made, and your way to the internet
stays as it was. [The manual](mesh-controller/docs/MANUAL.md) says the rest; its last chapter is about working with an AI agent.

**Take it away again**, on each of the two, as root:

```bash
systemctl disable --now tfam-my                         # stop it, also for the next start
rm -r /etc/tinc/my /etc/systemd/system/tfam-my.service  # its settings and its key
rm -r /opt/tinc-fam                                     # the programs; not if another mesh of yours uses them
systemctl daemon-reload
```

An empty folder `/etc/tinc` may stay. Where you type: `uv tool uninstall mesh-controller mesh-tinc`. Your family file stays, and so does
`~/.local/share/mesh-controller` (the engine, the public keys and the logs) until you delete it.

## 3. What is tested, and what is not

- Before every version: the programs' own tests, the simulation, and this on each Linux below: the packages are installed, two
  computers (containers) find each other, and nothing changes when it is done twice.
  Debian 12 and stable · Ubuntu 24.04 and 26.04 · Fedora 44 and 45 · openSUSE Leap 16.1 · AlmaLinux 10 · CentOS Stream 10, all x86_64.
- The same runs on Debian testing, Ubuntu 26.10, Fedora Rawhide, openSUSE Tumbleweed and Arch. They change every day, so a fault
  there is reported but does not hold a version back.
- macOS and Windows: they can take part, but they are tested less, and there is no script yet that builds the engine for them.
- Every computer of a mesh needs mesh-tinc. The original tinc 1.1 cannot join.
- Nobody but the author has examined the changes to tinc for security.

## 4. Work on it

```bash
cd mesh-node       && python3 -X utf8 -m unittest discover -s tests       # its windows are skipped where there is no screen
cd mesh-controller && python3 -X utf8 -m unittest discover -s tests && python3 -X utf8 -m unittest discover -s family/tests
test/system.sh docker.io/library/debian:stable <folder with the three packages>     # one Linux of the list above
```

The user manual is LaTeX, in [manual](manual): one file for each language, the commands they all show in `manual/shown`.
`manual/make.sh 20270102.1 out` sets the five booklets; it needs docker, or podman with `ENGINE=podman`.

mesh-node and mesh-controller have one version number; [versions.txt](versions.txt) names the engine they were tested with.

## Licence

GPL, version 2 or later (COPYING).
