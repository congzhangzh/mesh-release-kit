"""mesh-node: a small Tk window over the same core as mesh-node-cli."""
from __future__ import annotations

import datetime as dt
import sys
import threading
import time
import tkinter as tk
import traceback
import typing as T
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__, core, networks, speed, tools

DEFAULT_FIRST = core.DEFAULT_ORDER[0]
REFRESH_MS = 5000
DELAY_NOTE = "delay -: tinc gives no measure for this peer; use Ping"
ALL_ROW = "all computers"   # the last row; no computer has this name: tinc allows no space in one
SPEED_COLS = ("now", "1 min", "5 min", "fastest", "total")
SPEED_NOTE = "What two others send each other through this computer, sealed for each other, is counted nowhere here."


class Window:
    def __init__(self, root: tk.Tk, m: core.Machine) -> None:
        self.root, self.m = root, m
        self.busy = False
        root.report_callback_exception = self._callback_error   # type: ignore[method-assign]
        root.title(f"mesh-node {__version__} — {m.net}")
        root.minsize(980, 800)

        nets = ttk.Frame(root, padding=(8, 8, 8, 0))
        nets.pack(fill="x")
        ttk.Label(nets, text="Networks (one at a time; Disconnect stays off after a reboot)").pack(anchor="w")
        row = ttk.Frame(nets)
        row.pack(fill="x")
        self.nets = ttk.Treeview(row, columns=("state",), height=3, selectmode="browse")
        self.nets.heading("#0", text="network")
        self.nets.heading("state", text="state")
        self.nets.column("#0", width=120)
        self.nets.column("state", width=480, anchor="w")
        self.nets.pack(side="left", fill="x", expand=True)
        self.nets.bind("<<TreeviewSelect>>", lambda e: self.choose_net())
        self.switch_btn = ttk.Button(row, text="Connect", command=self.switch)
        self.switch_btn.pack(side="left", padx=8, anchor="n")
        self.net_warn = tk.StringVar()
        ttk.Label(nets, textvariable=self.net_warn, foreground="#9a6700", wraplength=760).pack(anchor="w")
        self.net_states: T.Dict[str, networks.NetState] = {}

        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        self.head = tk.StringVar(value="reading …")
        ttk.Label(top, textvariable=self.head, font=("TkDefaultFont", 11, "bold")).pack(anchor="w")
        self.warn = tk.StringVar()
        ttk.Label(top, textvariable=self.warn, foreground="#9a6700", wraplength=940).pack(anchor="w")

        # One table: what tinc says of each computer (read every 5 s) and its speeds (once a second). Both write into the
        # cells of rows that stay, so the chosen row, the last ping and the place of the scrollbars survive
        self.peer_box = ttk.Frame(root, width=960)
        self.peer_box.pack(fill="x", padx=8)
        self.peer_box.pack_propagate(False)   # the table is wider than the window: it scrolls, it does not widen it
        cols = (("path", "path now", 100), ("delay", "delay", 75), ("ping", "ping", 215),
                *((c, c, 175 if c == "total" else 130) for c in SPEED_COLS),
                ("address", "address", 185), ("cipher", "cipher", 150), ("pair", "pair settings (read-only)", 170))
        self.peers = ttk.Treeview(self.peer_box, columns=[c for c, _, _ in cols], height=4)
        self.peers.heading("#0", text="peer")
        self.peers.column("#0", width=130, stretch=False)
        for c, title, w in cols:
            self.peers.heading(c, text=title)
            self.peers.column(c, width=w, anchor="w", stretch=False)
        across = ttk.Scrollbar(self.peer_box, orient="horizontal", command=self.peers.xview)
        down = ttk.Scrollbar(self.peer_box, orient="vertical", command=self.peers.yview)
        self.peers.configure(xscrollcommand=across.set, yscrollcommand=down.set)
        across.pack(side="bottom", fill="x")
        down.pack(side="right", fill="y")
        self.peers.pack(fill="both", expand=True)
        self.peer_box.configure(height=self.peers.winfo_reqheight() + across.winfo_reqheight())
        self.across = across
        self.listed: T.Optional[T.List[str]] = []   # the computers of the last status read, in its order; None: not readable
        self.speed_note = tk.StringVar()
        ttk.Label(root, textvariable=self.speed_note, wraplength=940, padding=(8, 4, 8, 0)).pack(anchor="w")
        ttk.Label(root, text=SPEED_NOTE, foreground="#57606a", wraplength=940, padding=(8, 0)).pack(anchor="w")
        self.pings: T.Dict[str, T.List[tools.Ping]] = {}   # the last ping per peer
        self.pinging: T.Set[str] = set()
        self.status: T.Optional[core.Status] = None
        act = ttk.Frame(root, padding=(8, 4, 8, 0))
        act.pack(fill="x")
        ttk.Button(act, text="Ping", command=lambda: self.ping(self.peers.selection())).pack(side="left")
        ttk.Button(act, text="Ping all", command=lambda: self.ping(self.peers.get_children())).pack(side="left", padx=4)
        ttk.Button(act, text="Retry connections now", command=self.retry).pack(side="left", padx=4)
        ttk.Button(act, text="Log …", command=self.show_log).pack(side="left", padx=4)
        ttk.Label(act, text=DELAY_NOTE, foreground="#57606a").pack(side="left", padx=8)

        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        self.af_var = tk.StringVar(value="")
        self.family = ""  # the family in force, from the last status read
        self.order: T.List[str] = []   # the PathOrder in force, from the last status read
        self.shown: T.List[str] = list(core.DEFAULT_ORDER)   # what the ticks show: the set list or the default
        self.has_order = core.pathorder_supported(m) is True
        ttk.Button(bar, text="Restart tinc", command=self.restart).pack(side="right", anchor="n")
        if self.has_order:
            self._order_list(bar)
        else:
            ttk.Label(bar, text="Address family:").pack(side="left")
            # One choice of three; the one in force is shown selected (never greyed out, so all three stay
            # visible and clickable: a click on the current one just says so).
            for fam, label in (("ipv4", "IPv4 only"), ("ipv6", "IPv6 only"), ("any", "Both (IPv4 + IPv6)")):
                ttk.Radiobutton(bar, text=label, value=fam, variable=self.af_var,
                                command=lambda f=fam: self.set_af(f)).pack(side="left", padx=2)

        lower = ttk.PanedWindow(root, orient="horizontal")
        lower.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        left = ttk.Frame(lower)
        ttk.Label(left, text="History (each version = the file before that change; select one or two)").pack(anchor="w")
        self.hist = ttk.Treeview(left, columns=("when", "command", "change"), show="headings", selectmode="extended",
                                 height=6)
        for c, w in (("when", 150), ("command", 100), ("change", 200)):
            self.hist.heading(c, text=c)
            self.hist.column(c, width=w, anchor="w")
        ttk.Button(left, text="Restore selected …", command=self.restore).pack(side="bottom", anchor="e", pady=4)
        self.hist.pack(fill="both", expand=True)   # after the button: in a small window the list shrinks, not the button
        self.hist.bind("<<TreeviewSelect>>", lambda e: self.show_diff())
        lower.add(left, weight=1)
        right = ttk.Frame(lower)
        ttk.Label(right, text="Diff").pack(anchor="w")
        self.diff = tk.Text(right, height=8, font=("TkFixedFont", 10), wrap="none")
        self.diff.tag_configure("add", foreground="#1a7f37")
        self.diff.tag_configure("del", foreground="#cf222e")
        self.diff.pack(fill="both", expand=True)
        lower.add(right, weight=1)

        self.msg = tk.StringVar()
        ttk.Label(root, textvariable=self.msg, padding=(8, 0, 8, 8), wraplength=940).pack(
            side="bottom", anchor="w", before=lower)   # its room first: a long message is never cut
        self.sampler = Sampler(self)
        self.refresh()
        root.after(500, self.sampler.tick)   # the window is drawn first

    def _order_list(self, bar: ttk.Frame) -> None:
        """PathOrder: one row per entry with a tick, like the codec list. Up/down arrows only on a tinc that obeys
        the order (stage 2); before that the rows are the set only: no control that does nothing."""
        box = ttk.Frame(bar)
        box.pack(side="left", fill="x", expand=True)
        ttk.Label(box, text="Paths this machine may use (control link: TCP on the families you tick):").grid(
            row=0, column=0, columnspan=4, sticky="w")
        self.ticks: T.Dict[str, tk.BooleanVar] = {}
        self.tick_btns: T.Dict[str, ttk.Checkbutton] = {}
        self.order_what = tk.StringVar()   # "tinc's default" or where the list is set
        self.arrows = core.pathorder_obeys_order(self.m)
        self.rows = core.order_rows(core.DEFAULT_ORDER)   # display order, top = first tried
        self.sel = DEFAULT_FIRST                          # the row the arrows move
        for i, entry in enumerate(core.ENTRIES):
            var = tk.BooleanVar(value=True)
            btn = ttk.Checkbutton(box, text=f"{entry} · {core.ENTRY_WORDS[entry]}", variable=var,
                                  command=self._ticked)
            btn.grid(row=1 + i, column=0, sticky="w", padx=(8, 16))
            self.ticks[entry] = var
            self.tick_btns[entry] = btn
            btn.bind("<FocusIn>", lambda e, en=entry: setattr(self, "sel", en))
        if self.arrows:
            arrows = ttk.Frame(box)
            arrows.grid(row=1, column=2, rowspan=2, padx=4, sticky="nw")
            ttk.Button(arrows, text="▲ Up", width=8, command=lambda: self.move_row(-1)).pack(anchor="w")
            ttk.Button(arrows, text="▼ Down", width=8, command=lambda: self.move_row(1)).pack(anchor="w")
        ttk.Label(box, textvariable=self.order_what, foreground="#555").grid(row=3, column=1, columnspan=3,
                                                                            padx=4, sticky="w")
        # the default: IPv6 · UDP first and selected
        self.tick_btns[DEFAULT_FIRST].focus_set()
        self.apply_btn = ttk.Button(box, text="Apply", command=self.apply_order)
        self.apply_btn.grid(row=1, column=1, padx=4, sticky="w")
        ttk.Button(box, text="tinc's defaults", command=lambda: self.set_af("any")).grid(row=2, column=1, padx=4,
                                                                                         sticky="w")
        self.pending = tk.StringVar()
        style = ttk.Style()
        style.configure("Pending.TLabel", background="#fff3b0")
        self.pending_lbl = ttk.Label(box, textvariable=self.pending, wraplength=640)
        self.pending_lbl.grid(row=1 + len(core.ENTRIES), column=0, columnspan=4, sticky="w")
        self.dirty = False

    def _regrid(self) -> None:
        for i, entry in enumerate(self.rows):
            self.tick_btns[entry].grid(row=1 + i, column=0, sticky="w", padx=(8, 16))

    def move_row(self, delta: int) -> None:
        """The arrows: the selected row up or down; lights up until applied, like a tick."""
        self.rows = core.move(self.rows, self.sel, delta)
        self._regrid()
        self.tick_btns[self.sel].focus_set()
        self._ticked()

    def _chosen(self) -> T.List[str]:
        return [e for e in self.rows if self.ticks[e].get()]

    def _ticked(self) -> None:
        chosen = self._chosen()
        shown = self.shown
        self.dirty = chosen != list(shown) if self.arrows else set(chosen) != set(shown)
        if not self.dirty:
            self.pending.set("")
            self.pending_lbl.configure(style="TLabel")
            return
        note = "changed, not applied yet: press Apply (tinc restarts)"
        if not chosen:
            note = "tick at least one"
        elif not any(e.startswith("tcp") for e in chosen):
            note += f". Careful: {core.NO_TCP_WARNING}"
        self.pending.set(note)
        self.pending_lbl.configure(style="Pending.TLabel")   # lights up until applied

    def apply_order(self) -> None:
        chosen = self._chosen()
        if not chosen:
            messagebox.showinfo("Paths", "Tick at least one path.")
            return
        new = core.render_order(chosen)
        if new == core.own_text(self.m):
            self.msg.set("already in force")
            return
        extra = f"\n\n{core.NO_TCP_WARNING[0].upper()}{core.NO_TCP_WARNING[1:]}." if not any(
            e.startswith("tcp") for e in chosen) else ""
        if not messagebox.askyesno("Paths", f"Use only {', '.join(chosen)}{', tried in this order' if self.arrows else ''}? tinc restarts and links drop for a few "
                                            f"seconds.{extra}"):
            return

        def go() -> T.Tuple[bool, str]:
            v = core.apply_text(self.m, new, f"order {','.join(chosen)}")
            ok, text = core.restart(self.m)
            return ok, f"version {v.number} saved; {v.change}; {text}"
        self.dirty = False
        self._work("applying the paths", go)

    # -- reading ---------------------------------------------------------------------------------

    def refresh(self) -> None:
        if not self.busy:
            threading.Thread(target=self._read, daemon=True).start()
        self.root.after(REFRESH_MS, self.refresh)

    def _read(self) -> None:
        m = self.m
        states, lines = [], []
        try:
            states = networks.all_states(m.system)
            lines = [l for l in (networks.two_on_line(states),) if l]
            rec = networks.unfinished(m.system)
            if rec:
                lines.append(f"unfinished switch to {rec['to']} from {rec['when']}: mesh-node-cli nets --finish "
                             "or --rollback")
        except (core.MeshNodeError, OSError) as ex:
            lines.append(core.explain(ex, net=m.net))
        self.root.after(0, lambda: self._show_nets(states, lines))
        try:
            s = core.status(m)
            running = networks.running_words(m, s)
            known = tools.known_peers(m) if s.denied else []
            warn = core.shadowed(m, core.own_text(m))
        except (core.MeshNodeError, OSError) as ex:
            text = core.explain(ex, net=m.net)
            head = f"{m.net}: " + ("no permission to look" if isinstance(ex, core.NoPermission) else "cannot be read")
            self.root.after(0, lambda: self._show_closed(m, head, text))
            return
        if s.denied:
            warn.insert(0, "no permission to look at tinc. " + core.rights_hint(m))
        try:
            hist = core.history(m)
        except core.NoPermission as ex:
            hist = []
            warn.append(core.explain(ex, net=m.net))
        self.root.after(0, lambda: self._show(s, hist, warn, running, known))

    def _show_closed(self, m: core.Machine, head: str, text: str) -> None:
        """Nothing of this network can be read: say so, and show nothing old or empty as if it were the answer."""
        if m.net != self.m.net:
            return
        self.status = None
        self.head.set(head)
        self.warn.set("⚠ " + text)
        self.listed = None
        self.draw_speed()
        self.hist.delete(*self.hist.get_children())
        self.af_var.set("")   # no family marked: it is not known
        if self.has_order:
            self.order_what.set("not known")
        self.show_diff()

    def _callback_error(self, kind: T.Type[BaseException], ex: BaseException, trace: T.Any) -> None:
        """A button that meets a closed folder says so in the window; Tk would only print it to a terminal nobody sees."""
        if isinstance(ex, (core.MeshNodeError, OSError)):
            self.msg.set(f"✗ {core.explain(ex, net=self.m.net)}")
        else:
            traceback.print_exception(kind, ex, trace)

    def _show_nets(self, states: T.List[networks.NetState], lines: T.List[str]) -> None:
        self.net_states = {st.net: st for st in states}
        for st in states:
            text = st.words + (f" · {st.peers} peer(s)" if st.on and st.answers else "") + (
                f" · why: {st.reason}" if st.reason and not st.state.startswith("no-permission") else "")
            if self.nets.exists(st.net):
                self.nets.item(st.net, values=(text,))
            else:
                self.nets.insert("", "end", iid=st.net, text=st.net, values=(text,))
        for iid in self.nets.get_children():
            if iid not in self.net_states:
                self.nets.delete(iid)
        if not self.nets.selection() and self.nets.exists(self.m.net):
            self.nets.selection_set(self.m.net)
        self.net_warn.set("\n".join("⚠ " + l for l in lines))
        cur = self.net_states.get(self.m.net)
        self.switch_btn.configure(text="Disconnect" if cur and (cur.on or cur.enabled) else "Connect")

    def choose_net(self) -> None:
        sel = self.nets.selection()
        if not sel or sel[0] == self.m.net or self.busy:
            return
        try:
            self.m = core.machine(sel[0], self.m.system)
        except core.MeshNodeError as ex:
            self.msg.set(f"✗ {core.explain(ex, net=sel[0])}")
            if self.nets.exists(self.m.net):   # the buttons act on the network shown: never leave another one marked
                self.nets.selection_set(self.m.net)
            return
        self.root.title(f"mesh-node {__version__} — {self.m.net}")
        self.hist.delete(*self.hist.get_children())
        self.peers.delete(*self.peers.get_children())
        self.listed, self.pings, self.status = [], {}, None
        self.refresh_once()

    def _ask_force(self, net: str, why: str) -> bool:
        """The window's --force: the reason, then type the network's name, then a last yes."""
        if not messagebox.askyesno("Cut a session?", f"{why}.\n\nDo it anyway?"):
            return False
        typed = simpledialog.askstring("Cut a session? (1 of 2)", f"Type {net} to go on:")
        return typed == net and messagebox.askyesno("Cut a session? (2 of 2)", "Really cut it now?")

    def switch(self) -> None:
        net = self.m.net
        cur = self.net_states.get(net)
        if cur and (cur.on or cur.enabled):
            if not messagebox.askyesno("Disconnect", f"Disconnect {net}? It stays off after a reboot."):
                return
            fn, label = networks.disconnect, f"disconnecting {net}"
            cut = networks.sessions_over(net, self.m.system)
        else:
            on = [s for s in self.net_states.values() if s.on and s.net != net]
            q = (f"Disconnect {', '.join(s.net for s in on)} and connect {net}?" if on else f"Connect {net}?")
            if not messagebox.askyesno("Connect", q + " Links drop for a few seconds."):
                return
            fn, label = networks.connect, f"connecting {net}"
            cut = [l for s in on for l in networks.sessions_over(s.net, self.m.system)]
        force = False
        if cut:
            force = self._ask_force(net, "; ".join(cut))
            if not force:
                self.msg.set("nothing changed")
                return
        self._work(label, lambda: fn(net, force=force, system=self.m.system))

    def _show(self, s: core.Status, hist: T.List[core.Version], warn: T.List[str] = (), running: str = "",
              known: T.Iterable[str] = ()) -> None:
        if s.net != self.m.net:   # read before the user chose another network
            return
        self.status = s
        state = running + ("" if s.running or s.denied else f" ({s.error})")
        self.head.set(f"{s.me} on {s.net}: tinc {state} · {s.version} · family {s.family} (from {s.family_from})")
        warn = list(s.warnings) + list(warn)
        said = {p.name: {"path": p.path, "delay": p.delay, "address": p.address, "cipher": p.cipher or "-",
                         "pair": ", ".join(f"{k}={v}" for k, v in p.settings.items()) or "-"} for p in s.peers}
        for name in known:   # no right to ask tinc: the peers from hosts/, which can still be pinged
            said.setdefault(name, dict.fromkeys(("path", "delay", "address", "cipher", "pair"), "?"))
        self.listed = list(said)
        self.draw_speed()
        for name in self.peers.get_children():
            if name != ALL_ROW:
                self._cells(name, said.get(name) or dict.fromkeys(("path", "delay", "address", "cipher", "pair"), "-"))
        self.family = s.family
        self.order = s.order
        self.shown, what = core.shown_order(s)
        if self.has_order:
            self.order_what.set(what)
        if not self.busy:
            self.af_var.set(s.family)
            if self.has_order and not self.dirty:   # never overwrite ticks the user has not applied yet
                for e, var in self.ticks.items():
                    var.set(e in self.shown)
                self.rows = core.order_rows(self.shown) if self.arrows else list(core.ENTRIES)
                self._regrid()
                self._ticked()
        keep = self.hist.selection()
        if len(self.hist.get_children()) != len(hist):
            self.hist.delete(*self.hist.get_children())
            for v in hist:
                self.hist.insert("", "end", iid=str(v.number), values=(f"{v.number}  {v.when}", v.command, v.change))
            self.hist.selection_set([i for i in keep if self.hist.exists(i)])
        if not self.hist.selection():
            self.show_diff()   # the current file, kept fresh
        self.warn.set("\n".join("⚠ " + w for w in warn))

    # -- the table -------------------------------------------------------------------------------

    def _cells(self, iid: str, new: T.Dict[str, str]) -> None:
        for column, text in new.items():
            if self.peers.set(iid, column) != text:
                self.peers.set(iid, column, text)

    def draw_speed(self) -> None:
        """The speeds into their cells. Also where rows come and go: every computer of the last status read, and those
        that only the sampler knows (away for so long that tinc does not name them any more: their total stays)."""
        s = self.sampler
        *rows, everyone = s.table.rows() if s.net == self.m.net else speed.Table().rows()   # else: it starts again soon
        rows = {r.name: r for r in rows}
        names = [] if self.listed is None else [*self.listed, *(n for n in rows if n not in self.listed)]
        want = [*names, ALL_ROW] if names else []
        there = self.peers.get_children()
        if list(there) != want:
            self.peers.delete(*(set(there) - set(want)))
            for i, iid in enumerate(want):
                if self.peers.exists(iid):
                    self.peers.move(iid, "", i)
                else:
                    self.peers.insert("", i, iid=iid, text=iid, values=("" if iid == ALL_ROW else "-",) * len(self.peers["columns"]))
                    self.peers.set(iid, "ping", "" if iid == ALL_ROW else self._ping_words(iid))
            self.peers.configure(height=max(4, min(10, len(want))))   # the last row is seen without scrolling, up to 9 computers
            self.peer_box.configure(height=self.peers.winfo_reqheight() + self.across.winfo_reqheight())
        known = not s.error and s.table.clock is not None
        for iid in want:
            r = everyone if iid == ALL_ROW else rows.get(iid)
            c = speed.cells(r) if known and r else ["-"] * 2 * len(SPEED_COLS)   # never an old number as if it were new
            self._cells(iid, {col: "-" if c[2 * i] == c[2 * i + 1] == "-" else f"↑ {c[2 * i]} ↓ {c[2 * i + 1]}"
                              for i, col in enumerate(SPEED_COLS)})
            text = iid + (" (away)" if known and r and r.away else "")
            if self.peers.item(iid, "text") != text:
                self.peers.item(iid, text=text)
        wait = s.table.waits().split(", ")[0].replace(": in", " known in")   # the next one only: it stays one line, nothing jumps
        self.speed_note.set(
            "✗ No speeds: " + ("no permission to look at tinc" if s.denied else s.error.splitlines()[0]) if s.error else
            f"↑ up ↓ down in Mbit/s · now: the last {speed.WINDOWS[0]} s · fastest {speed.WINDOWS[0]} s since {s.since} · total since "
            "tinc started" + (f" · {wait}" if wait else ""))

    def show_diff(self) -> None:
        sel = sorted(int(i) for i in self.hist.selection())
        try:
            if not sel:   # nothing selected: the current file itself, the base every one-version diff compares to
                cur = core.own_text(self.m)
                text = (f"current {core.OWN_FILE} (select a version to see its diff against it):\n\n"
                        + (cur or "(no file yet: tinc's defaults)\n"))
            elif len(sel) == 1:
                text = core.diff(self.m, sel[0]) or f"version {sel[0]} is the same as the current file"
            else:
                text = core.diff(self.m, sel[0], sel[-1]) or "no difference"
        except core.NoPermission as ex:
            text = core.explain(ex, net=self.m.net)
        self.diff.delete("1.0", "end")
        for line in text.splitlines(True):
            tag = "add" if line.startswith("+") and not line.startswith("+++") else (
                "del" if line.startswith("-") and not line.startswith("---") else "")
            self.diff.insert("end", line, tag)

    # -- ping, retry, log ------------------------------------------------------------------------

    def _ping_words(self, name: str) -> str:
        if name in self.pinging:
            return "pinging …"
        return " · ".join(r.text for r in self.pings.get(name, []))

    def ping(self, names: T.Iterable[str]) -> None:
        """Ping these peers off the Tk thread; each row shows its own result when it is there."""
        names = [n for n in names if n not in self.pinging and n != ALL_ROW]
        if not names:
            self.msg.set("select a peer to ping, or use Ping all" if not self.pinging else "pinging …")
            return
        m = self.m

        def run(name: str) -> None:
            try:
                got = tools.ping(m, [name])
            except (core.MeshNodeError, OSError) as ex:
                got = [tools.Ping(name, "", reason=core.explain(ex, net=m.net))]
            self.root.after(0, lambda: done(name, got))

        def done(name: str, got: T.List[tools.Ping]) -> None:
            self.pinging.discard(name)
            if m.net == self.m.net:
                self.pings[name] = got
                self._ping_row(name)
                lost = [f"{n}: {self._ping_words(n)}" for n, rs in sorted(self.pings.items()) if not all(r.ok for r in rs)]
                if not self.busy and not self.pinging:   # the reasons in full: the column cuts them
                    self.msg.set("✗ ping " + "; ".join(lost) if lost else "✓ every ping answered")
        for name in names:
            self.pinging.add(name)
            self._ping_row(name)
            threading.Thread(target=run, args=(name,), daemon=True).start()

    def _ping_row(self, name: str) -> None:
        if self.peers.exists(name):
            self.peers.set(name, "ping", self._ping_words(name))

    def retry(self) -> None:
        m = self.m
        self._work("asking tinc to retry", lambda: tools.retry(m))

    def show_log(self) -> None:
        LogWindow(self)

    # -- changing --------------------------------------------------------------------------------

    def _work(self, label: str, fn: T.Callable[[], T.Tuple[bool, str]]) -> None:
        """Run a change off the Tk thread; one at a time."""
        if self.busy:
            return
        self.busy = True
        self.msg.set(f"{label} …")

        def run() -> None:
            try:
                ok, text = fn()
            except (core.MeshNodeError, OSError) as ex:
                ok, text = False, core.explain(ex, net=self.m.net)
            self.root.after(0, lambda: self._done(ok, text))
        threading.Thread(target=run, daemon=True).start()

    def _done(self, ok: bool, text: str) -> None:
        self.busy = False
        self.msg.set(("✓ " if ok else "✗ ") + text)
        self.refresh_once()

    def refresh_once(self) -> None:
        threading.Thread(target=self._read, daemon=True).start()

    def set_af(self, fam: str) -> None:
        new = core.render_af(self.m, fam)
        if new == core.own_text(self.m):
            self.msg.set(f"already {fam}")
            return
        if not messagebox.askyesno("Address family", f"Switch to {fam}? tinc restarts and links drop for a few seconds."):
            self.af_var.set(self.family)  # the click moved the mark; put it back on what is in force
            return

        def go() -> T.Tuple[bool, str]:
            v = core.apply_text(self.m, new, f"af {fam}")
            ok, text = core.restart(self.m)
            warning = core.af_warning(self.m, fam)
            return ok, f"version {v.number} saved; {v.change}; {text}" + (f". ⚠ {warning}" if warning else "")
        self.dirty = False
        self._work(f"switching to {fam}", go)

    def restart(self) -> None:
        if messagebox.askyesno("Restart", "Restart tinc? Links drop for a few seconds."):
            self._work("restarting", lambda: core.restart(self.m))

    def restore(self) -> None:
        sel = self.hist.selection()
        if len(sel) != 1:
            messagebox.showinfo("Restore", "Select exactly one version to restore.")
            return
        n = int(sel[0])
        preview = core.restore_preview(self.m, n)
        if not preview:
            messagebox.showinfo("Restore", f"Version {n} is the same as the current file; nothing to do.")
            return
        if not messagebox.askyesno("Restore (1 of 2)", f"This change will be applied:\n\n{preview}\nRestore version {n}?"):
            return
        if not messagebox.askyesno("Restore (2 of 2)", "tinc will restart and drop links for a few seconds. Restore now?"):
            return

        def go() -> T.Tuple[bool, str]:
            v = core.restore(self.m, n)
            ok, text = core.restart(self.m)
            return ok, f"restored version {n} (saved the replaced file as version {v.number}); {text}"
        self._work(f"restoring version {n}", go)


