#!/usr/bin/env python3
"""py_fuzz.py -- the fuzz targets for our own Python readers of what the cloud, the Pi 5 and other programs send (sdv/fuzz).

    python3 sdv/fuzz/py_fuzz.py TARGET FILE|DIR...                          play each file once
    python3 sdv/fuzz/py_fuzz.py TARGET --seconds N --corpus DIR FILE|DIR...  change inputs, keep those that reach new lines

    py_config   shadow messages, through the connector's settings and its cockpit view, to the updater's and the agent's readers
    py_files    the cockpit's report, outcome and desired files, the status files, and the VHAL tool's --get lines
    py_cloud    an alarm's event at the breaker, a capture at the local twin's fold, a twin's document at the Display's writer
    py_release  a release statement, a gate record, a manifest and a spool record
    py_sink     the tap's lines and a witness log at the AAOS bridge's sink, and the cockpit agent's ledger
    py_wish     the messages of the `wish` and `config` shadows, joined to the one document the connector takes its orders from
    py_update   what ota-lite exchanges around an update, the records it keeps, and a board's answer to the software readout
    py_view     what a collect read of the twin, a stored series and the marks beside them, at the twin view's page

A target raises for an input that breaks a rule or that its reader has no answer for. A long run leaves that input as
DIR/crash-NAME and goes on. Standard library only.
"""
from __future__ import annotations

import argparse
import atexit
import datetime
import hashlib
import json
import random
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

SDV = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for _part in ("cloud/breaker", "cloud", "ota", "aaos", "connector"):
    sys.path.insert(0, str(SDV / _part))
import breaker  # noqa: E402
import cockpit  # noqa: E402
import cockpit_agent  # noqa: E402
import cockpit_rule  # noqa: E402
import cockpit_table  # noqa: E402
import config  # noqa: E402
import local_twin  # noqa: E402
import ota_lite  # noqa: E402
import ota_manifest  # noqa: E402
import ota_update  # noqa: E402
import release  # noqa: E402
import spool  # noqa: E402
import status  # noqa: E402
import sw_ident  # noqa: E402
import topics  # noqa: E402
import twin_display  # noqa: E402
import twin_view  # noqa: E402
import vhal_map  # noqa: E402
import vhal_sink  # noqa: E402
import wish  # noqa: E402

THING = "example-thing"
BOOT = "01234567-89ab-cdef-0123-456789abcdef"
PATHS = ("Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.Body.Lights.Hazard.IsSignaling")
MAX_LEN = 16384
INTERESTING = (b"NaN", b"1e999", b"-1", b"null", b"{}", b"[]", b"true", b'"\\ud800"',
               b"9" * 400, b'{"a":' * 1100, b"[" * 1500, b"\n", b" ", b",", b":", b"0")


def check(rule: bool, what: str) -> None:
    if not rule:
        raise AssertionError(what)


def _parts(data: bytes) -> List[Tuple[int, bytes]]:
    """(kind, bytes) records: a byte, a length of two bytes, that many bytes."""
    out = []
    while len(data) > 3:
        n = int.from_bytes(data[1:3], "little")
        out.append((data[0], data[3:3 + n]))
        data = data[3 + n:]
    return out


def py_config(data: bytes) -> None:
    held, view = config.Config(PATHS), cockpit.DesiredView(1, BOOT)
    for kind, payload in _parts(data):
        doc = config.parse(payload)
        if doc is None:
            continue
        config.version_of(doc)
        state = doc.get("state")
        full = kind % 2 == 0
        got = held.apply(state.get("desired", {}) if full and isinstance(state, dict) else state, full)
        check(type(held.rate_hz) is int and held.rate_hz in (1, 10), "a rate outside the two")
        check(tuple(p for p in PATHS if p in held.paths) == held.paths, "a path set wider than the frozen one")
        if got.spool is not None:
            ota_lite.parse_spool(spool.encode(got.spool))              # what the connector spools, the updater reads
        if full:
            view.take_get(doc, got.cockpit, 0, 0)
            cockpit.reported_view(state.get("reported") if isinstance(state, dict) else None)
        else:
            view.take_delta(doc, got.cockpit, 0)
        written = view.encode()
        if written is not None:
            _read, why = cockpit_rule.parse_desired(written, cockpit_rule.APPLY, BOOT)
            check(why in (None, "field-type", "stamp-order"), "the agent refuses the connector's file: %s" % why)   # both are the stamps'


