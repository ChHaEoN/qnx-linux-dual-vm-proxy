#!/usr/bin/env python3
"""sw_ident.py -- one command that reads out which software the boards run, each part against its signed statement (sdv/ota). It runs
on the Orin, so that the vehicle itself gives the list, or on any PC that reaches the boards.

    sw_ident.py --config FILE --release-key KEY.pub.pem --pin sha256:<64 hex> [--json]

THE CONFIG is one JSON object, {"format": 1, "boards": [...]}, kept outside the repo: `reach` can hold an address or a serial.
No output names `reach`. A board is
  name    what the output calls it
  reach   the start of the command that runs a shell line there: [] for this machine, ["ssh", ..., "root@ADDRESS"] for another,
          ["/path/to/orin-adb", "-s", SERIAL, "shell"] for the Pi 5; null when nothing here can ask that board: it is then
          listed as `not known`
  kind    `ota-lite`: a board whose app ota-lite switches; `state` is ota-lite's state directory there
          `pi5`: the vendor copy that sdv-ota-verify admitted
          `cluster`: the Pi 4's QNX host with its cluster set (sdv/cluster/host/sdv-set.sh)
          `files`: none of these, only `files` and `running` are read
  files   optional, absolute paths: programs no statement covers, by their sha256
  running optional, absolute folders, for a board with Linux's /proc: every program that runs from below one. A binary by the
          sha256 of what the kernel runs, also when the file was replaced since; a script by its file and its VERSION line, or
          `not known` where the file is not sure: it, or a folder on the way, changed in the second of the start or later; the path
          goes through a link; the start line has a short name or a module's (`-m`).

A digest that sdv/stack/images.json pins is given that entry's name and version, or the digest of a C++ program's sources.

THE VERDICTS, one for each part:
  match         the signature of the statement kept on the board verifies here, under the key given, and names what runs
  differs       what runs is not what the kept statement names, or the kept statement does not verify
  no statement  the part was read, and no signed statement covers it
  not read      the board did not answer, or the part is not there. Never taken for a match.
  not known     this readout has no way to tell what runs there, and names the part all the same
With each verified statement: its version, sequence, digest and RXSWIN. An RXSWIN is the vehicle manufacturer's to give; one
that is empty or missing is printed as `none assigned`.

Exit 0 when every part was read and none differs, 1 when one differs or was not read, 2 for a wrong command line or config.
`no statement` and `not known` are no fault for the exit status, and they are not identified either: read the list.

NOT KNOWN on any board, and listed so: the systems below the containers beyond the kernel's name, the QNX host's image with its
hypervisor. Not listed: stopped containers and the modules a script loads. The digest of a `files` entry, of the cockpit app and of
a cluster set's programs is of the stored file. An app installed before ota-lite 1.2.0 has no statement kept until its next update.

It only reads: no board is changed. A statement's not_after is not asked here: it limits the installation, not the use.

Does not demonstrate: a readout over a vehicle's OBD connector, which needs the vehicle and its diagnostic service, or that a
board tells the truth: root on it can answer anything.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ota_update  # noqa: E402
import release  # noqa: E402

APP_CONTAINER, IMAGE_LABEL = "sdv-ota-app", "sdv.ota.image"       # ota_lite's
PI5_ROOT = "/data/vendor/sdv-ota"
PI5_VERIFIER = "/vendor/bin/sdv-ota-verify"
COCKPIT_APP = "sdv.cockpit"           # the cockpit app's applicationId
QNX_IMAGE, QNX_CARD = "/proc/boot", "/sdv/cluster"
PINS = Path(__file__).resolve().parents[1] / "stack" / "images.json"
KINDS = ("ota-lite", "pi5", "cluster", "files")
VERDICTS = ("match", "differs", "no statement", "not read", "not known")
BELOW = {"ota-lite": "the system below the containers", "pi5": "the firmware", "cluster": "the host's image and its hypervisor"}
TIMEOUT_S = 30.0
MAX_OUT = 1 << 20
MARK = "sw-ident-end"                 # the last line of an answer, so one that was cut is not read as a short one
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ANY_TIME = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
Run = Callable[[List[str]], Optional[bytes]]

# Every line is KEY VALUE. A program that fails leaves `KEY !`, so nothing missing looks like an empty answer.
COMMON = r"""echo "kernel $(uname -s -r -m)"
"""
OTA_LITE = r"""if [ -e %(state)s/identity.json ]; then echo "identity $(base64 < %(state)s/identity.json | tr -d '\n')"; else echo "identity -"; fi
if ids=$(docker ps -q --no-trunc); then echo "docker ok"
for i in $ids; do
  docker inspect -f 'container {{.Name}} {{.Image}} {{with index .Config.Labels "sdv.ota.image"}}{{.}}{{else}}-{{end}}' $i ||
    echo "container !"
