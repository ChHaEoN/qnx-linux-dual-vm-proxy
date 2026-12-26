#!/usr/bin/env python3
"""app.py -- the hard-brake-hazard container's entry point: kuksa-client I/O around hazard.App.

Everything the app decides is in hazard.py; this file only moves
values between the local databroker and that core, and writes the core's log records.

  inputs   one kuksa.val.v2 Subscribe on the two inputs (hazard.INPUTS), with the buffer size of
           hazard.SUBSCRIBE_BUFFER; every update goes to App.on_input.
           The first response of every stream holds the values the databroker kept, of any age: each is
           logged ("initial") and none reaches the core, so a decision needs an update of both inputs
           that arrived on the open stream.
  request  once, with the first response of the inputs' stream or, when the databroker refuses it, at a later heartbeat: the
           light's target (kuksa.val.v1), which an app that was killed leaves as it was, with the light and the
           time of that app's last heartbeat; App.on_target.
  monitor  a second, separate v2 Subscribe on the two Monitor leaves the app displays; every update
           goes to App.on_monitor, whose only output is a log record. A failure of this stream is
           logged and retried and never reaches the other streams. It takes its own lock (it touches
           only the display), never the one the inputs, the heartbeat and the actuation share, so no
           burst of Monitor updates can hold up an input or a heartbeat.
  light    with HBH_AFTER_STOP=hold a third v2 Subscribe, on the hazard light's current value; every update goes to
           App.on_light, the kept one too: how the light was before is how it is until its provider says otherwise.
  heartbeat  App.on_heartbeat every hazard.HEARTBEAT_S, the first at start; its eight leaves are
           published with v2 PublishValue (kuksa-client's set with try_v2). Its time is read before
           the shared lock is taken: an input or an actuation in flight may delay the publication,
           never move the instant the record's state is judged at (a late read could otherwise judge
           fresh inputs stale and publish degraded).
  actuation  the kuksa.val.v1 target set of Vehicle.Body.Lights.Hazard.IsSignaling. Why v1: the
           pinned mock provider (kuksa-mock-provider 0.4.1, kuksa-client 0.4.3) serves actuators
           through v1 target subscriptions only, and databroker 0.7.1 answers a v2 Actuate for an
           actuator with no v2 provider UNAVAILABLE. Consequence: a v1 target set succeeds whether or
           not anything serves the actuator, so actuate_result is ok or error here and never
           unavailable. The core asks again at each heartbeat after an error, "off" for
           hazard.OFF_ASKED_S only.

Configuration (environment; nothing else is read):
  APP_IMAGE_ID   required, sha256:<64 hex>: the image ID the starter ran (AppState image_id); the
                 app refuses to start without it.
  HBH_AFTER_STOP what becomes of the request once the car stands (hazard.py): hold, the default, or end; the app refuses
                 to start with another value. The image's Dockerfile sets hold; sdv/stack starts its own app with end.
  KUKSA_ADDRESS  host:port of the databroker, default 127.0.0.1:55555.
  HBH_LOG        the JSON-lines log, default /out/hard-brake-hazard.jsonl.
  HBH_LOG_INPUTS 1: one record per input update too, and the log is never cut (the stack's replays read them, into a
                 directory of the host). Otherwise no input record is written and the log is bounded: past
                 LOG_MAX_BYTES it becomes <HBH_LOG>.1, over the one before it, and a new one starts.

A task of the app that ends before a termination request ends the app: exit 1, after a "task-ended"
record, so a container that runs is one whose heartbeat and subscriptions run.

A log that cannot be written never stops the app: the record is dropped and counted, and the next one that can be
written is followed by a "log-lost" record with the count. The first record lost puts one "log-lost" line on stdout,
which the container's own log keeps while the file cannot take one.

Every log record carries t_wall (the host's realtime clock, time.time) and t (the monotonic clock
the core runs on). Neither is a timing claim; they order events and let a replay be mapped onto its
recording.
"""
import asyncio
import json
import os
import signal
import sys
import time
from typing import Any, Dict, List, Optional

