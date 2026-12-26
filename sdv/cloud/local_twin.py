#!/usr/bin/env python3
"""local_twin.py -- the two shadow documents of one thing, folded from what a connector sent to a LOCAL test broker,
in the form twin_view.py reads (sdv/cloud).

WHY
  The twin view (twin_view.py render) reads vss.json, config.json and releases.json as `collect` writes them from the
  account. A run on this PC has no account: the connector's far end is a local test broker (the opt-in broker tests'
  pinned eclipse-mosquitto, on an internal Docker network), which keeps no shadow. This file folds the messages that
  broker received on the thing's two `update` topics into the two documents a shadow would hold, so that the same view
  shows a local run. Nothing here opens a socket, starts a broker or calls a service: it reads one capture file and
  writes four small files and a mark.

    python3 sdv/cloud/local_twin.py fold --capture FILE --thing NAME --out DIR

  FILE  lines of `<topic> <payload as hex>`, as `mosquitto_sub -F "%t %x"` prints them; any other line is passed over.
  NAME  the thing whose topics are folded (topics.py's rule for a thing's name); messages of another thing, and of
        any topic but `$aws/things/NAME/shadow/name/vss/update` and `.../config/update`, are passed over.
  DIR   an existing, EMPTY directory outside every work tree: a directory that holds anything (a collect's replies
        from the account, an earlier fold) is refused, so a fold never overwrites what the account said and never mixes
        with it. It gets vss.json, config.json, releases.json and series.json, each written to a temporary name and renamed into
        place, and local-run.json, the mark of a local run: twin_view.py reads it and prints LOCAL RUN, NOT THE
        ACCOUNT on the page. releases.json lists nothing: a local run has no repository.
        series.json is the run's drive for `twin_view.py render --series`: the time, speed, gear and hazard lights of
        each row of the thing's telemetry batches ($aws/rules/<any rule>/NAME, sdv/connector/envelope.py), in the order
        of their times. A capture without those topics gives a series that holds no row.

THE FOLD (our reading of the shadow service's documentation, as the connector's own tests read it)
  A document is {"state": {"reported": {...}, "desired": {...}}}; a side that holds nothing is left out. Each update's
  `state.reported` and `state.desired` are merged into the side key by key, in the capture's order: a null deletes the
  key, an object is merged into an object the same way, any other value replaces what was there. An update that is not
  JSON, not an object, holds a key twice or a number no float holds, is over the service's 8 KB or its 8 levels, or
  whose `state` or side is not an object is refused whole and changes nothing; the fold goes on and counts it. No
  metadata, version or timestamp is written: none is made up.

EXIT  0 the files are written (one line: how many updates of each shadow and how many batches were taken, and how many
        of each were refused);
      2 refused (a line on stderr that holds no value read), nothing written.

Standard library only; redact.py is loaded by file for its work-tree check alone.

Does not demonstrate: anything of the account or of the service (its merge, its limits, its delta and its rejections
are not run here); that a view rendered from these files equals one rendered from the account's replies; a release
listing. The capture is what a local observer read, not what a far end of the real kind would accept.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, NoReturn, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
SHADOWS: Tuple[str, ...] = ("vss", "config")          # the connector's two named shadows (sdv/connector/topics.py)
SIDES: Tuple[str, ...] = ("reported", "desired")
OUTPUTS: Dict[str, str] = {"vss": "vss.json", "config": "config.json"}
RELEASES = "releases.json"
SERIES = "series.json"                           # the drive, in the form twin_view.py's --series takes
SERIES_PATHS: Tuple[str, ...] = ("Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Body.Lights.Hazard.IsSignaling")
BATCH_MAX_BYTES = 16384                               # the connector's bound on one batch (limits.py; a test holds the two equal)
T_RANGE = (1577836800000, 4102444800000)              # the view's (a test holds the two equal): it refuses a series with another time
CELL_MAX = 1e15                                       # a design value: past it a cell is no vehicle value (1e999 parses as infinity)
TEST_TRAFFIC: List[List[Any]] = [[]]                  # what a batch of version 0 gives: no row, and not counted
MARK = "local-run.json"                          # the mark of a local run, which twin_view.py reads (its LOCAL_FILE, LOCAL_MARK)
MARK_BYTES = b'{"local": true}\n'
DOC_MAX_BYTES = 8192                                  # the service's bound on a shadow document (a design value of the fold)
DOC_MAX_DEPTH = 8                                     # its bound on the levels of one (limits.py's; a test holds the two equal)
CAPTURE_MAX_BYTES = 64 << 20                          # a design value: a capture of a local run is a few MB
_THING = re.compile(r"[A-Za-z0-9:_-]{1,128}")         # topics.py's rule for a thing's name
_HEX = re.compile(r"(?:[0-9a-fA-F]{2})*")


class FoldError(Exception):
    """A refusal of this file's own. Its text holds no value read and no path."""


