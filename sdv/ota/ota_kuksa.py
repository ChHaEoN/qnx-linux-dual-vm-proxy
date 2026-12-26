"""ota_kuksa.py -- the health check's AppState source through kuksa-client (sdv/ota).

The only module of sdv/ota that imports kuksa-client, and no module imports this one
at its top: ota_lite imports it in one place, when a run's first health check needs a source, so `check`, `teardown`,
`reprocess`, the unit launcher and every test run without kuksa-client. The updater's venv takes kuksa-client 0.6.0
from the app's own locks (sdv/apps/hard-brake-hazard/requirements*.lock); there is no lock of its own.

    KuksaSource(address, token_file=None).read(paths) -> {path: the current value, or None when the databroker has none}

A leaf the databroker's catalogue lacks makes the read raise ota_health.NotServed: the databroker answered.
It reads the current values of the leaves it is given, nothing else, and writes nothing. The databroker keeps a
signal's last value after its provider is gone, so a value here proves nothing alone: ota_health counts only rising
heartbeats of the started image, and a leaf of MAX_AGE_S reads as None unless its own timestamp is at most that old.

THE SPEED'S AGE  The may-run gate takes a speed of 0 as parked, and its other rules a gear and an engagement of 0, a park lock
  and a brake that are on. One that a provider left behind when it ended would read as parked while the car drives, so these
  leaves have an age bound. A value with no timestamp, or one ahead of this clock, has no known age and is None too. None is not
  parked. The time is the databroker's own: the pinned one gives back when a write arrived, whatever time the writer gave (a test
  asks it), so two values written with one time come back with two, and no rule here compares them.
  The mark that says that a park lock and a brake are a simulated car's has an age bound the other way round: it counts until it is known to
  be older than MARK_MAX_AGE_S. With no time, or one ahead of this clock, it counts.

NO CALL WITHOUT A DEADLINE  kuksa-client 0.6.0's sync VSSClient makes a gRPC call with no deadline unless it is given
  one: connect() calls get_server_info() when ensure_startup_connection is true (its default), and every call takes
  grpc's `timeout` through **rpc_kwargs (both read in the extracted 0.6.0 wheel). So the client is made with
  ensure_startup_connection=False, connect() only opens the channel, and each read is one call bounded by
  RPC_TIMEOUT_S. A databroker that is down or never answers makes a read raise within that bound, which the health
  check counts as a read with nothing in it; its deadline then holds within one read.

THE TOKEN  token_file, or SDV_VSS_TOKEN_FILE when it is None, names ota-lite's own token (sdv/vssauth). It is read again at
  every read, so a renewed token is used with no restart; one that cannot be read makes the read raise, a read with nothing
  in it. With neither set, calls carry no token, as before. A token goes only to the databroker that holds the key of the
  certificate broker.pem beside the token file: the channel is TLS and takes no other (sdv/vssauth), and with no such file, or
  an address off loopback, nothing is opened (ValueError).

Does not demonstrate: that this call works against the pinned databroker (no test reaches one; the drill does),
or any timing.
"""
from __future__ import annotations

import datetime
import os
import time
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

for _name in ("GRPC_TRACE", "GRPC_VERBOSITY"):          # they have gRPC print each call's token; it reads them when it is imported
    os.environ.pop(_name, None)

import grpc  # noqa: E402
import ota_health  # noqa: E402
from kuksa_client.grpc import VSSClient, VSSClientError  # noqa: E402

RECONNECT_MAX_MS = 2000  # a design bound of the wait between two tries of the channel; gRPC's own grows to two minutes
NOT_FOUND = (404, 5)     # the databroker's own code in an answer, and gRPC's
TOKEN_ENV = "SDV_VSS_TOKEN_FILE"
RPC_TIMEOUT_S = 1.0     # a design bound: a hung databroker costs a read at most this
# Design values, for each leaf of ota_lite.PARKED; the providers write the speed and the gear at every CAN frame, the
# engagement, the park lock and the parking brake every 100 ms.
MAX_AGE_S: Mapping[str, float] = {"Vehicle.Speed": 1.0, "Vehicle.Powertrain.Transmission.CurrentGear": 1.0,
                                  "Vehicle.Powertrain.Transmission.IsParkLockEngaged": 1.0,
                                  "Vehicle.Chassis.ParkingBrake.IsEngaged": 1.0,
                                  "Vehicle.DualVm.DriveState.Engagement": 1.0}