done
else echo "docker !"; fi
"""
PI5 = r"""cd %(root)s && s=$(readlink current) || s=
f=$(getprop ro.build.fingerprint); if [ -n "$f" ]; then echo "build $(printf %%s "$f" | sha256sum | cut -d' ' -f1)"; fi
if [ -n "$s" ]; then echo "slot $s"
for f in statement.json statement.sig; do echo "$f $(base64 < current/$f | tr -d '\n')"; done
if %(verify)s verify $(basename "$s") "$(getprop ro.build.fingerprint)" >/dev/null; then echo "verify ok"; else echo "verify no"; fi
elif [ -d %(root)s ]; then echo "slot -"; else echo "slot !"; fi
"""
PI5_APP = r"""if a=$(pm path %(app)s | head -n1) && [ -n "$a" ]; then a=${a#package:}
if h=$(sha256sum < "$a"); then
  v=$(dumpsys package %(app)s | sed -n 's/^ *versionName=\([A-Za-z0-9._+-]*\).*/\1/p' | head -n1)
  if pidof %(app)s >/dev/null; then r=runs; else r=stopped; fi
  echo "cockpit ${h%%%% *} ${v:--} $r"
else echo "cockpit !"; fi
else echo "cockpit -"; fi
"""
# The sizes and the order of /proc/PID/stat are Linux's: the start is its 22nd field, in hundredths of a second since the boot.
RUNNING = r"""ran() {
x=$(readlink "$1/exe" 2>/dev/null) || x=
case $x in %(under)s/*)
  h=$(sha256sum < "$1/exe") 2>/dev/null || h=!
  case $x in *" (deleted)") k=replaced; x=${x%%" (deleted)"} ;; *) k=binary ;; esac
  echo "program ${h%%%% *} $k - ${x#%(under)s/}"; return ;;
esac
w=$(tr '\000' '\n' < "$1/cmdline" 2>/dev/null) || return 0
f= n=0 skip= mod=
while IFS= read -r a; do n=$((n + 1))
  if [ -n "$skip" ]; then skip=; continue; fi
  if [ -n "$mod" ]; then f="u $a"; break; fi
  case $n,$a in
  1,*) case ${a##*/} in sh|bash|dash|python|python3*) continue ;; esac
    case $a in %(under)s/*) [ -n "$x" ] || f="! $a" ;; esac
    break ;;
  *,-W|*,-X|*,-o) skip=1 ;;
  *,--*) ;;
  *,-*c) break ;;
  *,-*m) mod=1 ;;
  *,-*) ;;
  *,%(under)s/*) f="s $a"; break ;;
  *,/*) break ;;
  *) f="u $a"; break ;;
  esac
done <<END
$w
END
case $f in
"! "*) echo "program ! binary - ${f#"! "%(under)s/}" ;;
"u "*) case $(readlink "$1/cwd")/ in %(under)s/*) echo "program ! unnamed - ${f#u }" ;; esac ;;
"s "*) f=${f#s }
  p=$(cat "$1/stat" 2>/dev/null) || return 0
  set -- ${p##*) }
  t=$(sed -n 's/^btime //p' /proc/stat); t=$((t + ${20} / 100)); v=
  if c=$(stat -c %%Z "$f") && h=$(sha256sum < "$f"); then
    q=$f
    while q=${q%%/*}; case $q/ in %(under)s/*) ;; *) false ;; esac; do [ "$(stat -c %%Z "$q")" -lt "$t" ] || c=$t; done
    if [ "$c" -ge "$t" ] || [ "$(readlink -f "$f")" != "$f" ]; then k=changed
    else k=script; v=$(sed -n 's/^[A-Z_]*VERSION = "\([0-9][0-9.]*\)".*/\1/p' "$f" | head -n1); fi
    echo "program ${h%%%% *} $k ${v:--} ${f#%(under)s/}"
  else echo "program ! script - ${f#%(under)s/}"; fi ;;