import grpc
from kuksa.val.v2 import val_pb2 as val_v2
from kuksa_client.grpc import DataEntry, Datapoint, DataType, EntryUpdate, Field, Metadata, VSSClientError
from kuksa_client.grpc.aio import VSSClient

import hazard

DATATYPES = {"uint8": DataType.UINT8, "uint32": DataType.UINT32, "string": DataType.STRING, "boolean": DataType.BOOLEAN}
RETRY_S = 1.0
TARGET_S = 0.5                  # design: the longest wait for the light's target; the inputs wait behind it
RECONNECT_MAX = ("grpc.max_reconnect_backoff_ms", 2000)          # design: gRPC's own bound is two minutes
LOG_MAX_BYTES = 4 << 20         # design: the log and its .1 together stay well inside the updater's 16 MiB tmpfs


class Log:
    def __init__(self, path: str, inputs: bool = False) -> None:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.path, self.inputs = path, inputs
        self.lost = 0               # records dropped since the last one written
        self._cut = False           # the file ends inside a line
        self._f = self._open()

    def _open(self) -> Any:
        return open(self.path, "ab", buffering=0)       # unbuffered: a failed write leaves nothing to be written again

    def write(self, record: Dict[str, Any]) -> None:
        is_input = record.get("event") == "input"
        if is_input and not self.inputs:
            return
        rec = dict(record)
        rec["t_wall"] = time.time()
        line = json.dumps(rec, sort_keys=True, separators=(",", ":"))
        had = self.lost
        if not self._put(line):
            if not had:
                self._say(json.dumps({"event": "log-lost", "records": self.lost, "t": time.monotonic(), "t_wall": rec["t_wall"]},
                                     sort_keys=True, separators=(",", ":")))
        elif had:
            lost = {"event": "log-lost", "records": self.lost, "t": time.monotonic(), "t_wall": rec["t_wall"]}
            if self._put(json.dumps(lost, sort_keys=True, separators=(",", ":"))):
                self.lost = 0
        if not is_input:
            self._say(line)

    @staticmethod
    def _say(line: str) -> None:
        try:
            print(line, flush=True)
        except OSError:
            pass

    def _put(self, line: str) -> bool:
        """The line at the log's end, or False (counted) when it could not be written whole."""
        data = line.encode("utf-8") + b"\n"
        try:
            if not self.inputs and not self._f.closed and self._f.tell() + len(data) > LOG_MAX_BYTES:
                os.replace(self.path, self.path + ".1")
                self._f.close()
                self._cut = False
            if self._f.closed:
                self._f = self._open()
            if self._cut:
                data = b"\n" + data
            n = self._f.write(data)
        except OSError:
            self.lost += 1
            return False
        if n != len(data):
            self._cut = self._cut or bool(n)
            self.lost += 1
            return False
        self._cut = False
        return True

    def close(self) -> None:
        try:
            self._f.close()
        except OSError:
            pass


def _value(dp: Any) -> Optional[Any]:
    """The value of a v2 Datapoint, or None when it carries none."""
    fields = dp.value.ListFields()
    if not fields:
        return None
    return getattr(dp.value, fields[0][0].name)


def _age(dp: Any, now: float) -> float:
    """How long ago the databroker stamped the value, on this host's clock; 0 for one it did not stamp."""
    return now - dp.timestamp.seconds - dp.timestamp.nanos / 1e9 if dp.HasField("timestamp") else 0.0


