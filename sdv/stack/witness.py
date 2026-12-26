"""witness.py -- a buffered kuksa.val.v2 subscriber on the CAN-fed paths: every replay's exact value witness (sdv/stack).

Project-written. Run by stack.py in the recorder image -- python:3.12-slim by digest with
kuksa-client 0.6.0 and its resolution, the same pinned versions and hashes as the app's lock
(tests/test_sdv_stack.py holds the pins equal) -- with `--entrypoint python` and this file
mounted read-only, in the databroker's network namespace (--feed dumpfile) or the host's (vcan):

    python witness.py [--no-values | --consent DIR] [--keep-bytes N] HOST:PORT LOG PATH [PATH ...]
    python witness.py --has HOST:PORT PATH

WHAT IT DOES
  One kuksa.val.v2 Subscribe on the given paths (stack.py passes the six the CAN provider writes: the
  five kind 4 slots and Vehicle.Speed) with buffer_size BUFFER_SIZE. Every value that arrives is one
  JSON line {"event": "value", "path", "value", "initial", "t", "t_wall"} in LOG, in arrival order:
  sdv/stack/replaycheck.py compares these, count for count and value for value, with the recording
  decoded by cantools. The first response is the databroker's initial notification (the current
  values; before the provider starts there are none) and its values, if any, are marked initial.
  Other records: start, subscribed (at the first response), subscription-error, stream-ended, and
  stop with the number of values per path, written on SIGTERM or SIGINT (which cancel the stream) and
  on any end. A stream that ends or fails is not retried: a gap would be invisible, so the program
  logs it and exits 1.

A STANDING STACK (--keep-bytes N)
  Without the option LOG only grows, as a replay's comparison needs every value. With it no file passes N bytes: before the
  line that would, LOG is renamed to LOG.1 (over the one before) and begun anew. So at most two files and 2 N bytes are
  there, and they hold at least the last N bytes of lines, less one line. The counts of the stop record are of all values.

  --no-values (stack.py's --recorder off) stores no value and no count: a delivery that holds one only sets LOG's time to
  now, so that a reader of the file's age still sees whether values come. The other records stay.
  --consent DIR (the vehicle's consent record, sdv/connector/consent.py) asks the record at each delivery: it is stored only when
  the purpose `recorder` is given then, and handled as with --no-values when it is not, or when the record cannot be read.

IS THERE A VALUE (--has)
  Asks the databroker once for PATH and ends: 0 when it holds a value, 3 when it holds none, 1 when it does not answer. The value
  is neither printed nor kept, so no consent is asked. sdv/vehicle/vehicle.py runs it in this container (docker exec).

DESIGN VALUE
  BUFFER_SIZE = 1000: the largest buffer databroker 0.7.1 accepts for a v2 subscription
  (MAX_SUBSCRIBE_BUFFER_SIZE at the pinned revision; a larger one is refused with InvalidArgument).
  The databroker then queues up to 1001 notifications for this subscriber and drops the oldest only
  beyond that, logging "Slow subscriber with capacity 1001 lagged": at the slice's message rates that
  is many seconds of the whole feed, where the recorder's v1 subscription holds one. A drop would
  show as a count below the recording's and in the databroker's log, never be hidden.

Does not demonstrate: that nothing else wrote these paths (the databroker runs without
authorization), which component wrote a value, or any timing (t and t_wall only order the records).
"""
import json
import os
import signal
import sys
import time

import grpc
from kuksa.val.v2 import val_pb2 as v2
from kuksa.val.v2 import val_pb2_grpc as g2

BUFFER_SIZE = 1000
NO_VALUE = 3                 # --has: the databroker answers and holds no value of the path
HAS_TIMEOUT_S = 5


def value_of(dp):
    """The value a v2 Datapoint carries, or None when it carries none."""
    fields = dp.value.ListFields()
    if not fields:
        return None
    return getattr(dp.value, fields[0][0].name)


