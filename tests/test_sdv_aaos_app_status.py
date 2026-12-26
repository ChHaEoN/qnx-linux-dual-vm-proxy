"""The Orin-to-app status channel: the Orin's sender (sdv/aaos/app_status.py) and the cockpit app's receiver and view as
text (sdv/aaos/cockpit-app/; the application layer's plan is in the project's design notes).

The sender reads two files the Orin already writes, the OTA status file (sdv/ota/ota_lite.py: exactly `image_id`,
`scenario` and `result`) and the cockpit agent's report (sdv/aaos/cockpit_agent.py: `cockpit_link` beside the cockpit
keys), and sends their allowlisted keys to the app as one explicit broadcast over adb. What is tested, and how:

- The contract against its sources: the sender's rules equal ota_lite's (the image id and scenario patterns, read from
  the file's text; the three results; the status file's path) and the agent's (`cockpit_link`, `up`, `down`).
- The files: a status file of exactly the three keys and values by ota_lite's rules is read; a missing file is no part;
  an extra key, a missing key, a duplicate key, a value off its rule, a non-string, a file over its size, a file that is
  not JSON or not an object is refused. The report gives `cockpit_link` only; the cockpit keys beside it are never sent.
  A FIFO at a file's path is refused without blocking and without being opened (POSIX only: the sender run with a
  timeout, a writer waiting in open() still waiting after the refusal; a path swapped in after the stat is refused by
  the descriptor's own check); a directory at either path is refused before adb runs. A status or a report of exactly
  its size cap is read and one byte more is refused. The agent's own report of every table key at its longest value
  is read under the report's size cap. The status file ota_lite's own write_status writes is read and sent;
  ota_lite's release record in its place is refused.
- The broadcast: the argv, word for word, to the explicit component with the action; a null as `--esn`; every word that
  reaches the device's shell held to a closed character set; a key off the allowlist, a value off its rule, an OTA part
  that is not whole or a serial of no adb form refused before adb runs; nothing sent when a file is refused or there is
  nothing to send.
- The run on a fake runner (no adb runs): the exit codes, exit 0 only on the app's taken code in `am`'s completion line
  (`am`'s own code, the app's refused code or any other exits 1, as does a completion line with anything before it),
  the runner given a list and the sender's adb timeout and never a shell string, the success line naming the keys and
  no value, the real runner given `shell=False` (subprocess.run replaced), and the sender's source naming no shell
  route.
- The app, as text (never run here): the receiver declared once, not exported, with no intent filter and no permission
  of its own; the Kotlin channel's action, keys, results, links, patterns and result codes equal the sender's; the
  receiver checks the action, reads only the allowlisted keys and refuses a value of another type; as exact lines, the
  receiver skips a key the broadcast does not hold and returns on extras it cannot read, it answers refused first and
  taken only after a save of what the model accepted was written, the store keeps no session when the boot count is not
  given and replaces the status whole with its session in one synchronous edit (commit, never apply), each value goes
  to its own row, and the screen follows the
  store while it is up;
  the screen shows each age by its own label, no figure; the null's text is no value of either token form.
- Both senders: every case of the contract, the files, the broadcast and the run above runs against the Python reference
  and the C++ binary sdv-app-status (sdv/cpp/appstatus; the reference is never deployed, the binary is). A function's
  case goes through the binary's vector driver, appstatus_vectors, and is held to the Python's value or Refused text; a
  run's case goes through both CLIs with one fake adb that logs every argv, and is held to the same exit status, stderr,
  stdout and argv, with no IPv4 address and no key off the allowlist in any output. The C++ cases need this tree's amd64
  binaries in ~/.cache/sdvcpp (SDVCPP_CACHE moves it) and skip without them; SDVCPP_REQUIRED=1 makes such a skip a
  failure. The cases that read the Python's source or replace its subprocess.run or os.stat run on the Python only;
  tests/test_sdv_appstatus_cpp.py holds the binary to those rules.

What this does NOT show: anything on the AVD or the Pi 5 (no broadcast is sent to a device here, so not that `am`
delivers an explicit broadcast from root adb to a receiver that is not exported, that `--include-stopped-packages` and
`--esn` are taken as written, or that `am` prints the receiver's result code); the receiver's JVM half beyond the model
(StatusModelTest.kt runs with the Gradle build on the PC only; the exact lines above hold the text, not its behaviour);
that the left column fits the Pi 5's display; delivery while the Pi 5 is offline; any timing; that the C++ sender equals
the Python on inputs beyond these cases (where it is stricter, tests/test_sdv_appstatus_cpp.py names it; its stat-shim
case reaches the C++ sender's descriptor check, not a real swap); that the reference and the C++ hold the no-address
rule on a mistyped command line (both echo the words argparse did not take, a network serial among them: held as the
reference does it). Every value here is a design value or a made-up status; nothing is a result.
"""
from __future__ import annotations

import ast
import functools
import hashlib
import importlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
AAOS = REPO / "sdv" / "aaos"
OTA_LITE = REPO / "sdv" / "ota" / "ota_lite.py"
SENDER = AAOS / "app_status.py"
APP = AAOS / "cockpit-app"
KT = APP / "app" / "src" / "main" / "kotlin" / "sdv" / "cockpit"
KT_TEST = APP / "app" / "src" / "test" / "kotlin" / "sdv" / "cockpit"
STATUS_MODEL = KT / "StatusModel.kt"
RECEIVER = KT / "StatusReceiver.kt"
ACTIVITY = KT / "LinksActivity.kt"          # the status is on the links and updates page
STATUS_TEST = KT_TEST / "StatusModelTest.kt"
MANIFEST = APP / "app" / "src" / "main" / "AndroidManifest.xml"
RES = APP / "app" / "src" / "main" / "res"
ANDROID = "{http://schemas.android.com/apk/res/android}"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(AAOS) not in sys.path:
    sys.path.insert(0, str(AAOS))
import app_status as aps  # noqa: E402
import cockpit_agent as ca  # noqa: E402
import cockpit_rule as cr  # noqa: E402
import cockpit_table as ct  # noqa: E402
sys.dont_write_bytecode = _saved

IMAGE = "sha256:" + "ab" * 32
SCENARIO = "s1-demo"
SERIAL = "emulator-5554"
NET_SERIAL = "192.0.2.10:5555"
INTENT = "Broadcasting: Intent { flg=0x400000 cmp=sdv.cockpit/.StatusReceiver (has extras) }\n"
DONE = INTENT + "Broadcast completed: result=1\n"          # the receiver's taken code
NOT_TAKEN = INTENT + "Broadcast completed: result=0\n"     # am's own code: no receiver set one
REFUSED_BY_APP = INTENT + "Broadcast completed: result=2\n"
HEAD = ["adb", "-s", SERIAL, "shell", "am", "broadcast", "-a", "sdv.cockpit.action.STATUS",
        "-n", "sdv.cockpit/.StatusReceiver", "--include-stopped-packages"]


class FakeRunner:
    """Answers every call with one exit code and one output; keeps each argv and each timeout it was given."""

    def __init__(self, rc: int = 0, out: str = DONE) -> None:
        self.rc, self.out = rc, out
        self.calls: List[object] = []
        self.timeouts: List[float] = []

    def __call__(self, argv: object, timeout: float) -> Tuple[int, str]:
        self.calls.append(argv)
        self.timeouts.append(timeout)
        return self.rc, self.out


def status_file(tmp: Path, doc: object, raw: Optional[bytes] = None) -> Path:
    p = tmp / "status.json"
    p.write_bytes(raw if raw is not None else json.dumps(doc, separators=(",", ":")).encode("ascii"))
    return p


def report_file(tmp: Path, doc: object, raw: Optional[bytes] = None) -> Path:
    p = tmp / "report.json"
    p.write_bytes(raw if raw is not None else json.dumps(doc).encode("ascii"))
    return p


def good_status() -> Dict[str, object]:
    return {"image_id": IMAGE, "scenario": SCENARIO, "result": "applied"}


def good_report() -> Dict[str, object]:
    return {"0x1140050e": 49, "0x15600503:0x1": 21.5, "cockpit_link": "up"}


def run(aps: Any, tmp: Path, runner: FakeRunner, *extra: str, serial: str = SERIAL) -> Tuple[int, str]:
    err = io.StringIO()
    rc = aps.main(["--serial", serial, "--status", str(tmp / "status.json"), "--report", str(tmp / "report.json"),
                   *extra], runner=runner, err=err)
    return rc, err.getvalue()


# --- the two senders: the cases run against the Python reference and the C++ binary --------------------------------

APS_PY = aps
CPP = REPO / "sdv" / "cpp"
CPP_TARGETS = ("sdv-app-status", "appstatus_vectors")
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
IPV4 = re.compile(rb"(?<![0-9.])[0-9]{1,3}(?:\.[0-9]{1,3}){3}(?![0-9.])")
OFF_LIST = (b"0x1140050e", b"0x15600503", b"verdict", b"cause", b"monitor", b"address", b"rate_hz", b"LeakMe", b"ACCEPT")
FAKE_ADB = """#!{py} -I
import json, os, sys
with open({log!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.stdout.write({out!r})
sys.stdout.flush()
if {rc} < 0:
    os.kill(os.getpid(), -({rc}))
sys.exit({rc})
"""


