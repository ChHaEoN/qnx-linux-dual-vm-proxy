"""car_data.py -- everything the twin holds about one car: given out, or erased (sdv/cloud; twinctl's export-car, erase-car).

Standard library only. twinctl.py loads this file by its path and gives it itself (`tw`) and its Twin (`t`): every call goes
through twinctl's one runner, under its caller's check, and every line through its redactor.

WHAT IS HELD ABOUT A CAR, and how its own is told from another's
  the `vss` and `config` shadows of its thing, and `wish`, where the operator's orders to it stand
  rows in the bucket's telemetry/ and errors/: one JSON object a line, many cars in one object (the stream buffers all of
      them). A row is the car's when its `thing`, which the service writes from the topic, is the car's name. A record under
      errors/ carries the row it is about in base64 (rawData). A line that cannot be read is the car's when it holds the
      car's name as a JSON string; else it is left as it is and counted
  athena-results/: copies of rows, with no word of whose; an erasure takes all of them, whichever car they are of, and
      deletes no original of another car by it. An export leaves them out: the originals are in it
  on this PC: the shadows' replies and the query replies in the state directory, and the values of the orders in state.json. Exports,
      what twin_view.py collected and the pages in the state directory are named, not deleted: a person put them there

A CAR THAT IS TORN DOWN, or that the names file no longer gives, still has rows. It is named by --thing NAME, which is held to the
names this state recorded (salted hashes): a name it never had is refused, and none is printed. --car says whose number it had.

PLAN FIRST. The first call sends reads only, prints what it found and a hash; the second needs --approve STEP:HASH and the same
--until. --until is the moment the listing is cut at: an object that came later is in neither the plan nor the run, so a car
that goes on sending does not change what was approved. `erase-car` can be run again for what came later.

AN OBJECT THAT MIXES CARS is written back without this car's lines, every other byte as it was. That needs s3:PutObject under
telemetry/ and errors/. TWIN_ERASE=1 in the names file renders it as a managed policy of its own, which the owner attaches to
the operator role for that run; without the key a plan with a mixed object says so and gives no approval. Attached or not is
not read: the write back goes first, so a role without it is refused before anything was changed. The object's age starts again,
so its other rows expire later than they would have.

BOUNDS  MAX_OBJECTS and MAX_BYTES for one call: the cost of its reads and the time it takes. Over them it is refused.

Does not demonstrate: that a copy is gone from the service's own backups, that a person asked for it, or who a car belongs to.
"""
from __future__ import annotations

import base64
import csv
import datetime
import hashlib
import io
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

EXPORT, ERASE = "export-car", "erase-car"
ROW_PREFIXES = ("telemetry/", "errors/")
RESULTS = "athena-results/"
MAX_OBJECTS = 5000                    # design: objects one call reads
MAX_BYTES = 1 << 30                   # design: and their bytes
UNTIL = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
ALL_KEYS = 1000                       # the service's most keys in one delete-objects
FIELDS = {
    "telemetry.jsonl": "the car's telemetry batches as they are stored, one JSON object a line",
    "telemetry.csv": "the same samples as a table, one line a sample; an empty cell is a value that was not known then",
    "errors.jsonl": "batches of the car that the storage could not take, as they were kept with the reason",
    "shadow-vss.json": "the twin's last view of the car: `reported` is what the car said, `metadata` when (Unix s)",
    "shadow-wish.json": "the orders to the car that stand: `desired` is what was asked for",
    "shadow-config.json": "the car's settings: `desired` is what was asked for, `reported` what the car said",
    "columns of telemetry.csv": {
        "t_ms": "the time of the sample by the car's clock, Unix ms", "rx_ms": "when the cloud received its batch, Unix ms",
        "batch": "the batch's number since the connector started",
        "Vehicle.*": "a signal by its name in the COVESA Vehicle Signal Specification; a yes or no is 1 or 0"},
}


class Item(NamedTuple):
    key: str
    etag: str
    size: int


class Sorted(NamedTuple):
    mine: List[bytes]          # the car's lines
    rest: bytes                # every other byte, in order
    unknown: int               # lines of `rest` that cannot be read


# --- whose a line is ------------------------------------------------------------------------------------------------------

