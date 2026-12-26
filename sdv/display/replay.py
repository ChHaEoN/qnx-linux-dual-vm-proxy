"""The Display's replay source: writes v2 telemetry records to telemetry.json.

Two inputs: the seeded drive (`--seed N`, at `--rate` 5-10 records per second; the same function of wall-clock time
as the pages' demo in display.js, so both compute the same values for a given moment), or a JSONL recording (`--jsonl
FILE`, v2 records only, whose times are shifted by one constant so the first record is now; their own spacing is kept
and `--rate` is not used). Every record says `source` "replay:..." and the pages show it as a replay, never as the
vehicle.

Each record goes to a temporary file beside the target and is renamed over it (os.replace), so a reader sees a
whole record or the previous one. Test switches: `--freeze-after S` stops writing but keeps running (the frozen
case), `--drop FIELD` leaves a field out (the partial case), `--malformed-at S` writes one broken record at S seconds.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

LOOP_S = 120.0
FIELDS = ("speed_kmh", "gear", "mode", "estop", "hazard", "battery_pct", "steering_deg", "steering_target_deg", "orin_c")
BOARDS = ("orin", "pi5", "pi4", "cluster")
TAU = 2 * math.pi
WRITE_WAIT_S = 0.25   # how long one record may wait for Windows to allow its rename
MALFORMED = b'{"schema_version": 2, "seq": '     # the --malformed-at record: cut off mid-object


def mulberry32(seed: int) -> Callable[[], float]:
    """The pages' generator, bit for bit: display.js's mulberry32 on unsigned 32-bit words."""
    state = seed & 0xFFFFFFFF

    def nxt() -> float:
        nonlocal state
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = ((state ^ (state >> 15)) * (state | 1)) & 0xFFFFFFFF
        t = ((t + (((t ^ (t >> 7)) * (t | 61)) & 0xFFFFFFFF)) & 0xFFFFFFFF) ^ t
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296

    return nxt


def _r2(x: float) -> float:
    # rounding display.js does the same way (Math.floor(x * 100 + 0.5) / 100), not Python's half-to-even round()
    return math.floor(x * 100 + 0.5) / 100


def drive(seed: int, t: float) -> Dict[str, Any]:
    """The seeded drive at Unix time t: the values, and the boards present. Every value is simulated."""
    rng = mulberry32(seed)
    p0, p1, p2 = rng() * TAU, rng() * TAU, rng() * TAU
    u = t % LOOP_S
    v: Dict[str, Any] = {"estop": "released", "hazard": "off", "battery_pct": _r2(82 - 0.02 * u), "orin_c": _r2(47 + 3 * math.sin(TAU * u / 60 + p2))}
    boards = list(BOARDS)
    if u < 10:
        v.update(gear="P", mode="manual", speed_kmh=0.0, steering_deg=0.0, steering_target_deg=0.0)
    elif u < 55:
        v.update(gear="D", mode="autonomous" if u < 50 else "takeover", speed_kmh=_r2(6 + 3 * math.sin(TAU * u / 20 + p0)),
                 steering_deg=_r2(12 * math.sin(TAU * u / 9 + p1)), steering_target_deg=_r2(12 * math.sin(TAU * (u + 0.4) / 9 + p1)))
    elif u < 65:
        v.update(gear="D", mode="manual", estop="engaged", hazard="on", speed_kmh=_r2(max(0.0, 6 * (1 - (u - 55) / 4))),
                 steering_deg=0.0, steering_target_deg=0.0)
    elif u < 75:
        v.update(gear="R", mode="manual", speed_kmh=2.0, steering_deg=-8.0, steering_target_deg=-8.0)
    else:
        steer = _r2(10 * math.sin(TAU * u / 7 + p1))
        v.update(gear="D", mode="manual", speed_kmh=_r2(4 + 2 * math.sin(TAU * u / 15 + p2)), steering_deg=steer,
                 steering_target_deg=steer)
        if u >= 110:
            del v["battery_pct"]
            boards = ["orin", "pi5"]
    return {"values": v, "boards": boards}


def record(values: Dict[str, Any], boards: List[str], t: float, seq: int, source: str) -> Dict[str, Any]:
    """One v2 record: every value and heartbeat sampled at t."""
    rec: Dict[str, Any] = {"schema_version": 2, "seq": seq, "source": source, "timestamp": t}
    rec.update(values)
    rec["sampled_at"] = {k: t for k in values}
    rec["origin"] = {k: source for k in values}
    rec["heartbeat"] = {b: t for b in boards}
    return rec


def write_atomic(path: Path, data: bytes) -> bool:
    """Write `data` over `path` whole (a temporary file, fsync, a rename). False when the rename was refused for all of
    WRITE_WAIT_S: the record is not written and its temporary file is removed. Any other error is raised."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")   # its own per writer: two writers never rename each other's
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    deadline = time.monotonic() + WRITE_WAIT_S
    while True:
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            # Windows refuses the rename while another process holds the target open (the reader, briefly; a scanner
            # under load, longer). The writer gives up on this one record rather than stop: the page lets it age out.
            if time.monotonic() >= deadline:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return False
            time.sleep(0.005)