def py_files(data: bytes) -> None:
    how, body = data[0] % 6 if data else 0, data[1:]
    if how == 0:
        report = cockpit.parse_report(body)
        check((report.values is None) is (report.why is not None), "a report with a value and a reason")
    elif how == 1:
        decided = cockpit.parse_outcome(body)
        check((decided.keys is None) is (decided.why is not None), "an outcome with a value and a reason")
    elif how == 2:
        for switch in cockpit_rule.SWITCHES:
            doc, why = cockpit_rule.parse_desired(body, switch, BOOT)
            check((doc is None) is (why is not None), "a desired file with a value and a reason")
    elif how == 3:
        status.parse(body)
    elif how == 4:
        status.parse_pi5(body)
    else:
        lines = body.decode("utf-8", "replace").split("\n")
        for prop_id in cockpit_table.PROP_IDS:
            got, _problems = cockpit_agent.parse_get(lines, prop_id)
            ledger = cockpit_agent.Ledger(None, {k: (v, 1) for k, v in got.items()})
            check(cockpit_agent.ledger_problems(json.loads(cockpit_agent.encode_ledger(ledger))) == [], "a value the ledger's reader refuses")
            sent = cockpit.parse_report(cockpit_agent.encode_report(ledger, "up"))
            check(sent.why is None, "the connector refuses the agent's report: %s" % sent.why)


_TOP: List[Path] = []


def _scratch_dir() -> Path:
    if not _TOP:
        _TOP.append(Path(tempfile.mkdtemp(prefix="sdv-py-fuzz-")))
        atexit.register(shutil.rmtree, str(_TOP[0]), True)
    return _TOP[0]


def _display(document: bytes, local: bool = False) -> None:
    """The document as a collect's, or with the mark beside it as a local run's fold."""
    top = _scratch_dir()
    if local:
        (top / twin_display.LOCAL_FILE).write_bytes(local_twin.MARK_BYTES)
    else:
        (top / twin_display.LOCAL_FILE).unlink(missing_ok=True)
    (top / twin_display.VSS_FILE).write_bytes(document)
    try:
        fields, source = twin_display.load(top)
    except twin_display.DisplayError:
        return
    json.dumps(twin_display.record(fields, source, 1, 1700000000.0), allow_nan=False)


def _held(number: str) -> None:
    check(abs(float(number)) != float("inf"), "a number that no float holds is written")


def py_cloud(data: bytes) -> None:
    how, body = data[0] % 3 if data else 0, data[1:]
    if how == 0:
        try:
            event = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):
            return
        done, _by, _name, state = breaker.decide(event)
        check(done in ("trip", "status", "none"), "a decision outside the three")
        check(done == "trip" or state != "ALARM", "an alarm that trips nothing")
    elif how == 1:
        topics = sorted(local_twin.update_topics(THING)) + ["$aws/rules/example_rule/" + THING]
        capture = "\n".join("%s %s" % (topics[kind % 3], part.hex()) for kind, part in _parts(body))
        messages = local_twin.parse_capture(capture)
        docs, _counts = local_twin.fold(messages, THING)
        drive, _taken = local_twin.series(messages, THING)
        for doc in (drive, *docs.values()):
            json.loads(json.dumps(doc, allow_nan=False), parse_int=_held, parse_float=_held)
        for doc in docs.values():
            _display((json.dumps(doc, indent=1, sort_keys=True, allow_nan=False) + "\n").encode("ascii"), local=True)
    else:
        _display(body)