esac
}
for d in /proc/[0-9]*; do ran "$d"; done 2>/dev/null
echo "looked "%(under)s
"""
CLUSTER = r"""sum() { if h=$(openssl dgst -sha256 -r "$1"); then echo "part ${h%%%% *} $2"; else echo "part ! $2"; fi; }
i=$(sh %(img)s/sdv-set.sh status | sed -n 's/^sdv-set: runs //p')
case $i in image|nothing) ;; *[!0-9a-f]*) i= ;; esac
if pidin arg | grep '[/]qnx-cluster ' >/dev/null; then r=runs; else r=stopped; fi
w=-
case $i in
""|nothing) ;;
image) sum %(img)s/qnx-cluster qnx-cluster ;;
*) if sh %(img)s/sdv-set.sh check "$i" >/dev/null; then w=whole; else w=refused; fi
  while read -r h n; do echo "part $h $n"; done < "%(card)s/$i/SUMS" ;;
esac
sum %(img)s/cl-super cl-super
echo "set ${i:-!} $w $r"
"""
FILE = r"""if h=$(sha256sum < %s); then echo "file ${h%%%% *} "%s; else echo "file ! "%s; fi
"""


class Refused(Exception):
    """The config does not say what is to be read. The message names no value of it."""


def run_process(argv: List[str]) -> Optional[bytes]:
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return p.stdout if p.returncode == 0 and len(p.stdout) <= MAX_OUT else None


def _path_ok(v: Any) -> bool:
    return isinstance(v, str) and re.fullmatch(r"/[A-Za-z0-9._/+-]+", v) is not None


def check_config(doc: Any) -> List[Dict[str, Any]]:
    if not isinstance(doc, dict) or set(doc) != {"format", "boards"} or doc["format"] != 1 or not isinstance(doc["boards"], list) \
            or not doc["boards"]:
        raise Refused('the config is not {"format": 1, "boards": [...]}')
    for n, b in enumerate(doc["boards"], 1):
        if not isinstance(b, dict) or not {"name", "reach", "kind"} <= set(b) <= {"name", "reach", "kind", "state", "files", "running"}:
            raise Refused("board %d has a key missing or unknown" % n)
        if not isinstance(b["name"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}", b["name"]):
            raise Refused("board %d: name is not a short word" % n)
        if b["reach"] is not None and not isinstance(b["reach"], list) or not all(isinstance(w, str) and w for w in b["reach"] or []):
            raise Refused("board %d: reach is not a list of words, nor null" % n)
        if b["kind"] not in KINDS:
            raise Refused("board %d: kind is not one of %s" % (n, ", ".join(KINDS)))
        if (b["kind"] == "ota-lite") != ("state" in b) or ("state" in b and not _path_ok(b["state"])):
            raise Refused("board %d: state is for kind ota-lite, an absolute path, and needed there" % n)
        for key in ("files", "running"):
            if not isinstance(b.get(key, []), list) or not all(map(_path_ok, b.get(key, []))):
                raise Refused("board %d: %s is not a list of absolute paths" % (n, key))
        if b.get("running") and (b["kind"] == "cluster" or any(p.endswith("/") for p in b["running"])):
            raise Refused("board %d: running is for a board with Linux's /proc, and its folders end without a /" % n)
    names = [b["name"] for b in doc["boards"]]
    if len(set(names)) != len(names):
        raise Refused("two boards have one name")
    return list(doc["boards"])


def script(board: Mapping[str, Any]) -> str:
    text = COMMON
    if board["kind"] == "ota-lite":
        text += OTA_LITE % {"state": shlex.quote(board["state"])}
    elif board["kind"] == "pi5":
        text += PI5 % {"root": PI5_ROOT, "verify": PI5_VERIFIER} + PI5_APP % {"app": COCKPIT_APP}
    elif board["kind"] == "cluster":
        text += CLUSTER % {"img": QNX_IMAGE, "card": QNX_CARD}
    for f in board.get("running", []):
        text += RUNNING % {"under": f}
    for f in board.get("files", []):
        text += FILE % ((shlex.quote(f),) * 3)
    return text + "echo " + MARK + "\n"


def ask(board: Mapping[str, Any], run: Run) -> Optional[List[Tuple[str, str]]]:
    """The board's answer as (key, value) lines, None when it did not answer to its end."""
    out = run([*(board["reach"] or ["sh", "-c"]), script(board)])
    lines = out.decode("utf-8", "replace").replace("\r", "").splitlines() if out is not None else []
    if not lines or lines[-1] != MARK:
        return None
    return [(ln.partition(" ")[0], ln.partition(" ")[2]) for ln in lines[:-1]]