# ota_lite.MARK_LEAF: who writes the park lock and the parking brake. Written before them, so it is the first to grow old: its bound is
# above MAX_AGE_S and a call's bound together, and no value of a writer that has ended outlives its mark.
MARK_LEAF = "Vehicle.DualVm.ParkState.Source"
MARK_MAX_AGE_S = 3.0


def _stamp(point: Any) -> Optional[float]:
    """`point`'s time in seconds since the epoch, or None. A protobuf timestamp is UTC."""
    stamp = getattr(point, "timestamp", None)
    if not isinstance(stamp, datetime.datetime):
        return None
    return (stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=datetime.timezone.utc)).timestamp()


def _value(path: str, point: Any, now: float) -> Any:
    """`point`'s value; None for none, for a leaf of MAX_AGE_S that is older than its bound or of no known age, and for a mark
    known to be older than its own."""
    if point is None:
        return None
    if path == MARK_LEAF:
        stamp = _stamp(point)
        if stamp is not None and now - stamp > MARK_MAX_AGE_S:
            return None
    if path in MAX_AGE_S:
        stamp = _stamp(point)
        if stamp is None or not 0.0 <= now - stamp <= MAX_AGE_S[path]:
            return None
    return getattr(point, "value", None)


def bound_reconnect() -> None:
    """kuksa-client gives its channel no options, so they are added where it is made. gRPC's own wait grows to two minutes."""
    secure = grpc.secure_channel
    if not getattr(secure, "bounded", False):
        def secure_channel(target: str, credentials: Any, options: Any = None, compression: Any = None) -> Any:
            return secure(target, credentials, [*(options or ()), ("grpc.max_reconnect_backoff_ms", RECONNECT_MAX_MS)], compression)
        secure_channel.bounded = True  # type: ignore[attr-defined]
        grpc.secure_channel = secure_channel
    plain = grpc.insecure_channel
    if getattr(plain, "bounded", False):
        return

    def insecure_channel(target: str, options: Any = None, compression: Any = None) -> Any:
        return plain(target, [*(options or ()), ("grpc.max_reconnect_backoff_ms", RECONNECT_MAX_MS)], compression)
    insecure_channel.bounded = True  # type: ignore[attr-defined]
    grpc.insecure_channel = insecure_channel


class KuksaSource:
    def __init__(self, address: str, token_file: Optional[str] = None) -> None:
        self._token_file = token_file if token_file is not None else os.environ.get(TOKEN_ENV)
        if self._token_file is not None and not ota_health.LOOPBACK.fullmatch(address):
            raise ValueError("the databroker is not on loopback: a deployment's databroker is on this host")
        more: Dict[str, Any] = {}
        if self._token_file is not None:
            cert = Path(self._token_file).with_name(ota_health.BROKER_CERT)
            try:
                if not ota_health.ONE_CERT.fullmatch(cert.read_bytes()):
                    raise OSError("not one certificate")
            except OSError as exc:
                raise ValueError("the databroker's certificate (%s, beside the token) cannot be used (%s)"
                                 % (ota_health.BROKER_CERT, exc.strerror or exc)) from None
            more["root_certificates"] = cert          # kuksa-client then opens a TLS channel that takes no other
        bound_reconnect()
        host, _sep, port = address.rpartition(":")
        self._client = VSSClient(host, int(port), ensure_startup_connection=False, **more)
        self._client.connect()

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        if self._token_file is not None:
            self._client.authorization_header = "Bearer " + Path(self._token_file).read_text(encoding="ascii").strip()
        try:
            got = self._client.get_current_values(list(paths), timeout=RPC_TIMEOUT_S)
        except VSSClientError as exc:
            errors = [exc.error] + [e.get("error") for e in exc.errors]
            if any(e and e.get("code") in NOT_FOUND for e in errors):
                raise ota_health.NotServed("the databroker has not every leaf asked for") from exc
            raise
        now = time.time()
        return {p: _value(p, got.get(p), now) for p in paths}

    def close(self) -> None:
        self._client.disconnect()