def py_release(data: bytes) -> None:
    how, body = data[0] % 4 if data else 0, data[1:]
    if how == 0:
        try:
            st = release.parse(body, "statement")
            same = release.canonical(st) == body
        except release.ReleaseRefused:
            return
        if release.statement_problems(st) == []:
            release.expired(st, datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc))
            check(not same or release.parse(release.canonical(st), "statement") == st, "a statement that reads back as another")
    elif how == 1:
        try:
            gate = release.parse(body, "gate record")
        except release.ReleaseRefused:
            return
        if release.gate_record_problems(gate) == []:
            release.gate_problems({}, gate)
    elif how == 2:
        try:
            manifest = ota_manifest.parse(body)
        except ota_manifest.ManifestRefused:
            return
        ota_manifest.check(manifest, "orin", "arm64")
    else:
        try:
            ota_lite.parse_spool(body)
        except ota_lite.SpoolRefused:
            return


class _Offers:
    """The part of the sink that Feed calls: each value goes through its rows' conversions to the shell's text."""

    def offer(self, path: str, value: object, initial: bool = False, age: Optional[float] = 0.0) -> None:
        assert age is None or 0 <= age < float("inf")
        for row in vhal_map.ROWS:
            if row.source == path:
                try:
                    vhal_map.check_shell_text(vhal_map.set_command(row, vhal_map.convert(row, value)))
                except vhal_map.OutOfRange:
                    pass

    def source_down(self) -> None:
        pass

    def source_lost(self) -> str:
        return ""


def py_sink(data: bytes) -> None:
    """Three texts that only the car's own programs write (vhal_tap.py, witness.py, the agent itself). Each reader ends on a text nested
    deeper than Python's calls go, and load_witness on a time no float holds. None of the writers makes such a text, so those two ends
    are no finding here; any other is."""
    how, body = data[0] % 3 if data else 0, data[1:]
    try:
        if how == 0:
            feed = vhal_sink.Feed(_Offers(), lambda _text: None)
            for raw in body.split(b"\n"):
                feed.line(raw)
            feed.flush()
            feed.summary()
            return
        path = _scratch_dir() / "own.json"
        path.write_bytes(body)
        if how == 1:
            try:
                witness = vhal_sink.load_witness(path)
            except (vhal_sink.WitnessError, OverflowError):
                return
            due = [d for d, _path, _value in witness.records]
            check(due == sorted(due), "a record due before the one ahead of it")
            vhal_sink.no_source_rows(witness)
            for _due, source, value in witness.records:
                _Offers().offer(source, value)
            return
        try:
            ledger = cockpit_agent.load_ledger(path)
        except cockpit_agent.Refused:
            return
    except RecursionError:
        return
    path.write_bytes(cockpit_agent.encode_ledger(ledger))
    check(cockpit_agent.load_ledger(path) == ledger, "a ledger that reads back as another")
    sent = cockpit.parse_report(cockpit_agent.encode_report(ledger, "up"))
    check(sent.why is None, "the connector refuses the agent's report: %s" % sent.why)


VIEW_FILES = twin_view.INPUTS + (twin_view.SERIES, twin_view.CAR_FILE, twin_view.LOCAL_FILE)
VIEW_LITERAL = "example-literal"


def py_view(data: bytes) -> None:
    texts = {name: b"{}" for name in twin_view.INPUTS}
    texts.update((VIEW_FILES[kind % len(VIEW_FILES)], body) for kind, body in _parts(data))
    literals = twin_view.REDACT.Literals({"name": [VIEW_LITERAL]})
    try:
        page = twin_view.page_of(texts, literals)
    except (twin_view.ViewError, twin_view.REDACT.RedactError, RecursionError):      # the last: main's own last net refuses it
        return
    page.encode("ascii")                                              # as write_page does
    check(VIEW_LITERAL not in page, "a literal on the page")
    check("<script" not in page.lower(), "a script on the page")
    twin_view.page_findings(page, literals)