def part(name: str, verdict: str, digest: Optional[str] = None, st: Optional[Dict[str, Any]] = None, data: bytes = b"",
         note: Optional[str] = None) -> Dict[str, Any]:
    p: Dict[str, Any] = {"part": name, "verdict": verdict, "digest": digest, "version": None, "statement": None, "sequence": None,
                         "test": None, "rxswin": [], "note": note}
    if st is not None:
        p.update(version="%s %s" % (st["app"], st["version"]), statement="sha256:" + hashlib.sha256(data).hexdigest(),
                 sequence=st["sequence"], test=st.get("test") is True, rxswin=st.get("rxswin", []))
    return p


class Key:
    """The key every kept statement is held to, here and not on the board."""

    def __init__(self, path: str, pin: str) -> None:
        self.path, self.pin = path, pin

    def verified(self, data: bytes, sig: bytes) -> Optional[Dict[str, Any]]:
        try:
            return release.verify(data, sig, self.path, ANY_TIME, self.pin, allow_test=True)
        except release.ReleaseRefused:
            return None


def app_part(image: str, kept: Mapping[str, Tuple[bytes, bytes]], key: Key) -> Dict[str, Any]:
    if not _DIGEST.fullmatch(image):
        return part("app", "differs", note="the app container carries no image ID of ota-lite's")
    if image not in kept:
        if kept:
            return part("app", "differs", image, note="what runs is in none of the statements kept on the board")
        return part("app", "no statement", image)
    st = key.verified(*kept[image])
    if st is None:
        return part("app", "differs", image, note="the kept statement does not verify under the key")
    if st["image_id"] != image:
        return part("app", "differs", image, st, kept[image][0], "the kept statement names another image")
    return part("app", "match", image, st, kept[image][0])


def ota_lite_parts(got: List[Tuple[str, str]], key: Key) -> List[Dict[str, Any]]:
    one = dict(got)
    if one.get("docker") != "ok":
        return [part("app", "not read", note="Docker did not answer")]
    try:
        raw = None if one.get("identity") == "-" else base64.b64decode(one.get("identity", "!"), validate=True)
    except ValueError:
        return [part("app", "not read", note="the kept statements could not be read")]
    kept = ota_update.parse_identity(raw)
    out, app = [], None
    for k, v in got:
        if k != "container":
            continue
        w = v.split()
        if len(w) != 3:
            out.append(part("container", "not read"))
        elif w[0].lstrip("/") == APP_CONTAINER:
            app = app_part(w[2], kept, key)
        else:
            out.append(part("container " + w[0].lstrip("/"), "no statement", w[1]))
    if app is None:
        app = part("app", "not read", note="no app container runs")
    return [app, *sorted(out, key=lambda p: str(p["part"]))]


def pi5_parts(got: List[Tuple[str, str]], key: Key) -> List[Dict[str, Any]]:
    one = dict(got)
    build = "sha256:" + one.get("build", "")
    out = [part("system image", "no statement", build, note="the digest of the build's fingerprint") if _DIGEST.fullmatch(build)
           else part("system image", "not read")]
    slot = one.get("slot", "!")
    if slot == "-":
        return [part("vendor copy", "no statement", note="the payload of the system image runs"), *out]
    try:
        data = base64.b64decode(one.get("statement.json", "!"), validate=True)
        sig = base64.b64decode(one.get("statement.sig", "!"), validate=True)
    except ValueError:
        data = sig = b""
    if slot == "!" or not data or not sig:
        return [part("vendor copy", "not read"), *out]
    st = key.verified(data, sig)
    if st is None:
        return [part("vendor copy", "differs", note="its statement does not verify under the key"), *out]
    if one.get("verify") != "ok":
        return [part("vendor copy", "differs", None, st, data, "the board's verifier refuses the slot's files"), *out]
    return [part("vendor copy", "match", None, st, data), *out]


