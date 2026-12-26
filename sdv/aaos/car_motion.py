"""car_motion.py -- whether the car stands, for the cockpit agent: speed and gear from the databroker, on the Orin itself (sdv/aaos).

The agent (cockpit_agent.py, `--downlink dry` or `apply`) takes a setting asked for by the cloud only while the car stands. It must
know that with the Pi 5 away and with no vehicle bridge, so it has a subscriber of its own: vhal_tap.py in the stack's recorder image,
as the bridge runs it (vhal_launch.tap_argv: read-only, the login's user, no capability, the token of `aaos-tap` when SDV_VSS_AUTH
names a deployment), under the name NAME and the label LABEL. The label is not the bridge's: the updater reads that one as `the
bridge writes to the Pi 5`. The container writes nothing anywhere.

THE WORD (cockpit_rule.car_motion). A value counts for FRESH_S from the databroker's own stamp, the rule of the updater
(sdv/ota/ota_kuksa.MAX_AGE_S). The values a stream begins with do not count: they show what was, not that a writer lives. Nor does
one with no stamp, or one stamped after its receipt. The age at the receipt is taken from the wall clock, which stamped it; from then
on it is counted on the monotonic clock. With no container, no databroker or no writer there is no fresh value, and the word is
UNKNOWN, never STANDS.

THE CONTAINER is started by a thread and started again RETRY_S after it ended or could not be started, for as long as the agent runs.
stop() ends it. One left by an agent that was killed is removed at the next start, by its launcher's word (vhal_launch.launcher_gone);
another agent's that still runs is left alone, and this one then knows nothing.

Every period here is a design value. Standard library, and sdv/aaos's cockpit_rule, vhal_launch, vhal_map and, on the Orin, vhal_orin.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import cockpit_rule as cr
import vhal_launch as vl
import vhal_map as vm

NAME = "sdv-aaos-motion"
LABEL = "sdv.aaos.motion"
FRESH_S = 1.0          # design: ota_kuksa.MAX_AGE_S for the speed and the gear, held equal by a test
RETRY_S = 5.0          # design: from the container's end to its next start
SPEED, GEAR = "Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear"
GEAR_ROWS = tuple(r for r in vm.ROWS if r.source == GEAR)


def known_gear(value: Any) -> bool:
    """A gear the map knows: any it could show, neutral too."""
    try:
        for row in GEAR_ROWS:
            vm.convert(row, value)
    except vm.OutOfRange:
        return False
    return True


class Values:
    """The newest speed and gear, from the tap's lines."""

    def __init__(self, monotonic: Callable[[], float], wall: Callable[[], float] = time.time) -> None:
        self._monotonic, self._wall = monotonic, wall
        self._seen: Dict[str, cr.Seen] = {}

    def line(self, text: str) -> None:
        """One line of the tap; whatever is not a fresh speed or gear changes nothing."""
        now, wall = self._monotonic(), self._wall()
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            return
        if not isinstance(doc, dict) or doc.get("event") != "value" or doc.get("initial") is not False or doc.get("path") not in (SPEED, GEAR):
            return
        ts = doc.get("ts")
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not 0 <= wall - ts <= FRESH_S:
            return
        self._seen[doc["path"]] = cr.Seen(doc.get("value"), (now - (wall - ts) + FRESH_S) * 1000)

    def word(self) -> Tuple[str, float]:
        """cockpit_rule.car_motion now: the word, and until when it holds (ms on the monotonic clock)."""
        gear = self._seen.get(GEAR)
        return cr.car_motion(self._seen.get(SPEED), gear if gear is not None and known_gear(gear.value) else None, self._monotonic() * 1000)