def _thing_of(row: Any) -> Optional[str]:
    thing = row.get("thing") if isinstance(row, dict) else None
    return thing if isinstance(thing, str) else None


def whose(line: bytes, thing: str, errors: bool) -> Optional[bool]:
    """Whether a stored line is `thing`'s; None when it cannot be read and does not name it."""
    try:
        row = json.loads(line)
        if errors:
            row = json.loads(base64.b64decode(row["rawData"], validate=True))
        got = _thing_of(row)
    except (ValueError, KeyError, TypeError, RecursionError):
        got = None
    if got is not None:
        return got == thing
    return True if json.dumps(thing).encode("ascii") in line else None


def sort_lines(data: bytes, thing: str, errors: bool) -> Sorted:
    mine: List[bytes] = []
    rest: List[bytes] = []
    unknown = 0
    for line in re.findall(rb"[^\n]*\n|[^\n]+", data):
        what = whose(line, thing, errors) if line.strip() else False
        (mine if what else rest).append(line)
        unknown += what is None
    return Sorted(mine, b"".join(rest), unknown)


def samples(lines: Sequence[bytes]) -> Tuple[List[str], List[Dict[str, Any]]]:
    """(the signals' names, one record a sample) of telemetry lines; a line of another shape gives none."""
    names: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for line in lines:
        try:
            row = json.loads(line)
            paths, rows = [str(p) for p in row["paths"]], list(row["rows"])
            for cells in rows:
                out.append(dict(zip(paths, cells[1:]), t_ms=cells[0], rx_ms=row.get("rx_ms"), batch=row.get("batch")))
        except (ValueError, KeyError, TypeError, IndexError):
            continue
        names |= set(paths)
    return sorted(names), out


def table(lines: Sequence[bytes]) -> bytes:
    names, rows = samples(lines)
    text = io.StringIO()
    w = csv.DictWriter(text, ["t_ms", "rx_ms", "batch"] + names, restval="", lineterminator="\n")
    w.writeheader()
    w.writerows(sorted(rows, key=lambda r: (str(type(r["t_ms"])), r["t_ms"])))
    return text.getvalue().encode("utf-8")


# --- the account's side -----------------------------------------------------------------------------------------------------

def c_get_object(tw: Any, t: Any, key: str, out: Path) -> Any:
    return tw.R("s3api", "get-object", "--bucket", t.n.bucket, "--key", key, out.as_posix())


def c_put_object(tw: Any, t: Any, key: str, body: Path) -> Any:
    return tw.W("s3api", "put-object", "--bucket", t.n.bucket, "--key", key, "--body", body.as_posix())


def c_shadow_delete(tw: Any, t: Any, thing: str, label: str, shadow: str) -> Any:
    return tw.W("iot-data", "delete-thing-shadow", "--thing-name", thing, "--shadow-name", shadow,
                (t.state_dir / "replies" / ("shadow-erased-%s%s.json" % (label, shadow))).as_posix())


def listing(tw: Any, t: Any, until: str) -> List[Item]:
    """The bucket's objects that were there at `until`."""
    got = t.aws.read(tw.c_objects(t))
    cut = datetime.datetime.fromisoformat(until.replace("Z", "+00:00"))
    out = []
    for o in (got or {}).get("Contents", []) or []:
        try:
            when = datetime.datetime.fromisoformat(str(o["LastModified"]).replace("Z", "+00:00"))
            item = Item(str(o["Key"]), str(o.get("ETag", "")), int(o["Size"]))
        except (KeyError, ValueError, TypeError):
            tw.refuse("car-listing-unreadable", "an object of the bucket is listed without its key, its size or its time: nothing was changed")
        if when <= cut:
            out.append(item)
    return sorted(out)