def skip_or_fail(why: str) -> None:
    """Every skip of the C++ sender goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


@functools.lru_cache(maxsize=1)
def appstatus_sources_sha256() -> str:
    """The C++ sender's sources digest (sdv/cpp/build_image.py's form): sha256sum's lines over CMakeLists.txt, every file
    under lib/ and appstatus/, and the protos, in path order."""
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "appstatus") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def cpp_binaries() -> Dict[str, Path]:
    """The amd64 sdv-app-status and appstatus_vectors of this tree's sources; skipped (failed under SDVCPP_REQUIRED=1)
    when the cache holds none, so a stale binary is never tested as the current code."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ sender runs in WSL Ubuntu-24.04 only")
    if not (CPP / "appstatus").is_dir():
        skip_or_fail("no sdv/cpp/appstatus in this tree")
    out = {t: CACHE_ROOT / "amd64" / t / appstatus_sources_sha256() / t for t in CPP_TARGETS}
    for t, p in out.items():
        if not p.is_file():
            skip_or_fail("no %s of this tree's sources at %s: build it with sdv/cpp/build_image.py build --arch amd64 "
                         "--extract" % (t, p))
    return out


STRICTER = "the %s file is not one JSON object in ASCII with each key once"


def beyond_the_cpp_reader(path: Any) -> bool:
    """Whether the file is ASCII JSON json.loads takes but sdvcpp's reader refuses (sdv/cpp/lib/include/sdvcpp/json.hpp):
    nesting deeper than 64, an int outside int64, a float that overflows, a lone surrogate escape. There, and only there,
    the C++ sender refuses the whole file where the Python reads it (tests/test_sdv_appstatus_cpp.py holds it)."""
    try:
        if not Path(path).is_file():                   # a FIFO or a directory is never opened here either
            return False
        doc = json.loads(Path(path).read_bytes().decode("ascii"))
    except (OSError, ValueError, RecursionError):
        return False
    stack: List[Tuple[object, int]] = [(doc, 0)]
    while stack:
        v, depth = stack.pop()
        if isinstance(v, (dict, list)):
            if depth + 1 > 64:
                return True
            items = list(v.items()) if isinstance(v, dict) else [(None, x) for x in v]
            stack += [(k, depth) for k, _x in items if k is not None] + [(x, depth + 1) for _k, x in items]
        elif isinstance(v, int) and not isinstance(v, bool) and not -(2 ** 63) <= v < 2 ** 63:
            return True
        elif isinstance(v, float) and v in (float("inf"), float("-inf")):
            return True
        elif isinstance(v, str) and any(0xD800 <= ord(c) <= 0xDFFF for c in v):
            return True
    return False


class Pattern:
    def __init__(self, pattern: str) -> None:
        self.pattern = pattern


class PySender:
    """app_status itself, and its CLI as a command line."""

    cli = [sys.executable, "-B", str(SENDER)]

    def __getattr__(self, name: str) -> Any:
        return getattr(APS_PY, name)