TOPICS = topics.Topics(THING, "example_rule", wish=True)
WISH_TOPICS = (TOPICS.wish_get_accepted, TOPICS.config_get_accepted, TOPICS.wish_update_delta, TOPICS.config_update_delta,
               TOPICS.wish_get_rejected, TOPICS.config_get_rejected)


def _orders(doc: Optional[Dict[str, Any]], whole: bool) -> Set[Tuple[str, Any, str]]:
    """The orders of a message: (key, the service's stamp, the value's text)."""
    state, meta = (doc or {}).get("state"), (doc or {}).get("metadata")
    if whole:
        state, meta = (part.get("desired") if isinstance(part, dict) else None for part in (state, meta))
    if not isinstance(state, dict):
        return set()
    stamps = {k: e.get("timestamp") for k, e in meta.items() if isinstance(e, dict)} if isinstance(meta, dict) else {}
    return {(k, stamps[k] if type(stamps.get(k)) is int else None, json.dumps(v)) for k, v in state.items()}


def py_wish(data: bytes) -> None:
    """No order comes from `config`, and none that was acknowledged comes
    again on this process's word."""
    join, held = wish.Join(TOPICS), config.Config(PATHS)
    view, given, last, done = cockpit.DesiredView(1, BOOT), set(), set(), set()     # type: ignore[var-annotated]
    for kind, payload in _parts(data):
        kind %= 9
        if kind == 6:                                                     # a report went out: these are decided
            join.acknowledged([cockpit.wish_of(k, stamp, json.loads(v)) for k, stamp, v in last])
            done |= last
            continue
        if kind > 6:
            join.asked() if kind == 7 else join.reset()
            continue
        if kind in (0, 2):
            given |= _orders(config.parse(payload), kind == 0)
        for topic, body in join.take(WISH_TOPICS[kind], payload):
            if topic not in (TOPICS.config_get_accepted, TOPICS.config_update_delta):
                check(topic in ("", TOPICS.config_get_rejected), "a topic the connector does not take")
                continue
            whole, doc = topic == TOPICS.config_get_accepted, config.parse(body)
            check(doc is not None or body == wish.BAD, "a joined document that is none")
            made = _orders(doc, whole)
            check(made <= given, "an order that did not come from `wish`")
            check(not made & done, "an order that was acknowledged")
            last = {(k, stamp, v) for k, stamp, v in made if stamp is not None and cockpit.is_key(k)}
            if doc is None:
                continue
            state = doc["state"]
            got = held.apply(state.get("desired", {}) if whole else state, whole)
            view.take_get(doc, got.cockpit, 0, 0) if whole else view.take_delta(doc, got.cockpit, 0)
            written = view.encode()
            if written is not None:
                cockpit_rule.parse_desired(written, cockpit_rule.APPLY, BOOT)


class _Key:
    """A key under which every statement of the right form verifies."""

    def __init__(self) -> None:
        self.images: Set[Any] = set()

    def verified(self, data: bytes, _sig: bytes) -> Optional[Dict[str, Any]]:
        try:
            st = release.parse(data, "statement")
            if release.canonical(st) != data or release.statement_problems(st) != []:
                return None
        except release.ReleaseRefused:
            return None
        self.images.add(st["image_id"])
        return st


OFFER, NOW = "sha256:" + "a" * 64, 1700000000.0
MONO, BOOT = 100.0, "b"              # the updater's own clock and start, as the seeds have them