class Car:
    """One command's work: whose data, up to when, and the directory its copies pass through."""

    def __init__(self, tw: Any, t: Any, car: Optional[int], until: Optional[str], thing: Optional[str] = None) -> None:
        self.tw, self.t, self.car = tw, t, car
        if t.n.rehearsal:
            tw.refuse("car-rehearsal", "the rehearsal stores nothing of a car: nothing was read or printed")
        self.made = "thing" if car is None else "fleet-thing-%d" % car
        self.named = thing is not None
        if thing is not None:
            if not t.thing_on_record("TWIN_THING" if car is None else "TWIN_FLEET_THING_%d" % car, thing):
                tw.refuse("car-name-not-on-record", "--thing is not a name this state recorded for that car (the name is not printed): "
                          "whose data it would touch is not known; nothing was read")
            tw.OUT.use(dict(tw.OUT.kinds, **{"fleet-thing": sorted(set(tw.OUT.kinds.get("fleet-thing", [])) | {thing})}))
            self.thing = thing
        else:
            gone = "; a car that was torn down is named by --thing NAME"
            if car is not None and car not in t.n.fleet:
                tw.refuse("car-unknown", "the names file gives no thing for that car (TWIN_FLEET_THING_%d): nothing was read%s" % (car, gone))
            if t.state.status(self.made) != "created":
                tw.refuse("car-needs-thing", "the step %s is not recorded as made and proven: which data are the car's is not known; "
                          "nothing was read%s" % (self.made, gone))
            self.thing = t.n.thing if car is None else t.n.fleet_thing(car)
        self.label = "" if car is None else "car%d-" % car          # c_shadow_read's
        self.name = "the twin's own car" if car is None else "fleet car %d" % car
        present = tw.now()
        if until is not None and (UNTIL.fullmatch(until) is None or until > present):
            tw.refuse("car-until-form", "--until is a moment that has passed, as YYYY-MM-DDTHH:MM:SSZ: nothing was read")
        self.until = until or present
        self.work = t.state_dir / "car-work"
        self.has_bucket = t.state.status("bucket") in tw.OURS

    def words(self, step: str) -> str:
        return "twinctl %s%s%s --until %s" % (step, "" if self.car is None else " --car %d" % self.car,
                                              " --thing NAME" if self.named else "", self.until)

    @property
    def shadows(self) -> Tuple[str, ...]:
        """The orders' shadow always: a state that lost its step's record says nothing of the service's."""
        return tuple(self.tw.SHADOWS) + (self.tw.WISH_SHADOW,)

    def reading(self, shadow: str) -> Any:
        return self.tw.R("iot-data", "get-thing-shadow", "--thing-name", self.thing, "--shadow-name", shadow,
                         (self.t.state_dir / "replies" / ("shadow-read-%s%s.json" % (self.label, shadow))).as_posix())

    def items(self) -> List[Item]:
        return listing(self.tw, self.t, self.until) if self.has_bucket else []

    def rows(self, items: Sequence[Item]) -> List[Item]:
        """The objects that hold rows, inside the bounds."""
        out = [i for i in items if i.key.startswith(ROW_PREFIXES)]
        if len(out) > MAX_OBJECTS or sum(i.size for i in out) > MAX_BYTES:
            self.tw.refuse("car-too-much", "the bucket holds more than %d objects or %d bytes of rows: one call does not read that much; "
                           "nothing was changed" % (MAX_OBJECTS, MAX_BYTES))
        return out

    def fetch(self, item: Item) -> bytes:
        self.work.mkdir(parents=True, exist_ok=True, mode=0o700)
        out = self.work / "object"
        out.unlink(missing_ok=True)
        if self.t.aws.read(c_get_object(self.tw, self.t, item.key, out)) is None or not out.is_file():
            self.tw.refuse("car-object-gone", "an object that was listed is not there any more (it expired, or another run took it): print "
                           "the plan again")
        data = out.read_bytes()
        if len(data) != item.size:
            self.tw.refuse("car-object-cut", "an object did not come whole: nothing was made of it")
        return data

    def shadow(self, shadow: str) -> Optional[bytes]:
        call = self.reading(shadow)
        out = Path(call.args[-1])
        out.unlink(missing_ok=True)
        return out.read_bytes() if self.t.aws.read(call) is not None and out.is_file() else None

    def clean(self) -> None:
        shutil.rmtree(self.work, ignore_errors=True)


def _digest(parts: Sequence[Any]) -> str:
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()


def _record(t: Any, kind: str, record: Dict[str, Any]) -> None:
    t.state.data.setdefault(kind, []).append(record)
    t.state.save()