class CppSender:
    """app_status's functions and CLI as the C++ sender gives them: each function through appstatus_vectors, the CLI
    through sdv-app-status itself. Every call is made on the Python reference too and must agree with it (the lockstep):
    a function's value or its Refused text; the CLI's exit status, stderr and stdout bytes and every argv the same fake adb
    logged, with no IPv4 address and no key off the allowlist in any output."""

    class Refused(ValueError):
        pass

    PACKAGE: str
    COMPONENT: str
    ACTION: str
    LINK_KEY: str
    STATUS_PATH: str
    STATUS_MAX_BYTES: int
    REPORT_MAX_BYTES: int
    REPORT_MAX_AGE_S: float
    ADB_TIMEOUT_S: float
    TAKEN: int
    REFUSED: int
    OTA_KEYS: Tuple[str, ...]
    KEYS: Tuple[str, ...]
    APP_KEYS: Tuple[str, ...]
    APP_STATES: Tuple[str, ...]
    APP_STATE_MAX_BYTES: int
    APP_STATE_MAX_AGE_S: float
    APP_NAME_RE: Pattern
    RESULTS: Tuple[str, ...]
    LINKS: Tuple[str, ...]
    IMAGE_ID_RE: Pattern
    SCENARIO_RE: Pattern
    WORD_RE: Pattern
    DONE_RE: Pattern

    def __init__(self, bins: Dict[str, Path], tmp: Path) -> None:
        self.bins, self.tmp = bins, tmp
        self.cli = [str(bins["sdv-app-status"])]
        c = self._one({"op": "constants"})
        for k in ("PACKAGE", "COMPONENT", "ACTION", "LINK_KEY", "STATUS_PATH", "STATUS_MAX_BYTES", "REPORT_MAX_BYTES",
                  "REPORT_MAX_AGE_S", "ADB_TIMEOUT_S", "TAKEN", "REFUSED", "APP_STATE_MAX_BYTES", "APP_STATE_MAX_AGE_S",
                  "WISH_FILE", "WISH_MAX_BYTES", "WISH_MAX_AGE_S", "WISH_AHEAD_S"):
            setattr(self, k, c[k])
        for k in ("OTA_KEYS", "KEYS", "RESULTS", "LINKS", "APP_KEYS", "APP_STATES", "WISH_KEYS", "WISH_SETTINGS", "WISH_REASONS"):
            setattr(self, k, tuple(c[k]))
        for k in ("IMAGE_ID_RE", "SCENARIO_RE", "WORD_RE", "DONE_RE", "APP_NAME_RE"):
            setattr(self, k, Pattern(c[k]))

    def _one(self, case: Dict[str, Any]) -> Dict[str, Any]:
        p = subprocess.run([str(self.bins["appstatus_vectors"])], input=(json.dumps(case) + "\n").encode("utf-8"),
                           capture_output=True, timeout=60, env={"PATH": "/usr/bin:/bin", "LANG": "C"})
        assert p.returncode == 0 and not p.stderr, (p.returncode, p.stderr)
        lines = p.stdout.decode("utf-8").splitlines()
        assert len(lines) == 1, lines
        reply: Dict[str, Any] = json.loads(lines[0])
        return reply

    def _both(self, reference: Any, reply: Dict[str, Any], value: Any, held: Optional[str] = None) -> Any:
        """The C++'s answer, held equal to the Python's; held names the one refusal the C++ may give where the Python
        answers otherwise (the file is beyond sdvcpp's JSON reader)."""
        try:
            want = ("value", reference())
        except APS_PY.Refused as exc:
            want = ("refused", str(exc))
        got = ("refused", reply["refused"]) if "refused" in reply else ("value", value(reply))
        assert got == want or (held is not None and got == ("refused", held)), ("C++", got, "Python", want)
        if got[0] == "refused":
            raise self.Refused(got[1])
        return got[1]

    def read_status(self, path: Any) -> Optional[Dict[str, Optional[str]]]:
        r = self._one({"op": "read-status", "path": str(path)})
        return self._both(lambda: APS_PY.read_status(path), r, lambda x: None if x.get("none") else dict(x["status"]),
                          held=STRICTER % "status" if beyond_the_cpp_reader(path) else None)

    def read_link(self, path: Any) -> Optional[str]:
        r = self._one({"op": "read-link", "path": str(path)})
        return self._both(lambda: APS_PY.read_link(path), r, lambda x: None if x.get("none") else x["link"],
                          held=STRICTER % "report" if beyond_the_cpp_reader(path) else None)

    def read_app(self, path: Any) -> Optional[Dict[str, Optional[str]]]:
        r = self._one({"op": "read-app", "path": str(path)})
        return self._both(lambda: APS_PY.read_app(path), r, lambda x: None if x.get("none") else dict(x["app"]),
                          held=STRICTER % "app-state" if beyond_the_cpp_reader(path) else None)

    def read_wish(self, report: Any) -> Optional[Dict[str, Optional[str]]]:
        r = self._one({"op": "read-wish", "path": str(report)})
        return self._both(lambda: APS_PY.read_wish(report), r, lambda x: None if x.get("none") else dict(x["wish"]))

    def value_ok(self, key: str, value: Optional[str]) -> bool:
        r = self._one({"op": "value-ok", "key": key, "value": value})
        return self._both(lambda: APS_PY.value_ok(key, value), r, lambda x: x["ok"])

    def device_word(self, word: str) -> str:
        r = self._one({"op": "device-word", "word": word})
        return self._both(lambda: APS_PY.device_word(word), r, lambda x: x["word"])

    def broadcast_argv(self, adb: str, serial: str, pairs: List[Tuple[str, Optional[str]]]) -> List[str]:
        assert all(isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in pairs), pairs
        r = self._one({"op": "broadcast-argv", "adb": adb, "serial": serial, "pairs": [list(kv) for kv in pairs]})
        return self._both(lambda: APS_PY.broadcast_argv(adb, serial, pairs), r, lambda x: x["argv"])

    def main(self, argv: List[str], runner: Optional[FakeRunner] = None, err: Optional[io.StringIO] = None) -> int:
        """Both CLIs on argv with one fake adb answering as runner does; runner gets the C++'s calls (argv[0] as the
        sender was given it), err its stderr; the C++'s exit status is returned."""
        runner = runner if runner is not None else FakeRunner()
        assert "--adb" not in argv
        d = Path(tempfile.mkdtemp(prefix="fake-adb-", dir=str(self.tmp)))
        log = d / "calls.jsonl"
        adb = d / "adb"
        adb.write_text(FAKE_ADB.format(py=sys.executable, log=str(log), out=runner.out, rc=runner.rc), encoding="utf-8")
        adb.chmod(0o755)
        args = list(argv) + ["--adb", str(adb)]

        def one(cmd: List[str], env: Dict[str, str]) -> Tuple[subprocess.CompletedProcess, List[List[str]]]:
            if log.exists():
                log.unlink()
            p = subprocess.run(cmd + args, capture_output=True, timeout=60, env=env, cwd=str(d))
            calls = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
            return p, calls

        py, py_calls = one(PySender.cli, dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        cc, cc_calls = one(self.cli, {"PATH": "/usr/bin:/bin", "LANG": "C"})
        assert (cc.returncode, cc.stderr, cc.stdout) == (py.returncode, py.stderr, py.stdout), ("C++", cc, "Python", py)
        assert cc_calls == py_calls, (cc_calls, py_calls)
        for out in (cc.stderr, cc.stdout):
            assert not IPV4.search(out), out
            assert not [w for w in OFF_LIST if w in out], out
        runner.calls.extend(["adb"] + c for c in cc_calls)
        runner.timeouts.extend([self.ADB_TIMEOUT_S] * len(cc_calls))
        (err if err is not None else sys.stderr).write(cc.stderr.decode("utf-8"))
        return cc.returncode


@pytest.fixture(name="aps", params=["py", "cpp"])
def sender(request: Any, tmp_path_factory: Any) -> Any:
    """The sender under test: the Python reference (app_status.py) or the C++ binary (sdv-app-status)."""
    if request.param == "py":
        return PySender()
    return CppSender(cpp_binaries(), tmp_path_factory.mktemp("cpp-sender"))


# --- the contract against its sources --------------------------------------------------------------------------------

def test_the_keys_are_the_status_files_three_cockpit_link_the_apps_two_and_the_refused_wishs_two(aps):
    assert aps.OTA_KEYS == ("image_id", "scenario", "result")
    assert aps.LINK_KEY == ca.LINK_KEY == "cockpit_link"
    assert aps.APP_KEYS == ("app_name", "app_state")
    assert aps.APP_STATES == ("running", "missing", "missing-until-parked")
    assert aps.WISH_KEYS == ("wish_key", "wish_reason") and aps.WISH_FILE == cr.REFUSED_FILE
    assert aps.WISH_SETTINGS == cr.SETTABLE and aps.WISH_REASONS == cr.REFUSALS
    assert aps.KEYS == aps.OTA_KEYS + (aps.LINK_KEY,) + aps.APP_KEYS + aps.WISH_KEYS


def test_the_value_rules_equal_ota_lites_and_the_agents(aps):
    src = OTA_LITE.read_text(encoding="utf-8")
    image = re.search(r'^_IMAGE_ID = re\.compile\(r"([^"]+)"\)$', src, re.M)
    scenario = re.search(r'^_SCENARIO = re\.compile\(r"([^"]+)"\)$', src, re.M)
    results = re.search(r'^RESULTS = \(("[a-z-]+"(?:, "[a-z-]+")*)\)$', src, re.M)
    assert image and scenario and results
    assert aps.IMAGE_ID_RE.pattern == image.group(1)
    assert aps.SCENARIO_RE.pattern == scenario.group(1)
    assert aps.RESULTS == tuple(re.findall(r'"([a-z-]+)"', results.group(1)))
    assert aps.LINKS == (ca.LINK_UP, ca.LINK_DOWN)


def test_the_default_status_path_is_ota_lites(aps):
    src = OTA_LITE.read_text(encoding="utf-8")
    d = re.search(r'^STATUS_DIR = "([^"]+)"$', src, re.M)
    f = re.search(r'^STATUS_FILE = "([^"]+)"$', src, re.M)
    m = re.search(r"^STATUS_MAX_BYTES = (\d+)$", src, re.M)
    assert d and f and m
    assert aps.STATUS_PATH == d.group(1) + "/" + f.group(1)
    assert aps.STATUS_MAX_BYTES == int(m.group(1))


# --- the files -------------------------------------------------------------------------------------------------------

def test_a_status_file_of_the_three_keys_is_read(aps, tmp_path):
    assert aps.read_status(status_file(tmp_path, good_status())) == good_status()
    doc = {"image_id": None, "scenario": None, "result": "refused"}
    assert aps.read_status(status_file(tmp_path, doc)) == doc


def test_no_status_file_is_no_part(aps, tmp_path):
    assert aps.read_status(tmp_path / "status.json") is None
    assert aps.read_link(tmp_path / "report.json") is None


def test_the_status_file_ota_lite_writes_is_sent_and_its_release_record_is_refused(aps, tmp_path):
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(OTA_LITE.parent))
    try:
        ota_lite = importlib.import_module("ota_lite")
    finally:
        sys.path.remove(str(OTA_LITE.parent))
        sys.dont_write_bytecode = saved
    written = tmp_path / ota_lite.STATUS_FILE

    def write(image_id: Optional[str], scenario: Optional[str], result: str) -> None:
        if hasattr(os, "fchmod"):           # write_status itself where it runs (it needs os.fchmod: POSIX)
            assert ota_lite.write_status(tmp_path, image_id, scenario, result) == written
        else:                               # else the bytes it writes, from ota_lite's own status_bytes
            written.write_bytes(ota_lite.status_bytes(image_id, scenario, result))

    write(IMAGE, SCENARIO, "applied")
    r = FakeRunner()
    assert aps.main(["--serial", SERIAL, "--status", str(written)], runner=r, err=io.StringIO()) == 0
    assert r.calls == [HEAD + ["--es", "image_id", IMAGE, "--es", "scenario", SCENARIO, "--es", "result", "applied"]]
    write(None, None, "refused")
    assert aps.read_status(written) == {"image_id": None, "scenario": None, "result": "refused"}
    release = tmp_path / ota_lite.RELEASE_FILE       # ota_lite's release record is not its status file: refused whole
    release.write_bytes(b'{"version":3,"release":null,"test":null,"admitted":[],"spent":[]}')
    r = FakeRunner()
    err = io.StringIO()
    assert aps.main(["--serial", SERIAL, "--status", str(release)], runner=r, err=err) == 2
    assert r.calls == [] and "does not hold exactly" in err.getvalue()


@pytest.mark.parametrize("doc", [
    dict(good_status(), cause="pull failed"),           # an extra key: the record never carries a cause
    dict(good_status(), verdict="ACCEPT"),              # nor a verdict
    {"image_id": IMAGE, "scenario": SCENARIO},          # a missing key
    dict(good_status(), image_id="sha256:" + "AB" * 32),
    dict(good_status(), image_id="sha256:" + "ab" * 31),
    dict(good_status(), image_id=IMAGE + "0"),
    dict(good_status(), image_id=IMAGE + "\n"),
    dict(good_status(), scenario="s1 demo"),
    dict(good_status(), scenario="s1;reboot"),
    dict(good_status(), scenario="-s1"),
    dict(good_status(), scenario="s" * 49),
    dict(good_status(), scenario=""),
    dict(good_status(), result="ok"),
    dict(good_status(), result=None),
    dict(good_status(), result=1),
    dict(good_status(), image_id=7),
    dict(good_status(), result="Applied"),
    dict(good_status(), result="rolled_back"),
    dict(good_status(), scenario="a" * 48 + "-"),
    dict(good_status(), scenario="S1"),
    dict(good_status(), image_id="sha256:" + "g" * 64),
    dict(good_status(), image_id="sha1:" + "ab" * 32),
    dict(good_status(), scenario=5),
    dict(good_status(), result=["applied"]),
    ["applied"],
    "applied",
])
def test_a_status_file_off_the_rules_is_refused(aps, tmp_path, doc):
    with pytest.raises(aps.Refused):
        aps.read_status(status_file(tmp_path, doc))


@pytest.mark.parametrize("raw", [
    b'{"image_id":null,"scenario":null,"result":"applied","result":"refused"}',   # a duplicate key
    b'{"image_id":null,"scenario":null,"result":"applied"',                       # not JSON
    b'{"image_id":NaN,"scenario":null,"result":"applied"}',
    b"\xff\xfe",
    b'{"image_id":null,"scenario":null,"result":"applied"}' + b" " * 256,           # over the status file's size
])
def test_a_status_file_that_is_not_one_object_of_its_size_is_refused(aps, tmp_path, raw):
    with pytest.raises(aps.Refused):
        aps.read_status(status_file(tmp_path, None, raw=raw))