class LogWindow:
    """tinc's last log lines, and Export …: status, pings and log as one text file."""

    def __init__(self, win: Window) -> None:
        self.win, self.m = win, win.m
        self.top = tk.Toplevel(win.root)
        self.top.title(f"tinc log — {self.m.net}")
        self.top.minsize(820, 420)
        bar = ttk.Frame(self.top, padding=8)
        bar.pack(fill="x")
        ttk.Button(bar, text="Refresh", command=self.read).pack(side="left")
        ttk.Button(bar, text="Export …", command=self.export).pack(side="left", padx=4)
        self.where = tk.StringVar(value="reading …")
        ttk.Label(bar, textvariable=self.where, wraplength=620).pack(side="left", padx=8)
        self.text = tk.Text(self.top, font=("TkFixedFont", 10), wrap="none")
        self.text.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.read()

    def _after(self, fn: T.Callable[[], None]) -> None:
        """Back on the Tk thread, unless this window was closed meanwhile."""
        self.win.root.after(0, lambda: fn() if self.top.winfo_exists() else None)

    def read(self) -> None:
        def run() -> None:
            try:
                where, lines = tools.log_tail(self.m)
            except (core.MeshNodeError, OSError) as ex:
                where, lines = f"✗ {core.explain(ex, net=self.m.net)}", []
            self._after(lambda: self.show(where, lines))
        threading.Thread(target=run, daemon=True).start()

    def show(self, where: str, lines: T.List[str]) -> None:
        self.where.set(where)
        self.text.delete("1.0", "end")
        self.text.insert("end", "\n".join(lines))
        self.text.see("end")

    def export(self) -> None:
        name = f"tinc-{self.m.net}-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.txt"
        path = filedialog.asksaveasfilename(parent=self.top, title="Export log", initialfile=name,
                                            defaultextension=".txt", confirmoverwrite=False)
        if not path:
            return
        pings = [r for rs in self.win.pings.values() for r in rs] if self.win.m.net == self.m.net else []

        def run() -> None:
            try:
                said = f"✓ saved {tools.export(self.m, path, core.status(self.m), pings)}"
            except (core.MeshNodeError, OSError) as ex:
                said = f"✗ {core.explain(ex, net=self.m.net)}"
            self._after(lambda: self.where.set(said))
        threading.Thread(target=run, daemon=True).start()


