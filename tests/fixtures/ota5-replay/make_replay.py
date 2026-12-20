#!/usr/bin/env python3
"""make_replay.py -- the moderate-stop replay: sigsim's seed-1 drive with its hard brake made a moderate stop.

    python make_replay.py write DIR     write moderate-stop.candump and replay.json into DIR
    python make_replay.py check DIR     regenerate both and compare them with DIR's, byte for byte (exit 1 on a
                                        difference); a recording directory (one with manifest-line.json) is
                                        checked against what record writes, every file and no other
    python make_replay.py record OUT    write the replay as a sigsim recording directory OUT (below)

Run with the sim venv's interpreter (~/sdv-sim-venv, sdv/sim/requirements.lock: the encoding is cantools through
slice.dbc, as sigsim's own `record` does it) in WSL, with the generated contract present (sdv-out/gen). `trip()` and
`segments()` need the standard library and the contract only; the tests use them without the venv.

THE BASE. The slice's sigsim recording of seed 1 (sigsim.py `record --seed 1`, the run every earlier replay used). Its
log is a pure function of the seed and the trip script (sigsim's `verify` regenerates it byte for byte), so the base is
taken from its generator rather than read from a log kept outside the repo.

THE TRANSFORM (one change, deterministic). The script's one segment labelled "hard brake" (from cruise to standstill at
the sigsim envelope's braking_max, 6.0 m/s^2) is replaced by a segment labelled "moderate stop": the same targets, the
same place in the trip, at MODERATE_STOP_DECEL_MPS2 = 3.75 m/s^2. Every other segment, the seed's choices, the
integration, the envelope checks and the encoding are sigsim's, unchanged. The change is made in the script and the
model integrated again, never by editing frames, so the speed still integrates the acceleration and every envelope row
still holds (simulate's strict check runs). The trip is then a little longer (the stop takes longer), and the
segments after it shift.

Why 3.75: strictly between v2's switch-on value (3.5, sdv/apps/hard-brake-hazard/hazard_v2.py) and v1's (4.0), 0.25
from each, so v2 switches the hazard lights on and v1 does not; exactly representable in slice.dbc's LongAccel (0.001
m/s^2 per bit) and in float32. The stop was the only deceleration above 2.0 m/s^2 in the base, so the replay has no
deceleration above 3.75 at all: under v1 the lights stay off for the whole replay.

THE FILES. moderate-stop.candump: candump -l text, as sigsim writes it (timestamps from zero, channel vcan0).
replay.json: the base, the transform, the trip's segments (label, start ms, end ms) and the log's sha256.

RECORD. `record OUT` writes the same log as a recording directory in sigsim's layout, the form the stack reads
(sdv/stack/stack.py, A MARKED SIGSIM RECORDING): sigsim.log (moderate-stop.candump's bytes, so it hashes to replay.json's
log_sha256), sigsim.log.sha256, summary.json and manifest-line.json, the line last. The line is sigsim.scenario_entry's
with one key more, the marker source.params.hazard_window "none", without which the stack refuses a sigsim trip that has
no hard brake; summary.json is {name, recorded, trip, replay}: sigsim.summary of the replay's trip, and the transform and
the log's sha256. The name is OUT's last component ([a-z0-9][a-z0-9-]{0,47}, sigsim's NAME_PATTERN). The line's
recording.path follows sigsim's record: under ~/sdv-recordings that ~ form, elsewhere the resolved path written to. No
other file is written, nothing records a date or a clock, and sigsim's verify is not run (it regenerates the base trip,
not this one; `check OUT` regenerates this one). OUT is refused when it exists (a file or a directory, left as it is) and
anywhere inside the repository, sdv-out/ included (in_repository; sigsim's record allows sdv-out/, this one does not: the
recording belongs beside the others, outside the repo). A record into a fresh OUT therefore writes the same
four files every time, and two OUTs with the same name differ only in the line's recording.path.

Simulated vehicle values only; no run measured anything here. Does not demonstrate: that the replay feeds a real stack
(the provider's --dumpfile, canplayer) or a board; that the recording reaches the Orin or the instance intact; that the
replay is a real drive; any timing.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _d in (REPO / "sdv" / "sim", REPO / "sdv" / "frame"):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))
import sigsim  # noqa: E402

SEED = 1
REPLACED_LABEL = "hard brake"
LABEL = "moderate stop"
MODERATE_STOP_DECEL_MPS2 = 3.75
LOG_NAME = "moderate-stop.candump"
META_NAME = "replay.json"
# record: sigsim's recording layout, the manifest line last, and the marker the stack reads it by
REC_LOG = sigsim.LOG_NAME
RECORDING_FILES = (REC_LOG, REC_LOG + ".sha256", sigsim.SUMMARY_NAME, sigsim.MANIFEST_NAME)
HAZARD_WINDOW_PARAM = "hazard_window"
HAZARD_WINDOW_NONE = "none"


class RecordError(Exception):
    """A record refused before anything is written (OUT exists, lies in the repository, or is not a recording's name)."""


def segments(contract: Any = None) -> List[Any]:
    """sigsim's seed-1 script with its one "hard brake" segment replaced by the moderate stop."""
    su = sigsim.setup(contract)
    base = sigsim.script(sigsim.trip_params(SEED, su.env), su.env)
    hits = [i for i, s in enumerate(base) if s.label == REPLACED_LABEL]
    if len(hits) != 1:
        raise ValueError("sigsim's script has %d segment(s) labelled %r, not one" % (len(hits), REPLACED_LABEL))
    old = base[hits[0]]
    if old.v_target != 0.0 or old.accel != su.env.braking_max or old.d_target is not None or old.gear is not None:
        raise ValueError("sigsim's %r segment is not a straight stop at braking_max: %r" % (REPLACED_LABEL, old))
    new = sigsim.Seg(LABEL, v_target=0.0, accel=MODERATE_STOP_DECEL_MPS2)
    return base[:hits[0]] + [new] + base[hits[0] + 1:]


def trip(contract: Any = None) -> Any:
    """The integrated replay trip (sigsim.simulate, strict)."""
    return sigsim.simulate(SEED, contract, segments=segments(contract))


def log_text(tr: Any) -> str:
    """The candump text of the trip, encoded through slice.dbc with cantools (the sim venv)."""
    return sigsim.candump_text(sigsim.encode_frames(tr, sigsim.load_dbc(tr.setup)))


def meta(tr: Any, log: str) -> Dict[str, Any]:
    return {
        "format": 1,
        "about": "The moderate-stop replay (tests/fixtures/ota5-replay/make_replay.py): sigsim's seed-1 drive with its one "
                 "hard brake replaced by a moderate stop. Simulated vehicle values; no run measured anything.",
        "base": {"generator": "sdv/sim/sigsim.py", "seed": SEED},
        "transform": {"replaced_segment": REPLACED_LABEL, "segment": LABEL,
                      "decel_mps2": MODERATE_STOP_DECEL_MPS2, "v_target": 0.0},
        "segments": [list(s) for s in tr.segments],
        "log": LOG_NAME,
        "log_sha256": hashlib.sha256(log.encode("ascii")).hexdigest(),
    }


def render() -> Dict[str, bytes]:
    tr = trip()
    log = log_text(tr)
    return {LOG_NAME: log.encode("ascii"),
            META_NAME: (json.dumps(meta(tr, log), indent=1, sort_keys=True) + "\n").encode("ascii")}


def recorded_path(out: Path) -> str:
    """The manifest line's recording.path for a recording written to out, as sigsim's record gives it: under
    ~/sdv-recordings that ~ form (sigsim.log_path_shown), elsewhere the resolved path of the log."""
    return sigsim.log_path_shown(out) or str(out.expanduser().resolve() / REC_LOG)


def recording_files(tr: Any, log: bytes, out: Path) -> Dict[str, bytes]:
    """The four files of the recording directory out, from the replay's trip and its log (log_text's bytes): sigsim's
    layout, the manifest line marked source.params.hazard_window "none" (module docstring, RECORD)."""
    name = out.name
    sha = hashlib.sha256(log).hexdigest()
    entry = sigsim.scenario_entry(name, recorded_path(out), sha, tr)
    entry["source"]["params"][HAZARD_WINDOW_PARAM] = HAZARD_WINDOW_NONE
    summ = {"name": name, "recorded": True, "trip": sigsim.summary(tr),
            "replay": {"generator": "tests/fixtures/ota5-replay/make_replay.py",
                       "transform": meta(tr, log.decode("ascii"))["transform"], "log_sha256": sha}}
    return {REC_LOG: log,
            REC_LOG + ".sha256": ("%s  %s\n" % (sha, REC_LOG)).encode("ascii"),
            sigsim.SUMMARY_NAME: (json.dumps(summ, sort_keys=True, indent=1) + "\n").encode("ascii"),
            sigsim.MANIFEST_NAME: (json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")}


def render_recording(out: Path) -> Dict[str, bytes]:
    """recording_files of the regenerated trip and log (the sim venv: cantools)."""
    tr = trip()
    return recording_files(tr, log_text(tr).encode("ascii"), out)


def in_repository(out: Path) -> bool:
    """True when out, resolved, is the repository's root or lies anywhere under it, sdv-out/ included (module docstring,
    RECORD: stricter than sigsim.inside_repo, which allows sdv-out/)."""
    p = out.expanduser().resolve()
    root = REPO.resolve()
    return p == root or root in p.parents


def record(out: Path) -> Dict[str, bytes]:
    """Write the recording directory out (module docstring, RECORD): every file is rendered before out is made, out must
    not exist (mkdir refuses it), and the manifest line is written last. Refusals raise RecordError."""
    out = out.expanduser()
    if not sigsim.NAME_PATTERN.fullmatch(out.name):
        raise RecordError("%s: the recording's name %r is not [a-z0-9][a-z0-9-]{0,47}" % (out, out.name))
    if in_repository(out):
        raise RecordError("%s is inside the repository: a recording belongs outside it (sdv-out/ included)" % out)
    files = render_recording(out)
    try:
        out.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise RecordError("%s exists: record writes a new directory and never over one" % out) from None
    for name in RECORDING_FILES:
        (out / name).write_bytes(files[name])
    return files


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("write", "check", "record"):
        print("usage: make_replay.py write|check|record DIR", file=sys.stderr)
        return 2
    out = Path(args[1])
    if args[0] == "record":
        try:
            written = record(out)
        except RecordError as exc:
            print("make_replay.py: %s" % exc, file=sys.stderr)
            return 1
        print("recorded %s: %s" % (out, ", ".join(sorted(written))))
        return 0
    if args[0] == "check" and (out / sigsim.MANIFEST_NAME).is_file():
        want = render_recording(out)
        extra = sorted(p.name for p in out.iterdir() if p.name not in want)
        bad = [name for name, data in want.items() if not (out / name).is_file() or (out / name).read_bytes() != data]
        for name in sorted(bad):
            print("DIFFERS %s" % name)
        for name in extra:
            print("EXTRA %s" % name)
        print("check %s" % ("ok" if not bad and not extra else "failed"))
        return 1 if bad or extra else 0
    files = render()
    if args[0] == "write":
        out.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (out / name).write_bytes(data)
        print("wrote %s" % ", ".join(sorted(files)))
        return 0
    bad = [name for name, data in files.items() if not (out / name).is_file() or (out / name).read_bytes() != data]
    for name in bad:
        print("DIFFERS %s" % name)
    print("check %s" % ("ok" if not bad else "failed"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