def test_a_report_nested_past_the_parsers_depth_is_a_refusal_or_read_never_another_error(aps, tmp_path):
    raw = b'{"cockpit_link":"up","x":' + b"[" * 2000 + b"]" * 2000 + b"}"
    try:
        got = aps.read_link(report_file(tmp_path, None, raw=raw))
    except aps.Refused:
        return
    assert got == "up"


def test_an_up_the_agent_no_longer_touches_is_left_out_of_the_send(aps, tmp_path):
    """Ten seconds inside the bound it is read, ten past it the update status goes without it; a time ahead of the clock is not judged."""
    p = report_file(tmp_path, good_report())
    status_file(tmp_path, {"image_id": None, "scenario": SCENARIO, "result": "rolled-back"})
    for back, link in ((aps.REPORT_MAX_AGE_S - 10, "up"), (-1000.0, "up"), (aps.REPORT_MAX_AGE_S + 10, None)):
        t = time.time() - back
        os.utime(p, (t, t))
        assert aps.read_link(p) == link
    r = FakeRunner()
    run(aps, tmp_path, r)
    sent = " ".join(r.calls[0][0]) if isinstance(r.calls[0], tuple) else " ".join(r.calls[0])
    assert len(r.calls) == 1 and "rolled-back" in sent and "cockpit_link" not in sent


def app_file(tmp: Path, raw: bytes, back: float = 0.0) -> Path:
    p = tmp / "app-state.json"
    p.write_bytes(raw)
    os.utime(p, (time.time() - back,) * 2)
    return p


@pytest.mark.parametrize("state, back, said", [
    ("running", 0, "running"), ("running", 50, "running"), ("running", 70, "not-known"), ("running", -1000, "running"),
    ("missing", 0, "missing"), ("missing", 10000, "missing"), ("missing-until-parked", 50, "missing-until-parked"),
    ("missing-until-parked", 70, "not-known")])
def test_the_updaters_word_on_its_app_is_sent_and_an_old_one_is_not_known(aps, tmp_path, state, back, said):
    p = app_file(tmp_path, b'{"name":"hard-brake-hazard","state":"%s"}' % state.encode(), back)
    assert aps.read_app(p) == ({"app_name": "hard-brake-hazard", "app_state": said})
    report_file(tmp_path, {"cockpit_link": "down"})
    r = FakeRunner()
    rc, err = run(aps, tmp_path, r, "--app-state", str(p))
    app = ["--es", "app_name", "hard-brake-hazard", "--es", "app_state", said]
    assert rc == 0 and r.calls == [HEAD + ["--es", "cockpit_link", "down"] + app] and "hard-brake" not in err
    (tmp_path / "report.json").unlink()                # the app part alone is a send
    r = FakeRunner()
    assert run(aps, tmp_path, r, "--app-state", str(p))[0] == 0 and r.calls == [HEAD + app]


@pytest.mark.parametrize("raw, words", [
    (b'{"name":"a"}', "exactly name, state"), (b'{"name":"a","state":"missing","x":1}', "exactly name, state"),
    (b'{"name":"A","state":"missing"}', "name is off"), (b'{"name":"a-","state":"missing"}', "name is off"),
    (b'{"name":"' + b"a" * 33 + b'","state":"missing"}', "name is off"), (b'{"name":null,"state":"missing"}', "name is off"),
    (b'{"name":"a\\n","state":"missing"}', "name is off"), (b'{"name":"a","state":"gone"}', "state is off"),
    (b'{"name":"a","state":"not-known"}', "state is off"),
    (b'{"name":"a","state":null}', "state is off"), (b'{"name":"a","name":"a","state":"missing"}', "each key once"),
    (b'[]', "not a JSON object"), (b'{"name":"a","state":"missing"}' + b" " * 99, "over 128 bytes")])
def test_an_app_state_file_off_its_form_refuses_the_whole_send(aps, tmp_path, raw, words):
    p = app_file(tmp_path, raw)
    with pytest.raises(aps.Refused, match=words):
        aps.read_app(p)
    status_file(tmp_path, good_status())
    r = FakeRunner()
    rc, err = run(aps, tmp_path, r, "--app-state", str(p))
    assert rc == 2 and r.calls == [] and "app-state" in err


def test_with_no_file_the_part_says_not_known_with_no_name(aps, tmp_path):
    none = tmp_path / "none.json"
    assert aps.read_app(none) == {"app_name": None, "app_state": "not-known"}
    r = FakeRunner()
    assert run(aps, tmp_path, r, "--app-state", str(none))[0] == 0
    assert r.calls == [HEAD + ["--esn", "app_name", "--es", "app_state", "not-known"]]
    r = FakeRunner()
    assert run(aps, tmp_path, r)[0] == 2 and r.calls == []     # without the option nothing is said of it


@pytest.mark.parametrize("state", ["running", "missing", "missing-until-parked"])
def test_a_null_name_goes_with_not_known_alone(aps, state):
    with pytest.raises(aps.Refused, match="no name"):
        aps.broadcast_argv("adb", SERIAL, [("app_name", None), ("app_state", state)])


def test_the_longest_app_state_fits_its_cap(aps, tmp_path):
    p = app_file(tmp_path, json.dumps({"name": "a" * 32, "state": "missing-until-parked"}).encode())
    assert aps.read_app(p)["app_name"] == "a" * 32 and p.stat().st_size <= aps.APP_STATE_MAX_BYTES


def wish_file(tmp: Path, raw: bytes, back: float = 0.0) -> Path:
    """The agent's word on its last refused wish, beside the report; the report's path."""
    p = tmp / "refused.json"
    p.write_bytes(raw)
    os.utime(p, (time.time() - back,) * 2)
    return tmp / "report.json"


@pytest.mark.parametrize("reason", cr.REFUSALS)
def test_the_refused_wish_the_agent_names_is_sent_after_the_other_parts(aps, tmp_path, reason):
    for key in cr.SETTABLE:
        raw = cr.encode_refused(key, reason)
        assert len(raw) <= aps.WISH_MAX_BYTES
        report = wish_file(tmp_path, raw)
        assert aps.read_wish(report) == {"wish_key": key, "wish_reason": reason}
        assert len(raw) < aps.WISH_MAX_BYTES and aps.read_wish(wish_file(tmp_path, raw + b"\n")) == aps.read_wish(report)   # said again
    app = app_file(tmp_path, b'{"name":"a","state":"missing"}')
    r = FakeRunner()
    report_file(tmp_path, {"cockpit_link": "up"})
    assert run(aps, tmp_path, r, "--app-state", str(app))[0] == 0
    assert r.calls == [HEAD + ["--es", "cockpit_link", "up", "--es", "app_name", "a", "--es", "app_state", "missing",
                               "--es", "wish_key", cr.SETTABLE[-1], "--es", "wish_reason", reason]]


GOOD_WISH = b'{"key":"0x11400600","reason":"not_standing","version":1}'


@pytest.mark.parametrize("raw, back", [
    (GOOD_WISH, 70), (GOOD_WISH, -3600), (GOOD_WISH, -20), (b"", 0), (b"[]", 0), (b'{"key":"0x11400600","reason":"not_standing"}', 0),
    (GOOD_WISH.replace(b":1}", b":2}"), 0), (GOOD_WISH.replace(b":1}", b":true}"), 0), (GOOD_WISH.replace(b":1}", b":1.0}"), 0),
    (GOOD_WISH.replace(b":1}", b':1,"text":"x"}'), 0), (GOOD_WISH.replace(b"0x11400600", b"0x11400605"), 0),
    (GOOD_WISH.replace(b"not_standing", b"applied"), 0), (GOOD_WISH.replace(b"not_standing", b"free text"), 0),
    (GOOD_WISH.replace(b'"not_standing"', b"null"), 0), (GOOD_WISH.replace(b'"0x11400600"', b"7"), 0),
    (GOOD_WISH + b" " * 128, 0)])
def test_an_old_or_malformed_refused_wish_is_no_part_and_refuses_nothing(aps, tmp_path, raw, back):
    assert aps.read_wish(wish_file(tmp_path, raw, back)) is None
    report_file(tmp_path, {"cockpit_link": "up"})
    r = FakeRunner()
    assert run(aps, tmp_path, r)[0] == 0
    assert r.calls == [HEAD + ["--es", "cockpit_link", "up"]]


def test_the_refused_wish_is_read_beside_the_report_only_and_goes_whole(aps, tmp_path):
    assert aps.read_wish(tmp_path / "report.json") is None
    assert aps.read_wish(wish_file(tmp_path, GOOD_WISH, -3)) is not None         # a little ahead: a step of the clock
    report = wish_file(tmp_path, GOOD_WISH, 50)
    assert aps.read_wish(report) == {"wish_key": "0x11400600", "wish_reason": "not_standing"}
    (tmp_path / "refused.json").unlink()
    (tmp_path / "refused.json").mkdir()
    assert aps.read_wish(report) is None
    for pair in (("wish_key", "0x11400600"), ("wish_reason", "expired")):
        with pytest.raises(aps.Refused, match="wish part"):
            aps.broadcast_argv("adb", SERIAL, [("cockpit_link", "up"), pair])