def has_value(target, path):
    """--has: 0 when the databroker holds a value of `path` now, NO_VALUE when it holds none, 1 when it does not answer."""
    from kuksa.val.v2 import types_pb2
    channel = grpc.insecure_channel(target)
    try:
        got = g2.VALStub(channel).GetValue(v2.GetValueRequest(signal_id=types_pb2.SignalID(path=path)), timeout=HAS_TIMEOUT_S)
        return 0 if value_of(got.data_point) is not None else NO_VALUE
    except grpc.RpcError:
        return 1
    finally:
        channel.close()


def main(argv):
    if argv[1:2] == ["--has"]:
        if len(argv) != 4:
            print("usage: witness.py --has HOST:PORT PATH", file=sys.stderr)
            return 2
        return has_value(argv[2], argv[3])
    store, consent, keep = argv[1:2] != ["--no-values"], None, 0          # keep 0: no limit
    if not store:
        argv = argv[:1] + argv[2:]
    elif argv[1:2] == ["--consent"]:
        consent = argv[2] if len(argv) > 2 else ""
        argv = argv[:1] + argv[3:]
    if argv[1:2] == ["--keep-bytes"]:
        keep = int(argv[2]) if argv[2:3] and argv[2].isdigit() else -1
        argv = argv[:1] + argv[3:]
    if len(argv) < 4 or keep < 0:
        print("usage: witness.py [--no-values | --consent DIR] [--keep-bytes N] HOST:PORT LOG PATH [PATH ...]", file=sys.stderr)
        return 2
    if consent is not None:
        import consent as record          # sdv/connector/consent.py, mounted beside this file: the record has one reader
    target, log_path, paths = argv[1], argv[2], list(argv[3:])
    log = open(log_path, "a", encoding="utf-8", buffering=1)

    def write(event):
        nonlocal log
        rec = dict(event, t_wall=time.time())
        line = json.dumps(rec, sort_keys=True, separators=(",", ":"))          # ASCII: as many bytes as characters
        size = os.fstat(log.fileno()).st_size          # the file's own: a withdrawal empties it from outside
        if keep and size and size + len(line) + 1 > keep:
            log.close()
            os.replace(log_path, log_path + ".1")
            log = open(log_path, "a", encoding="utf-8", buffering=1)
        log.write(line + "\n")
        if rec["event"] != "value":
            print(line, flush=True)

    counts = {p: 0 for p in paths}
    write({"event": "start", "target": target, "paths": paths, "buffer_size": BUFFER_SIZE, "t": time.monotonic(),
           **({"values": "as the consent record says"} if consent is not None else {} if store else {"values": "not stored"})})
    channel = grpc.insecure_channel(target, options=[("grpc.max_reconnect_backoff_ms", 2000)])          # by itself up to two minutes
    call = g2.VALStub(channel).Subscribe(v2.SubscribeRequest(signal_paths=paths, buffer_size=BUFFER_SIZE), wait_for_ready=True)
    stopping = []

    def on_signal(signum, _frame):
        stopping.append(signum)
        call.cancel()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    rc = 0
    first = True
    try:
        for resp in call:
            t = time.monotonic()
            if first:
                write({"event": "subscribed", "paths": paths, "t": t})
            if not (store if consent is None else record.RECORDER in record.read(consent).allowed):
                first = False
                if any(value_of(dp) is not None for dp in resp.entries.values()):
                    os.utime(log_path)
                continue
            for path in sorted(resp.entries):
                value = value_of(resp.entries[path])
                if value is None:
                    continue
                counts[path] = counts.get(path, 0) + 1
                write({"event": "value", "path": path, "value": value, "initial": first, "t": t})
            first = False
        if not stopping:
            write({"event": "stream-ended", "t": time.monotonic()})
            rc = 1
    except grpc.RpcError as exc:
        if not (stopping and exc.code() == grpc.StatusCode.CANCELLED):
            write({"event": "subscription-error", "code": exc.code().name, "error": str(exc.details())[:300], "t": time.monotonic()})
            rc = 1
    write({"event": "stop", "counts": counts if store else {}, "signal": stopping[0] if stopping else None, "t": time.monotonic()})
    log.close()
    channel.close()
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv))
