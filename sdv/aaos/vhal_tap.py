"""vhal_tap.py -- the AAOS emulator bridge's tap: the map's five source paths from the databroker, one JSON line per value (sdv/aaos).

Project-written. Run by vhal_launch.py in the stack's recorder image (python:3.12-slim by digest with kuksa-client 0.6.0
and grpcio 1.84.0, the image's own pins in sdv/stack/recorder/requirements.lock; nothing is added to any lock), by the
image's ID, with `--entrypoint python` and this file mounted read-only, in the host's network namespace, as the witness
runs (sdv/stack/witness.py; the bridge specification is in the project's design notes):

    python vhal_tap.py HOST:PORT

WHAT IT DOES
  One kuksa.val.v2 Subscribe on exactly PATHS, the five source paths of the map's six rows (vhal_map.SOURCES; a test
  holds the two equal: this file runs alone in the image and imports nothing of sdv/aaos), with buffer_size BUFFER_SIZE
  and wait_for_ready, on an insecure channel of its own, as the witness and the twin connector's source make it. Each
  value that arrives is one JSON line on stdout, in the witness's value record shape without its clocks:

      {"event": "value", "initial": true|false, "path": PATH, "ts": SECONDS, "value": VALUE}

  ts is the databroker's own time stamp of the value, in seconds since 1970 on this host's clock; null when it gave none.
  A response's values are written in the order of their paths. The first response of every stream carries the
  databroker's current values, and its values are written first and marked initial. A datapoint with no value is
  skipped; a path that was not asked for is dropped, whatever the databroker sent. A stream that ends is one line
  {"event": "stream-ended"}, one that fails {"event": "subscription-error", "code": NAME} (grpc's status name, or the
  exception's class), and the stream is opened again after RETRY_S; one that had given values first at once, as its end is
  mostly its token's (sdv/vssauth), and the next token is there; the next
  one again so only if it held for longer than RETRY_S. SIGTERM, SIGINT or SIGHUP cancels the call; the
  tap then writes {"event": "stop"} and exits 0. A stdout that is closed (the sink has gone) ends it at once, with no
  retry, when the tap runs outside a container; in the container its stdout is Docker's stream, which does not close
  when the sink goes, and the launcher stops it.

DESIGN VALUES
  BUFFER_SIZE = 500: neither the witness's 1000 nor the app's and the connector's 100, nor the recorder's v1 buffer of
  one, so the databroker's lag log for this subscriber names a capacity (501) no gate of the stack reads.
  RETRY_S = 1.0: the twin connector's interval for a stream that ended or failed (sdv/connector/limits.py).

The tap opens no listener and writes nothing to the databroker: it is a reader, with no row in the attribution table.
Standard library at import; grpc and kuksa's generated kuksa.val.v2 modules are imported in main, or handed in.

Does not demonstrate: that nothing else wrote these paths, which component wrote a value, that every value reached the
sink (the sink coalesces by design), or any timing.
"""
from __future__ import annotations

import json
import signal
import sys
import threading
import time
from typing import Any, Callable, List, Optional, Sequence, TextIO, Tuple