@pytest.mark.parametrize("pairs", [[("app_name", "a")], [("app_state", "missing"), ("cockpit_link", "up")]])
def test_an_app_part_that_is_not_whole_is_refused(aps, pairs):
    with pytest.raises(aps.Refused, match="app part"):
        aps.broadcast_argv("adb", SERIAL, pairs)


def test_a_down_the_agent_left_at_its_end_is_sent_at_any_age(aps, tmp_path):
    p = report_file(tmp_path, {"cockpit_link": "down"})
    t = time.time() - aps.REPORT_MAX_AGE_S * 5
    os.utime(p, (t, t))
    assert aps.read_link(p) == "down"


def test_the_report_gives_cockpit_link_only(aps, tmp_path):
    assert aps.read_link(report_file(tmp_path, good_report())) == "up"
    assert aps.read_link(report_file(tmp_path, {"cockpit_link": "down"})) == "down"


@pytest.mark.parametrize("doc", [
    {"0x1140050e": 49},                      # no link
    {"cockpit_link": "UP"},
    {"cockpit_link": "up;reboot"},
    {"cockpit_link": None},
    {"cockpit_link": 1},
    ["cockpit_link", "up"],
])
def test_a_report_without_a_link_of_its_two_values_is_refused(aps, tmp_path, doc):
    with pytest.raises(aps.Refused):
        aps.read_link(report_file(tmp_path, doc))


@pytest.mark.parametrize("raw", [
    b'{"cockpit_link":"up","cockpit_link":"down"}',
    b'{"cockpit_link":"up"',
    b'{"cockpit_link":"up","x":"' + b"a" * 4096 + b'"}',
    b'{"cockpit_link":"up","0x1140050e":NaN}',             # NaN and Infinity are no JSON
    b'{"cockpit_link":"up","0x1140050e":Infinity}',
])
def test_a_report_that_is_not_one_object_of_its_size_is_refused(aps, tmp_path, raw):
    with pytest.raises(aps.Refused):
        aps.read_link(report_file(tmp_path, None, raw=raw))


@pytest.mark.parametrize("which", ["status", "report"])
def test_a_file_of_exactly_its_size_cap_is_read_and_one_byte_more_is_refused(aps, tmp_path, which):
    if which == "status":
        limit, doc, make, read, want = aps.STATUS_MAX_BYTES, good_status(), status_file, aps.read_status, good_status()
        raw = json.dumps(doc, separators=(",", ":")).encode("ascii")
    else:
        limit, doc, make, read, want = aps.REPORT_MAX_BYTES, {"cockpit_link": "up"}, report_file, aps.read_link, "up"
        raw = json.dumps(doc).encode("ascii")
    exact = raw + b" " * (limit - len(raw))
    assert len(exact) == limit
    assert read(make(tmp_path, None, raw=exact)) == want
    with pytest.raises(aps.Refused, match="is over %d bytes" % limit):
        read(make(tmp_path, None, raw=exact + b" "))


def test_the_agents_full_report_is_read_under_the_reports_cap(aps, tmp_path):
    longest = {}
    for e in ct.ENTRIES:            # each entry at the allowed value of the longest text
        values = [v for v in (*e.allowed, False, True, 16.5, 27.5) if ct.allowed_value(e, v)]
        assert values, e.key
        longest[e.key] = (max(values, key=lambda v: len(json.dumps(v))), 1)
    data = ca.encode_report(ca.Ledger("0" * 8 + "-0000-0000-0000-" + "0" * 12, longest), ca.LINK_DOWN)
    assert len(data) <= aps.REPORT_MAX_BYTES
    assert aps.read_link(report_file(tmp_path, None, raw=data)) == "down"


# --- the broadcast ---------------------------------------------------------------------------------------------------

def test_the_argv_word_for_word(aps):
    pairs = [("image_id", IMAGE), ("scenario", SCENARIO), ("result", "applied"), ("cockpit_link", "up")]
    assert aps.broadcast_argv("adb", SERIAL, pairs) == HEAD + [
        "--es", "image_id", IMAGE, "--es", "scenario", SCENARIO, "--es", "result", "applied",
        "--es", "cockpit_link", "up"]


def test_a_null_goes_as_esn_with_no_value(aps):
    pairs = [("image_id", None), ("scenario", None), ("result", "refused")]
    assert aps.broadcast_argv("adb", SERIAL, pairs) == HEAD + [
        "--esn", "image_id", "--esn", "scenario", "--es", "result", "refused"]


def test_the_component_and_action_are_the_apps(aps):
    assert aps.PACKAGE == "sdv.cockpit"
    assert aps.COMPONENT == "sdv.cockpit/.StatusReceiver"
    assert aps.ACTION == "sdv.cockpit.action.STATUS"


@pytest.mark.parametrize("pairs", [
    [("verdict", "ACCEPT")],
    [("monitor", "up")],
    [("address", "192.0.2.10")],
    [("cockpit_link", "up"), ("0x1140050e", "49")],
    [("image_id", "sha256:" + "AB" * 32)],
    [("image_id", IMAGE + ";reboot")],
    [("scenario", "a b")],
    [("scenario", "a'b")],
    [("scenario", "$(reboot)")],
    [("result", "ok")],
    [("result", None)],
    [("cockpit_link", "sideways")],
    [("cockpit_link", None)],
    [("cockpit_link", "up"), ("cockpit_link", "down")],
    [("scenario", "a|b")],
    [("scenario", "a&b")],
    [("scenario", "a>b")],
    [("image_id", IMAGE + " ")],
    [("cockpit_link", "up ")],
    [("rate_hz", "10")],
    [("IMAGE_ID", IMAGE)],
    [],
])
def test_a_pair_off_the_allowlist_or_its_rule_is_refused(aps, pairs):
    with pytest.raises(aps.Refused):
        aps.broadcast_argv("adb", SERIAL, pairs)


@pytest.mark.parametrize("pairs", [
    [("result", "applied")],
    [("image_id", IMAGE), ("scenario", SCENARIO)],
    [("result", "applied"), ("cockpit_link", "up")],
    [("cockpit_link", "down"), ("image_id", None), ("scenario", None)],
])
def test_an_ota_part_that_is_not_whole_is_refused(aps, pairs):
    with pytest.raises(aps.Refused, match="OTA part"):      # the app's model would refuse it whole too
        aps.broadcast_argv("adb", SERIAL, pairs)
    whole = [("scenario", SCENARIO), ("cockpit_link", "up"), ("result", "applied"), ("image_id", None)]
    assert aps.broadcast_argv("adb", SERIAL, whole)[len(HEAD):] == [
        "--es", "scenario", SCENARIO, "--es", "cockpit_link", "up", "--es", "result", "applied", "--esn", "image_id"]


def test_value_ok_takes_no_key_outside_the_allowlist(aps):
    for key in ("verdict", "monitor", "address", "cause", "rate_hz", "0x1140050e", "", "IMAGE_ID"):
        for value in (None, "up", "applied", IMAGE, SCENARIO):
            assert not aps.value_ok(key, value), (key, value)
    assert aps.value_ok("image_id", None) and aps.value_ok("scenario", None)
    assert not aps.value_ok("result", None) and not aps.value_ok("cockpit_link", None)


@pytest.mark.parametrize("serial", ["", "a b", "x;reboot", "-s", "999.0.2.10:5555", "192.0.2.10:99999", "a/b"])
def test_a_serial_of_no_adb_form_is_refused(aps, serial):
    with pytest.raises(aps.Refused):
        aps.broadcast_argv("adb", serial, [("cockpit_link", "up")])


def test_a_network_serial_is_taken(aps):
    assert aps.broadcast_argv("adb", NET_SERIAL, [("cockpit_link", "down")])[:3] == ["adb", "-s", NET_SERIAL]


def test_every_word_after_shell_is_of_the_closed_set(aps):
    argv = aps.broadcast_argv("adb", SERIAL, [("image_id", IMAGE), ("scenario", SCENARIO), ("result", "rolled-back"),
                                              ("cockpit_link", "down")])
    device = argv[argv.index("shell") + 1:]
    assert device and all(re.fullmatch(r"[A-Za-z0-9._:/-]+", w) for w in device), device
    assert aps.WORD_RE.pattern == r"[A-Za-z0-9._:/-]+\Z"


def test_the_word_check_refuses_a_word_with_a_shell_character(aps):
    for word in ("a b", "a;b", "a'b", 'a"b', "a$b", "a`b", "a|b", "a&b", "a>b", "a\nb", "a\\b", "a*b", ""):
        with pytest.raises(aps.Refused):
            aps.device_word(word)


