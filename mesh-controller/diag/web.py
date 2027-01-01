#!/usr/bin/env python3
"""tdiag web: live view of a tinc mesh in the browser (standard library only).

    mesh-controller web ACCESS [--port 8790] [--interval 2]

Listens on 127.0.0.1 only. Endpoints:
    /             the page (diag/web/index.html)
    /buildinfo    fingerprint: mesh-controller commit, each host's tincd sha256 -> dist + mesh-tinc commit
    /api/state    the current state as JSON (same schema as `tdiag snapshot --json`)
    /api/events   Server-Sent Events: one `state` event per change
    /api/history  recorded changes as JSON (?since=10m|2h|epoch|ISO, default 1d; ?limit=N, default 200)
It records the history (diag/history.py) while it holds the history lock.
Read-only: nothing here changes a host.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import queue
import signal
import sys
import threading
import typing as T
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import history  # noqa: E402
import tdiag  # noqa: E402

PAGE = os.path.join(HERE, "web", "index.html")


class Hub:
    """Latest state + subscribers that get every change."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state = b"{}"
        self.subs: T.List["queue.Queue[bytes]"] = []

    def publish(self, state: T.Dict[str, T.Any]) -> None:
        data = json.dumps(state, ensure_ascii=False).encode("utf-8")
        with self.lock:
            if data == self.state:
                return
            self.state = data
            for q in self.subs:
                q.put(data)

    def subscribe(self) -> "queue.Queue[bytes]":
        q: "queue.Queue[bytes]" = queue.Queue()
        with self.lock:
            self.subs.append(q)
            q.put(self.state)
        return q

    def unsubscribe(self, q: "queue.Queue[bytes]") -> None:
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)


def make_handler(hub: Hub, net: str = "") -> T.Type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: T.Any) -> None:  # quiet
            pass

        def send(self, code: int, ctype: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            path = url.path
            if path in ("/", "/index.html"):
                with open(PAGE, "rb") as file:
                    self.send(200, "text/html; charset=utf-8", file.read())
            elif path in ("/buildinfo", "/api/buildinfo"):
                with hub.lock:
                    state = json.loads(hub.state or b"{}")
                body = json.dumps(tdiag.buildinfo(state) if state.get("hosts") else {"error": "no state yet"},
                                  indent=1, ensure_ascii=False).encode("utf-8")
                self.send(200, "application/json; charset=utf-8", body)
            elif path == "/api/state":
                with hub.lock:
                    body = hub.state
                self.send(200, "application/json; charset=utf-8", body)
            elif path == "/api/history":
                q = urllib.parse.parse_qs(url.query)
                try:
                    since = history.parse_when(q.get("since", ["1d"])[0])
                    limit = max(1, min(5000, int(q.get("limit", ["200"])[0])))
                except ValueError as e:
                    self.send(400, "text/plain; charset=utf-8", f"{e}\n".encode("utf-8"))
                    return
                evs = [e for e in history.read(tdiag.DIAG_ROOT, net, since) if e["type"] not in ("start", "stop")]
                body = json.dumps({"schema": history.HISTORY_SCHEMA, "net": net, "events": evs[-limit:]},
                                  ensure_ascii=False).encode("utf-8")
                self.send(200, "application/json; charset=utf-8", body)
            elif path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                q = hub.subscribe()
                try:
                    while True:
                        try:
                            data = q.get(timeout=15)
                            self.wfile.write(b"event: state\ndata: " + data + b"\n\n")
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    hub.unsubscribe(q)
            else:
                self.send(404, "text/plain; charset=utf-8", b"not found\n")

    return Handler


def main(argv: T.Optional[T.List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("access")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--ping-every", type=int, default=30, help="VPN ping at most every N s (0 = never)")
    args = ap.parse_args(argv)
    acc, errors = tdiag.load_access(args.access)
    for e in errors:
        print(f"✗ {e}", file=sys.stderr)
    if errors:
        return 2
    acc.ping_every = max(0, args.ping_every)
    hub = Hub()
    # bind first: a port in use must fail before any ssh stream or history recorder starts
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(hub, acc.net))
    server.daemon_threads = True
    rec = history.Recorder(tdiag.DIAG_ROOT, acc.net, "web")

    def on_change(state: T.Dict[str, T.Any]) -> None:
        rec.observe(state)
        hub.publish(state)

    live = tdiag.Live(acc, args.interval, on_change)
    hub.publish(live.state())
    live.start()
    print(f"tdiag web: http://127.0.0.1:{args.port}/  (net {acc.net}, {len(acc.targets)} hosts, every {args.interval:g} s)",
          flush=True)
    def on_term(signum: int, frame: T.Any) -> None:
        raise KeyboardInterrupt  # kill <pid> ends like Ctrl-C: ssh closed, history "stop" written

    signal.signal(signal.SIGTERM, on_term)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        live.close()
        rec.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