def _visible(w: T.Union[tk.Tk, tk.Toplevel]) -> bool:
    return bool(w.winfo_exists()) and w.state() not in ("iconic", "withdrawn")


class Sampler:
    """The only one here that asks tinc for the speed, once a second at most. While the window is minimized it does not
    ask at all."""

    def __init__(self, win: Window) -> None:
        self.win = win
        self._begin()

    def _begin(self) -> None:
        self.net, self.table, self.since = self.win.m.net, speed.Table(), dt.datetime.now().strftime("%H:%M:%S")
        self.error, self.denied = "", False

    def tick(self) -> None:
        started = time.monotonic()
        if self.win.m.net != self.net:   # another network was chosen
            self._begin()
            self.win.draw_speed()
        if not _visible(self.win.root):
            self._again(started)
            return
        m = self.win.m

        def run() -> None:
            look, error, wait = None, "", speed.EVERY
            try:
                look = speed.look(m)
            except core.NoPermission as ex:
                error, wait = core.explain(ex, net=m.net), REFRESH_MS / 1000   # it will hardly change: ask seldom
            except (core.MeshNodeError, OSError) as ex:
                error = str(ex) or "tinc does not answer"
            self.win.root.after(0, lambda: self.take(m, look, error, started, wait))
        threading.Thread(target=run, daemon=True).start()

    def take(self, m: core.Machine, look: T.Optional[speed.Look], error: str, started: float, wait: float) -> None:
        if m.net == self.net == self.win.m.net:   # else the network was changed while tinc answered
            self.error, self.denied = error, wait > speed.EVERY
            if look is not None:
                self.table.add(look)
            self.win.draw_speed()
        self._again(started, wait)

    def _again(self, started: float, wait: T.Optional[float] = None) -> None:
        wait = speed.EVERY if wait is None else wait
        self.win.root.after(max(0, round((started + wait - time.monotonic()) * 1000)), self.tick)


def main(argv: T.Optional[T.List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    net = argv[argv.index("--net") + 1] if "--net" in argv else None
    root = tk.Tk()
    try:
        nets = core.find_nets()
        if not net and nets and len(nets) + len(core.closed_nets()) > 1:   # several: open on the one that is on
            on = [st.net for st in networks.all_states() if st.on and st.net in nets]
            net = on[0] if on else nets[0]
        m = core.machine(net)
    except core.MeshNodeError as ex:
        root.withdraw()
        messagebox.showerror("mesh-node", core.explain(ex, net=net or ""))
        return 2
    Window(root, m)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