# --- the run ---------------------------------------------------------------------------------------------------------

def test_a_run_sends_both_parts_and_exits_zero(aps, tmp_path):
    status_file(tmp_path, good_status())
    report_file(tmp_path, good_report())
    r = FakeRunner()
    rc, err = run(aps, tmp_path, r)
    assert rc == 0, err
    assert r.calls == [HEAD + ["--es", "image_id", IMAGE, "--es", "scenario", SCENARIO, "--es", "result", "applied",
                               "--es", "cockpit_link", "up"]]
    assert "0x1140050e" not in " ".join(r.calls[0])      # type: ignore[arg-type]
    assert r.timeouts == [aps.ADB_TIMEOUT_S]
    assert "image_id, scenario, result, cockpit_link" in err      # the success line names the keys, no value
    for value in (IMAGE, SCENARIO, "applied", aps.COMPONENT):
        assert value not in err, value


def test_the_report_alone_sends_the_link_alone(aps, tmp_path):
    report_file(tmp_path, {"cockpit_link": "down", "0x11400600": 35})
    r = FakeRunner()
    assert run(aps, tmp_path, r)[0] == 0
    assert r.calls == [HEAD + ["--es", "cockpit_link", "down"]]


def test_the_status_alone_sends_the_status_alone(aps, tmp_path):
    status_file(tmp_path, {"image_id": None, "scenario": SCENARIO, "result": "rolled-back"})
    r = FakeRunner()
    assert run(aps, tmp_path, r)[0] == 0
    assert r.calls == [HEAD + ["--esn", "image_id", "--es", "scenario", SCENARIO, "--es", "result", "rolled-back"]]


def test_no_report_option_sends_no_link(aps, tmp_path):
    status_file(tmp_path, good_status())
    report_file(tmp_path, good_report())
    r = FakeRunner()
    err = io.StringIO()
    rc = aps.main(["--serial", SERIAL, "--status", str(tmp_path / "status.json")], runner=r, err=err)
    assert rc == 0 and len(r.calls) == 1 and "cockpit_link" not in r.calls[0]    # type: ignore[operator]


def test_nothing_to_send_is_refused_and_adb_never_runs(aps, tmp_path):
    r = FakeRunner()
    rc, err = run(aps, tmp_path, r)
    assert rc == 2 and r.calls == [] and "nothing to send" in err


def test_a_refused_file_sends_nothing_not_even_the_other_part(aps, tmp_path):
    status_file(tmp_path, dict(good_status(), verdict="ACCEPT"))
    report_file(tmp_path, good_report())
    r = FakeRunner()
    rc, err = run(aps, tmp_path, r)
    assert rc == 2 and r.calls == []
    assert "ACCEPT" not in err                           # a refusal names the file and the rule, never the value
    status_file(tmp_path, good_status())
    report_file(tmp_path, {"cockpit_link": "up;reboot"})
    rc, err = run(aps, tmp_path, r)
    assert rc == 2 and r.calls == [] and "reboot" not in err
    status_file(tmp_path, dict(good_status(), scenario="LeakMe"))      # a value off its rule: the file, not the value
    report_file(tmp_path, good_report())
    rc, err = run(aps, tmp_path, r)
    assert rc == 2 and r.calls == [] and "LeakMe" not in err


def test_a_refused_serial_sends_nothing(aps, tmp_path):
    status_file(tmp_path, good_status())
    r = FakeRunner()
    rc, _err = run(aps, tmp_path, r, serial="x;reboot")
    assert rc == 2 and r.calls == []


@pytest.mark.parametrize("rc_out", [(1, DONE), (-1, ""), (0, "Broadcasting: Intent { }\n"), (0, ""),
                                    (0, "Error: Broadcast completed\n"),
                                    (0, INTENT + "x Broadcast completed: result=1\n")])    # the line must open with it
def test_adb_failing_or_no_completion_line_exits_one(aps, tmp_path, rc_out):
    status_file(tmp_path, good_status())
    r = FakeRunner(*rc_out)
    rc, _err = run(aps, tmp_path, r)
    assert rc == 1 and len(r.calls) == 1


@pytest.mark.parametrize("out, words", [
    (NOT_TAKEN, "no receiver took the status"),          # not installed, not reached, or an older app
    (REFUSED_BY_APP, "the app refused the status"),
    (INTENT + "Broadcast completed: result=-1\n", "no receiver took the status"),
    (INTENT + "Broadcast completed: result=11\n", "no receiver took the status"),
])
def test_exit_zero_needs_the_apps_taken_code(aps, tmp_path, out, words):
    status_file(tmp_path, good_status())
    r = FakeRunner(0, out)
    rc, err = run(aps, tmp_path, r)
    assert rc == 1 and len(r.calls) == 1 and words in err, err
    assert "taken by the app" not in err


def test_the_taken_code_exits_zero_and_says_the_app_took_it(aps, tmp_path):
    status_file(tmp_path, good_status())
    r = FakeRunner(0, INTENT + "Broadcast completed: result=1, data=\"x\"\n")
    rc, err = run(aps, tmp_path, r)
    assert rc == 0 and "taken by the app" in err, err
    assert (aps.TAKEN, aps.REFUSED) == (1, 2)


def test_the_sender_opens_a_file_without_blocking_or_a_controlling_terminal():
    src = SENDER.read_text(encoding="utf-8")
    for flag in ("O_NONBLOCK", "O_NOCTTY"):
        assert '| getattr(os, "%s", 0)' % flag in src, flag


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO needs POSIX (WSL, hosted CI)")
def test_a_fifo_is_refused_before_it_is_opened_so_a_waiting_writer_stays_waiting(aps, tmp_path):
    fifo = tmp_path / "status.json"
    os.mkfifo(str(fifo))
    entered, done = threading.Event(), threading.Event()

    def writer() -> None:
        entered.set()
        os.close(os.open(str(fifo), os.O_WRONLY))       # blocks until a reader opens the FIFO
        done.set()

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    try:
        assert entered.wait(5)
        time.sleep(0.5)                                  # the writer is inside open() by now
        with pytest.raises(aps.Refused, match="not a regular file"):
            aps.read_status(fifo)
        assert not done.wait(0.5), "the sender opened the FIFO and let the writer through"
    finally:
        os.close(os.open(str(fifo), os.O_RDONLY | os.O_NONBLOCK))       # lets a waiting writer go
        t.join(5)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO needs POSIX (WSL, hosted CI)")
@pytest.mark.parametrize("kind", ["fifo", "directory"])
def test_a_path_swapped_for_a_special_file_after_the_stat_is_refused_by_the_descriptors_check(tmp_path, monkeypatch,
                                                                                               kind):
    regular = tmp_path / "regular.json"
    regular.write_bytes(b"{}")
    path = tmp_path / "status.json"
    if kind == "fifo":
        os.mkfifo(str(path))
    else:
        path.mkdir()
    seen = os.stat(str(regular))
    monkeypatch.setattr(aps.os, "stat", lambda p, *a, **k: seen)      # the stat saw a regular file; the open sees this
    with pytest.raises(aps.Refused, match="not a regular file"):
        aps.read_status(path)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO needs POSIX (WSL, hosted CI)")
def test_a_special_file_in_place_of_a_file_is_refused_without_blocking(aps, tmp_path):
    fifo = tmp_path / "status.json"
    os.mkfifo(str(fifo))
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run(aps.cli + ["--serial", SERIAL, "--adb", "/bin/false",
                                  "--status", str(fifo)], capture_output=True, text=True, timeout=20, env=env)
    assert p.returncode == 2 and "not a regular file" in p.stderr, p.stderr
    with pytest.raises(aps.Refused):
        aps.read_link(fifo)


@pytest.mark.parametrize("which", ["status", "report"])
def test_a_directory_in_place_of_a_file_is_refused_and_adb_never_runs(aps, tmp_path, which):
    (tmp_path / (which + ".json")).mkdir()
    if which == "report":
        status_file(tmp_path, good_status())
    r = FakeRunner()
    rc, err = run(aps, tmp_path, r)
    assert rc == 2 and r.calls == [], err
    if os.name == "posix":          # Windows refuses to open a directory at all ("cannot be read")
        assert "the %s file is not a regular file" % which in err, err


def test_the_runner_is_given_a_list_and_the_real_runner_no_shell(monkeypatch):
    seen: Dict[str, object] = {}

    def fake_run(args, **kw):
        seen["args"], seen["kw"] = args, kw
        return subprocess.CompletedProcess(args, 0, DONE, "")

    monkeypatch.setattr(aps.subprocess, "run", fake_run)
    argv = HEAD + ["--es", "cockpit_link", "up"]
    assert aps.run_adb(argv, 3.0) == (0, DONE)
    assert seen["args"] == argv and isinstance(seen["args"], list)
    kw = seen["kw"]
    assert isinstance(kw, dict) and kw.get("shell", False) is False and kw["timeout"] == 3.0
    assert kw.get("stdin") is subprocess.DEVNULL