def cockpit_part(got: List[Tuple[str, str]]) -> Dict[str, Any]:
    w = dict(got).get("cockpit", "!").split()
    if len(w) != 3 or not _DIGEST.fullmatch("sha256:" + w[0]):
        return part("cockpit app", "not read", note="it is not installed" if w == ["-"] else None)
    p = part("cockpit app", "no statement", "sha256:" + w[0], note=None if w[2] == "runs" else "it does not run now")
    p["version"] = None if w[1] == "-" else "%s %s" % (COCKPIT_APP, w[1])
    return p


def running_parts(got: List[Tuple[str, str]], folders: Sequence[str]) -> List[Dict[str, Any]]:
    """One part for each program and digest; two processes of one program that run different bytes are two parts."""
    out: List[Dict[str, Any]] = []
    seen, count = set(), 0
    for k, v in got:
        if k == "looked":
            if not count:
                out.append(part("programs of " + v, "not read", note="none runs from there"))
            count = 0
        if k != "program":
            continue
        count += 1
        w = v.split(" ", 3)
        if v in seen:
            continue
        seen.add(v)
        digest = "sha256:" + w[0]
        if len(w) != 4 or w[1] not in ("binary", "replaced", "script", "changed", "unnamed"):
            out.append(part("program", "not read"))
        elif w[1] == "changed":
            out.append(part(w[3], "not known", note="its file, or a folder or link on the way to it, may have changed since the start"))
        elif w[1] == "unnamed":
            out.append(part(w[3], "not known", note="its start line does not say which file runs"))
        elif not _DIGEST.fullmatch(digest):
            out.append(part(w[3], "not read", note="its bytes are another user's"))
        else:
            p = part(w[3], "no statement", digest, note="its file was replaced since: this is what still runs" if w[1] == "replaced" else None)
            p["version"] = None if w[2] == "-" else "%s %s" % (w[3].rsplit("/", 1)[-1], w[2])
            out.append(p)
    looked = [v for k, v in got if k == "looked"]
    out += [part("programs of " + f, "not read") for f in folders if f not in looked]
    return sorted(out, key=lambda p: str(p["part"]))


def cluster_parts(got: List[Tuple[str, str]]) -> List[Dict[str, Any]]:
    """The set that sdv-set.sh says it runs, and the programs of it. The set's name is the start of the digest of its SUMS."""
    w = dict(got).get("set", "!").split()
    if len(w) != 3 or w[0] in ("!", "nothing") or w[2] != "runs":
        return [part("cluster set", "not read", note="no cluster runs" if len(w) == 3 and w[0] != "!" else None)]
    if w[1] == "refused":
        return [part("cluster set", "differs", note="sdv-set.sh no longer takes the set that runs")]
    top = part("cluster set", "no statement", note="the one in the host's image" if w[0] == "image" else None)
    top["version"] = "set " + w[0]
    out = [top]
    for k, v in got:
        h, _, name = v.partition(" ")
        if k == "part":
            digest = "sha256:" + h
            out.append(part(name, "no statement", digest) if _DIGEST.fullmatch(digest) else part(name or "a file of the set", "not read"))
    return out