def _readout(kind: str, body: bytes) -> None:
    board = {"name": "example", "reach": [], "kind": kind, "files": ["/etc/example"]}
    if kind == "ota-lite":
        board.update(state="/data/example", running=["/opt/example"])
    key = _Key()
    got = sw_ident.read_board(board, key, lambda _argv: body)             # type: ignore[arg-type]
    for p in got["parts"]:
        check(p["verdict"] in sw_ident.VERDICTS, "a verdict outside the five")
        check(p["verdict"] != "match" or p["statement"] is not None, "a match without a verified statement")
        check(p["verdict"] != "match" or p["part"] != "app" or p["digest"] in key.images, "a match with another image's statement")
    check(sw_ident.text_of([got]) != "", "a readout with no text")


def py_update(data: bytes) -> None:
    how, body = data[0] % 7 if data else 0, data[1:]
    top = _scratch_dir()
    if how == 0:
        u = ota_update.parse_update(body)
        if u is not None:
            check(ota_update.parse_update(ota_update.dump(u)) is not None or len(ota_update.dump(u)) > ota_update.UPDATE_MAX_BYTES,
                  "a record that does not read back")
    elif how == 1:
        (top / ota_update.ANSWER_FILE).write_bytes(body)
        answer = ota_update.read_answer(top, OFFER, 7)
        check(answer is None or json.loads(body) == {"statement": OFFER, "ask": 7, "answer": answer}, "an answer to another offer")
    elif how == 2:
        (top / "vehicle.json").write_bytes(body)
        ota_update.boot_id = lambda: BOOT
        why, source = ota_update.vehicle_problem(top / "vehicle.json", NOW, 40, True, mono=MONO)
        if why is None:
            v = json.loads(body)
            check(source == v["source"] != ota_update.STAND_IN and v["drive_inhibited"] is True and 40 <= v["energy_pct"] <= 100
                  and NOW - ota_update.WORD_MAX_AGE_S <= v["time"] <= NOW and MONO - ota_update.WORD_MAX_AGE_S <= v["mono"] <= MONO
                  and v["boot"] == BOOT, "an update allowed on a vehicle that is not ready")
        (top / ota_update.DRIVE_REQUEST_FILE).write_bytes(body)
        if ota_update.drive_requested(top, NOW):
            check(0 <= NOW - json.loads(body)["time"] <= ota_update.DRIVE_REQUEST_MAX_AGE_S, "an old request that is obeyed")
    elif how == 3:
        images = ota_update.parse_identity(body)
        check(ota_update.parse_identity(ota_update.identity_bytes(images)) == images, "an identity that reads back as another")
    elif how == 4:
        try:                                                              # ota-lite's own files: no writer nests one deeper than calls go
            ota_lite.parse_kept(body)
            ota_lite.parse_record(body)
            own = json.loads(body)
        except (ValueError, RecursionError):
            return
        ota_lite._release_ok(own)
        ota_lite._image_rec_ok(own)
    else:
        for kind in ("ota-lite",) if how == 5 else ("pi5", "cluster"):
            _readout(kind, body)


TARGETS: Dict[str, Callable[[bytes], None]] = {"py_wish": py_wish, "py_update": py_update,
                                               "py_config": py_config, "py_files": py_files, "py_cloud": py_cloud, "py_release": py_release,
                                               "py_sink": py_sink, "py_view": py_view}


# --- the long run ------------------------------------------------------------------------------------------------------------

class Lines:
    """The pairs of lines of sdv/ that an input reaches one after the other."""

    def __init__(self) -> None:
        self.seen: Set[Tuple[str, int, int]] = set()
        self.now: Set[Tuple[str, int, int]] = set()
        self.root = str(SDV)

    def _call(self, frame: Any, _event: str, _arg: Any) -> Any:
        name = frame.f_code.co_filename
        if not name.startswith(self.root) or name == __file__:
            return None
        last = [0]

        def line(inner: Any, _event: str, _arg: Any) -> Any:
            self.now.add((name, last[0], inner.f_lineno))
            last[0] = inner.f_lineno
            return line
        return line

    def new(self, target: Callable[[bytes], None], data: bytes) -> bool:
        self.now = set()
        sys.settrace(self._call)
        try:
            target(data)
        finally:
            sys.settrace(None)
        fresh = not self.now <= self.seen
        self.seen |= self.now
        return fresh