def test_the_real_runner_maps_a_timeout_and_a_missing_adb(monkeypatch):
    def timeout(args, **kw):
        raise subprocess.TimeoutExpired(args, kw["timeout"])

    def missing(args, **kw):
        raise FileNotFoundError(args[0])

    for fake in (timeout, missing):
        monkeypatch.setattr(aps.subprocess, "run", fake)
        assert aps.run_adb(["adb"], 1.0)[0] != 0


def test_the_sender_names_no_shell_route():
    src = SENDER.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "shell":
            assert isinstance(node.value, ast.Constant) and node.value.value is False
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("system", "popen", "Popen", "check_output", "getoutput",
                                     "getstatusoutput"), node.attr
    for word in ("shlex", "os.system", "eval(", "exec("):
        assert word not in src, word


def test_the_sender_imports_the_standard_library_and_sdv_aaos_only():
    tree = ast.parse(SENDER.read_text(encoding="utf-8"))
    own = {p.stem for p in AAOS.glob("*.py")}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "").split(".")[0]]
        else:
            continue
        for m in mods:
            stdlib = getattr(sys, "stdlib_module_names", None)
            assert m in own or m == "__future__" or (stdlib is None or m in stdlib), m


def test_the_sender_is_lf_only_and_ascii():
    for p in (SENDER, Path(__file__)):
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p


# --- the app, as text ------------------------------------------------------------------------------------------------

def manifest() -> ET.Element:
    return ET.parse(str(MANIFEST)).getroot()


def code(p: Path) -> str:
    """A Kotlin file's text with its comments removed."""
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8"), flags=re.S))


def test_the_receiver_is_declared_once_not_exported_with_no_filter_or_permission():
    receivers = [r for r in manifest().iter("receiver") if r.get(ANDROID + "name") == aps.COMPONENT.split("/", 1)[1]]
    assert len(receivers) == 1
    r = receivers[0]
    assert r.get(ANDROID + "name") == aps.COMPONENT.split("/", 1)[1]
    assert r.get(ANDROID + "exported") == "false"
    assert set(r.attrib) == {ANDROID + "name", ANDROID + "exported"}     # no process, permission or other attribute
    assert not r.findall("intent-filter") and r.get(ANDROID + "permission") is None
    assert r.get(ANDROID + "enabled") in (None, "true")
    names = {e.get(ANDROID + "name") or "" for e in manifest().iter() if e.tag.startswith("uses-permission")}
    assert not [n for n in names if "INTERNET" in n or "NETWORK" in n or "RECEIVE_BOOT" in n]


def test_the_kotlin_channel_equals_the_sender():
    src = code(STATUS_MODEL)
    action = re.search(r'^    const val ACTION = "([^"]+)"$', src, re.M)
    assert action and action.group(1) == aps.ACTION
    consts = dict(re.findall(r'^    const val ([A-Z_]+) = "([^"]+)"$', src, re.M))
    keys = re.search(r"^    val KEYS: List<String> = listOf\(([A-Z_, ]+)\)$", src, re.M)
    assert keys
    assert tuple(consts[k.strip()] for k in keys.group(1).split(",")) == aps.KEYS
    for name, want in (("RESULTS", aps.RESULTS), ("LINKS", aps.LINKS), ("WISH_REASONS", aps.WISH_REASONS)):
        m = re.search(r"^    val %s: List<String> = listOf\(([^)]*)\)$" % name, src, re.M)
        assert m and tuple(re.findall(r'"([^"]+)"', m.group(1))) == want, name
    for name, rx in (("IMAGE_ID_RE", aps.IMAGE_ID_RE), ("SCENARIO_RE", aps.SCENARIO_RE)):
        m = re.search(r'^    val %s = Regex\("([^"]+)"\)$' % name, src, re.M)
        assert m and m.group(1) == rx.pattern, name


def test_the_model_matches_whole_values_only_and_imports_nothing_from_android():
    src = code(STATUS_MODEL)
    assert ".matches(" in src
    for partial in (".containsMatchIn(", ".find(", ".matchAt(", "startsWith(\"sha"):
        assert partial not in src, partial
    imports = re.findall(r"^import (\S+)", STATUS_MODEL.read_text(encoding="utf-8"), re.M)
    assert not [i for i in imports if i.split(".")[0] in ("android", "androidx")]
    assert not re.search(r"\bandroidx?\.", src)


def test_the_receiver_checks_the_action_and_reads_only_the_allowlisted_keys():
    src = code(RECEIVER)
    assert "if (intent.action != StatusChannel.ACTION) return" in src
    assert "for (k in StatusChannel.KEYS)" in src
    # every read of the extras is by the loop's key; no literal key and no whole-bundle walk
    reads = re.findall(r"extras\.(\w+)\(([^)]*)\)", src)
    assert reads and all(arg == "k" for _fn, arg in reads), reads
    assert "keySet" not in src and ".keys" not in src
    lines = [ln.strip() for ln in src.splitlines()]
    assert "taken[k] = extras.get(k)" in lines                    # judged by StatusModel.texts, which the Kotlin tests hold
    assert "if (!extras.containsKey(k)) continue" in lines        # a key the broadcast does not hold is no null
    assert "StatusModel.accept(" in src
    # nothing is read off the intent but its action and its extras: no getXxxExtra beside the loop
    assert set(re.findall(r"\bintent\.(\w+)", src)) == {"action", "extras"}
    assert not re.search(r"get\w*Extra\w*\(", src)


def test_the_store_keeps_the_session_by_androids_boot_count_and_the_model_judges_on_load():
    src = code(RECEIVER)
    assert "Settings.Global.BOOT_COUNT" in src
    assert "StatusModel.decode(" in src and "StatusModel.encode(" in src
    assert ".clear()" in src                             # each broadcast replaces the whole status
    assert "e.putInt(SESSION, it)" in src and "all[SESSION] as? Int" in src     # the session is kept and read back
    session = [ln.strip() for ln in body(src, "fun session(context: Context): Int?").splitlines()]
    assert session[-1] == "return if (n >= 0) n else null"        # no boot count given: the session is not known


def test_the_screen_shows_each_age_by_its_own_label_and_no_figure():
    act = code(ACTIVITY)
    ages = re.findall(r"^                StatusAge\.([A-Z_]+) -> R\.string\.(\w+)$", act, re.M)
    model = code(STATUS_MODEL)
    enum = re.search(r"enum class StatusAge \{\s*([A-Z_, ]+?)\s*[,;]?\s*\}", model, re.S)
    assert enum
    members = [m.strip() for m in enum.group(1).split(",") if m.strip()]
    assert [m for m, _s in ages] == members and len({s for _m, s in ages}) == len(members)
    assert ages == [("THIS_SESSION", "status_age_this"), ("EARLIER_SESSION", "status_age_earlier"),
                    ("UNKNOWN", "status_age_unknown"), ("NONE", "status_age_none")]
    root = ET.parse(str(RES / "values" / "strings.xml")).getroot()
    strings = {s.get("name"): s.text or "" for s in root.iter("string")}
    for _m, s in ages:
        assert s in strings and not re.search(r"\d", strings[s]), s
        assert "session" in strings[s] or "no status" in strings[s], s
    assert "this session" in strings["status_age_this"] and "earlier session" in strings["status_age_earlier"]
    assert "not known" in strings["status_age_unknown"] and "no status" in strings["status_age_none"]
    assert "StatusModel.screen(" in act


def body(src: str, head: str) -> str:
    """The body of the one function whose declaration line is head, up to its closing brace at that indent."""
    m = re.search(r"^( *)%s \{\n(.*?)\n\1\}$" % re.escape(head), src, re.M | re.S)
    assert m, head
    return m.group(2)


def test_the_receiver_saves_only_what_the_model_accepted_and_answers_taken_after_the_save():
    src = code(RECEIVER)
    receive = body(src, "override fun onReceive(context: Context, intent: Intent)")
    lines = [ln.strip() for ln in receive.splitlines() if ln.strip()]
    assert lines[0] == "resultCode = StatusChannel.REFUSED"          # every way out but the last answers refused
    assert lines[lines.index("} catch (e: RuntimeException) {") + 1] == "return"    # unreadable extras: nothing taken
    assert lines[-3:] == ["val status = StatusModel.accept(StatusModel.texts(taken) ?: return) ?: return",
                          "if (!StatusStore.save(context, status)) return",     # a failed write: refused
                          "resultCode = StatusChannel.TAKEN"]
    assert src.count("StatusChannel.TAKEN") == 1 and src.count("StatusStore.save(") == 1
    consts = dict(re.findall(r"^    const val (TAKEN|REFUSED) = (\d+)$", code(STATUS_MODEL), re.M))
    assert {k: int(v) for k, v in consts.items()} == {"TAKEN": aps.TAKEN, "REFUSED": aps.REFUSED}