class Shell:
    def __init__(self, app: hazard.App, client: VSSClient, log: Log) -> None:
        self.app, self.client, self.log = app, client, log
        self.lock = asyncio.Lock()            # the inputs, the heartbeat, the actuation: the App's own state
        self.display_lock = asyncio.Lock()    # the Monitor display only (App.display)
        self.target_read = False             # the light's target was read: App.on_target has it
        self.silent: Optional[float] = None         # how long the app before had been silent at this one's first heartbeat

    async def run_actions(self, actions: List[hazard.Action]) -> None:
        for act in actions:
            if isinstance(act, hazard.Note):
                self.log.write(act.record)
            elif isinstance(act, hazard.Publish):
                await self.publish(act)
            elif isinstance(act, hazard.Actuate):
                if act.wait_s:
                    await asyncio.sleep(act.wait_s)
                result = await self.actuate(act)
                await self.run_actions(self.app.on_actuated(act.value, result, time.monotonic()))

    async def publish(self, act: hazard.Publish) -> None:
        updates = [EntryUpdate(DataEntry(path, value=Datapoint(value), metadata=Metadata(data_type=DATATYPES[dt])), (Field.VALUE,))
                   for path, value, dt in act.leaves]
        try:
            await self.client.set(updates=updates, try_v2=True)
        except VSSClientError as exc:
            self.log.write({"event": "publish-error", "error": str(exc)[:300], "t": time.monotonic()})

    async def actuate(self, act: hazard.Actuate) -> str:
        upd = EntryUpdate(DataEntry(act.path, actuator_target=Datapoint(act.value), metadata=Metadata(data_type=DataType.BOOLEAN)),
                          (Field.ACTUATOR_TARGET,))
        try:
            await self.client.set(updates=[upd])
        except VSSClientError as exc:
            self.log.write({"event": "actuate-error", "error": str(exc)[:300], "t": time.monotonic()})
            return "error"
        return "ok"

    async def kept(self, get: Any, *paths: str) -> Optional[Dict[str, Any]]:
        """What the databroker holds for `paths`, by one of the client's two reads; None when it did not say."""
        try:
            held: Dict[str, Any] = await asyncio.wait_for(get(list(paths)), TARGET_S)
        except (VSSClientError, asyncio.TimeoutError) as exc:
            self.log.write({"event": "target-error", "error": (str(exc) or type(exc).__name__)[:300], "t": time.monotonic()})
            return None
        return held

    async def find_request(self) -> None:
        """The light's target to the core, once, with the light and how long the app before had been silent."""
        if self.target_read:
            return
        target = await self.kept(self.client.get_target_values, hazard.HAZARD)
        current = None if target is None else await self.kept(self.client.get_current_values, hazard.HAZARD)
        if target is None or current is None:
            return
        self.target_read = True
        asked, light = target.get(hazard.HAZARD), current.get(hazard.HAZARD)
        await self.run_actions(self.app.on_target(None if asked is None else asked.value, time.monotonic(),
                                                  lit=light is None or light.value is not False,
                                                  silent=self.silent))

    async def find_last_beat(self) -> None:
        """How long ago the app before gave its last heartbeat; read before the first one of this app takes its place, since the
        light's provider counts from that one on, however late the inputs' stream opens."""
        last = (await self.kept(self.client.get_current_values, hazard.SEQ) or {}).get(hazard.SEQ)
        if last is not None and last.timestamp is not None:
            self.silent = time.time() - last.timestamp.timestamp()

    async def subscribe(self, paths: List[str], on_first: bool, handler: str, lock: asyncio.Lock) -> None:
        req = val_v2.SubscribeRequest(signal_paths=paths, buffer_size=hazard.SUBSCRIBE_BUFFER)
        while True:
            first = True
            initial = on_first                  # the inputs' stream: its first response is what the databroker kept
            try:
                async for resp in self.client.client_stub_v2.Subscribe(req):
                    t = time.monotonic()
                    async with lock:
                        if first and on_first:
                            await self.run_actions(self.app.on_subscribed(t))
                            await self.find_request()
                        if first and handler == "on_light":
                            self.app.on_light_subscribed()
                        first = False
                        for path in sorted(resp.entries):
                            value = _value(resp.entries[path])
                            if initial:
                                self.log.write({"event": "initial", "path": path, "value": value, "t": t})
                                continue
                            if handler == "on_input":
                                await self.run_actions(self.app.on_input(path, value, t, _age(resp.entries[path], time.time())))
                            else:
                                await self.run_actions(getattr(self.app, handler)(path, value, t))
                        initial = False
                self.log.write({"event": "subscription-ended", "paths": paths, "t": time.monotonic()})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- any stream failure is logged and retried
                self.log.write({"event": "subscription-error", "paths": paths, "error": str(exc)[:300], "t": time.monotonic()})
            await asyncio.sleep(RETRY_S)

    async def beat(self) -> None:
        """One heartbeat, judged at the time read before the shared lock is taken."""
        t = time.monotonic()
        async with self.lock:
            if self.app.seq == 0:
                await self.find_last_beat()
            await self.run_actions(self.app.on_heartbeat(t))
            if self.app.subscribed:
                await self.find_request()

    async def heartbeat(self) -> None:
        while True:
            await self.beat()
            await asyncio.sleep(hazard.HEARTBEAT_S)


