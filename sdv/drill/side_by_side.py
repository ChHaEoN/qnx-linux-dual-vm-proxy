#!/usr/bin/env python3
"""side_by_side.py -- two applications beside each other: each is updated and rolled back while the other one's heartbeat goes on (sdv/drill).

    side_by_side.py manifest --first M1 --beside M2 --out M      one manifest of both apps, the second with a place of its own
    side_by_side.py run --manifest M --record DIR [--spool-dir D] [--status-dir D] [--kuksa HOST:PORT] [--step-timeout-s N]

MANIFEST  M1 and M2 are what drill.py and overspeed.py write for one host and one stack run. M holds M1's entries, M2's of its app that M1 has
  not, and `places` with M2's app. The updater's own check judges it.

RUN  The stack and both updaters are up already (sdv/ota/README.md, "A place of its own"), and the car stands. Six requests go through
  the spool: for each app its 1.0.0, then in turn 1.1.0 and 1.2.0, the broken one, which rolls back to 1.1.0. During every step after the
  first the other app's heartbeat is read once a second. The step is ok when the status is the expected one, and the other app's
  heartbeats kept its image, rose, and were never more than GAP_S apart. DIR/side-by-side.json gets the steps and the verdict.
  It starts and stops nothing.

EXIT STATUS  0 done and ok, 1 it ran and a step is not ok, 2 a refusal.

Runs under the updater's Python (kuksa-client). Does not demonstrate: that either app is right, or any timing.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
for _d in (HERE.parent / "ota", HERE):
    if str(_d) not in sys.path:
        sys.path.append(str(_d))
import ota_health  # noqa: E402
import ota_manifest  # noqa: E402

GOOD, NEXT, BROKEN = "1.0.0", "1.1.0", "1.2.0"           # build_drill.py's and overspeed.py's versions
GAP_S = 5.0                                              # design: five of the apps' heartbeats
Step = Tuple[str, str, str, str]                         # the app, the version asked for, the version after it, the result


def merged(one: Dict[str, Any], two: Dict[str, Any]) -> Dict[str, Any]:
    """M of MANIFEST. ValueError when the two are not of one host and one stack run, or M2 has not exactly one app of its own."""
    if any(one.get(k) != two.get(k) for k in ("host_role", "arch", "scenarios")):
        raise ValueError("the two manifests are not of one host and one stack run")
    have = {c["name"] for c in one["components"] if c["class"] == "app"}
    more = [c for c in two["components"] if c["class"] == "app" and c["name"] not in have]
    names = {c["name"] for c in more}
    if len(have) != 1 or len(names) != 1:
        raise ValueError("each manifest gives one app")
    return dict(one, components=[*one["components"], *more], places=sorted(names))


def steps(m: Dict[str, Any]) -> List[Step]:
    beside = m["places"][0]
    first = next(c["name"] for c in m["components"] if c["class"] == "app" and c["name"] != beside)
    out: List[Step] = [(app, GOOD, GOOD, "applied") for app in (first, beside)]
    for app in (first, beside, first, beside):
        out.append((app, NEXT, NEXT, "applied") if (app, NEXT, NEXT, "applied") not in out else (app, BROKEN, NEXT, "rolled-back"))
    return out


def beat(source: Any, app: str) -> Optional[Dict[str, Any]]:
    """The app's heartbeat in the databroker, None when it cannot be read or is not whole."""
    branch, fields = ota_health.leaf_fields(app)
    try:
        rec = ota_health.appstate().assemble(fields, branch, source.read(sorted(fields)))
    except Exception:  # noqa: BLE001 -- one read without an answer; GAP_S judges a row of them
        return None
    return rec if not ota_health.appstate().validate(ota_health.schema(), rec) else None