def update_topics(thing: str) -> Dict[str, str]:
    """{topic: shadow} of the thing's two update topics, or FoldError for a name that cannot stand in a topic."""
    if not isinstance(thing, str) or not _THING.fullmatch(thing):
        raise FoldError("the thing's name is not 1 to 128 of letters, digits, ':', '_' and '-'")
    return {"$aws/things/%s/shadow/name/%s/update" % (thing, shadow): shadow for shadow in SHADOWS}


def parse_capture(text: str) -> List[Tuple[str, bytes]]:
    """(topic, payload) of every line of the form `<topic> <hex>`, in order. A topic with no payload is `<topic> `
    or the topic alone; a line that is not of the form is passed over."""
    out: List[Tuple[str, bytes]] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        topic, _sep, hexed = line.partition(" ")
        if not topic.startswith("$aws/") or not _HEX.fullmatch(hexed):
            continue
        out.append((topic, bytes.fromhex(hexed)))
    return out


def _no_repeats(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key twice")
        out[key] = value
    return out


def _constant(_name: str) -> NoReturn:
    raise ValueError("not a JSON number")


def _finite(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")):       # 1e999: no reader of the written files takes it
        raise ValueError("not a finite number")
    return value


def _whole(text: str) -> int:
    _finite(text)                                    # 400 digits: the readers of the written files take a number as a float
    return int(text)


def _too_deep(value: Any) -> bool:
    """Whether the document nests past DOC_MAX_DEPTH, so that merge() never goes deeper than that."""
    level = [value]
    for _ in range(DOC_MAX_DEPTH + 1):
        level = [v for x in level if isinstance(x, (dict, list)) for v in (x.values() if isinstance(x, dict) else x)]
    return bool(level)


def merge(into: Dict[str, Any], change: Dict[str, Any]) -> None:
    """One update's side merged into the document's side, in place: null deletes, an object goes into an object key by
    key, anything else replaces."""
    for key, value in change.items():
        if value is None:
            into.pop(key, None)
        elif isinstance(value, dict):
            held = into.get(key)
            if not isinstance(held, dict):
                held = {}
            merge(held, value)
            if held:
                into[key] = held
            else:
                into.pop(key, None)
        else:
            into[key] = value


def _sides(payload: bytes) -> Optional[Dict[str, Dict[str, Any]]]:
    """The update's sides, each an object, or None for an update the fold refuses."""
    if len(payload) > DOC_MAX_BYTES:
        return None
    try:
        doc = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_repeats, parse_constant=_constant, parse_float=_finite,
                         parse_int=_whole)
    except (ValueError, RecursionError):
        return None
    if _too_deep(doc):
        return None
    state = doc.get("state") if isinstance(doc, dict) else None
    if not isinstance(state, dict):
        return None
    out: Dict[str, Dict[str, Any]] = {}
    for side in SIDES:
        if side in state:
            if not isinstance(state[side], dict):
                return None
            out[side] = state[side]
    return out


def fold(messages: Iterable[Tuple[str, bytes]], thing: str) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, int]]:
    """({shadow: its document}, counts) from the messages in order. counts: `<shadow>` the updates folded into it,
    `refused` the updates refused whole, `other` the messages of any other topic."""
    topics = update_topics(thing)
    held: Dict[str, Dict[str, Dict[str, Any]]] = {shadow: {side: {} for side in SIDES} for shadow in SHADOWS}
    counts: Dict[str, int] = dict({shadow: 0 for shadow in SHADOWS}, refused=0, other=0)
    for topic, payload in messages:
        shadow = topics.get(topic)
        if shadow is None:
            counts["other"] += 1
            continue
        sides = _sides(payload)
        if sides is None:
            counts["refused"] += 1
            continue
        for side, change in sides.items():
            merge(held[shadow][side], change)
        counts[shadow] += 1
    docs = {shadow: {"state": {side: held[shadow][side] for side in SIDES if held[shadow][side]}} for shadow in SHADOWS}
    return docs, counts


def series(messages: Iterable[Tuple[str, bytes]], thing: str) -> Tuple[Dict[str, Any], Dict[str, int]]:
    """(the stored series, counts) from the thing's telemetry batches (sdv/connector/envelope.py), whatever the rule's name.
    counts: `batches` taken, `refused` those off the form, whole. A batch of version 0 is test traffic and is passed over."""
    update_topics(thing)
    topic_ok = re.compile(r"\$aws/rules/[A-Za-z0-9_]{1,128}/" + re.escape(thing))
    at: Dict[int, List[Any]] = {}
    counts = {"batches": 0, "refused": 0}
    for topic, payload in messages:
        if not topic_ok.fullmatch(topic):
            continue
        rows = _batch_rows(payload)
        if rows is None:
            counts["refused"] += 1
        elif rows is not TEST_TRAFFIC:
            counts["batches"] += 1
            for row in rows:
                at[row[0]] = row                      # a batch delivered twice is one batch
    return {"v": 1, "local": True, "car": 0, "paths": list(SERIES_PATHS), "rows": [at[t] for t in sorted(at)]}, counts