def seeded(seed: int, drop: List[str]) -> Callable[[float, int], Dict[str, Any]]:
    def make(t: float, seq: int) -> Dict[str, Any]:
        d = drive(seed, t)
        values = {k: x for k, x in d["values"].items() if k not in drop}
        return record(values, d["boards"], t, seq, f"replay:seed={seed}")
    return make


def recording(path: Path, start: float, drop: List[str]) -> Iterator[Dict[str, Any]]:
    """The recording's records, re-stamped so the first is at `start`, with fields in `drop` left out."""
    recs: List[Dict[str, Any]] = []
    for n, ln in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        rec = json.loads(ln)
        # v2 only: a v1 record has no source, and the pages could not show it as a replay
        if not isinstance(rec, dict) or rec.get("schema_version") != 2:
            raise ValueError(f"{path}:{n}: not a v2 record (schema_version 2)")
        recs.append(rec)
    if not recs:
        raise ValueError(f"{path}: no record")
    name = re.sub(r"[^A-Za-z0-9._:=/+-]", "_", path.name)[:40]   # within the source's alphabet (telemetry.SOURCE_RE)
    shift = start - float(recs[0]["timestamp"])
    for seq, rec in enumerate(recs, 1):
        out = dict(rec)
        out["seq"] = seq
        out["source"] = "replay:" + name
        out["timestamp"] = float(rec["timestamp"]) + shift
        for key in ("sampled_at", "heartbeat"):
            if isinstance(rec.get(key), dict):
                out[key] = {k: float(x) + shift for k, x in rec[key].items()}
        for field in drop:
            out.pop(field, None)
            for key in ("sampled_at", "origin"):
                if isinstance(out.get(key), dict):
                    out[key] = {k: x for k, x in out[key].items() if k != field}
        yield out


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Replay source for the Display: writes telemetry.json.")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--seed", type=int, default=1, help="the seeded drive (default 1, the pages' demo seed)")
    src.add_argument("--jsonl", type=Path, help="a recording of v2 records, one per line")
    p.add_argument("--out", type=Path, default=Path("telemetry.json"))
    p.add_argument("--rate", type=float, default=10.0, help="records per second, 5-10 (default 10)")
    p.add_argument("--duration", type=float, default=0.0, help="seconds to run, 0 for until Ctrl+C")
    p.add_argument("--drop", action="append", default=[], choices=FIELDS, help="leave a field out (repeatable)")
    p.add_argument("--freeze-after", type=float, default=0.0, help="stop writing after this many seconds, keep running")
    p.add_argument("--malformed-at", type=float, default=0.0, help="write one malformed record at this many seconds")
    p.add_argument("--once", action="store_true", help="write one record and exit")
    args = p.parse_args(argv)
    if not 5.0 <= args.rate <= 10.0:
        p.error("--rate must be 5..10 records per second")
    period = 1.0 / args.rate
    t0 = time.time()
    m0 = time.monotonic()
    it = recording(args.jsonl, t0, args.drop) if args.jsonl else None
    make = None if it else seeded(args.seed, args.drop)
    seq = 0
    malformed_done = False
    frozen_said = False
    refused = 0

    def put(data: bytes) -> bool:
        nonlocal refused
        if write_atomic(args.out, data):
            return True
        refused += 1
        print(f"replay: record {seq} not written: the rename was refused ({refused} so far); the next is written as usual",
              file=sys.stderr, flush=True)
        return False

    ok = True
    try:
        while True:
            elapsed = time.monotonic() - m0
            if args.duration and elapsed >= args.duration:
                break
            if args.freeze_after and elapsed >= args.freeze_after:
                if not frozen_said:
                    print("replay: frozen (no more writes)", flush=True)
                    frozen_said = True
                time.sleep(period)
                continue
            seq += 1
            if args.malformed_at and not malformed_done and elapsed >= args.malformed_at:
                ok = put(MALFORMED)
                malformed_done = True
            elif it is not None:
                rec = next(it, None)
                if rec is None:
                    break
                wait = rec["timestamp"] - time.time()
                if wait > 0:
                    time.sleep(wait)
                ok = put(json.dumps(rec, ensure_ascii=False).encode("utf-8"))
            else:
                assert make is not None
                ok = put(json.dumps(make(time.time(), seq), ensure_ascii=False).encode("utf-8"))
            if args.once:
                return 0 if ok else 1
            if it is None:
                time.sleep(max(0.0, m0 + seq * period - time.monotonic()))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