class Watch:
    """The other app's heartbeats during one step."""

    def __init__(self, image_id: str, now: float) -> None:
        self.image_id, self.at, self.seq, self.rises, self.gap, self.why = image_id, now, -1, 0, 0.0, ""

    def look(self, rec: Optional[Dict[str, Any]], now: float) -> None:
        if rec is not None and rec["image_id"] != self.image_id:
            self.why = "it reports another image"
        elif rec is not None and rec["seq"] < self.seq:
            self.why = "its sequence went back: it was started again"
        elif rec is not None and rec["seq"] > self.seq:
            self.rises, self.seq, self.at = self.rises + 1, rec["seq"], now
        self.gap = max(self.gap, now - self.at)
        if self.gap > GAP_S:
            self.why = self.why or "its heartbeat stood still"


def run(m: Dict[str, Any], spool: Path, status: Path, source: Any, timeout_s: float, clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    ids = {(c["name"], c["app_version"]): c["image_id"] for c in m["components"] if c["class"] == "app"}
    done: List[Dict[str, Any]] = []
    installed: Dict[str, str] = {}
    for app, asked, after, result in steps(m):
        old = _stamp(status)
        tmp = spool.with_name("." + spool.name + ".tmp")
        tmp.write_bytes(json.dumps({"image_id": ids[app, asked], "scenario": None}, separators=(",", ":")).encode("ascii"))
        os.replace(tmp, spool)
        other = next((a for a in installed if a != app), None)
        t0 = clock()
        watch = Watch(ids[other, installed[other]], t0) if other else None
        while _stamp(status) == old and clock() - t0 < timeout_s:
            sleep(1.0)
            if watch is not None and other is not None:
                watch.look(beat(source, other), clock())
        got: Dict[str, Any] = {} if _stamp(status) == old else json.loads(status.read_bytes())
        why = [] if (got.get("image_id"), got.get("result")) == (ids[app, after], result) else ["the status is not the expected one"]
        if watch is not None and (watch.why or watch.rises < 2):
            why.append("%s: %s" % (other, watch.why or "no rising heartbeat was seen"))
        done.append({"app": app, "asked": asked, "status": got, "other": other, "rises": watch.rises if watch else None, "why": why})
        print("side_by_side: %s %s: %s" % (app, asked, "ok" if not why else "; ".join(why)), flush=True)
        if why:
            break
        installed[app] = after
    return {"format": "sdv-side-by-side/1", "steps": done, "verdict": "ok" if len(done) == 6 and not done[-1]["why"] else "not ok"}


def _stamp(status: Path) -> Any:
    try:
        st = status.stat()
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_mtime_ns


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="side_by_side.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("manifest")
    for name in ("--first", "--beside", "--out"):
        p.add_argument(name, required=True)
    p = sub.add_parser("run")
    p.add_argument("--manifest", required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--spool-dir", default="/run/sdv-local/spool/v1")
    p.add_argument("--status-dir", default="/run/sdv-local/status/v1")
    p.add_argument("--kuksa", default="127.0.0.1:55555")
    p.add_argument("--step-timeout-s", type=float, default=180.0)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "manifest":
            one, two = (json.loads(Path(f).read_text(encoding="utf-8")) for f in (a.first, a.beside))
            m = merged(one, two)
            with open(a.out, "x", encoding="utf-8") as f:
                json.dump(m, f, indent=1)
            ota_manifest.load(a.out, m["host_role"], m["arch"])
            return 0
        raw = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
        m = ota_manifest.load(a.manifest, raw["host_role"], raw["arch"])
        if len(m.get("places", [])) != 1:
            raise ValueError("the manifest gives no app, or more than one, a place of its own")
        out = Path(a.record)
        out.mkdir(parents=True)
        import ota_kuksa
        source = ota_kuksa.KuksaSource(a.kuksa, None)
        res = run(m, Path(a.spool_dir) / "desired.json", Path(a.status_dir) / "status.json", source, a.step_timeout_s)
        (out / "side-by-side.json").write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
        return 0 if res["verdict"] == "ok" else 1
    except (ValueError, KeyError, OSError, StopIteration) as exc:
        print("side_by_side.py: refused: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