def _step(tw: Any, t: Any, name: str) -> Any:
    return t.render(tw.Step(name, "-", "one car's data", lambda _t, _r: tw.Built(), None, kind="other"))


# --- export -------------------------------------------------------------------------------------------------------------------

def export_car(tw: Any, t: Any, car: Optional[int], until: Optional[str], approve: Optional[str], thing: Optional[str] = None) -> int:
    c = Car(tw, t, car, until, thing)
    tw.require_caller(t)
    items = c.rows(c.items())
    rd = _step(tw, t, EXPORT)
    calls = [c.reading(s) for s in c.shadows]
    digest = tw.render_hash(t, rd, EXPORT, calls, {"car": car, "until": c.until, "listing": _digest(items)})
    if not tw.approved(t, EXPORT, EXPORT, digest, approve):
        tw.say("export-car: everything held about %s, copied to this PC. Nothing in the account is changed." % c.name)
        tw.say("  reads its shadows (%s) and %d stored object(s), %d bytes, up to %s; only its own rows are kept"
               % (", ".join(c.shadows), len(items), sum(i.size for i in items), c.until))
        tw.say("  writes %s, a directory of this login's only" % ", ".join(k for k in FIELDS if "." in k and " " not in k))
        tw.say("render sha256: %s" % digest)
        tw.say("to go on, once the owner said yes to this: %s --approve %s:%s" % (c.words(EXPORT), EXPORT, digest))
        tw.note_approval(t, EXPORT, EXPORT, digest, "shown")
        return int(tw.EXIT_SHOWN)
    tw.note_approval(t, EXPORT, EXPORT, digest, "used")
    tw.spend(t, EXPORT, EXPORT, digest)
    files: Dict[str, bytes] = {}
    unknown = 0
    try:
        held: Dict[str, List[bytes]] = {p: [] for p in ROW_PREFIXES}
        for item in items:
            prefix = next(p for p in ROW_PREFIXES if item.key.startswith(p))
            got = sort_lines(c.fetch(item), c.thing, prefix == "errors/")
            held[prefix] += [ln if ln.endswith(b"\n") else ln + b"\n" for ln in got.mine]
            unknown += got.unknown
    finally:
        c.clean()
    files["telemetry.jsonl"], files["errors.jsonl"] = (b"".join(held[p]) for p in ROW_PREFIXES)
    files["telemetry.csv"] = table(held["telemetry/"])
    for s in c.shadows:
        doc = c.shadow(s)
        if doc is not None:
            files["shadow-%s.json" % s] = doc
    files["fields.json"] = (json.dumps(FIELDS, indent=1, sort_keys=True) + "\n").encode("ascii")
    files["manifest.json"] = (json.dumps({"format": 1, "until": c.until, "made": tw.now(), "lines_not_readable": unknown, "files": {
        name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()} for name, data in sorted(files.items())}},
        indent=1, sort_keys=True) + "\n").encode("ascii")
    out = export_dir(t, c) / digest[:12]
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, data in files.items():
        tw.write_atomic(out / name, data)
    _record(t, "car_exports", {"car": car, "until": c.until, "at": tw.now(), "files": len(files)})
    tw.say("export-car: written: %d file(s), %d telemetry line(s), %d error line(s), in %s" % (
        len(files), len(held["telemetry/"]), len(held["errors/"]), out))
    if unknown:
        tw.say("  %d stored line(s) could not be read and name no car: they are not in it" % unknown)
    tw.say("  it is personal data: delete it here once it was handed over")
    return int(tw.EXIT_OK)


def export_dir(t: Any, c: Car) -> Path:
    return Path(t.state_dir) / "exports" / ("car-%d" % (c.car or 1))


# --- erasure -------------------------------------------------------------------------------------------------------------------

def local_copies(t: Any, c: Car) -> List[Path]:
    """The raw replies on this PC that hold this car's data: its shadows' and its settings', and every query's (they name no car)."""
    replies = Path(t.state_dir) / "replies"
    if not replies.is_dir():
        return []
    own = re.compile(r"shadow-(read|erased|deleted)-%s(vss|config|wish)\.json|shadow-(written|deleted)-wish%s\.json"
                     % (re.escape(c.label), "" if c.car is None else "-car%d" % c.car))
    last = (t.state.data.get("cockpit_desired") or [{}])[-1]
    out = []
    for f in sorted(replies.iterdir()):
        if own.fullmatch(f.name) or "-athena-get-query-results" in f.name \
                or (f.name.startswith("cockpit-desired") and last.get("car", 0) == c.car):
            out.append(f)
    return out


