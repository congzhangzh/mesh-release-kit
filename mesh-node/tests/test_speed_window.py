"""Ping and speed in the main window's one table; skipped where there is no display (xvfb-run gives one). Runs on the Mac
and on Windows too: the window is the real one, everything below it is made up."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import typing as T
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))
from mesh_node import core, speed, tools  # noqa: E402
from desktop import open_root  # noqa: E402
from test_speed import MBIT, count  # noqa: E402

SUM = "all computers"


def peer(name: str, path: str = "IPv4 · UDP") -> core.Peer:
    return core.Peer(name, path, "192.0.2.1 port 655", "00da", 10.0, {})


class OneTableTest(unittest.TestCase):
    """A second lasts 20 ms: ``look`` counts a second for each look. The status is read every 60 ms."""

    def setUp(self) -> None:
        self.root = open_root(self)
        self.addCleanup(self.shut)
        from mesh_node import window
        self.window = window
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = core.Machine("Linux", "mesh", tmp.name, ["tinc"], [])
        self.looks, self.reads, self.process = 0, 0, "1"
        self.error: T.Optional[Exception] = None
        self.denied = self.stopped = self.closed = False
        self.peers = [peer("all"), peer("hub")]
        self.nodes: T.Dict[str, T.Callable[[int], T.Tuple[speed.Counters, bool]]] = {
            "hub": lambda n: (count(up=n * MBIT, down=2 * n * MBIT), True), "all": lambda n: (count(up=5 * MBIT), False)}
        for target, new in (("speed.look", self.look), ("speed.EVERY", 0.02), ("window.REFRESH_MS", 60),
                            ("core.status", self.status), ("core.shadowed", lambda m, t: []), ("core.own_text", lambda m: ""),
                            ("core.history", lambda m: []), ("core.pathorder_supported", lambda m: None),
                            ("networks.all_states", lambda s: []), ("networks.unfinished", lambda s: None),
                            ("networks.running_words", lambda m, s: "running"), ("tools.known_peers", lambda m: ["hub", "all"])):
            p = mock.patch("mesh_node." + target, new)
            p.start()
            self.addCleanup(p.stop)

    def shut(self) -> None:
        while True:   # a running read ends into the live window; then no timer is left that could start another one
            self.until(lambda: threading.active_count() == 1)
            for timer in self.root.tk.splitlist(self.root.tk.call("after", "info")):
                self.root.after_cancel(timer)
            if threading.active_count() == 1:
                break
        self.root.destroy()

    def status(self, m: core.Machine) -> core.Status:
        self.reads += 1
        if self.closed:
            raise core.NoPermission("no permission to look in it")
        return core.Status(m.net, not (self.denied or self.stopped), "tinc 1.1", "any", "tinc's default", "me",
                           [] if self.denied or self.stopped else list(self.peers), denied=self.denied)

    def look(self, m: core.Machine, command: str = "") -> speed.Look:
        self.looks += 1
        if self.error:
            raise self.error
        return speed.Look(float(self.looks), self.process, {n: f(self.looks) for n, f in self.nodes.items()})

    def until(self, what: T.Callable[[], bool], limit: float = 8, must: bool = True) -> None:
        """Run Tk's own loop (the threads call back into it) until ``what`` is true."""
        deadline, seen = time.monotonic() + limit, []

        def look() -> None:
            if what():
                seen.append(True)   # asked once: the loop may go on a little after quit, and it may be over by then
            if seen or time.monotonic() > deadline:
                self.root.quit()
            else:
                self.root.after(2, look)
        self.root.after(0, look)
        self.root.mainloop()
        if must:
            self.assertTrue(seen)

    def open(self) -> T.Any:
        w = self.window.Window(self.root, self.m)
        self.until(lambda: w.peers.exists("hub") and w.peers.set("hub", "now") == "↑ 1.00 ↓ 2.00" and self.reads > 1)
        return w

    def more(self, looks: int = 3, reads: int = 2) -> None:
        n, r = self.looks + looks, self.reads + reads
        self.until(lambda: self.looks >= n and self.reads >= r)

    # -- what is in it

    def test_one_row_per_computer_and_one_for_all(self) -> None:
        w = self.open()
        self.assertEqual(w.peers.get_children(), ("all", "hub", SUM))   # a computer may be called "all"
        self.assertEqual([w.peers.item(i, "text") for i in w.peers.get_children()], ["all (away)", "hub", SUM])
        self.assertEqual(w.peers.set("hub", "path"), "IPv4 · UDP")
        self.assertEqual(w.peers.set("hub", "5 min"), "-")
        self.assertEqual((w.peers.set(SUM, "now"), w.peers.set(SUM, "fastest")), ("↑ 1.00 ↓ 2.00",) * 2)
        self.assertEqual((w.peers.set(SUM, "path"), w.peers.set(SUM, "ping")), ("", ""))
        self.until(lambda: w.peers.set("hub", "1 min") == "↑ 1.00 ↓ 2.00")
        self.assertRegex(w.peers.set("hub", "total"), r"^↑ [\d.]+ MB ↓ [\d.]+ MB$")

    def test_what_is_said_under_it(self) -> None:
        w = self.open()
        self.assertRegex(w.speed_note.get(), r"^↑ up ↓ down in Mbit/s · now: the last 5 s · fastest 5 s since \d\d:\d\d:\d\d · "
                                             r"total since tinc started · 1 min known in \d+ s$")
        self.until(lambda: " · 5 min known in " in w.speed_note.get())
        self.until(lambda: w.speed_note.get().endswith("since tinc started"))

    def test_the_first_columns_are_seen(self) -> None:
        self.peers = [peer(f"pc{i}") for i in range(7)] + [peer("hub")]
        w = self.open()
        self.assertEqual(w.peer_box.winfo_reqwidth(), 960)    # the wide table does not widen the window
        self.root.geometry("980x800")   # its smallest size
        self.until(lambda: self.root.winfo_width() == 980 and w.peers.winfo_width() > 900)
        x, _, width, _ = w.peers.bbox("hub", "now")
        self.assertLessEqual(x + width, w.peers.winfo_width())
        self.assertNotEqual(w.peers.bbox(SUM), "")           # the last row too, with nine computers
        self.assertLess(w.peers.xview()[1], 1)               # and there is more to the right

    # -- what a refresh leaves alone

    def test_a_refresh_changes_cells_only(self) -> None:
        self.peers = [peer(f"pc{i:02}") for i in range(20)] + [peer("hub")]
        w = self.open()
        w.pings["hub"] = [tools.Ping("hub", "192.0.2.1", 9.0)]
        w._ping_row("hub")
        ping = w.peers.set("hub", "ping")
        self.assertIn("9", ping)
        w.peers.selection_set("hub")
        w.peers.yview_moveto(0.4)
        w.peers.xview_moveto(0.2)
        self.root.update_idletasks()
        at = (w.peers.yview(), w.peers.xview())
        self.assertGreater(min(at[0][0], at[1][0]), 0)
        gone, seen = [], set()
        with mock.patch.object(w.peers, "delete", lambda *i: gone.extend(i)):
            for _ in range(30):
                self.more(1, 0)
                seen.add((w.peers.set("hub", "now"), w.peers.set("hub", "ping"), w.peers.selection(), w.peers.yview(), w.peers.xview()))
            self.more()
        self.assertEqual(seen, {("↑ 1.00 ↓ 2.00", ping, ("hub",), *at)})
        self.assertEqual(gone, [])

    def test_a_new_computer_and_one_that_went(self) -> None:
        w = self.open()
        w.peers.selection_set("hub")
        w.pings["cell"] = [tools.Ping("cell", "192.0.2.1", 1, 1, [7.5])]   # from before it went
        self.peers.insert(1, peer("cell"))
        self.until(lambda: w.peers.get_children() == ("all", "cell", "hub", SUM))
        self.assertEqual(w.peers.set("cell", "now"), "-")     # no look has met it yet
        self.assertIn("7.5", w.peers.set("cell", "ping"))
        self.peers.pop(1)
        self.until(lambda: w.peers.get_children() == ("all", "hub", SUM))
        self.assertEqual(w.peers.selection(), ("hub",))

    # -- ping

    def test_the_last_row_is_never_pinged(self) -> None:
        w, asked = self.open(), []
        with mock.patch.object(tools, "ping", lambda m, names: asked.extend(names) or [tools.Ping(names[0], "192.0.2.1", 9.0)]):
            w.peers.selection_set(SUM)
            w.ping(w.peers.selection())
            self.assertIn("select a peer", w.msg.get())
            w.ping(w.peers.get_children())
            self.until(lambda: not w.pinging)
        self.assertEqual((sorted(asked), w.peers.set(SUM, "ping")), (["all", "hub"], ""))

    # -- away, no answer, no right

    def test_away_keeps_its_row_and_total(self) -> None:
        w = self.open()
        self.peers.pop()
        del self.nodes["hub"]                                 # tinc does not name it any more
        self.until(lambda: w.peers.item("hub", "text") == "hub (away)" and w.peers.set("hub", "path") == "-")
        self.assertRegex(w.peers.set("hub", "total"), r"^↑ [\d.]+ MB ↓ [\d.]+ MB$")
        self.until(lambda: w.peers.set("hub", "now") == "↑ 0 ↓ 0")
        self.assertEqual(w.peers.get_children(), ("all", "hub", SUM))

    def test_tinc_does_not_answer(self) -> None:
        w = self.open()
        w.peers.selection_set("hub")
        self.stopped, self.error = True, core.MeshNodeError("tinc does not answer: no pid file")
        self.until(lambda: w.speed_note.get() == "✗ No speeds: tinc does not answer: no pid file")
        self.assertEqual({w.peers.set(i, c) for i in w.peers.get_children() for c in self.window.SPEED_COLS}, {"-"})
        self.until(lambda: w.peers.set("hub", "path") == "-")
        self.assertEqual((w.peers.get_children(), w.peers.selection()), (("all", "hub", SUM), ("hub",)))
        self.process, self.error, self.stopped = "2", None, False
        self.until(lambda: w.peers.set("hub", "now") == "↑ 1.00 ↓ 2.00")

    def test_without_the_right_to_look(self) -> None:
        self.denied, self.error = True, core.NoPermission("no permission to look at tinc")
        w = self.window.Window(self.root, self.m)
        with mock.patch.object(self.window, "REFRESH_MS", 5000):
            self.until(lambda: w.speed_note.get() == "✗ No speeds: no permission to look at tinc")
            self.until(lambda: w.peers.get_children() == ("hub", "all", SUM))
            self.assertEqual((w.peers.set("hub", "path"), w.peers.set("hub", "now")), ("?", "-"))
            n = self.looks
            self.until(lambda: False, 0.3, must=False)
            self.assertEqual(self.looks, n)                   # not once a second

    def test_the_folder_closes(self) -> None:
        w = self.open()
        self.closed = True
        self.until(lambda: w.head.get() == "mesh: no permission to look")
        self.more(3, 0)                                       # the sampler still knows them: no old row comes back
        self.assertEqual(w.peers.get_children(), ())

    # -- when it asks

    def test_the_speeds_do_not_wait_for_a_refresh(self) -> None:
        w = self.open()
        with mock.patch.object(self.window, "REFRESH_MS", 60_000):
            self.until(lambda: False, 0.3, must=False)        # the refresh that was already set
            reads, total = self.reads, w.peers.set("hub", "total")
            self.until(lambda: w.peers.set("hub", "total") != total)
            self.assertEqual(self.reads, reads)

    def test_minimized_it_does_not_ask(self) -> None:
        self.open()
        self.root.withdraw()
        self.until(lambda: threading.active_count() == 1)
        n = self.looks
        self.until(lambda: False, 0.3, must=False)
        self.assertEqual(self.looks, n)
        self.root.deiconify()
        self.until(lambda: self.looks > n + 2)

    def test_another_network_starts_again(self) -> None:
        w = self.open()
        self.until(lambda: w.peers.set("hub", "1 min") != "-")
        home = core.Machine("Linux", "home", self.m.conf, ["tinc"], [])
        w.nets.insert("", "end", iid="home")
        w.nets.selection_set("home")
        with mock.patch.object(core, "machine", lambda net, system: home):
            w.choose_net()
        w.draw_speed()                                        # before anything of the new one was read: nothing of the old one
        self.assertEqual(w.peers.get_children(), ())
        w.listed = ["hub"]                                    # its status is there, its speeds are not
        w.draw_speed()
        self.assertEqual((w.peers.set("hub", "total"), w.sampler.net), ("-", "mesh"))
        self.until(lambda: w.sampler.net == "home" and w.peers.set("hub", "now") == "↑ 1.00 ↓ 2.00")
        self.assertEqual(w.peers.set("hub", "1 min"), "-")


if __name__ == "__main__":
    unittest.main()