PATHS: Tuple[str, ...] = (
    "Vehicle.DualVm.Motion.LongitudinalVelocity",      # R1
    "Vehicle.Speed",                                   # R2
    "Vehicle.Chassis.Axle.Row1.SteeringAngle",         # R3
    "Vehicle.Powertrain.Transmission.CurrentGear",     # R4, R5
    "Vehicle.Body.Lights.Hazard.IsSignaling",          # R6
)
BUFFER_SIZE = 500
RETRY_S = 1.0
RECONNECT_MAX = ("grpc.max_reconnect_backoff_ms", 2000)          # design: gRPC's own bound is two minutes
USAGE = "usage: vhal_tap.py HOST:PORT"
STOP_SIGNALS = tuple(s for s in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGHUP", None)) if s is not None)


class _OutClosed(Exception):
    """stdout is closed: the sink has gone."""


def value_of(dp: Any) -> Any:
    """The value a kuksa.val.v2 Datapoint carries: its one typed field, or None when it carries none."""
    fields = dp.value.ListFields()
    if not fields:
        return None
    return getattr(dp.value, fields[0][0].name)


def stamp_of(dp: Any) -> Optional[float]:
    """The databroker's time stamp of a Datapoint in seconds, or None without one."""
    return dp.timestamp.seconds + dp.timestamp.nanos / 1e9 if dp.HasField("timestamp") else None


class Tap:
    """One subscription, reopened until stopped. `modules` stands for (grpc, val_pb2, val_pb2_grpc)."""

    def __init__(self, target: str, modules: Tuple[Any, Any, Any], out: TextIO,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.target = target
        self._grpc, self._val, self._stubs = modules
        self.out = out
        self.sleep = sleep
        self._lock = threading.RLock()     # re-entrant: stop() runs in a signal handler on the thread that may hold it
        self._stopping = False
        self._call: Any = None

    def stop(self) -> None:
        """End the tap: cancel the current call. Safe from a signal handler: the handler runs on the main thread, which
        may hold the lock when the signal lands, and the lock is re-entrant."""
        with self._lock:
            self._stopping = True
            call = self._call
        if call is not None:
            call.cancel()

    def _stopped(self) -> bool:
        with self._lock:
            return self._stopping

    def _write(self, record: dict) -> None:
        try:
            self.out.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
            self.out.flush()
        except (BrokenPipeError, ValueError) as exc:     # ValueError: a write to a closed file
            raise _OutClosed() from exc

    def run(self) -> int:
        channel = self._grpc.insecure_channel(self.target, options=[RECONNECT_MAX])
        stub = self._stubs.VALStub(channel)
        wanted = frozenset(PATHS)
        lately = False
        try:
            while not self._stopped():
                first, began = True, time.monotonic()
                try:
                    call = stub.Subscribe(self._val.SubscribeRequest(signal_paths=list(PATHS), buffer_size=BUFFER_SIZE),
                                          wait_for_ready=True)
                    with self._lock:
                        self._call = call
                        stopping = self._stopping
                    if stopping:
                        call.cancel()
                        break
                    for resp in call:
                        for path in sorted(resp.entries):
                            if path not in wanted:
                                continue
                            value = value_of(resp.entries[path])
                            if value is not None:
                                self._write({"event": "value", "path": path, "value": value, "initial": first,
                                             "ts": stamp_of(resp.entries[path])})
                        first = False
                    if self._stopped():
                        break
                    self._write({"event": "stream-ended"})
                except _OutClosed:
                    return 0
                except Exception as exc:  # noqa: BLE001 -- any stream failure is reported and the stream opened again
                    if self._stopped():
                        break
                    code = exc.code().name if isinstance(exc, self._grpc.RpcError) else type(exc).__name__
                    self._write({"event": "subscription-error", "code": str(code)})
                with self._lock:
                    self._call = None
                # it gave values: its token ended, and the next one is there (sdv/vssauth)
                if not first and (not lately or time.monotonic() - began > RETRY_S):
                    lately = True
                    continue
                self.sleep(RETRY_S)
                lately = False
            self._write({"event": "stop"})
        except _OutClosed:
            pass
        finally:
            channel.close()
        return 0


def main(argv: Sequence[str], modules: Optional[Tuple[Any, Any, Any]] = None, out: Optional[TextIO] = None,
         install_signals: bool = True) -> int:
    args: List[str] = list(argv[1:])
    if len(args) != 1 or ":" not in args[0]:
        print(USAGE, file=sys.stderr)
        return 2
    if modules is None:
        import grpc
        from kuksa.val.v2 import val_pb2, val_pb2_grpc
        modules = (grpc, val_pb2, val_pb2_grpc)
    tap = Tap(args[0], modules, out if out is not None else sys.stdout)
    if install_signals:
        for s in STOP_SIGNALS:
            signal.signal(s, lambda _s, _f: tap.stop())
    print("vhal_tap: subscribing to %d paths on %s, buffer %d" % (len(PATHS), args[0], BUFFER_SIZE), file=sys.stderr, flush=True)
    return tap.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