def _batch_rows(payload: bytes) -> Optional[List[List[Any]]]:
    """[t_ms, speed, gear, hazard] of each row of one batch that holds any of the three, or None for a batch off the form."""
    if len(payload) > BATCH_MAX_BYTES:
        return None
    try:
        doc = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_repeats, parse_constant=_constant)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or type(doc.get("v")) is not int or doc["v"] not in (0, 1):
        return None
    if doc["v"] == 0:
        return TEST_TRAFFIC
    paths, rows = doc.get("paths"), doc.get("rows")
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths) or len(set(paths)) != len(paths) or not isinstance(rows, list):
        return None
    out: List[List[Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 1 + len(paths) or type(row[0]) is not int or not T_RANGE[0] <= row[0] <= T_RANGE[1]:
            return None
        if not all(c is None or (type(c) in (int, float) and abs(c) <= CELL_MAX) for c in row[1:]):
            return None
        kept = [row[1 + paths.index(p)] if p in paths else None for p in SERIES_PATHS]
        if any(c is not None for c in kept):
            out.append([row[0]] + kept)
    return out


def _work_tree_check() -> Any:
    spec = importlib.util.spec_from_file_location("_sdv_local_twin_redact", str(HERE / "redact.py"))
    if spec is None or spec.loader is None:
        raise FoldError("redact.py is not beside this file")
    mod = importlib.util.module_from_spec(spec)
    saved_path, saved_bytecode = list(sys.path), sys.dont_write_bytecode
    sys.path.insert(0, str(HERE))
    sys.dont_write_bytecode = True
    try:
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = saved_path
        sys.dont_write_bytecode = saved_bytecode
    return mod.in_a_work_tree


def write_all(out: Path, files: Dict[str, bytes]) -> None:
    """Every file to a temporary name first, then each renamed into place; a failure removes the temporary files."""
    tmps = {name: out / ("." + name + ".tmp") for name in files}
    try:
        for name, data in files.items():
            tmps[name].write_bytes(data)
        for name in files:
            os.replace(str(tmps[name]), str(out / name))
    except OSError as e:
        for tmp in tmps.values():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise FoldError("the files cannot be written (%s); the directory may hold files of two folds"
                        % (e.strerror or type(e).__name__)) from None


def run_fold(capture: str, thing: str, out_value: str) -> Dict[str, int]:
    update_topics(thing)
    out = Path(os.path.abspath(out_value))
    if not out.is_dir():
        raise FoldError("--out is not a directory that exists (nothing was written)")
    why = _work_tree_check()(out / "x")
    if why:
        raise FoldError("--out would lie %s: the documents are written outside every work tree (nothing was written)" % why)
    try:
        if any(True for _ in out.iterdir()):
            raise FoldError("--out is not empty: a fold goes into a directory of its own, never over a collect's replies "
                            "or an earlier fold (nothing was written)")
    except OSError as e:
        raise FoldError("--out cannot be listed (%s) (nothing was written)" % (e.strerror or type(e).__name__)) from None
    try:
        if os.path.getsize(capture) > CAPTURE_MAX_BYTES:
            raise FoldError("the capture is larger than a capture of a local run is (nothing was written)")
        text = Path(capture).read_bytes().decode("utf-8", "replace")
    except OSError as e:
        raise FoldError("the capture cannot be read (%s)" % (e.strerror or type(e).__name__)) from None
    messages = parse_capture(text)
    docs, counts = fold(messages, thing)
    drive, taken = series(messages, thing)
    counts.update(batches=taken["batches"], batches_refused=taken["refused"])
    files = {OUTPUTS[shadow]: (json.dumps(docs[shadow], indent=1, sort_keys=True) + "\n").encode("ascii") for shadow in SHADOWS}
    files[RELEASES] = b'{\n "imageIds": []\n}\n'
    files[SERIES] = (json.dumps(drive, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
    files = dict({MARK: MARK_BYTES}, **files)          # the mark first: no document stands without it
    write_all(out, files)
    return counts


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:          # never argparse's echo of what was typed
        raise FoldError("usage: local_twin.py fold --capture FILE --thing NAME --out DIR")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = _Parser(add_help=False)
    ap.add_argument("command", choices=("fold",))
    ap.add_argument("--capture", required=True)
    ap.add_argument("--thing", required=True)
    ap.add_argument("--out", required=True)
    try:
        a = ap.parse_args(list(sys.argv[1:] if argv is None else argv))
        counts = run_fold(a.capture, a.thing, a.out)
    except FoldError as e:
        print("local_twin: refused: %s" % e, file=sys.stderr)
        return 2
    print("local_twin: fold: vss %d, config %d, refused %d; telemetry batches %d, refused %d; the four files and the local run's mark are written"
          % (counts["vss"], counts["config"], counts["refused"], counts["batches"], counts["batches_refused"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
