"""ota_manifest.py -- the per-host manifest's loader for the updater ota-lite (sdv/ota).

Standard library only, so the updater runs on a host's Python with no package beyond
the health check's kuksa-client.

WHAT IT CHECKS
  load(path, host_role, arch) refuses, before anything else, a manifest whose real path lies inside the repo (the
  manifest never enters the repo), then a file over MAX_BYTES, one that is not UTF-8 JSON, or that holds a duplicate
  key (the spool's rule: a parser that keeps the last duplicate would let a second value past a reader's eye). Then:
    schema   manifest.schema.json beside this file (the local-build
             pull carries store_id; the ecr ref names the placeholder <registry> and sdv-twin/<name>);
    cross    the checks the schema cannot express: (name, image_id) unique; an image_id never
             in both classes; every allowed_scenarios name defined; at most one replay_source; host_role and arch the
             given ones; every source.rtf min <= mean <= max. And the loader's own, each because the updater selects
             or builds by them: an image_id names one container entry only (a spool record selects by image_id
             alone); scenario names unique (the hand-off maps a name to one recording); an ecr ref's repository is
             sdv-twin/<the entry's name> and its digest the entry's manifest_digest; a path starting with
             '~' starts with '~/' ('~user' would name another account's home); in the optional `ota` section
             the release key and the test key never share a pin or a public key file, so the one pin under which
             ota-lite allows test statements is never the release pin.
  Every finding names a place in the file and a rule, never a value from it.

validate(schema, instance) is a draft 2020-12 validator for the keywords that schema uses ($ref to #/$defs, type,
const, enum, pattern, maxLength, minimum, maximum, exclusiveMinimum, items, minItems, maxItems, uniqueItems,
required, properties, additionalProperties, maxProperties, allOf, anyOf, oneOf, not, if/then/else). Two places where
it is stricter than a Python JSON Schema validator, as sdv/connector/appstate.py is: an integer is an int and never a
float such as 1.0, and a pattern's `$` is ECMA-262's (the end of the input only, never before a trailing newline).
tests/test_sdv_ota.py holds it to jsonschema's validator on every case it has.

Does not demonstrate: that any listed image or recording exists or is what its digest says (the updater proves an
image after every pull or load and hashes a recording before every hand-off), or any secure OTA property.
"""
from __future__ import annotations

import errno
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
SCHEMA_FILE = Path(__file__).resolve().with_name("manifest.schema.json")
MAX_BYTES = 1 << 20                 # a design bound: 64 components and 64 scenarios fit in a small fraction of it
VEHICLE_ROLES = ("orin", "pi4-linux")   # the boards of a vehicle: their manifest asks for VEHICLE_RULE or has to say bench
VEHICLE_RULE = "held"               # ota_lite.PARKED's rule for a vehicle
ECR_REPO_PREFIX = "sdv-twin/"       # a constant namespace with no names-file value in it

_DIGEST = re.compile(r"@(sha256:[0-9a-f]{64})\Z")