def test_the_store_replaces_the_status_whole_with_its_session_in_one_edit():
    src = code(RECEIVER)
    save = [ln.strip() for ln in body(src, "fun save(context: Context, status: OrinStatus): Boolean").splitlines()]
    assert save == ["val e = prefs(context).edit().clear()",
                    "for ((k, v) in StatusModel.encode(StatusModel.after(load(context).first, status))) e.putString(k, v)",
                    "session(context)?.let { e.putInt(SESSION, it) }",
                    "e.putLong(RECEIVED_MS, SystemClock.elapsedRealtime())",
                    "return e.commit()"]                  # written to the file before taken is answered
    assert src.count(".edit()") == 1 and ".apply()" not in src


def test_the_screen_shows_each_value_in_its_own_row_and_follows_the_store():
    act = code(ACTIVITY)
    rows = re.findall(r'^            "(\w+)" to findViewById\(R\.id\.(status_\w+)\),$', act, re.M)
    assert rows == [("imageId", "status_image_value"), ("scenario", "status_scenario_value"),
                    ("result", "status_result_value"), ("link", "status_link_value")]
    shown = [ln.strip() for ln in body(act, "private fun showStatus()").splitlines()]
    assert ('val texts = mapOf("imageId" to s.imageId, "scenario" to s.scenario, "result" to result(s.result), '
            '"link" to s.link)') in shown
    assert "val (status, received) = StatusStore.load(this)" in shown       # the age's inputs: what was stored, and
    # this session's count, and whether the Orin is heard, which showLive() looks at again
    assert "val s = StatusModel.screen(status, received, StatusStore.session(this), LiveStore.screen(null).orin)" in shown
    assert 'statusViews.getValue("link").text = StatusModel.screen(status, null, null, s.orin).link' in body(act, "private fun showLive()")
    layout = ET.parse(str(RES / "layout" / "activity_links.xml")).getroot()
    beside = []                                  # each status value's id with the label of the view before it
    for parent in layout.iter():
        kids = list(parent)
        for i, kid in enumerate(kids):
            vid = kid.get(ANDROID + "id") or ""
            if vid.startswith("@+id/status_") and vid.endswith("_value"):
                assert i > 0 and kids[i - 1].tag == "TextView", vid
                beside.append((kids[i - 1].get(ANDROID + "text"), vid))
    assert beside == [("@string/status_link", "@+id/status_link_value"),
                      ("@string/status_result", "@+id/status_result_value"),
                      ("@string/status_image", "@+id/status_image_value"),
                      ("@string/status_scenario", "@+id/status_scenario_value"),
                      ("@string/status_age", "@+id/status_age_value")]
    start = [ln.strip() for ln in body(act, "override fun onStart()").splitlines()]
    stop = [ln.strip() for ln in body(act, "override fun onStop()").splitlines()]
    assert "StatusStore.prefs(this).registerOnSharedPreferenceChangeListener(statusListener)" in start
    assert start.index("StatusStore.prefs(this).registerOnSharedPreferenceChangeListener(statusListener)") < \
        start.index("showStatus()")
    assert "StatusStore.prefs(this).unregisterOnSharedPreferenceChangeListener(statusListener)" in stop


def test_each_result_has_its_own_word_on_the_page():
    words = dict(re.findall(r'^        "([a-z-]+)" -> getString\(R\.string\.(\w+)\)$', code(ACTIVITY), re.M))
    assert set(words) == set(aps.RESULTS) and len(set(words.values())) == len(words)


def test_the_page_has_its_own_words_for_every_refused_wish_and_hides_the_line_without_one():
    act, settings = code(ACTIVITY), code(KT / "SettingsActivity.kt")
    text = dict(re.findall(r'<string name="(\w+)">(.*)</string>', (RES / "values" / "strings.xml").read_text(encoding="utf-8")))
    words = dict(re.findall(r'^            "([a-z_]+)" to R\.string\.(wish_\w+),$', act, re.M))
    assert set(words) == set(aps.WISH_REASONS)
    rows = r'^            "(0x[0-9a-f:x]+)" to R\.string\.(\w+),$'
    labels = {**dict(re.findall(rows, settings, re.M)), **dict(re.findall(rows, act, re.M))}
    assert set(labels) == set(aps.WISH_SETTINGS)
    for name in (*words.values(), *labels.values()):
        assert text[name] and "%" not in text[name]
    assert "refusal.visibility = if (r == null) View.GONE else View.VISIBLE" in act
    line = [v for v in ET.parse(str(RES / "layout" / "activity_links.xml")).getroot() if v.get(ANDROID + "id") == "@+id/wish_refused"]
    assert len(line) == 1 and line[0].tag == "TextView" and line[0].get(ANDROID + "visibility") == "gone"
    assert line[0].get(ANDROID + "maxLines") == "1" and line[0].get(ANDROID + "onClick") is None
    shown = re.search(r"const val WISH_SHOWN_MAX_MS = ([0-9_]+)L", code(STATUS_MODEL))
    assert shown and int(shown.group(1)) == ca.REFUSAL_SHOWN_S * 1000        # no longer than the agent lets it stand


def test_the_nulls_text_is_no_value_of_either_form():
    consts = dict(re.findall(r'^    const val ([A-Z_]+) = "([^"]*)"$', code(STATUS_MODEL), re.M))
    none = consts["NONE"]
    assert not aps.SCENARIO_RE.fullmatch(none) and not aps.IMAGE_ID_RE.fullmatch(none) and none != "NO DATA"


def test_the_jvm_test_names_the_allowlist_drop_and_each_age():
    src = STATUS_TEST.read_text(encoding="utf-8")
    for fun in ("dropsEveryKeyOffTheAllowlistUnshown", "refusesAValueOffItsRule", "eachAgeOfTheStatus",
                "aStoredStatusIsJudgedAgainOnLoad", "theImageIdIsShownByItsFirstTwelveHexDigits",
                "theNullsTextIsNoValueOfEitherForm"):
        assert re.search(r"@Test fun %s\(\)" % fun, src), fun


# --- the README ------------------------------------------------------------------------------------------------------

def test_the_readme_rows_and_the_apps_section_state_the_channel_and_its_limits():
    readme = (AAOS / "README.md").read_text(encoding="utf-8")
    names = [m.group(1) for m in re.finditer(r"^\| `([^`]+)` \|", readme, re.M)]
    assert names[names.index("cockpit-app/") + 1] == "app_status.py"
    section = readme.split("## The cockpit app\n", 1)[1].split("## The cockpit agent (Orin)", 1)[0]
    flat = " ".join(section.split())
    for words in ("never a count or a time", "`sdv.cockpit/.StatusReceiver`", "`--esn KEY` for a null",
                  "the report's cockpit keys are never sent", "refuses the whole send, and nothing is sent",
                  "never through a shell on the Orin", "not exported and with no intent filter",
                  "never reads another key", "only when `am` printed the app's taken code",
                  "`sha256:` and its first twelve hex digits, then `...`", "`(none)` for the status file's null",
                  "a status file of any other form than ota_lite's",
                  "a report that is not one JSON object of its size with a `cockpit_link` of `up` or `down`",
                  "`--status` takes the file ota_lite's `write_status` writes, `status.json`",
                  "never ota_lite's release record, `release.json`",
                  "the OTA part goes whole, its three keys each once, or not at all",
                  "only once its preferences file is written (a synchronous write"):
        assert words in flat, words
    assert "a value off ota_lite's or the agent's rule" not in flat     # the report's other keys are not judged
    last = " ".join(section.strip().split("\n\n")[-1].split())
    for words in ("The status channel has reached the app on the emulator only",
                  "a status delivered while the Pi 5 is offline",
                  "The link state shown is the last one that arrived",
                  "`down` cannot arrive and the screen keeps `up`",
                  "leaves out an `up` the agent has not touched for a minute",
                  "which Android user's receiver takes the broadcast", "headless system user",
                  "nor that `sdv-cockpit-push` has sent anything from the Orin to the Pi 5",
                  "that `am` prints the receiver's result code",
                  "A send that timed out exits 1, but only the `docker exec` client is killed",
                  "the adb client it started inside `sdv-aaos-adb` may go on, so the status may still arrive",
                  "such clients add up in a reused server (not checked, as for the sink)"):
        assert words in last, words


def test_the_senders_docstring_states_what_exit_zero_and_the_link_state_mean():
    doc = " ".join((aps.__doc__ or "").split())
    for words in ("0 when adb exited 0 and `am` printed the completion line with TAKEN",
                  "The link state sent is the last one the agent wrote",
                  "`down` cannot arrive", "a report older than REPORT_MAX_AGE_S is one of an agent that has stopped",
                  "a report that is not one JSON object of its size with a `cockpit_link` of `up` or `down`",
                  "The OTA part goes whole, its three keys each once, or not at all",
                  "only after it has written the status to its preferences file",
                  "A send that timed out exits 1, but only the `docker exec` client is killed",
                  "the adb client it started inside `sdv-aaos-adb` may go on, so the status may still arrive",
                  "such clients add up in a reused server (not checked, as for the sink)",
                  "refused before it is opened, so a writer waiting on a FIFO is not let through"):
        assert words in doc, words