def change(rng: random.Random, data: bytes, corpus: Sequence[bytes]) -> bytes:
    x = bytearray(data)
    for _ in range(1 << rng.randrange(4)):
        i, n = rng.randrange(len(x) + 1), rng.choice((1, 2, 4, 16, 64))
        what = rng.randrange(8)
        if what == 0 and i < len(x):
            x[i] ^= 1 << rng.randrange(8)
        elif what == 1 and i < len(x):
            x[i] = rng.randrange(256)
        elif what == 2:
            del x[i:i + n]
        elif what == 3:
            x[i:i] = x[rng.randrange(len(x) + 1):][:n]
        elif what == 4:
            x[i:i] = rng.choice(INTERESTING)
        elif what == 5:
            other = rng.choice(corpus)
            at = rng.randrange(len(other) + 1)
            x[i:i + n] = other[at:at + rng.choice((n, 256))]
        elif what == 6:                                               # one JSON word or number for another
            words = [m for m in range(len(x)) if x[m:m + 1] in b':,[']
            if words:
                at = rng.choice(words) + 1
                end = min([m for m in (x.find(c, at) for c in b",]}") if m >= 0] or [at])
                x[at:end] = rng.choice(INTERESTING)
        elif i < len(x):
            x[i:] = b""
    return bytes(x[:MAX_LEN])


def long_run(target: Callable[[bytes], None], seeds: Sequence[bytes], corpus_dir: Path, seconds: float, seed: Optional[int]) -> int:
    rng, lines, corpus, faults = random.Random(seed), Lines(), [b""], set()
    corpus_dir.mkdir(parents=True, exist_ok=True)

    def one(data: bytes, keep: bool) -> None:
        try:
            fresh = lines.new(target, data)
        except Exception as exc:                                       # noqa: BLE001 - every one is a finding
            tb = traceback.extract_tb(exc.__traceback__)
            where = (type(exc).__name__, tb[-1].filename, tb[-1].lineno)
            if where not in faults:
                faults.add(where)
                (corpus_dir / ("crash-" + hashlib.sha256(data).hexdigest()[:16])).write_bytes(data)
                print("fault: %s in %s line %s" % (where[0], Path(where[1]).name, where[2]), flush=True)
            return
        if fresh:
            corpus.append(data)
            if keep:
                (corpus_dir / hashlib.sha256(data).hexdigest()[:16]).write_bytes(data)

    for data in seeds:
        one(data, False)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        one(change(rng, rng.choice(corpus), corpus), True)
    print("faults %d" % len(faults))
    return 1 if faults else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Fuzz one Python target, or play files through it once.")
    ap.add_argument("target", choices=sorted(TARGETS))
    ap.add_argument("--seconds", type=float, help="how long to change inputs")
    ap.add_argument("--corpus", type=Path, help="where a long run keeps what it finds")
    ap.add_argument("--seed", type=int, help="a long run's first random number")
    ap.add_argument("inputs", nargs="+", type=Path)
    a = ap.parse_args(argv)
    files = [f for p in a.inputs for f in (sorted(p.iterdir()) if p.is_dir() else [p])]
    if (a.seconds is None) is not (a.corpus is None):
        ap.error("--seconds and --corpus go together")
    if a.seconds is not None:
        return long_run(TARGETS[a.target], [f.read_bytes() for f in files if not f.name.startswith("crash-")], a.corpus, a.seconds, a.seed)
    for f in files:
        print(f, file=sys.stderr)
        TARGETS[a.target](f.read_bytes())
    print("replayed %d" % len(files))
    return 0 if files else 1


if __name__ == "__main__":
    sys.exit(main())