class ManifestRefused(ValueError):
    """The manifest fails a check: the updater refuses it and nothing runs."""

    def __init__(self, problems: List[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = list(problems)


class _Duplicate(Exception):
    pass


def _no_duplicates(pairs: List[Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _Duplicate()
        out[k] = v
    return out


def inside(path: Any, root: Path = REPO) -> bool:
    """Whether the real path of `path` is `root` or lies under it (symbolic links followed). A loop of links has no real
    path: it counts as inside, so every caller refuses it."""
    r, top = Path(os.path.realpath(str(Path(path).expanduser()))), Path(root).resolve()
    try:
        os.stat(str(r))
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return True
    return r == top or top in r.parents


def load_schema() -> Dict[str, Any]:
    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


# --- the validator ---------------------------------------------------------------------------------------------------

def ecma(pattern: str) -> str:
    """The pattern with each `$` outside a character class and not escaped written as \\Z (ECMA-262's end of input)."""
    out: List[str] = []
    i, in_class = 0, False
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            out.append(pattern[i:i + 2])
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "$":
            c = "\\Z"
        out.append(c)
        i += 1
    return "".join(out)


_TYPES = {"string": str, "object": dict, "array": list, "boolean": bool}


def _type_ok(name: str, v: Any) -> bool:
    if name == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if name == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if name == "null":
        return v is None
    t = _TYPES.get(name)
    return t is not None and isinstance(v, t)


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return bool(a == b)


def _resolve(root: Mapping[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        raise ValueError("only local references are followed: %s" % ref)
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def validate(schema: Any, instance: Any, root: Optional[Mapping[str, Any]] = None, at: str = "") -> List[str]:
    """Why `instance` fails `schema`: [] when it passes. Each finding is '<where>: <keyword>'."""
    root = schema if root is None else root
    where = at or "/"
    if schema is True:
        return []
    if schema is False:
        return ["%s: false" % where]
    errs: List[str] = []
    if "$ref" in schema:
        errs += validate(_resolve(root, schema["$ref"]), instance, root, at)
    if "type" in schema:
        types_ = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(t, instance) for t in types_):
            return errs + ["%s: type" % where]
    if "const" in schema and not _equal(instance, schema["const"]):
        errs.append("%s: const" % where)
    if "enum" in schema and not any(_equal(instance, e) for e in schema["enum"]):
        errs.append("%s: enum" % where)
    if isinstance(instance, str):
        if "pattern" in schema and re.search(ecma(schema["pattern"]), instance) is None:
            errs.append("%s: pattern" % where)
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errs.append("%s: maxLength" % where)
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errs.append("%s: minimum" % where)
        if "maximum" in schema and instance > schema["maximum"]:
            errs.append("%s: maximum" % where)
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            errs.append("%s: exclusiveMinimum" % where)
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errs.append("%s: minItems" % where)
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errs.append("%s: maxItems" % where)
        if schema.get("uniqueItems"):
            seen = [json.dumps(x, sort_keys=True) for x in instance]
            if len(set(seen)) != len(seen):
                errs.append("%s: uniqueItems" % where)
        if "items" in schema:
            for i, item in enumerate(instance):
                errs += validate(schema["items"], item, root, "%s/%d" % (at, i))
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in instance:
                errs.append("%s: required %s" % (where, k))
        for k, v in instance.items():
            if k in props:
                errs += validate(props[k], v, root, "%s/%s" % (at, k))
            elif "additionalProperties" in schema:
                if schema["additionalProperties"] is False:
                    errs.append("%s: additionalProperties %s" % (where, k if re.fullmatch(r"[a-z_]{1,32}", k) else "(a key)"))
                else:
                    errs += validate(schema["additionalProperties"], v, root, "%s/%s" % (at, k))
        if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
            errs.append("%s: maxProperties" % where)
    for sub in schema.get("allOf", []):
        errs += validate(sub, instance, root, at)
    if "anyOf" in schema and not any(validate(s, instance, root, at) == [] for s in schema["anyOf"]):
        errs.append("%s: anyOf" % where)
    if "oneOf" in schema:
        n = sum(1 for s in schema["oneOf"] if validate(s, instance, root, at) == [])
        if n != 1:
            errs.append("%s: oneOf (%d of %d match)" % (where, n, len(schema["oneOf"])))
    if "not" in schema and validate(schema["not"], instance, root, at) == []:
        errs.append("%s: not" % where)
    if "if" in schema:
        branch = "then" if validate(schema["if"], instance, root, at) == [] else "else"
        if branch in schema:
            errs += validate(schema[branch], instance, root, at)
    return errs


# --- the loader ------------------------------------------------------------------------------------------------------

def parse(data: bytes) -> Any:
    """The manifest's JSON value; ManifestRefused when it is not UTF-8 JSON or holds a duplicate key."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ManifestRefused(["the manifest is not UTF-8"]) from None
    try:
        return json.loads(text, object_pairs_hook=_no_duplicates)
    except _Duplicate:
        raise ManifestRefused(["the manifest holds a duplicate key"]) from None
    except (ValueError, RecursionError):                # no JSON; or JSON nested deeper than the reader goes
        raise ManifestRefused(["the manifest is not JSON"]) from None


def _paths(m: Mapping[str, Any]) -> List[str]:
    out: List[str] = []
    for c in m["components"]:
        pull = c.get("pull") or {}
        if "tar_path" in pull:
            out.append(pull["tar_path"])
        out += [f["path"] for f in c.get("files", [])]
    for s in m["scenarios"]:
        out += [s["recording"]["path"], s["ownership"]["file"]]
    ota = m.get("ota") or {}
    out += [ota[k]["pub"] for k in ("release_key", "test_key") if k in ota]
    if "path" in ota.get("statements", {}):
        out.append(ota["statements"]["path"])
    if "vehicle" in ota:
        out.append(ota["vehicle"]["file"])
    out += [v for k, v in sorted((m.get("pi5") or {}).items()) if k != "push_sha256"]   # push_sha256 is a digest, not a path
    return out


def is_bench(m: Mapping[str, Any]) -> bool:
    """Whether the manifest says that this board stands on a bench: by its own word, or by the one for a stand-in vehicle."""
    return "bench" in m or "bench" in (m.get("ota") or {}).get("vehicle", {})


def cross_problems(m: Mapping[str, Any], host_role: str, arch: str) -> List[str]:
    """The checks the schema cannot express, on a manifest that passed the schema."""
    out: List[str] = []
    if m["host_role"] != host_role:
        out.append("host_role is %s, the host's role is %s" % (m["host_role"], host_role))
    if m["arch"] != arch:
        out.append("arch is %s, the host's is %s" % (m["arch"], arch))
    containers = [(i, c) for i, c in enumerate(m["components"]) if c["form"] == "container"]
    pairs = [(c["name"], c["image_id"]) for _i, c in containers]
    if len(set(pairs)) != len(pairs):
        out.append("a (name, image_id) pair is listed twice")
    ids = [c["image_id"] for _i, c in containers]
    if len(set(ids)) != len(ids):
        out.append("an image_id names more than one container entry: a spool record selects by image_id alone")
    for img in sorted(set(ids)):
        if len({c["class"] for _i, c in containers if c["image_id"] == img}) > 1:
            out.append("an image_id appears in both classes")
    names = [s["name"] for s in m["scenarios"]]
    if len(set(names)) != len(names):
        out.append("a scenario name is defined twice")
    defined = set(names)
    for i, c in enumerate(m["components"]):
        for s in c.get("allowed_scenarios", []):
            if s not in defined:
                out.append("/components/%d/allowed_scenarios names a scenario the manifest does not define" % i)
                break
    if sum(1 for c in m["components"] if c.get("replay_source")) > 1:
        out.append("more than one replay_source")
    for i, s in enumerate(m["scenarios"]):
        rtf = s["source"].get("rtf")
        if rtf is not None and not rtf["min"] <= rtf["mean"] <= rtf["max"]:
            out.append("/scenarios/%d/source/rtf: min <= mean <= max does not hold" % i)
    for i, c in containers:
        pull = c["pull"]
        if pull["via"] == "ecr":
            path, _sep, _digest = pull["ref"].partition("/")[2].partition("@")
            if path != ECR_REPO_PREFIX + c["name"]:
                out.append("/components/%d/pull/ref: the repository is not %s<the entry's name>" % (i, ECR_REPO_PREFIX))
            mt = _DIGEST.search(pull["ref"])
            if mt is None or mt.group(1) != pull["manifest_digest"]:
                out.append("/components/%d/pull: manifest_digest is not the ref's digest" % i)
    ota = m.get("ota") or {}
    if "release_key" in ota and "test_key" in ota:
        if ota["release_key"]["pin"] == ota["test_key"]["pin"]:
            out.append("/ota: the release key and the test key carry one pin (a test statement would pass under the release pin)")
        if ota["release_key"]["pub"] == ota["test_key"]["pub"]:
            out.append("/ota: the release key and the test key name one public key file")
    if "release_key" in ota and "bench" in ota.get("vehicle", {}):
        out.append("/ota/vehicle/bench: beside a release key, and a stand-in's word is for a bench with test statements only")
    apps = {c["name"] for _i, c in containers if c["class"] == "app"}
    if any(name not in apps for name in m.get("places", [])):
        out.append("/places names an application the manifest does not list")
    if "places" in m and m["host_role"] == "pi4-linux":
        out.append("/places: the pi4-linux guest starts one updater, so an application with a place of its own would never run")
    if "ota" in m and not is_bench(m) and m["host_role"] in VEHICLE_ROLES and ota.get("parked") != VEHICLE_RULE:
        out.append("/ota/parked: not \"%s\". On %s only a bench's manifest, which says \"bench\": true, may ask for less"
                   % (VEHICLE_RULE, m["host_role"]))
    if "ota" in m and not is_bench(m) and m["host_role"] in VEHICLE_ROLES and "drive_inhibited" not in ota.get("vehicle", {}):
        out.append("/ota/vehicle/drive_inhibited: missing. Nothing would keep the car from driving during an update, so on %s only a bench's "
                   "manifest, which says \"bench\": true, may lack it" % m["host_role"])
    if "ota" not in m and "bench" not in m and m["host_role"] in VEHICLE_ROLES:
        out.append("/ota: missing. Without it nothing asks whether the vehicle is parked, so on %s only a bench's manifest, which says "
                   "\"bench\": true, may lack it" % m["host_role"])
    if "information" in ota and ota.get("listed") == "as-listed":
        out.append("/ota: information is asked, and listed is as-listed: an image with no statement carries none")
    if "serves_no_speed" in m and "ota" in m and "drive_inhibited" not in ota.get("vehicle", {}):
        out.append("/serves_no_speed: beside an ota section, whose may-run gate needs the speed")
    if "serves_no_speed" in m and "ota" in m and ota.get("parked", "speed") not in ("speed", VEHICLE_RULE):
        out.append("/ota/parked: beside serves_no_speed, on a host that serves none of the values the rule reads")
    if "serves_no_speed" in m and m["host_role"] != "pi4-linux":
        out.append("/serves_no_speed: only the pi4-linux guest serves no speed, and host_role is %s" % m["host_role"])
    if "pi5" in m:
        if "test_key" not in ota and "release_key" not in ota:
            out.append("/pi5: no key pinned (the Pi 5's payload comes with a statement only)")
        if m["host_role"] != "orin":
            out.append("/pi5: only the orin has adb to the Pi 5, and host_role is %s" % m["host_role"])
    if any(p.startswith("~") and not p.startswith("~/") for p in _paths(m)):
        out.append("a path starts with '~' but not with '~/' (another account's home)")
    return out


def check(m: Any, host_role: str, arch: str) -> List[str]:
    """Every reason the manifest is refused: [] when it passes the schema and the cross-entry checks."""
    problems = validate(load_schema(), m)
    if problems:
        return problems
    return cross_problems(m, host_role, arch)


def load(path: Any, host_role: str, arch: str) -> Dict[str, Any]:
    """The manifest at `path` for a host of this role and arch, or ManifestRefused."""
    p = Path(path).expanduser()
    if inside(p):
        raise ManifestRefused(["the manifest %s is inside the repo: it never enters the repo" % p])
    try:
        with open(str(p), "rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as exc:
        raise ManifestRefused(["the manifest cannot be read (%s)" % (exc.strerror or type(exc).__name__)]) from None
    if len(data) > MAX_BYTES:
        raise ManifestRefused(["the manifest is over %d bytes" % MAX_BYTES])
    m = parse(data)
    problems = check(m, host_role, arch)
    if problems:
        raise ManifestRefused(problems)
    return m


KEY_WORD = re.compile(r"(?:(release|test) (sha256:[0-9a-f]{64})|(bench))\n")
KEY_WORD_MAX = 256


def key_word(data: bytes) -> Tuple[str, Optional[str]]:
    """What a guest was made with, out of its key file's one line: ("release" or "test", the key's pin), or ("bench", None)."""
    found = KEY_WORD.fullmatch(data.decode("ascii", "replace"))
    if found is None:
        raise ManifestRefused(["the key file is not one line: release or test and a pin, or bench"])
    return ("bench", None) if found.group(3) else (found.group(1), found.group(2))


def key_word_problems(m: Mapping[str, Any], path: Any) -> List[str]:
    """Why a manifest is not one for a guest made with the key that the file at `path` names (guest_push.py install): the manifest
    pins that key and no other, so the first push cannot choose it. A guest with no such file takes no manifest."""
    try:
        with open(str(path), "rb") as f:
            kind, pin = key_word(f.read(KEY_WORD_MAX + 1))
    except OSError:
        return ["no key was given to this guest when it was installed (the key file cannot be read)"]
    except ManifestRefused as exc:
        return exc.problems
    ota = m.get("ota") or {}
    pinned = {k: ota[k + "_key"]["pin"] for k in ("release", "test") if k + "_key" in ota}
    if kind == "bench":
        return [] if "ota" not in m else ["/ota: this guest was installed for a bench, with no key"]
    if pinned != {kind: pin} or not listed_signed(m):
        return ["/ota: not every image needs a statement under the %s key this guest was installed with, and that key alone" % kind]
    return []


def listed_signed(m: Mapping[str, Any]) -> bool:
    """Whether a listed app image needs a release statement too: as ota.listed says; without it, when a release key is pinned
    or information for the user is asked."""
    ota = m.get("ota") or {}
    return bool(ota) and ota.get("listed", "signed" if "release_key" in ota or "information" in ota else "as-listed") == "signed"


def container_entry(m: Mapping[str, Any], image_id: str) -> Optional[Dict[str, Any]]:
    """The container entry whose image_id this is, or None (the loader made it unique)."""
    for c in m["components"]:
        if c["form"] == "container" and c.get("image_id") == image_id:
            return c
    return None


def scenario_entry(m: Mapping[str, Any], name: str) -> Optional[Dict[str, Any]]:
    for s in m["scenarios"]:
        if s["name"] == name:
            return s
    return None


def app_entry(m: Mapping[str, Any], image_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The entry when this image_id is an app-class container entry, else None."""
    e = container_entry(m, image_id) if image_id else None
    return e if e is not None and e["class"] == "app" else None