def pinned(path: Path = PINS) -> Dict[str, str]:
    """What sdv/stack/images.json calls each digest it pins. Without the file no digest has a name."""
    names: Dict[str, str] = {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        for arch in doc["cppbuild"]["binaries"].values():
            for name, b in arch.items():
                names["sha256:" + b["sha256"]] = "%s, sources %s" % (name, b["sources_sha256"][:16])
        entries = [(n, e) for n, e in doc.items() if isinstance(e, dict)]
        entries += [(n, e) for group in ("upstream", "local", "test_only") for n, e in doc.get(group, {}).items() if isinstance(e, dict)]
        for name, e in entries:
            version = e.get("app_version", e.get("version"))
            for place in [e, *(v for v in e.values() if isinstance(v, dict))]:
                for k, d in place.items():
                    if isinstance(d, str) and _DIGEST.fullmatch(d) and (k == "id" or k.endswith(("_id", "_digest", "_manifest"))):
                        names[d] = name if version is None else "%s %s" % (name, version)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    return names


def read_board(board: Mapping[str, Any], key: Key, run: Run, names: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    if board["reach"] is None:
        return {"board": board["name"], "kernel": None, "parts": [part("the board", "not known", note="nothing here can ask it")]}
    got = ask(board, run)
    if got is None:
        return {"board": board["name"], "kernel": None, "parts": [part("the board", "not read", note="no whole answer")]}
    parts: List[Dict[str, Any]] = []
    if board["kind"] == "ota-lite":
        parts = ota_lite_parts(got, key)
    elif board["kind"] == "pi5":
        parts = [*pi5_parts(got, key), cockpit_part(got)]
    elif board["kind"] == "cluster":
        parts = cluster_parts(got)
    if board.get("running"):
        parts += running_parts(got, board["running"])
    files = dict((v.partition(" ")[2], v.partition(" ")[0]) for k, v in got if k == "file")
    for f in board.get("files", []):
        d = "sha256:" + files.get(f, "!")
        parts.append(part(f, "no statement", d) if _DIGEST.fullmatch(d) else part(f, "not read"))
    for p in parts:
        p["version"] = p["version"] or (names or {}).get(str(p["digest"]))
    if board["kind"] in BELOW:
        parts.append(part(BELOW[board["kind"]], "not known"))
    return {"board": board["name"], "kernel": dict(got).get("kernel"), "parts": parts}


def text_of(boards: List[Dict[str, Any]]) -> str:
    out = []
    for b in boards:
        out.append("%s%s" % (b["board"], "  (%s)" % b["kernel"] if b["kernel"] else ""))
        for p in b["parts"]:
            out.append("  %-13s %-34s %s" % (p["verdict"], p["part"], p["version"] or p["digest"] or "-"))
            if p["version"] and p["digest"]:
                out.append("  %-13s   %s" % ("", p["digest"]))
            if p["note"]:
                out.append("  %-13s   %s" % ("", p["note"]))
            if p["statement"]:
                out.append("  %-13s   statement %s, sequence %d%s" % ("", p["statement"], p["sequence"], ", TEST" if p["test"] else ""))
                out.append("  %-13s   RXSWIN: %s" % ("", "; ".join("%s %s" % (r["regulation"], r["code"] or "none assigned") for r in p["rxswin"])
                                                     or "none assigned"))
    n = [p["verdict"] for b in boards for p in b["parts"]]
    out.append(", ".join("%d %s" % (n.count(v), v) for v in VERDICTS))
    return "\n".join(out)


def main(argv: Optional[Sequence[str]] = None, run: Run = run_process) -> int:
    ap = argparse.ArgumentParser(prog="sw_ident.py", description="which software the boards run, against its signed statements")
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--release-key", required=True, help="the public key, a PEM file")
    ap.add_argument("--pin", required=True, help="sha256 of the key's DER form, as the manifest's ota section pins it")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if not _DIGEST.fullmatch(a.pin):
            raise Refused("--pin is not sha256:<64 hex>")
        boards = check_config(json.loads(a.config.read_text(encoding="utf-8")))
        if release.key_pin(a.release_key) != a.pin:
            raise Refused("the public key is not the pinned key")
    except (Refused, release.ReleaseRefused) as exc:
        print("sw_ident: refused: %s" % exc, file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print("sw_ident: refused: the config cannot be read (%s)" % type(exc).__name__, file=sys.stderr)
        return 2
    names = pinned()
    got = [read_board(b, Key(a.release_key, a.pin), run, names) for b in boards]
    print(json.dumps({"format": 1, "boards": got}, indent=1) if a.json else text_of(got))
    return 1 if any(p["verdict"] in ("differs", "not read") for b in got for p in b["parts"]) else 0


if __name__ == "__main__":
    sys.exit(main())