def container(run: vl.Runner, docker: str, nonce: str) -> List[str]:
    """The docker run line for this host; LaunchRefused or OSError says why there is none."""
    cpuset: Optional[str] = None
    if platform.machine() in ("aarch64", "arm64"):
        import vhal_orin as vo
        image, cpuset = vo.recorder_arm64_id(), vo.container_cpuset()
    else:
        image = vl.recorder_id(run, docker, vl.recorder_tag())
    argv = vl.tap_argv(docker, image, os.getuid(), os.getgid(), vl.broker_port(None), str(vl.TAP_FILE), nonce, vl.vss_auth_dir(),
                       vl.launcher_word(), name=NAME, label=LABEL)
    if cpuset is None:
        return argv
    import vhal_orin as vo
    return vo.with_cpuset(argv, cpuset)


class CarMotion(Values):
    """The word, kept by a container of its own."""

    def __init__(self, log: Callable[[str], None], docker: str = "docker", monotonic: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time, run: vl.Runner = vl._run, popen: Callable[..., Any] = subprocess.Popen,
                 line_for: Callable[[vl.Runner, str, str], List[str]] = container, proc_root: Any = "/proc") -> None:
        super().__init__(monotonic, wall)
        self._log, self._docker, self._run, self._popen, self._line_for = log, docker, run, popen, line_for
        self._proc_root = proc_root
        self._nonce = vl.new_nonce()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._proc: Any = None
        self._said: Optional[str] = None
        self._thread = threading.Thread(target=self._keep, name="car-motion", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _say(self, text: str) -> None:
        if text != self._said:
            self._said = text
            self._log(text)

    def _keep(self) -> None:
        while not self._stop.is_set():
            try:
                self._clear_left()
                self._once()
                if self._stop.is_set():
                    return
                self._say("the subscriber for the car's speed and gear ended: whether the car stands is not known; it is started again")
            except (vl.LaunchRefused, OSError, ValueError, subprocess.SubprocessError) as exc:
                self._say("no subscriber for the car's speed and gear (%s): whether the car stands is not known"
                          % (exc if isinstance(exc, vl.LaunchRefused) else exc.__class__.__name__))
            self._stop.wait(RETRY_S)

    def _once(self) -> None:
        argv = self._line_for(self._run, self._docker, self._nonce)
        with self._lock:
            if self._stop.is_set():
                return
            proc = self._proc = self._popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                            encoding="utf-8", errors="replace")
        for text in proc.stdout:
            self.line(text)
        proc.wait()

    def _clear_left(self) -> None:
        rc, text = self._run([self._docker, "ps", "-a", "--no-trunc", "--filter", "label=" + LABEL, "--format",
                              '{{.ID}} {{.Label "%s"}}' % vl.LAUNCHER_LABEL], vl.QUERY_S)
        if rc != 0:
            raise vl.LaunchRefused("docker ps failed")
        for row in (ln.split() for ln in text.splitlines()):
            if len(row) == 2 and vl.CONTAINER_ID_RE.match(row[0]) and vl.launcher_gone(row[1], self._proc_root):
                self._remove(row[0])

    def _remove(self, cid: str) -> None:
        self._run([self._docker, "stop", "-t", str(vl.DOCKER_STOP_S), cid], vl.QUERY_S + vl.DOCKER_STOP_S)
        self._run([self._docker, "rm", "-f", cid], vl.QUERY_S)

    def stop(self) -> None:
        """The container ended and gone; never raises."""
        self._stop.set()
        with self._lock:
            proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()             # docker's client hands it on
                try:
                    proc.wait(timeout=vl.STOP_WAIT_S)
                except subprocess.TimeoutExpired:
                    proc.kill()
            rc, text = self._run([self._docker, "ps", "-a", "-q", "--no-trunc", "--filter", "label=%s=%s" % (LABEL, self._nonce)], vl.QUERY_S)
            for cid in text.split() if rc == 0 else ():
                if vl.CONTAINER_ID_RE.match(cid):
                    self._remove(cid)
        except (OSError, subprocess.SubprocessError) as exc:
            self._log("the subscriber's container may still be there (%s)" % exc.__class__.__name__)
