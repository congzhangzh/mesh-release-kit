#!/usr/bin/env python3
"""tfam console: edit a tinc family and deploy it in one go (Tk, standard library only).

    mesh-controller window [FAMILY_FILE]

Top: the family settings (the first node, networks, cipher, dist).
Middle: the hosts, one per line: name id ssh address [udp].
Buttons: Check (parse only), Plan (probe hosts, show what would change),
Deploy (make the changes; safe to run again), Status (who sees whom, VPN pings).
The console only edits the family file; the work is done by family/tfam.py.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import typing as T

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, "family"))
import tfam  # noqa: E402

SETTINGS = [
    ("first", "First node"),
    ("net", "Network name"),
    ("ipv4", "VPN IPv4"),
    ("ipv6", "VPN IPv6"),
    ("port", "Port"),
    ("cipher", "Cipher"),
    ("dist", "Dist version"),
    ("ssh_config", "ssh config"),
]
HOST_HEADER = "# name  id  ssh  address  udp"
PIN_HEADER = "# udp_pin  from|*  to  address[:port]   (on <from>, <to>'s UDP goes there; strict)"
HELP = (
    "One host per line.  ssh: user@host[:port] or an ssh_config alias.  "
    "address: - (dials out only) or host[:port],...  udp: auto | on | off.  "
    "After the hosts: udp_pin <from|*> <to> <address>[:<port>]"
)


def split_family(text: str) -> T.Tuple[T.Dict[str, str], T.List[str]]:
    """Settings and host lines (comments other than the header dropped)."""
    settings: T.Dict[str, str] = {}
    hosts: T.List[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "=":
            key, value = (p.strip() for p in line.split("=", 1))
            settings[key] = value
        else:
            hosts.append(line)
    return settings, hosts


def join_family(settings: T.Dict[str, str], hosts: T.List[str]) -> str:
    out = ["# tinc family, written by the tfam console", ""]
    width = max(len(k) for k, _ in SETTINGS)
    for key, _ in SETTINGS:
        value = settings.get(key, "").strip()
        if value:
            out.append(f"{key.ljust(width)} = {value}")
    out += ["", HOST_HEADER]
    rows = [h.split() for h in hosts if h.strip() and not h.strip().startswith("#")]
    # udp_pin pair lines go after the hosts, aligned among themselves.
    pins = [r for r in rows if r[0] == tfam.PIN_WORD]
    rows = [r for r in rows if r[0] != tfam.PIN_WORD]
    for block, header in ((rows, None), (pins, PIN_HEADER)):
        if not block:
            continue
        if header:
            out += ["", header]
        widths = [max(len(r[i]) for r in block if len(r) > i) for i in range(max(len(r) for r in block))]
        for r in block:
            out.append("  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip())
    return "\n".join(out) + "\n"


class Console(tk.Tk):
    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        self.busy = False
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.title("tinc family deploy")
        self.geometry("1100x760")

        top = ttk.Frame(self, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Family file:").grid(row=0, column=0, sticky="w")
        self.path_var = tk.StringVar(value=path)
        ttk.Entry(top, textvariable=self.path_var, width=70).grid(row=0, column=1, columnspan=4, sticky="we")
        ttk.Button(top, text="Open…", command=self.open).grid(row=0, column=5, padx=4)
        ttk.Button(top, text="Save", command=self.save).grid(row=0, column=6)

        self.vars: T.Dict[str, tk.StringVar] = {}
        for i, (key, label) in enumerate(SETTINGS):
            r, c = 1 + i // 4, (i % 4) * 2
            ttk.Label(top, text=label + ":").grid(row=r, column=c, sticky="e", padx=(8, 2), pady=3)
            var = tk.StringVar()
            self.vars[key] = var
            if key == "first":
                self.first_box = ttk.Combobox(top, textvariable=var, width=18, postcommand=self.fill_first)
                widget: tk.Widget = self.first_box
            elif key == "cipher":
                widget = ttk.Combobox(top, textvariable=var, values=list(tfam.SUITES), width=18, state="readonly")
            else:
                widget = ttk.Entry(top, textvariable=var, width=22)
            widget.grid(row=r, column=c + 1, sticky="we")

        mid = ttk.Frame(self, padding=(8, 0))
        mid.pack(fill="both", expand=True)
        ttk.Label(mid, text=HOST_HEADER.lstrip("# "), font=("TkFixedFont", 10, "bold")).pack(anchor="w")
        self.hosts = tk.Text(mid, height=12, font="TkFixedFont", undo=True, wrap="none")
        self.hosts.pack(fill="both", expand=True)
        ttk.Label(mid, text=HELP, wraplength=1060, foreground="#555").pack(anchor="w", pady=(2, 6))

        bar = ttk.Frame(self, padding=(8, 0))
        bar.pack(fill="x")
        self.buttons = []
        for text, cmd in (("Check", self.check), ("Plan", lambda: self.run("plan")),
                          ("Deploy", lambda: self.run("deploy")), ("Status", lambda: self.run("status"))):
            b = ttk.Button(bar, text=text, command=cmd)
            b.pack(side="left", padx=(0, 6))
            self.buttons.append(b)
        self.restart_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="restart even if nothing changed", variable=self.restart_var).pack(side="left", padx=12)
        self.state_label = ttk.Label(bar, text="")
        self.state_label.pack(side="right")

        self.out = tk.Text(self, height=16, font="TkFixedFont", background="#111", foreground="#ddd", wrap="none")
        self.out.pack(fill="both", expand=True, padx=8, pady=8)
        for tag, color in (("ok", "#7c7"), ("todo", "#fc6"), ("bad", "#f77"), ("head", "#8cf")):
            self.out.tag_configure(tag, foreground=color)

        if os.path.isfile(path):
            self.load(path)
        self.after(100, self.drain)

    # ---- file
    def fill_first(self) -> None:
        names = [h.split()[0] for h in self.host_lines() if h.split()]
        self.first_box["values"] = names

    def host_lines(self) -> T.List[str]:
        return [l for l in self.hosts.get("1.0", "end").splitlines() if l.strip() and not l.strip().startswith("#")]

    def text(self) -> str:
        return join_family({k: v.get() for k, v in self.vars.items()}, self.host_lines())

    def load(self, path: str) -> None:
        with open(path, "r", encoding="utf-8") as file:
            settings, hosts = split_family(file.read())
        for key, var in self.vars.items():
            var.set(settings.get(key, ""))
        self.hosts.delete("1.0", "end")
        rows = join_family({}, hosts).split(HOST_HEADER + "\n", 1)[1]
        self.hosts.insert("1.0", rows)
        self.path_var.set(path)
        self.log(f"loaded {path}", "head")

    def open(self) -> None:
        path = filedialog.askopenfilename(initialdir=os.getcwd(),
                                          filetypes=[("family", "*.family"), ("all", "*")])
        if path:
            self.load(path)

    def save(self) -> bool:
        path = self.path_var.get().strip()
        if not path:
            messagebox.showerror("tfam", "Set a family file path first.")
            return False
        _, errors = tfam.parse_family(path, self.text())
        if errors and not messagebox.askyesno("tfam", "The family has errors:\n\n" + "\n".join(errors) + "\n\nSave anyway?"):
            return False
        with open(path, "w", encoding="utf-8") as file:
            file.write(self.text())
        self.log(f"saved {path}", "head")
        return True

    # ---- actions
    def check(self) -> None:
        fam, errors = tfam.parse_family(self.path_var.get(), self.text())
        if errors:
            for err in errors:
                self.log("✗ " + err, "bad")
            return
        for h in fam.hosts:
            self.log(f"✓ {h.name:12} vpn {fam.vpn_ipv4(h) or '-'} {fam.vpn_ipv6(h) or '-'}  "
                     f"ssh {h.ssh}  "
                     f"addr {','.join(a for a, _ in h.addresses) or '-'}  "
                     f"udp {'on' if h.udp else 'off'}", "ok")

    def run(self, action: str) -> None:
        if self.busy:
            return
        fam, errors = tfam.parse_family(self.path_var.get(), self.text())
        if errors:
            for err in errors:
                self.log("✗ " + err, "bad")
            return
        if action == "deploy":
            if not messagebox.askyesno("tfam", f"Deploy network '{fam.net}' to {len(fam.hosts)} host(s)?\n"
                                               "Only what differs is changed; running it again is safe."):
                return
            if not self.save():
                return
        restart = self.restart_var.get()  # read Tk state here: worker threads must not touch Tk
        self.busy = True
        for b in self.buttons:
            b.state(["disabled"])
        self.state_label.configure(text=f"{action} running…")

        def work() -> None:
            try:
                if action == "status":
                    good = tfam.status(fam, None, self.lines.put)
                else:
                    good = tfam.plan(fam, None, self.lines.put, apply=action == "deploy",
                                     restart=restart)
                self.lines.put(f"\x00{action} {'OK' if good else 'finished with errors'}")
            except Exception as ex:  # shown in the console, never swallowed
                self.lines.put(f"✗ {type(ex).__name__}: {ex}")
                self.lines.put(f"\x00{action} failed")

        threading.Thread(target=work, daemon=True).start()

    def drain(self) -> None:
        while True:
            try:
                line = self.lines.get_nowait()
            except queue.Empty:
                break
            if line.startswith("\x00"):
                self.busy = False
                for b in self.buttons:
                    b.state(["!disabled"])
                self.state_label.configure(text=line[1:])
                continue
            tag = "ok" if "✓" in line else "bad" if "✗" in line else "todo" if ("→" in line or "!" in line) else \
                "head" if line.startswith("==") else ""
            self.log(line, tag)
        self.after(100, self.drain)

    def log(self, line: str, tag: str = "") -> None:
        self.out.insert("end", line + "\n", tag)
        self.out.see("end")


def main(argv: T.Optional[T.List[str]] = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    path = argv[0] if argv else os.path.join(os.getcwd(), "my.family")
    Console(os.path.abspath(path)).mainloop()


if __name__ == "__main__":
    main()
