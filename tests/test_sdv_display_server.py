"""The Display's read-only HTTP service (sdv/display/server.py), on real loopback sockets.

Each test starts the service's own servers on 127.0.0.1 with an ephemeral port and drives its reader by hand
(State.read_once), so no test waits on the 50 ms poll. Records are written with times taken from the real clock just
before, since the service ages them on time.time() and time.monotonic().

What this does NOT show: a second host on a LAN (only loopback addresses are bound here), the pages' own behaviour
(test_sdv_display_pages.py and the browser), or any timing figure.
"""
import argparse
import http.client
import ipaddress
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DISPLAY = HERE.parent / "sdv" / "display"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(DISPLAY) not in sys.path:
    sys.path.insert(0, str(DISPLAY))
import server as srv  # noqa: E402
import telemetry as tm  # noqa: E402

sys.dont_write_bytecode = _saved

LOOPBACK = ipaddress.IPv4Address("127.0.0.1")


def record(seq=1, source="test", **values):
    t = time.time()
    r = {"schema_version": 2, "seq": seq, "source": source, "timestamp": t}
    r.update(values)
    r["sampled_at"] = {k: t for k in values}
    return json.dumps(r).encode()


class Running:
    """The service's servers on loopback, with the reader left to the test."""

    def __init__(self, tmp_path, binds=(LOOPBACK,)):
        self.file = tmp_path / "telemetry.json"
        self.state = srv.State(self.file)
        self.app = srv.App(self.state, srv.load_assets(DISPLAY))
        self.servers = srv.make_servers(self.app, list(binds), 0)
        self.threads = [threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True) for s in self.servers]
        for t in self.threads:
            t.start()

    def write(self, data):
        self.file.write_bytes(data)
        return self.state.read_once()

    def request(self, method, path, index=0, body=None, headers=None):
        host, port = self.servers[index].server_address[:2]
        c = http.client.HTTPConnection(host, port, timeout=5)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            c.close()

    def close(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()


@pytest.fixture
def svc(tmp_path):
    r = Running(tmp_path)
    yield r
    r.close()


# --- binding ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["127.0.0.1", "127.0.0.2", "192.0.2.10", "198.51.100.7", "169.254.10.20"])
def test_bind_accepts_loopback_private_and_link_local(text):
    assert srv.check_bind(text) == ipaddress.IPv4Address(text)


# "This network", multicast, reserved and public addresses are built from their integers: tests/test_no_real_identifiers.py
# allows no address literal under tests/ outside the documentation and private ranges, and these are refused because they
# are outside them.
OUTSIDE = [str(ipaddress.IPv4Address(n)) for n in (0x00010203, 0xE0000001, 0xF0000001, 0x08080808)]


@pytest.mark.parametrize("text", [
    "0.0.0.0", "255.255.255.255",      # every interface, the limited broadcast
    *OUTSIDE,                          # this network, multicast, reserved, public
    "::1", "localhost", "", "127.0.0.1 ", "127.1",
])
def test_bind_refuses_everything_else(text):
    with pytest.raises(argparse.ArgumentTypeError):
        srv.check_bind(text)


def test_main_refuses_all_interfaces_before_listening(capsys):
    with pytest.raises(SystemExit) as e:
        srv.main(["--bind", "0.0.0.0"])
    assert e.value.code == 2
    assert "every interface" in capsys.readouterr().err


@pytest.mark.parametrize("port", ["0", "65536"])
def test_main_refuses_a_port_out_of_range(port):
    with pytest.raises(SystemExit) as e:
        srv.main(["--port", port])
    assert e.value.code == 2


# --- routes and headers -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("route", sorted(srv.ASSETS))
def test_every_page_and_asset_is_served_with_the_safety_headers(svc, route):
    status, h, body = svc.request("GET", route)
    rel, mime = srv.ASSETS[route]
    assert status == 200
    assert body == (DISPLAY / rel).read_bytes()
    assert h["content-type"] == mime
    assert h["cache-control"] == "no-store"
    assert h["x-content-type-options"] == "nosniff"
    assert h["content-security-policy"] == srv.CSP
    assert h["referrer-policy"] == "no-referrer"


def test_csp_forbids_inline_code_and_other_origins():
    parts = dict(p.strip().split(" ", 1) for p in srv.CSP.split(";"))
    assert parts["default-src"] == "'none'"
    assert parts["script-src"] == "'self'"
    assert parts["style-src"] == "'self'"
    assert parts["connect-src"] == "'self'"
    assert parts["form-action"] == "'none'"
    assert parts["frame-ancestors"] == "'none'"
    assert "unsafe" not in srv.CSP


def test_the_frame_origins_replace_none_and_nothing_else():
    assert srv.csp_for([]) == srv.CSP
    two = srv.csp_for(["http://127.0.0.1:8200", "http://localhost:8201"])
    assert two == srv.CSP[:-len("'none'")] + "http://127.0.0.1:8200 http://localhost:8201"


FRAME_BAD = ["*", "", "'self'", "http://127.0.0.1", "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://127.0.0.1:080", "http://127.0.0.1:*",
             "http://127.0.0.1:8200/", "http://127.0.0.1:8200 *", "http://127.0.0.1:8200;", "http://127.0.0.1:8200\r\nX: y", "http://127.0.0.1:8200\n",
             "http://192.0.2.10:8200", "http://localhost.example:8200", "https://127.0.0.1:8200", "HTTP://127.0.0.1:8200", "http://u@localhost:8200"]


@pytest.mark.parametrize("text", FRAME_BAD)
def test_a_frame_origin_is_a_page_of_the_same_host_by_its_port(text, capsys):
    assert srv.check_frame_origin("http://127.0.0.1:8200") and srv.check_frame_origin("http://localhost:65535")
    with pytest.raises(SystemExit) as e:
        srv.main(["--frame-origin", text])
    assert e.value.code == 2 and "--frame-origin" in capsys.readouterr().err


def test_the_service_answers_with_the_frame_origins_it_was_given(svc):
    svc.servers[0].app.csp = srv.csp_for(["http://127.0.0.1:8200"])
    for method, path in (("GET", "/"), ("GET", "/telemetry"), ("GET", "/none"), ("POST", "/")):
        assert svc.request(method, path)[1]["content-security-policy"].endswith("; frame-ancestors http://127.0.0.1:8200")


@pytest.mark.parametrize("path", ["/cluster?demo", "/?demo&seed=7", "/telemetry?x=1"])
def test_a_query_string_does_not_change_the_route(svc, path):
    status, _, _ = svc.request("GET", path)
    assert status in (200, 503)


@pytest.mark.parametrize("path", ["/server.py", "/static/index.html", "/../server.py", "/%2e%2e/server.py", "/telemetry.json",
                                  "/samples/valid/v2-full.json", "/mapping.yaml", "/favicon.ico"])
def test_nothing_outside_the_list_is_served(svc, path):
    status, _, body = svc.request("GET", path)
    assert status == 404
    assert body == b"not found\n"


@pytest.mark.parametrize("method", srv.REFUSED_METHODS)
def test_every_other_method_is_refused(svc, method):
    # CONNECT goes without a body: http.client reads its answer to the close, and Windows resets a socket closed with
    # an unread body under it
    status, h, body = svc.request(method, "/telemetry", body=None if method == "CONNECT" else b'{"speed_kmh": 1}')
    assert status == 405
    assert h["allow"] == "GET, HEAD"
    assert body == b"read only\n"


SAFETY = {"cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer"}


@pytest.mark.parametrize("method", ["PROPFIND", "get", "BREW"])
def test_an_unlisted_method_is_refused_like_the_listed_ones(svc, method):
    status, h, body = svc.request(method, "/telemetry")
    assert status == 405 and h["allow"] == "GET, HEAD" and body == b"read only\n"
    assert {k: h[k] for k in SAFETY} == SAFETY and h["content-security-policy"] == srv.CSP


def test_a_malformed_request_is_answered_with_the_safety_headers(svc):
    host, port = svc.servers[0].server_address[:2]
    with socket.create_connection((host, port), timeout=5) as c:
        c.sendall(b"GET /a b HTTP/1.1\r\nHost: x\r\n\r\n")
        raw = b""
        while chunk := c.recv(4096):
            raw += chunk
    head = raw.split(b"\r\n\r\n", 1)[0].decode("ascii").lower()
    assert head.startswith("http/1.0 400") or head.startswith("http/1.1 400")
    for k, v in SAFETY.items():
        assert f"{k}: {v}" in head
    assert "content-security-policy: default-src 'none'" in head


@pytest.mark.parametrize("host", ["evil.example", "evil.example:{port}", "127.0.0.2:{port}", "127.0.0.1:1", ""])
def test_a_host_the_service_was_not_bound_under_is_refused(svc, host):
    port = svc.servers[0].server_port
    status, h, body = svc.request("GET", "/telemetry", headers={"Host": host.format(port=port)})
    assert status == 403 and body == b"host not served\n"
    assert {k: h[k] for k in SAFETY} == SAFETY


@pytest.mark.parametrize("host", ["127.0.0.1:{port}", "localhost:{port}", "LOCALHOST:{port}"])
def test_the_bound_address_and_localhost_are_served(svc, host):
    port = svc.servers[0].server_port
    assert svc.request("GET", "/cluster", headers={"Host": host.format(port=port)})[0] == 200


def test_head_sends_the_headers_and_no_body(svc):
    status, h, body = svc.request("HEAD", "/cluster")
    assert status == 200
    assert int(h["content-length"]) == len((DISPLAY / "static" / "cluster.html").read_bytes())
    assert body == b""


def test_the_service_has_no_route_that_takes_data():
    assert set(srv.ASSETS) | {"/telemetry"} == {"/", "/index.html", "/cluster", "/display.js", "/laptop.js", "/cluster.js",
                                                 "/laptop.css", "/cluster.css", "/telemetry-v2.schema.json", "/telemetry"}
    for m in srv.REFUSED_METHODS:
        assert getattr(srv.Handler, "do_" + m) is srv.Handler._refuse


# --- /telemetry ---------------------------------------------------------------------------------------------------

def test_no_file_gives_503_with_nothing_in_it(svc):
    assert svc.state.read_once() is None
    status, h, body = svc.request("GET", "/telemetry")
    assert status == 503
    assert h["content-type"] == "application/json"
    assert json.loads(body) == {"schema_version": 2, "error": "no-fresh-data", "stale": []}


def test_a_fresh_record_is_served_with_its_ages(svc):
    assert svc.write(record(speed_kmh=12.5, gear="D", estop="released")) == "accepted"
    status, _, body = svc.request("GET", "/telemetry")
    b = json.loads(body)
    assert status == 200
    assert (b["speed_kmh"], b["gear"], b["estop"]) == (12.5, "D", "released")
    assert set(b["age_ms"]) == {"speed_kmh", "gear", "estop"}
    assert all(0 <= a < 1500 for a in b["age_ms"].values())
    assert "battery_pct" not in b and "orin_c" not in b
    assert b["source"] == "test" and b["seq"] == 1


def test_unchanged_bytes_are_not_read_twice(svc):
    data = record(speed_kmh=3.0)
    assert svc.write(data) == "accepted"
    assert svc.state.read_once() == "unchanged"
    assert svc.state.telemetry.counts.get("accepted") == 1


def test_a_malformed_file_keeps_nothing_new_and_is_counted(svc):
    assert svc.write(b'{"schema_version": 2, "seq": ') == "not-json"
    status, _, _ = svc.request("GET", "/telemetry")
    assert status == 503


def test_a_record_too_old_on_arrival_gives_503(svc):
    t = time.time() - 2.0
    old = json.dumps({"schema_version": 2, "seq": 1, "source": "test", "timestamp": t, "speed_kmh": 5.0,
                      "sampled_at": {"speed_kmh": t}}).encode()
    assert svc.write(old) == "accepted"
    status, _, body = svc.request("GET", "/telemetry")
    assert status == 503
    assert "speed_kmh" in json.loads(body)["stale"]


def test_a_value_is_dropped_once_it_is_older_than_the_limit(svc):
    assert svc.write(record(speed_kmh=7.0)) == "accepted"
    assert svc.request("GET", "/telemetry")[0] == 200
    time.sleep(tm.MAX_AGE_S + 0.1)
    status, _, body = svc.request("GET", "/telemetry")
    assert status == 503
    assert json.loads(body)["stale"] == ["speed_kmh"]


def test_the_body_is_ascii_json_whatever_the_source_text(svc):
    assert svc.write(record(source="replay:seed=1", speed_kmh=1.0)) == "accepted"
    _, _, body = svc.request("GET", "/telemetry")
    body.decode("ascii")
    assert json.loads(body)["source"] == "replay:seed=1"


# --- several clients, several addresses ---------------------------------------------------------------------------

def test_two_clients_read_the_same_record(svc):
    assert svc.write(record(seq=41, speed_kmh=8.25, gear="D")) == "accepted"
    out = []

    def get():
        out.append(json.loads(svc.request("GET", "/telemetry")[2]))

    threads = [threading.Thread(target=get) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(out) == 2
    assert out[0]["seq"] == out[1]["seq"] == 41
    assert out[0]["speed_kmh"] == out[1]["speed_kmh"] == 8.25


def test_two_binds_serve_one_state(tmp_path):
    try:
        r = Running(tmp_path, binds=(LOOPBACK, ipaddress.IPv4Address("127.0.0.2")))
    except OSError as e:
        pytest.skip(f"this host cannot bind a second loopback address: {e}")
    try:
        assert r.write(record(seq=5, speed_kmh=2.5)) == "accepted"
        a = json.loads(r.request("GET", "/telemetry", 0)[2])
        b = json.loads(r.request("GET", "/telemetry", 1)[2])
        assert r.servers[0].server_address[0] == "127.0.0.1"
        assert r.servers[1].server_address[0] == "127.0.0.2"
        assert a["seq"] == b["seq"] == 5
    finally:
        r.close()


def test_a_port_in_use_closes_what_was_opened(tmp_path):
    first = Running(tmp_path)
    try:
        port = first.servers[0].server_address[1]
        app = srv.App(srv.State(tmp_path / "x.json"), {})
        with pytest.raises(OSError):
            srv.make_servers(app, [LOOPBACK, LOOPBACK], port)
    finally:
        first.close()