def bound_reconnect() -> None:
    """kuksa-client gives its channel no options, so they are added where it is made."""
    plain = grpc.aio.insecure_channel

    def insecure_channel(target: str, options: Any = None, **kw: Any) -> Any:
        return plain(target, options=[*(options or ()), RECONNECT_MAX], **kw)
    grpc.aio.insecure_channel = insecure_channel


async def until_stopped(stop: asyncio.Event, tasks: List["asyncio.Task[None]"]) -> Optional[str]:
    """Wait for a termination request, or for a task to end: None, or that task's error by its kind."""
    asked = asyncio.create_task(stop.wait())
    done, _pending = await asyncio.wait([asked, *tasks], return_when=asyncio.FIRST_COMPLETED)
    if asked in done:
        return None
    asked.cancel()
    task = done.pop()
    exc = None if task.cancelled() else task.exception()
    return "ended" if exc is None else type(exc).__name__


async def main() -> int:
    image_id = os.environ.get("APP_IMAGE_ID", "")
    try:
        app = hazard.App(image_id=image_id, after_stop=os.environ.get("HBH_AFTER_STOP", hazard.AFTER_STOP[0]))
    except ValueError as exc:
        print("hard-brake-hazard: refusing to start: %s" % exc, file=sys.stderr)
        return 2
    host, _, port = os.environ.get("KUKSA_ADDRESS", "127.0.0.1:55555").rpartition(":")
    log = Log(os.environ.get("HBH_LOG", "/out/hard-brake-hazard.jsonl"), os.environ.get("HBH_LOG_INPUTS") == "1")
    log.write({"event": "start", "app": hazard.APP_NAME, "app_version": hazard.APP_VERSION, "image_id": image_id,
               "decel_on": hazard.DECEL_ON_MPS2, "decel_off": hazard.DECEL_OFF_MPS2, "input_deadline_s": hazard.INPUT_DEADLINE_S,
               "inputs_lost_s": hazard.INPUTS_LOST_S, "off_asked_s": hazard.OFF_ASKED_S,
               "after_stop": app.after_stop, "heartbeat_s": hazard.HEARTBEAT_S,
               "actuation": "kuksa.val.v1 target set", "t": time.monotonic()})
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    bound_reconnect()
    async with VSSClient(host, int(port), ensure_startup_connection=False) as client:
        shell = Shell(app, client, log)
        tasks = [asyncio.create_task(shell.heartbeat()),
                 asyncio.create_task(shell.subscribe(list(hazard.INPUTS), True, "on_input", shell.lock)),
                 asyncio.create_task(shell.subscribe(list(hazard.MONITOR_DISPLAY), False, "on_monitor", shell.display_lock))]
        if app.after_stop == "hold":
            tasks.append(asyncio.create_task(shell.subscribe(list(hazard.LIGHT), False, "on_light", shell.lock)))
        ended = await until_stopped(stop, tasks)
        if ended is not None:
            log.write({"event": "task-ended", "error": ended, "t": time.monotonic()})
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        async with shell.lock:
            await shell.run_actions(app.on_stop(time.monotonic()))
    log.write({"event": "stop", "t": time.monotonic()})
    log.close()
    return 0 if ended is None else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
