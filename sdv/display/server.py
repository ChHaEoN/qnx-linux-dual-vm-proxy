"""The Display's read-only HTTP service: the two pages and GET /telemetry, on the laptop.

Run from this folder: `py -3 server.py` on Windows, `python3 server.py` elsewhere, then open
http://127.0.0.1:8080/?demo (the seeded demo) or http://127.0.0.1:8080/ (the formal page, which reads telemetry.json).
`--bind` may be given more than once (loopback plus one named IPv4 of this host); nothing listens on 0.0.0.0. The
service answers GET and HEAD only and has no control endpoint: the pages show data, they never send any.

A reader thread checks telemetry.json every 50 ms (telemetry.py's rules) and keeps each field with its own age;
`/telemetry` returns the fresh fields, or 503 when none is fresh. Standard library only; the pages and the schema are
read once at start, and no other file is served.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import telemetry as tm

HERE = Path(__file__).resolve().parent
PORT = 8080
POLL_S = 0.05
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
FRAME_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})", re.ASCII)
MAX_FRAME_ORIGINS = 4
HTML = "text/html; charset=utf-8"
ASSETS: Dict[str, Tuple[str, str]] = {
    "/": ("static/index.html", HTML),
    "/index.html": ("static/index.html", HTML),
    "/cluster": ("static/cluster.html", HTML),
    "/display.js": ("static/display.js", "text/javascript; charset=utf-8"),
    "/laptop.js": ("static/laptop.js", "text/javascript; charset=utf-8"),
    "/cluster.js": ("static/cluster.js", "text/javascript; charset=utf-8"),
    "/laptop.css": ("static/laptop.css", "text/css; charset=utf-8"),
    "/cluster.css": ("static/cluster.css", "text/css; charset=utf-8"),
    "/telemetry-v2.schema.json": ("schema/telemetry-v2.schema.json", "application/schema+json"),
}
REFUSED_METHODS = ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "CONNECT")


def check_bind(text: str) -> ipaddress.IPv4Address:
    """One address to listen on: loopback, private or link-local IPv4, never all interfaces or a public address."""
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an IPv4 address") from None
    if addr in ipaddress.IPv4Network("0.0.0.0/8"):
        raise argparse.ArgumentTypeError(f"{addr} would listen on every interface or none: name this host's IPv4")
    if addr.is_multicast or addr.is_reserved:
        raise argparse.ArgumentTypeError(f"{addr} is a multicast, broadcast or reserved address")
    if not (addr.is_loopback or addr.is_private or addr.is_link_local):
        raise argparse.ArgumentTypeError(f"{addr} is a public address: this service is for a private demo network only")
    return addr


def check_frame_origin(text: str) -> str:
    """One origin whose page may show these pages in a frame: a page the browser's own host serves, by its exact port."""
    m = FRAME_ORIGIN.fullmatch(text)
    if m is None or int(m.group(1)) > 65535:
        raise argparse.ArgumentTypeError(f"{text!r} is not http://127.0.0.1:PORT or http://localhost:PORT")
    return text


def csp_for(origins: List[str]) -> str:
    """CSP, with frame-ancestors naming these origins in place of 'none' when there are any."""
    return CSP.replace("frame-ancestors 'none'", "frame-ancestors " + " ".join(origins)) if origins else CSP