def orders(t: Any, c: Car) -> List[Dict[str, Any]]:
    """The records of the orders to this car that still hold their value."""
    return [o for o in t.state.data.get("cockpit_desired") or [] if o.get("car") == c.car and "value" in o]


def erase_car(tw: Any, t: Any, car: Optional[int], until: Optional[str], approve: Optional[str], thing: Optional[str] = None) -> int:
    c = Car(tw, t, car, until, thing)
    tw.require_caller(t)
    rd = _step(tw, t, ERASE)
    listed = c.items()
    results = [i for i in listed if i.key.startswith(RESULTS)]
    whole: List[Item] = []
    mixed: Dict[str, bytes] = {}
    lines = unknown = 0
    try:
        for item in c.rows(listed):
            got = sort_lines(c.fetch(item), c.thing, item.key.startswith("errors/"))
            unknown += got.unknown
            lines += len(got.mine)
            if got.mine and got.rest.strip():
                mixed[item.key] = got.rest
            elif got.mine:
                whole.append(item)
    finally:
        c.clean()
    keys = [i.key for i in whole + results]
    for start in range(0, len(keys), ALL_KEYS):
        rd.render.put("delete-%04d" % (start // ALL_KEYS), {"Objects": [{"Key": k} for k in keys[start:start + ALL_KEYS]], "Quiet": True})
    shadows = [c_shadow_delete(tw, t, c.thing, c.label, s) for s in c.shadows]
    digest = tw.render_hash(t, rd, ERASE, shadows, {"car": car, "until": c.until, "delete": _digest(whole + results),
                                                    "rewrite": {k: hashlib.sha256(v).hexdigest() for k, v in mixed.items()}})
    if mixed and not t.n.erase:
        tw.refuse("erase-needs-grant", "%d object(s) hold rows of this car and of others: to write them back without this car's the operator "
                  "role needs s3:PutObject there: TWIN_ERASE=1 in the names file, and the managed policy that plan then renders attached "
                  "to the role (sdv/cloud/README.md). Nothing was changed" % len(mixed))
    if not tw.approved(t, ERASE, ERASE, digest, approve):
        tw.say("erase-car: everything held about %s up to %s. THIS IS PERMANENT: export-car first, if a copy is wanted." % (c.name, c.until))
        tw.say("  %d stored line(s) of this car: %d object(s) deleted, %d object(s) written back without them (their age starts again)"
               % (lines, len(whole), len(mixed)))
        tw.say("  %d object(s) under %s deleted: query results, which do not say whose rows they copy" % (len(results), RESULTS))
        tw.say("  its shadows deleted (%s), a wish that waits in them included" % ", ".join(c.shadows))
        tw.say("  on this PC: %d raw repl(ies) deleted, and the value taken out of %d recorded order(s)"
               % (len(local_copies(t, c)), len(orders(t, c))))
        if unknown:
            tw.say("  left: %d stored line(s) that cannot be read and name no car" % unknown)
        for what in left(t, c):
            tw.say("  left: " + what)
        tw.say("render sha256: %s" % digest)
        tw.say("to go on, once the owner said yes to this: %s --approve %s:%s" % (c.words(ERASE), ERASE, digest))
        tw.note_approval(t, ERASE, ERASE, digest, "shown")
        return int(tw.EXIT_SHOWN)
    tw.require_operator(t)
    tw.note_approval(t, ERASE, ERASE, digest, "used")
    tw.spend(t, ERASE, ERASE, digest)
    record = {"car": car, "until": c.until, "at": tw.now(), "status": "sending", "deleted": len(keys), "written_back": len(mixed)}
    _record(t, "car_erasures", record)

    def failed(what: str, code: str) -> None:
        record["status"] = "failed"
        t.state.save()
        tw.refuse("erase-failed", "%s was refused (%s): part of the erasure is done and part is not; run erase-car again, with a new "
                  "approval for what is then held" % (what, code))
    rd.render.write()
    try:
        c.work.mkdir(parents=True, exist_ok=True, mode=0o700)
        for key, rest in sorted(mixed.items()):
            body = c.work / "body"
            body.write_bytes(rest)
            got = t.aws.run(c_put_object(tw, t, key, body), ERASE)
            if got.rc != 0:
                failed("writing an object back (is operator-erase-policy attached to the operator role?)", got.code)
        for name in sorted(rd.render.texts):
            got = t.aws.run(tw.c_delete_objects(t, rd.render.url(name)), ERASE)
            if got.rc != 0 or (got.obj or {}).get("Errors"):
                failed("a delete of objects", got.code or "errors in the reply")
        for call in shadows:
            got = t.aws.run(call, ERASE)
            if got.rc != 0 and not got.missing:
                failed("a shadow's delete", got.code)
        wrong = _look_again(c, set(keys), mixed)
    finally:
        c.clean()
    # last: the reads just made leave replies of their own
    for f in local_copies(t, c):
        f.unlink(missing_ok=True)
    for o in orders(t, c):
        del o["value"]
    t.state.save()                                      # and once more below: the copy beside state.json is the version before
    if wrong:
        failed("the look afterwards", "; ".join(wrong))
    record["status"] = "erased"
    t.state.save()
    tw.say("erase-car: done and read back: %d line(s) of %s are gone, %d object(s) deleted, %d written back" % (lines, c.name, len(keys), len(mixed)))
    for what in left(t, c):
        tw.say("  left: " + what)
    return int(tw.EXIT_OK)


def _look_again(c: Car, deleted: Set[str], mixed: Dict[str, bytes]) -> List[str]:
    """What is not as it should be after an erasure."""
    present = {str(o.get("Key")): o for o in (c.t.aws.read(c.tw.c_objects(c.t)) or {}).get("Contents", []) or []} if c.has_bucket else {}
    out = []
    if deleted & set(present):
        out.append("%d deleted object(s) are still listed" % len(deleted & set(present)))
    bad = sum(1 for key, rest in mixed.items() if key not in present or c.fetch(Item(key, "", len(rest))) != rest)
    if bad:
        out.append("%d object(s) written back do not read back as written" % bad)
    if any(c.shadow(s) is not None for s in c.shadows):
        out.append("a shadow is there (the car may be connected: withdraw its consent or stop it first)")
    return out


def collected(t: Any, c: Car) -> List[str]:
    """What twin_view.py left in the state directory of this car, or of a car it does not say: its directories, and every page or series."""
    top = Path(t.state_dir)
    out = []
    for d, dirs, files in os.walk(str(top)):
        dirs[:] = sorted(x for x in dirs if Path(d) != top or x not in ("exports", "replies", "render", "rehearsal", "car-work"))
        here = str(Path(d).relative_to(top))
        if "vss.json" in files:
            try:
                doc = json.loads(Path(d, "car.json").read_bytes()) if "car.json" in files else {"car": None}
                whom = doc.get("car", "?")
            except (OSError, ValueError, AttributeError):
                whom = "?"
            if whom in (c.car, "?"):
                out.append(here + "/")
        out += [f if here == "." else "%s/%s" % (here.replace(os.sep, "/"), f) for f in sorted(files)
                if f.endswith(".html") or (f.startswith("series") and f.endswith(".json"))]
    return out


def left(t: Any, c: Car) -> List[str]:
    out = ["the service's logs that name the car, until they expire", "rows still on their way through the stream: run it again after a while",
           "what the car sends from now on, while it is connected and its user agrees"]
    kept = export_dir(t, c)
    if kept.is_dir() and any(kept.iterdir()):
        out.append("%d export(s) of this car on this PC (%s): delete them once handed over" % (len(os.listdir(str(kept))), kept))
    views = collected(t, c)
    if views:
        out.append("%d collected cop(ies) of the twin's view in the state directory, for you to delete: %s" % (len(views), ", ".join(views)))
    out.append("pages and series that twin_view.py or twin_series.py wrote outside the state directory: they are not known here")
    return out