class State:
    """The telemetry state the reader writes and every listener reads, behind one lock."""

    def __init__(self, path: Path, wall: Callable[[], float] = time.time) -> None:
        self.path, self.wall = path, wall            # `wall`: the clock the writer of `path` stamps its records with
        self.lock = threading.Lock()
        self.telemetry = tm.Telemetry()
        self.stop = threading.Event()
        self._last: Optional[bytes] = None

    def read_once(self) -> Optional[str]:
        try:
            with self.path.open("rb") as f:
                raw = f.read(tm.MAX_BYTES + 1)
        except OSError:
            return None  # no file yet, or the writer's rename in progress on Windows: the fields age out
        if raw == self._last:
            return "unchanged"
        self._last = raw
        with self.lock:
            return self.telemetry.ingest(raw, self.wall(), time.monotonic())

    def run_reader(self) -> None:
        while not self.stop.is_set():
            self.read_once()
            self.stop.wait(POLL_S)

    def snapshot(self) -> Tuple[int, bytes]:
        with self.lock:
            status, body = self.telemetry.snapshot(time.monotonic(), self.wall())
        return status, json.dumps(body, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def load_assets(root: Path) -> Dict[str, Tuple[bytes, str]]:
    return {route: ((root / rel).read_bytes(), mime) for route, (rel, mime) in ASSETS.items()}


class Handler(BaseHTTPRequestHandler):
    server_version = "sdv-display"
    sys_version = ""
    timeout = 5

    def _send(self, status: int, mime: str, body: bytes, with_body: bool, extra: Optional[List[Tuple[str, str]]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", self.server.app.csp)  # type: ignore[attr-defined]
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in extra or []:
            self.send_header(k, v)
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def _serve(self, with_body: bool) -> None:
        path = urlsplit(self.path).path
        app = self.server.app  # type: ignore[attr-defined]
        # only a Host the service was bound under: a page on another site whose name a resolver re-points at this
        # address (DNS rebinding) sends its own name and is refused
        if (self.headers.get("Host") or "").strip().lower() not in app.hosts:
            self._send(403, "text/plain; charset=utf-8", b"host not served\n", with_body)
            return
        if path == "/telemetry":
            status, body = app.state.snapshot()
            self._send(status, "application/json", body, with_body)
            return
        asset = app.assets.get(path)
        if asset is None:
            self._send(404, "text/plain; charset=utf-8", b"not found\n", with_body)
            return
        self._send(200, asset[1], asset[0], with_body)

    def do_GET(self) -> None:
        self._serve(True)

    def do_HEAD(self) -> None:
        self._serve(False)

    def _refuse(self) -> None:
        self._send(405, "text/plain; charset=utf-8", b"read only\n", True, [("Allow", "GET, HEAD")])

    def send_error(self, code: int, message: Optional[str] = None, explain: Optional[str] = None) -> None:
        # http.server's own answers (a malformed request, an over-long line, an unknown method) carry the same headers
        # as every other; an unknown method (its 501, e.g. PROPFIND or a lower-case "get") is refused like the listed ones
        self.close_connection = True
        if code == 501:
            self._refuse()
            return
        self._send(code, "text/plain; charset=utf-8", f"{code}\n".encode("ascii"), self.command != "HEAD")

    def log_message(self, format: str, *args: object) -> None:
        pass


for _m in REFUSED_METHODS:
    setattr(Handler, "do_" + _m, Handler._refuse)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second socket bind a port already in use, so a second copy of this service would
    # share the port without an error; exclusive use makes that bind fail instead. Elsewhere it only skips TIME_WAIT.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class App:
    def __init__(self, state: State, assets: Dict[str, Tuple[bytes, str]], csp: str = CSP) -> None:
        self.state = state
        self.assets = assets
        self.csp = csp
        self.hosts: Set[str] = set()   # the Host values served: each bound address with its port, and localhost's


def make_servers(app: App, binds: List[ipaddress.IPv4Address], port: int) -> List[Server]:
    servers: List[Server] = []
    try:
        for addr in binds:
            srv = Server((str(addr), port), Handler)
            srv.app = app  # type: ignore[attr-defined]
            servers.append(srv)
            names = [str(addr)] + (["localhost"] if addr.is_loopback else [])
            for name in names:
                app.hosts.add(f"{name}:{srv.server_port}")
                if srv.server_port == 80:
                    app.hosts.add(name)   # a browser leaves the default port out of Host
    except OSError:
        for srv in servers:
            srv.server_close()
        raise
    return servers


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Read-only Display service.")
    p.add_argument("--bind", type=check_bind, action="append",
                   help="an IPv4 of this host to listen on; repeat for loopback and one LAN address (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument("--file", type=Path, default=Path("telemetry.json"), help="the input record (default ./telemetry.json)")
    p.add_argument("--frame-origin", type=check_frame_origin, action="append", default=[],
                   help="http://127.0.0.1:PORT or http://localhost:PORT whose page may show these in a frame; repeat for more (default none)")
    args = p.parse_args(argv)
    if not 1 <= args.port <= 65535:
        p.error("--port must be 1..65535")
    if len(args.frame_origin) > MAX_FRAME_ORIGINS:
        p.error(f"--frame-origin is given more than {MAX_FRAME_ORIGINS} times")
    binds = list(dict.fromkeys(args.bind or [ipaddress.IPv4Address("127.0.0.1")]))
    state = State(args.file)
    app = App(state, load_assets(HERE), csp_for(args.frame_origin))
    try:
        servers = make_servers(app, binds, args.port)
    except OSError as e:
        print(f"server: cannot listen: {e}", file=sys.stderr)
        return 2
    reader = threading.Thread(target=state.run_reader, name="telemetry-reader", daemon=True)
    reader.start()
    threads = [threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True) for s in servers]
    for t in threads:
        t.start()
    for addr, s in zip(binds, servers):
        print(f"server: read only on http://{addr}:{s.server_port}/  (demo: /?demo, cluster: /cluster)", flush=True)
    print(f"server: input {args.file.resolve()}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        state.stop.set()
        for s in servers:
            s.shutdown()
            s.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
