"""The C++ sender sdv-app-status (sdv/cpp/appstatus): the build side and the rules of the binary that the
cases of tests/test_sdv_aaos_app_status.py (run against both senders) cannot reach.

sdv/aaos/app_status.py is the reference and is never deployed; sdv-app-status is its port, linked on sdvcpp
(sdv/cpp/lib) and built in a container of the toolchain build image by sdv/cpp/build_image.py, with appstatus_vectors,
the vector driver the tests drive. What is tested, and how:

- Everywhere: the package directory (targets.json names both targets, targets.cmake defines each by
  sdvcpp_target, CMakeLists.txt holds no line of the package); the sources digest (the common files and every file under
  appstatus/) and build_image.py's discovery of the two targets; images.json's cppbuild.binaries pins of both targets for
  both arches; the sources' open flags and no shell route; the README row.
- In WSL, against the amd64 binaries of this tree's sources (~/.cache/sdvcpp/amd64/<target>/<sources_sha256>/,
  SDVCPP_CACHE moves it): each binary's --sources; NEEDED and the highest GLIBC_ version; the two link maps of each
  target; the cached binary against its pin; the constants against the Python's; the completion line read as the Python
  reads it; and both CLIs run with one fake adb, held to the same exit status, stderr and argv: adb from a directory
  whose name a shell would split, adb missing, adb named by a relative path or a name on PATH, adb left to its default,
  --report left to its default (no link; a report.json in the working directory not read), adb named --es (its words
  counted among the keys), an empty PATH entry, a directory named adb first on PATH, the status path read as pathlib
  reads it, an image_id whose seventh character is no colon, a 48-character scenario, a key given twice (through the
  vector driver), a file the user may not read, a file with a byte outside ASCII, both files refused, a bad serial with
  nothing to send, the completion line on adb's stderr alone, a completion code past Python's int() digit limit, a
  completion code of -2, a value of the device words' characters but off its key's rule (a scenario with `_` or a
  leading `.`, a result that is a link's word and the reverse), two values off their rules, an option joined to an
  empty value, and the command line as argparse's two passes read it (the usage errors' text after ': error: ', an
  argument's undecodable byte and an ignored explicit argument's repr included; help taken where argparse takes it;
  negative numbers as values; the usage line names each program). The C++ alone: adb run with the runner's fixed environment, a send past the adb
  timeout ending the adb process group, a FIFO that stat() reports as a regular file (an LD_PRELOAD shim built with the
  host's C compiler) refused by the descriptor's check, and --status left to its default: the one path stat-ed is the
  Python parser's default (a second shim logs each stat() and reports that path missing). Where the C++ is stricter than
  the Python (its JSON reader), the difference is held as it stands.

WHEN IT RUNS. A test that needs the binaries or a POSIX host skips with the reason; with SDVCPP_REQUIRED=1 every such
skip is a failure. A tree whose sources digest names no cache entry skips, so a stale binary is never tested as the
current code. Hosted CI builds no C++ and skips those tests.

Every value here is a design value, a documentation value or a made-up status; nothing is a result. The timeout case
waits for the sender's own design bound; no duration is measured or kept.

What this does NOT show: anything on the AVD, the Orin or the Pi 5; the arm64 binary run (its pin is read, never run
here); that the C++ sender equals the Python on inputs beyond these cases and those of
test_sdv_aaos_app_status.py; a real path swap between the C++ sender's stat and its open (the shim stands in for one);
the no-address rule on a mistyped command line (both senders echo the words argparse did not take, a network
serial among them, as the reference does); --help's text and the usage line past `usage: PROG [-h] --serial SERIAL` as argparse's bytes
(a held difference: argparse wraps both at the terminal's width, the C++ prints its own); any timing.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
APPSTATUS = CPP / "appstatus"
AAOS = REPO / "sdv" / "aaos"
SENDER = AAOS / "app_status.py"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
TARGETS = ("sdv-app-status", "appstatus_vectors")
SERIAL = "emulator-5554"
IMAGE = "sha256:" + "ab" * 32
DONE = "Broadcasting: Intent { cmp=sdv.cockpit/.StatusReceiver (has extras) }\nBroadcast completed: result=1\n"
FIXED_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
BIN_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C"}
FAKE_ADB = """#!{py} -I
import json, os, subprocess, sys, time
d = {d!r}
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
with open("/proc/self/environ", "rb") as f:
    env = dict(e.decode().split("=", 1) for e in f.read().split(b"\\0") if e)
with open(os.path.join(d, "env.json"), "w") as f:
    json.dump(env, f)
if {sleep}:
    child = subprocess.Popen(["/bin/sleep", "60"])
    with open(os.path.join(d, "pids"), "w") as f:
        f.write("%d %d\\n" % (os.getpid(), child.pid))
    time.sleep(40)
sys.stdout.write({out!r})
sys.stdout.flush()
sys.stderr.write({err!r})
sys.stderr.flush()
sys.exit({rc})
"""


def skip_or_fail(why):
    """Every skip in this module goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def appstatus_sources_sha256():
    """sha256sum's lines over CMakeLists.txt, the protos and every file under lib/ and appstatus/, in path order."""
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "appstatus") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def images():
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def bi():
    p = CPP / "build_image.py"
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_cppa", str(p))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


@pytest.fixture(scope="module")
def cpp():
    """{name: path} of both targets, their -test variants and link maps, amd64, of this tree's sources."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    out = {}
    for t in TARGETS:
        d = CACHE_ROOT / "amd64" / t / appstatus_sources_sha256()
        for name in (t, t + "-test", t + ".map", t + "-test.map"):
            if not (d / name).is_file():
                skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`"
                             % (name, d))
            out[name] = d / name
    return out


def fake_adb(d, rc=0, out=DONE, sleep=False, name="adb", err=""):
    d.mkdir(parents=True, exist_ok=True)
    adb = d / name
    adb.write_text(FAKE_ADB.format(py=sys.executable, d=str(d), out=out, rc=rc, sleep=sleep, err=err), encoding="utf-8")
    adb.chmod(0o755)
    return adb


def calls(d):
    log = d / "calls.jsonl"
    return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def status_file(tmp, doc=None, raw=None):
    p = tmp / "status.json"
    p.write_bytes(raw if raw is not None else json.dumps(doc or {"image_id": IMAGE, "scenario": "s1-demo",
                                                                  "result": "applied"}).encode("ascii"))
    return p


def both(cpp, d, args, py_env=None, cc_env=None):
    """Both CLIs on args from directory d, one fake adb's log between them: ((rc, stderr, stdout, calls) of the Python,
    the same of the C++)."""
    res = []
    for cmd, env in (([sys.executable, "-B", str(SENDER)], py_env or dict(os.environ, PYTHONDONTWRITEBYTECODE="1")),
                     ([str(cpp["sdv-app-status"])], cc_env or BIN_ENV)):
        for log in d.rglob("calls.jsonl"):
            log.unlink()
        p = subprocess.run(cmd + args, capture_output=True, timeout=60, env=env, cwd=str(d))
        res.append((p.returncode, p.stderr, p.stdout, [c for log in sorted(d.rglob("calls.jsonl")) for c in calls(log.parent)]))
    return res[0], res[1]


# ============================================================ everywhere

def test_the_package_directory_declares_both_targets_and_touches_no_shared_file_of_sdv_cpp():
    """sdv/cpp/README.md's "Package targets": targets.json names the two targets, targets.cmake calls sdvcpp_target once
    for each and does nothing else, and CMakeLists.txt holds no line of this package."""
    assert json.loads((APPSTATUS / "targets.json").read_text(encoding="utf-8")) == {"targets": list(TARGETS)}
    lines = [ln for ln in (APPSTATUS / "targets.cmake").read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.startswith("#")]
    assert lines == ["sdvcpp_target(sdv-app-status SOURCES sdv_app_status.cpp appstatus_core.cpp)",
                     "sdvcpp_target(appstatus_vectors SOURCES appstatus_vectors.cpp appstatus_core.cpp)"], lines
    common = (CPP / "CMakeLists.txt").read_text(encoding="utf-8")
    for word in ("appstatus", "sdv-app-status"):
        assert word not in common, word


def test_the_sources_digest_covers_the_common_files_and_every_file_under_appstatus(bi):
    names = sorted(p.name for p in APPSTATUS.iterdir())
    assert names == ["appstatus_core.cpp", "appstatus_core.hpp", "appstatus_vectors.cpp", "sdv_app_status.cpp",
                     "targets.cmake", "targets.json"], names
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "appstatus") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted(p.relative_to(REPO).as_posix() for p in files)
    assert {"sdv/cpp/appstatus/%s" % n for n in names} <= set(rels) and "sdv/cpp/lib/vhal.cpp" in rels
    assert not [r for r in rels if r.startswith("sdv/cpp/src/") or r.endswith(("build_image.py", "Dockerfile.build"))]
    assert re.fullmatch(r"[0-9a-f]{64}", appstatus_sources_sha256())
    assert appstatus_sources_sha256() not in (bi.sources_sha256("sdvcpp_selftest"), bi.sources_sha256("sdvcpp_vectors"))


def test_build_image_knows_both_targets_and_digests_them_as_these_tests_do(bi):
    """build_image.py finds both targets in appstatus/ (the package targets) and builds, checks and caches them
    from the files there."""
    found = bi.discover_targets()
    assert {t: found.get(t) for t in TARGETS} == {t: "appstatus" for t in TARGETS}, found
    for t in TARGETS:
        files = bi.project_sources(t)
        assert "sdv/cpp/appstatus/appstatus_core.cpp" in files and "sdv/cpp/appstatus/targets.cmake" in files
        assert "sdv/cpp/CMakeLists.txt" in files and not any(r.startswith("sdv/cpp/src/") for r in files), t
        assert bi.sources_sha256(t) == appstatus_sources_sha256(), t


def test_the_cppbuild_binaries_pin_both_targets_of_this_trees_sources_for_both_arches():
    pins = images()["cppbuild"]["binaries"]
    for arch in ("amd64", "arm64"):
        for t in TARGETS:
            assert sorted(pins[arch][t]) == ["sha256", "sources_sha256"], (arch, t)
            assert pins[arch][t]["sources_sha256"] == appstatus_sources_sha256(), (arch, t, "the pin is not this tree's")
            assert re.fullmatch(r"[0-9a-f]{64}", pins[arch][t]["sha256"]), (arch, t)
    assert pins["amd64"]["sdv-app-status"]["sha256"] != pins["arm64"]["sdv-app-status"]["sha256"]


def test_the_sender_opens_a_file_without_blocking_following_no_terminal_and_stats_it_first():
    src = (APPSTATUS / "appstatus_core.cpp").read_text(encoding="utf-8")
    assert "::open(path.c_str(), O_RDONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC)" in src
    assert src.index("if (::stat(path.c_str(), &st) != 0)") < src.index("if (!S_ISREG(st.st_mode))") < \
        src.index("::open(path.c_str(),")


def test_the_sources_name_no_shell_route_and_run_adb_through_sdvcpps_runner():
    for p in APPSTATUS.iterdir():
        src = p.read_text(encoding="utf-8")
        for word in ("system(", "popen", "/bin/sh", "execl", "execv", "fork(", '"sh"', "bash"):
            assert word not in src, (p.name, word)
    core = (APPSTATUS / "appstatus_core.cpp").read_text(encoding="utf-8")
    assert core.count("run::run(o)") == 1 and "o.timeout_s = timeout_s;" in core and "o.merge_stderr = true;" in core
    assert "const AdbResult res = runner(argv, ADB_TIMEOUT_S);" in core


def test_the_sources_are_lf_only_ascii_and_hold_no_address():
    for p in list(APPSTATUS.iterdir()) + [Path(__file__)]:
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p
        assert not re.search(rb"(?<![0-9.])(?:10|172|192)\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", raw.replace(b"192.0.2.", b"")), p


def test_the_readme_row_names_the_reference_and_the_binary_deployed():
    readme = (AAOS / "README.md").read_text(encoding="utf-8")
    row = [ln for ln in readme.splitlines() if ln.startswith("| `app_status.py` |")]
    assert len(row) == 1
    for words in ("the reference, never deployed", "`sdv-app-status`", "sdv/cpp/appstatus/", "byte for byte",
                  "held difference", "`--help`", "`usage: sdv-app-status [-h] --serial SERIAL`",
                  "nested deeper than 64", "It also takes `--sources`", "appstatus_core.hpp lists every other difference"):
        assert words in row[0], words


# ============================================================ the binaries (WSL)

def test_each_binary_prints_this_trees_sources_digest(cpp):
    for t in TARGETS:
        for v in (t, t + "-test"):
            p = subprocess.run([str(cpp[v]), "--sources"], capture_output=True, text=True, timeout=30, env=BIN_ENV)
            assert (p.returncode, p.stdout, p.stderr) == (0, appstatus_sources_sha256() + "\n", ""), v


def test_each_binary_needs_glibc_only_at_most_2_39(cpp, bi):
    if shutil.which("readelf") is None:
        skip_or_fail("no readelf on PATH")
    for t in TARGETS:
        for v in (t, t + "-test"):
            text = subprocess.run(["readelf", "-d", "-V", "--wide", str(cpp[v])], capture_output=True, text=True,
                                  timeout=60).stdout
            got = bi.check_elf(text, "amd64")
            assert "libc.so.6" in got["needed"], v
            assert tuple(int(x) for x in got["glibc_max"].split(".")[:2]) <= (2, 39), v


def test_the_link_maps_differ_only_in_the_clock_object_and_pull_in_no_grpc(cpp, bi):
    for t in TARGETS:
        dm = cpp[t + ".map"].read_text(encoding="utf-8", errors="replace")
        bi.check_link_maps(dm, cpp[t + "-test.map"].read_text(encoding="utf-8", errors="replace"))
        assert "appstatus_core.cpp.o" in dm
        pulled = [ln for ln in dm.splitlines() if re.match(r"^\S*lib(grpc|protobuf|ssl|crypto)\S*\.a\(", ln)]
        assert pulled == [], pulled[:5]


def test_the_cached_amd64_binary_is_the_pinned_one(cpp):
    pins = images()["cppbuild"]["binaries"]["amd64"]
    for t in TARGETS:
        assert hashlib.sha256(cpp[t].read_bytes()).hexdigest() == pins[t]["sha256"], t


def _aps():
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(AAOS))
    try:
        import app_status as aps
    finally:
        sys.path.remove(str(AAOS))
        sys.dont_write_bytecode = saved
    return aps


def test_the_constants_are_the_pythons(cpp):
    """Every constant of app_status.py the core holds, the adb timeout among them (the cases run
    against both senders see the C++'s only through this driver)."""
    aps = _aps()
    p = subprocess.run([str(cpp["appstatus_vectors"])], input=b'{"op":"constants"}\n', capture_output=True, timeout=30,
                       env=BIN_ENV)
    got = json.loads(p.stdout)
    want = {k: getattr(aps, k) for k in ("PACKAGE", "COMPONENT", "ACTION", "LINK_KEY", "STATUS_PATH", "STATUS_MAX_BYTES",
                                         "REPORT_MAX_BYTES", "REPORT_MAX_AGE_S", "APP_STATE_MAX_BYTES",
                                         "APP_STATE_MAX_AGE_S", "WISH_FILE", "WISH_MAX_BYTES", "WISH_MAX_AGE_S", "WISH_AHEAD_S",
                                         "APP_NOT_KNOWN", "ADB_TIMEOUT_S", "TAKEN", "REFUSED")}
    want.update({k: list(getattr(aps, k)) for k in ("OTA_KEYS", "APP_KEYS", "KEYS", "RESULTS", "LINKS", "APP_STATES",
                                                      "WISH_KEYS", "WISH_SETTINGS", "WISH_REASONS")})
    want.update({k: getattr(aps, k).pattern for k in ("IMAGE_ID_RE", "SCENARIO_RE", "APP_NAME_RE", "WORD_RE", "DONE_RE")})
    assert got == want
    assert isinstance(got["ADB_TIMEOUT_S"], float) and isinstance(got["TAKEN"], int)


APP_WORDS = ["--es", "app_name", "sdv-scenario-app", "--es", "app_state"]


def _app_state(cpp, tmp, raw, age_s=0.0):
    """sdv-app-status on an app-state file alone, `raw` with a time `age_s` ago: (exit, stderr, the broadcast's extras)."""
    p = tmp / "app-state.json"
    if raw is not None:
        p.write_bytes(raw)
        t = time.time() - age_s
        os.utime(p, (t, t))
    adb = fake_adb(tmp / "bin")
    r = subprocess.run([str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb), "--status", str(tmp / "none.json"),
                        "--app-state", str(p)], capture_output=True, env=BIN_ENV, timeout=30)
    sent = [c[c.index("--include-stopped-packages") + 1:] for c in calls(tmp / "bin")]
    return r.returncode, r.stderr.decode(), sent


@pytest.mark.parametrize("state, age_s, known", [("running", 0, True), ("running", 55, True), ("running", 61, False), ("missing", 0, True),
                                                 ("missing", 86400, True), ("missing-until-parked", 55, True), ("missing-until-parked", 61, False)])
def test_the_app_state_is_sent_and_one_that_nobody_looked_at_for_60_s_as_not_known(cpp, tmp_path, state, age_s, known):
    raw = json.dumps({"name": "sdv-scenario-app", "state": state}).encode()
    rc, err, got = _app_state(cpp, tmp_path, raw, age_s)
    assert (rc, got) == (0, [APP_WORDS + [state if known else "not-known"]]), err


def test_without_an_app_state_file_the_app_is_not_known_and_has_no_name(cpp, tmp_path):
    rc, err, got = _app_state(cpp, tmp_path, None)
    assert (rc, got) == (0, [["--esn", "app_name", "--es", "app_state", "not-known"]]), err


@pytest.mark.parametrize("raw, why", [
    (b'{"name":"a","state":"stopped"}', "state is off its rule"), (b'{"name":"a","state":null}', "state is off its rule"),
    (b'{"name":"a","state":"not-known"}', "state is off its rule"), (b'{"name":null,"state":"missing"}', "name is off its rule"),
    (b'{"name":"A","state":"missing"}', "name is off its rule"), (b'{"name":"a b","state":"missing"}', "name is off its rule"),
    (b'{"name":"-a","state":"missing"}', "name is off its rule"), (b'{"name":"a-","state":"missing"}', "name is off its rule"),
    (b'{"name":"a--b","state":"missing"}', "name is off its rule"), (b'{"name":"a-1","state":"missing"}', "name is off its rule"),
    (b'{"name":"' + b"a" * 33 + b'","state":"missing"}', "name is off its rule"), (b'{"name":"","state":"missing"}', "name is off its rule"),
    (b'{"name":"a"}', "exactly name, state"), (b'{"name":"a","state":"missing","x":1}', "exactly name, state"),
    (b'{"name":"a","state":"missing"}' + b" " * 99, "app-state")])
def test_an_app_state_file_off_its_form_is_refused_and_nothing_is_sent(cpp, tmp_path, raw, why):
    rc, err, sent = _app_state(cpp, tmp_path, raw)
    assert rc == 2 and sent == [] and why in err, (rc, err, sent)


@pytest.mark.parametrize("name", ["a", "a" * 32, "sdv-scenario-app", "overspeed-warning", "a1-b2"])
def test_every_name_the_manifest_may_give_an_app_is_taken(cpp, tmp_path, name):
    assert _app_state(cpp, tmp_path, json.dumps({"name": name, "state": "missing"}).encode())[0] == 0


def test_the_app_state_goes_after_the_status_and_the_link_in_one_broadcast(cpp, tmp_path):
    status_file(tmp_path)
    (tmp_path / "report.json").write_bytes(b'{"cockpit_link":"up"}')
    (tmp_path / "app-state.json").write_bytes(b'{"name":"sdv-scenario-app","state":"missing"}')
    adb = fake_adb(tmp_path / "bin")
    r = subprocess.run([str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb), "--status", str(tmp_path / "status.json"),
                        "--report", str(tmp_path / "report.json"), "--app-state", str(tmp_path / "app-state.json")],
                       capture_output=True, env=BIN_ENV, timeout=30)
    assert r.returncode == 0, r.stderr
    (one,) = calls(tmp_path / "bin")
    assert one[one.index("--es", one.index("applied")):] == ["--es", "cockpit_link", "up"] + APP_WORDS + ["missing"]


@pytest.mark.parametrize("raw", [b'{"cockpit_link":"up","x":"\xc3\xa9"}', b'{"cockpit_link":"up"}\xff',
                                 b'\xef\xbb\xbf{"cockpit_link":"up"}', b'{"cockpit_link":"up","x":"\x80"}'])
def test_a_file_with_a_byte_outside_ascii_is_refused_as_the_python_refuses_it(cpp, tmp_path, raw):
    (tmp_path / "report.json").write_bytes(raw)
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "none.json"), "--report", str(tmp_path / "report.json")])
    assert cc == py and cc[0] == 2 and b"not one JSON object in ASCII" in cc[1], (cc, py)


def _python_codes(out):
    aps = _aps()
    text = out.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")      # subprocess's text=True
    codes = [int(m.group(1)) for m in (aps.DONE_RE.match(line) for line in text.splitlines()) if m]
    return str(codes[0]) if codes else None


@pytest.mark.parametrize("out", [
    b"", b"Broadcast completed: result=1\n", b"Broadcast completed: result=1, data=\"x\"\n",
    b"Broadcast completed: result=007\n", b"Broadcast completed: result=-0\n", b"Broadcast completed: result=-12\n",
    b"Broadcast completed: result=123456789012345678901234567890\n", b"Broadcast completed: result=\n",
    b"Broadcast completed: result=-\n", b"x Broadcast completed: result=1\n", b"broadcast completed: result=1\n",
    b"a\r\nBroadcast completed: result=2\r\n", b"a\rBroadcast completed: result=2", b"a\x85Broadcast completed: result=2",
    b"a\xe2\x80\xa8Broadcast completed: result=2", b"\xffBroadcast completed: result=1\n", b"a\x0cBroadcast completed: result=3",
    b"Broadcast completed: result=\xd9\xa1\n", b"Broadcast completed: result=1\nBroadcast completed: result=2\n",
    b"\x1eBroadcast completed: result=9",
    b"Broadcast completed: result=\nBroadcast completed: result=1\n",     # a line with no digits is passed over
    b"Broadcast completed: result=+1\n",                                   # DONE_RE takes '-' only: no code
])
def test_the_completion_line_is_read_as_the_python_reads_it(cpp, out):
    p = subprocess.run([str(cpp["appstatus_vectors"])], input=(json.dumps({"op": "completion-code", "out_hex": out.hex()})
                                                               + "\n").encode(), capture_output=True, timeout=30, env=BIN_ENV)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["code"] == _python_codes(out), out


def test_adb_runs_with_no_shell_from_a_directory_whose_name_a_shell_would_split(cpp, tmp_path):
    d = tmp_path / "bin dir;$HOME`x`"
    adb = fake_adb(d)
    status_file(tmp_path)
    py, cc = both(cpp, d, ["--serial", SERIAL, "--adb", str(adb), "--status", str(tmp_path / "status.json")])
    assert cc == py and cc[0] == 0, (cc, py)
    assert cc[3] == [["-s", SERIAL, "shell", "am", "broadcast", "-a", "sdv.cockpit.action.STATUS", "-n",
                      "sdv.cockpit/.StatusReceiver", "--include-stopped-packages", "--es", "image_id", IMAGE, "--es",
                      "scenario", "s1-demo", "--es", "result", "applied"]]


def test_adb_runs_with_the_runners_fixed_environment(cpp, tmp_path):
    d = tmp_path / "adb"
    adb = fake_adb(d)
    status_file(tmp_path)
    env = dict(BIN_ENV, HOME="/nonexistent.invalid", DOCKER_HOST="unix:///nonexistent.invalid", SDV_X="1")
    p = subprocess.run([str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb), "--status",
                        str(tmp_path / "status.json")], capture_output=True, timeout=60, env=env, cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr
    assert json.loads((d / "env.json").read_text(encoding="utf-8")) == FIXED_ENV


def test_a_sender_started_with_sigchld_ignored_still_sends(cpp, tmp_path):
    """exec hands an ignored SIGCHLD on; the runner would refuse it, so the program takes the default back at its start."""
    adb = fake_adb(tmp_path / "adb")
    status_file(tmp_path)
    p = subprocess.run(["env", "--ignore-signal=CHLD", str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb), "--status",
                        str(tmp_path / "status.json")], capture_output=True, timeout=60, env=BIN_ENV, cwd=str(tmp_path))
    assert p.returncode == 0 and len(calls(tmp_path / "adb")) == 1, p.stderr


def test_a_send_past_the_adb_timeout_exits_one_and_ends_adbs_process_group(cpp, tmp_path):
    """The fake adb answers taken only after waiting past the sender's bound; the sender must not wait for it."""
    d = tmp_path / "adb"
    adb = fake_adb(d, sleep=True)
    status_file(tmp_path)
    p = subprocess.run([str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb), "--status",
                        str(tmp_path / "status.json")], capture_output=True, timeout=120, env=BIN_ENV, cwd=str(tmp_path))
    assert (p.returncode, p.stdout) == (1, b""), p
    assert p.stderr == b"app_status: adb failed or printed no completion line (exit -1); keys image_id, scenario, result\n"
    pids = [int(x) for x in (d / "pids").read_text(encoding="utf-8").split()]
    for _ in range(100):
        alive = []
        for pid in pids:
            try:
                os.kill(pid, 0)
                stat = Path("/proc/%d/stat" % pid).read_text(encoding="utf-8")
                if stat.rsplit(")", 1)[1].split()[0] != "Z":
                    alive.append(pid)
            except (ProcessLookupError, FileNotFoundError):
                pass
        if not alive:
            break
        time.sleep(0.1)
    else:
        for pid in alive:
            os.kill(pid, signal.SIGKILL)
        pytest.fail("adb's process group outlived the timeout: %s" % alive)


def test_adb_ended_by_a_signal_is_reported_with_the_signals_number(cpp, tmp_path):
    """The number in `(exit -N)` is the signal's: an adb that ends itself with SIGTERM."""
    status_file(tmp_path)
    adb = tmp_path / "bin" / "adb"
    adb.parent.mkdir()
    adb.write_text("#!/bin/sh\nkill -TERM $$\n", encoding="ascii")
    adb.chmod(0o755)
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(adb), "--status", str(tmp_path / "status.json")])
    assert cc == py and cc[0] == 1 and b"(exit -15)" in cc[1], (cc, py)


def test_a_missing_adb_exits_one_as_the_python_does(cpp, tmp_path):
    status_file(tmp_path)
    for adb in (str(tmp_path / "no-such-adb"), "no-such-adb-on-path", "./no-such-adb"):
        py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", adb, "--status", str(tmp_path / "status.json")],
                      py_env=dict(BIN_ENV, PYTHONDONTWRITEBYTECODE="1"))
        assert cc == py and cc[0] == 1 and b"(exit -1)" in cc[1], (adb, cc, py)


def test_the_broadcast_follows_the_keys_order_not_the_status_files(cpp, tmp_path):
    """A status file written with its keys out of order is sent in the allowlist's order, as the Python sends it."""
    fake_adb(tmp_path / "bin")
    status_file(tmp_path, raw=b'{"result":"rolled-back","scenario":"z9","image_id":null}')
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json"])
    head = ["-s", SERIAL, "shell", "am", "broadcast", "-a", "sdv.cockpit.action.STATUS", "-n",
            "sdv.cockpit/.StatusReceiver", "--include-stopped-packages"]
    assert cc == py and cc[0] == 0, (cc, py)
    assert cc[3] == [head + ["--esn", "image_id", "--es", "scenario", "z9", "--es", "result", "rolled-back"]], cc


@pytest.mark.parametrize("sep", ["-", "."])
def test_an_image_id_whose_seventh_character_is_no_colon_is_refused_as_the_python_refuses_it(cpp, tmp_path, sep):
    """IMAGE_ID_RE's prefix is the seven characters `sha256:`: `sha256`, another character and 64
    hex refuse the whole send."""
    status_file(tmp_path, {"image_id": "sha256" + sep + "ab" * 32, "scenario": "s1-demo", "result": "applied"})
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json"])
    assert cc == py and cc[0] == 2 and b"image_id is off its rule" in cc[1] and cc[3] == [], (cc, py)


def test_a_scenario_of_48_characters_is_sent_as_the_python_sends_it(cpp, tmp_path):
    """SCENARIO_RE takes 48 characters (49 is a refused case of the Python sender's tests)."""
    status_file(tmp_path, {"image_id": None, "scenario": "a" * 48, "result": "refused"})
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json"])
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1 and "a" * 48 in cc[3][0], (cc, py)


def test_a_key_given_twice_is_refused_as_such_before_its_second_value_is_judged(cpp):
    """The duplicate check comes before the value rule, as the Python's; a function's case, as the
    CLI's pairs never repeat a key."""
    aps = _aps()
    pairs = [("result", "applied"), ("result", "bogus")]
    with pytest.raises(aps.Refused) as exc:
        aps.broadcast_argv("adb", SERIAL, pairs)
    case = {"op": "broadcast-argv", "adb": "adb", "serial": SERIAL, "pairs": [list(kv) for kv in pairs]}
    p = subprocess.run([str(cpp["appstatus_vectors"])], input=(json.dumps(case) + "\n").encode(), capture_output=True,
                       timeout=30, env=BIN_ENV)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == {"refused": str(exc.value)} and str(exc.value) == "a key given twice", p.stdout


def test_adb_with_no_path_in_the_environment_or_a_non_executable_file_first_on_it_runs_as_the_python_runs_it(cpp, tmp_path):
    """A bare adb name with PATH unset is looked up in the default path (here nothing is found); a file of that name
    without the execute bit earlier on PATH is passed over for the executable one after it."""
    status_file(tmp_path)
    fake_adb(tmp_path / "ok")
    fake_adb(tmp_path / "plain").chmod(0o644)
    env = {"LANG": "C"}
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", "adb", "--status", "status.json"],
                  py_env=dict(env, PYTHONDONTWRITEBYTECODE="1"), cc_env=env)
    assert cc == py and cc[0] == 1 and b"(exit -1)" in cc[1], (cc, py)
    env = dict(BIN_ENV, PATH=str(tmp_path / "plain") + ":" + str(tmp_path / "ok") + ":/usr/bin:/bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", "adb", "--status", "status.json"],
                  py_env=dict(env, PYTHONDONTWRITEBYTECODE="1"), cc_env=env)
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (cc, py)


def test_adb_named_by_a_relative_path_or_a_name_on_path_runs_as_the_python_runs_it(cpp, tmp_path):
    fake_adb(tmp_path / "bin")
    status_file(tmp_path)
    env = dict(BIN_ENV, PATH=str(tmp_path / "bin") + ":/usr/bin:/bin")
    for adb in ("./bin/adb", "bin/adb", "adb"):
        py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", adb, "--status", "status.json"],
                      py_env=dict(env, PYTHONDONTWRITEBYTECODE="1"), cc_env=env)
        assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (adb, cc, py)


def test_adb_left_to_its_default_is_the_name_adb_on_path_as_the_python_runs_it(cpp, tmp_path):
    """No --adb: both take the option's default, the name adb, looked up on PATH (not a file of the working directory)."""
    fake_adb(tmp_path / "bin")
    status_file(tmp_path)
    env = dict(BIN_ENV, PATH=str(tmp_path / "bin") + ":/usr/bin:/bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--status", "status.json"],
                  py_env=dict(env, PYTHONDONTWRITEBYTECODE="1"), cc_env=env)
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (cc, py)
    assert (tmp_path / "bin" / "calls.jsonl").is_file(), cc


def test_no_report_sends_no_link_even_with_a_report_file_in_the_working_directory_as_the_python_does(cpp, tmp_path):
    """No --report: both take its default, none, so no link is read or sent; a report.json in the working directory
    that holds a link is not read."""
    status_file(tmp_path)
    (tmp_path / "report.json").write_bytes(b'{"cockpit_link":"up"}')
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json"])
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (cc, py)
    assert "cockpit_link" not in cc[3][0] and b"cockpit_link" not in cc[1], cc


STATLOG_SHIM = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
/* stat() appends each path it is given to the file $STATLOG, one per line, and reports the path $STATGONE as missing
   (so the case does not depend on whether the host has that file); every other path is stat-ed as it stands. */
int stat(const char* path, struct stat* st) {
    const char* log = getenv("STATLOG");
    const char* gone = getenv("STATGONE");
    if (log != NULL) {
        int fd = open(log, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0600);
        if (fd >= 0) {
            if (write(fd, path, strlen(path)) < 0 || write(fd, "\n", 1) < 0) { /* the case then sees a short log */ }
            close(fd);
        }
    }
    if (gone != NULL && strcmp(path, gone) == 0) { errno = ENOENT; return -1; }
    return fstatat(AT_FDCWD, path, st, 0);
}
"""


def test_no_status_reads_the_pythons_default_status_path_and_no_report(cpp, tmp_path):
    """No --status and no --report: the one path the C++ stats is app_status.STATUS_PATH, the Python parser's default
    (an LD_PRELOAD shim logs every stat() and reports that path missing, so the host's own file is never read), and with
    nothing to send the whole send is refused. The C++ alone: the Python's default is read from
    its parser."""
    aps = _aps()
    assert aps.parser().get_default("status") == aps.STATUS_PATH and aps.parser().get_default("report") is None
    cc_tool = shutil.which("cc") or shutil.which("gcc")
    if cc_tool is None:
        skip_or_fail("no C compiler for the stat shim")
    (tmp_path / "shim.c").write_text(STATLOG_SHIM, encoding="ascii")
    shim = tmp_path / "shim.so"
    subprocess.run([cc_tool, "-shared", "-fPIC", "-O2", "-o", str(shim), str(tmp_path / "shim.c")], check=True,
                   capture_output=True, timeout=120)
    (tmp_path / "report.json").write_bytes(b'{"cockpit_link":"up"}')
    adb = fake_adb(tmp_path / "bin")
    log = tmp_path / "stat.log"
    p = subprocess.run([str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb)], capture_output=True,
                       timeout=30, env=dict(BIN_ENV, LD_PRELOAD=str(shim), STATLOG=str(log), STATGONE=aps.STATUS_PATH),
                       cwd=str(tmp_path))
    assert (p.returncode, p.stdout, p.stderr) == (2, b"", b"app_status: refused, nothing sent: nothing to send\n"), p
    assert log.read_text(encoding="ascii").splitlines() == [aps.STATUS_PATH]
    assert calls(tmp_path / "bin") == []


def test_an_adb_named_like_an_extra_option_is_counted_among_the_keys_as_the_python_counts_it(cpp, tmp_path):
    """--adb=--es: the keys line counts every word after an --es or --esn of the whole argv, adb's words included."""
    status_file(tmp_path)
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb=--es", "--status", "status.json"],
                  py_env=dict(BIN_ENV, PYTHONDONTWRITEBYTECODE="1"))
    assert cc == py and cc[0] == 1 and b"(exit -1); keys -s, image_id, scenario, result\n" in cc[1], (cc, py)


def test_an_empty_path_entry_is_the_working_directory_as_the_python_reads_it(cpp, tmp_path):
    fake_adb(tmp_path)
    status_file(tmp_path)
    env = dict(BIN_ENV, PATH=":/usr/bin:/bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--status", "status.json"],
                  py_env=dict(env, PYTHONDONTWRITEBYTECODE="1"), cc_env=env)
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (cc, py)
    assert (tmp_path / "calls.jsonl").is_file(), cc


def test_a_directory_named_adb_first_on_path_is_passed_over_as_the_python_passes_it(cpp, tmp_path):
    (tmp_path / "first" / "adb").mkdir(parents=True)
    fake_adb(tmp_path / "second")
    status_file(tmp_path)
    env = dict(BIN_ENV, PATH=str(tmp_path / "first") + ":" + str(tmp_path / "second") + ":/usr/bin:/bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--status", "status.json"],
                  py_env=dict(env, PYTHONDONTWRITEBYTECODE="1"), cc_env=env)
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (cc, py)
    assert (tmp_path / "second" / "calls.jsonl").is_file(), cc


@pytest.mark.parametrize("given", ["", ".", "d//status.json", "d/./status.json", "d/status.json/", "./d/status.json",
                                   "d/status.json/.", "d/missing.json", "d/status.json/x", "//" ])
def test_the_status_path_is_read_as_pathlib_reads_it(cpp, tmp_path, given):
    (tmp_path / "d").mkdir()
    status_file(tmp_path / "d")
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", given])
    assert cc == py, (given, cc, py)


def test_a_file_the_user_may_not_read_is_refused_as_the_python_refuses_it(cpp, tmp_path):
    if os.geteuid() == 0:
        skip_or_fail("root reads every file: the case needs an ordinary user")
    p = status_file(tmp_path)
    p.chmod(0)
    fake_adb(tmp_path / "bin")
    try:
        py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", str(p)])
    finally:
        p.chmod(0o644)
    assert cc == py and cc[0] == 2 and b"cannot be read (Permission denied)" in cc[1], (cc, py)


@pytest.mark.parametrize("args", [[], ["--serial"], ["--serial", SERIAL, "extra"], ["--serial", "-x"],
                                  ["--s", SERIAL], ["--serial", SERIAL, "--bogus", "1"], ["--serial", SERIAL, "--", "x"],
                                  ["--serial", SERIAL, "-x"],
                                  # argparse's first pass classifies every argument before any is taken:
                                  # an ambiguous prefix names the whole argument and the matches in the
                                  # parser's order; a value is an option when the first pass says so
                                  ["--s=x"], ["--=x"], ["--serial", "--s"], ["-h", "--s", "x"],
                                  ["--serial", SERIAL, "--status", "-1."], ["--adb", "--serial=a b"],
                                  ["--serial", SERIAL, "--adb", "-s"],
                                  # an explicit argument help does not take: its repr, quotes and escapes as Python's
                                  ["--serial", SERIAL, "-h=1"], ["--serial", SERIAL, "--help=x"],
                                  ["--serial", SERIAL, "--he="], ["--serial", SERIAL, "-h-"],
                                  ["--serial", SERIAL, "--help=a'b\n\t\\"],
                                  ["--serial", SERIAL, "--help=\"'"], ["--serial", SERIAL, b"--help=\xff\xc3\xa9\x7f"],
                                  # a CR, a soft hyphen and an overlong UTF-8 run in an ignored argument's repr
                                  ["--serial", SERIAL, "--help=a\rb"], ["--serial", SERIAL, "--help=\u00ad"],
                                  ["--serial", SERIAL, b"--bogus=\xe0\x80\x80"],
                                  # a 4-byte run past U+10FFFF
                                  ["--serial", SERIAL, b"--bogus=\xf4\x90\x80\x80"],
                                  # printable or not as Python's repr has it: the first code points of three and four
                                  # bytes, an unassigned one, private use and the last code point
                                  ["--serial", SERIAL, "--bogus=\u0800"], ["--serial", SERIAL, "--bogus=\u0fff"],
                                  ["--serial", SERIAL, "--bogus=\U00010000"], ["--serial", SERIAL, "--bogus=\U00100000"],
                                  ["--serial", SERIAL, "--bogus=\U0010ffff"],
                                  # a C0/C1 lead byte, an encoded surrogate, a C1 control and U+001F in a repr
                                  ["--serial", SERIAL, b"--bogus=\xc1\xbf"], ["--serial", SERIAL, b"--bogus=\xed\xa0\x80"],
                                  ["--serial", SERIAL, "--help=\u0085"], ["--serial", SERIAL, "--help=\x1f"],
                                  # unrecognised words as stderr carries them (an undecodable byte as \udcXX); the
                                  # reference echoes them, a mistyped option's address too (held as it is)
                                  ["--serial", SERIAL, b"\xff-x"], ["--serial", SERIAL, "--serail", "192.0.2.10:5555"],
                                  ["--serial", SERIAL, "---x"], ["--serial", SERIAL, "-", ""],
                                  # the required option is named before an unrecognised word; --sources is the C++'s
                                  # alone when it is the only argument
                                  ["x"], ["--sources", "--serial", SERIAL]])
def test_a_usage_error_exits_two_with_argparses_error_text(cpp, tmp_path, args):
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, args)
    assert (cc[0], cc[2], cc[3]) == (py[0], py[2], py[3]) == (2, b"", []), (cc, py)
    assert cc[1].split(b": error: ", 1)[1] == py[1].split(b": error: ", 1)[1], (cc, py)
    assert cc[1].startswith(b"usage: sdv-app-status [-h] --serial SERIAL"), cc[1]


@pytest.mark.parametrize("args", [["-hx"], ["-help"], ["-h x"], ["--he"], ["-h", "--serial"], ["--serial", SERIAL, "-hh"],
                                  ["--serial", SERIAL, "-hx-", "--bogus"]])
def test_help_is_taken_where_argparse_takes_it_and_exits_zero_sending_nothing(cpp, tmp_path, args):
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, args)
    assert (cc[0], cc[1], cc[3]) == (py[0], py[1], py[3]) == (0, b"", []), (cc, py)
    assert py[2].startswith(b"usage: app_status.py") and cc[2].startswith(b"usage: sdv-app-status"), (cc, py)


@pytest.mark.parametrize("args", [["--serial", SERIAL, "--status", "-1"], ["--serial", SERIAL, "--report", "-.5", "--status", "x"],
                                  ["--status", "x", "--serial", "-1\n"], ["--serial", SERIAL, "--status", "-2.5", "--report", "-7"]])
def test_a_negative_number_is_a_value_as_argparse_reads_it(cpp, tmp_path, args):
    """argparse's negative-number rule: -N and -N.N are values (-N. is an option: a usage case)."""
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, args + ["--adb", str(tmp_path / "bin" / "adb")])
    assert cc == py and cc[0] == 2 and cc[3] == [], (cc, py)


def test_an_argument_with_a_space_is_a_value_not_an_option_as_argparse_reads_it(cpp, tmp_path):
    """`-x y` after --serial is its value (argparse's first pass: an argument with a space is no option); the serial is
    then refused, which is no usage error."""
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", "-x y", "--status", "none.json"])
    assert cc == py and cc[0] == 2 and cc[3] == [], (cc, py)
    assert b"usage:" not in cc[1], cc


@pytest.mark.parametrize("link,sent", [("up", False), ("down", True)])
def test_an_old_reports_up_is_left_out_as_in_the_python(cpp, tmp_path, link, sent):
    """Five times the bound old: the update status goes without an `up`, and with a `down` its agent left at its end."""
    aps = _aps()
    status_file(tmp_path)
    p = tmp_path / "report.json"
    p.write_text(json.dumps({"cockpit_link": link}), encoding="ascii")
    old = p.stat().st_mtime - 5 * aps.REPORT_MAX_AGE_S
    os.utime(p, (old, old))
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json",
                                  "--report", "report.json"])
    assert cc == py and len(cc[3]) == 1 and ("cockpit_link" in str(cc[3])) is sent, (cc, py)


def test_both_files_refused_names_the_status_file_as_the_python_does(cpp, tmp_path):
    """The status file is read before the report: its refusal is the one told."""
    status_file(tmp_path, raw=b"[")
    (tmp_path / "report.json").write_bytes(b"{}")
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "status.json"), "--report", str(tmp_path / "report.json")])
    assert cc == py and cc[0] == 2 and b"the status file is not one JSON object" in cc[1], (cc, py)


def test_a_bad_serial_with_nothing_to_send_names_the_serial_as_the_python_does(cpp, tmp_path):
    """The serial is checked before an empty send is refused."""
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", "a b", "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "none.json")])
    assert cc == py and cc[0] == 2 and b"the serial is of no adb form" in cc[1], (cc, py)


def test_the_completion_line_on_adbs_stderr_alone_is_read_as_the_python_reads_it(cpp, tmp_path):
    """adb's stderr is read with its stdout: the completion line on stderr alone is taken."""
    fake_adb(tmp_path / "bin", out="", err=DONE)
    status_file(tmp_path)
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "status.json")])
    assert cc == py and cc[0] == 0 and len(cc[3]) == 1, (cc, py)


def test_a_completion_code_of_minus_two_is_no_refusal_and_no_taking_as_the_python_says_it(cpp, tmp_path):
    """Only 2 is the app's refusal: -2 is a code no receiver took, in the Python's words."""
    fake_adb(tmp_path / "bin", out="Broadcast completed: result=-2\n")
    status_file(tmp_path)
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "status.json")])
    assert cc == py and cc[0] == 1 and b"no receiver took the status (result code -2)" in cc[1], (cc, py)


@pytest.mark.parametrize("key,value", [("scenario", "s1_demo"), ("scenario", ".s1"), ("result", "up"),
                                       ("cockpit_link", "applied")])
def test_a_value_of_the_device_words_characters_but_off_its_keys_rule_is_refused_as_the_python_refuses_it(cpp, tmp_path, key, value):
    """A value whose every character the device's word check takes, but which its own key's rule does not: a scenario
    with `_` or a leading `.`, a result that is a link's word, a link that is a result's word. The whole send is refused."""
    doc = {"image_id": IMAGE, "scenario": "s1-demo", "result": "applied"}
    report = {"cockpit_link": "up"}
    (report if key == "cockpit_link" else doc)[key] = value
    status_file(tmp_path, doc)
    (tmp_path / "report.json").write_text(json.dumps(report), encoding="ascii")
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json",
                                  "--report", "report.json"])
    assert cc == py and cc[0] == 2 and key.encode("ascii") in cc[1] and cc[3] == [], (cc, py)


def test_two_values_off_their_rules_name_the_first_key_in_the_allowlists_order_as_the_python_does(cpp, tmp_path):
    status_file(tmp_path, raw=b'{"result":"bogus","scenario":"s","image_id":"x"}')
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json"])
    assert cc == py and cc[0] == 2 and b"image_id is off its rule" in cc[1] and cc[3] == [], (cc, py)


@pytest.mark.parametrize("opt", ["--status=", "--report="])
def test_an_option_joined_to_an_empty_value_takes_the_empty_value_as_argparse_takes_it(cpp, tmp_path, opt):
    """`--opt=` is the option with an empty value, not the option waiting for the next argument: the empty path is the
    working directory, no regular file."""
    status_file(tmp_path)
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status", "status.json", opt])
    assert cc == py and cc[0] == 2 and b"file is not a regular file" in cc[1] and cc[3] == [], (cc, py)


@pytest.mark.parametrize("digits", ["1" * 4300, "0" * 4299 + "1", "1" * 4301, "0" * 4300 + "1", "-" + "2" * 4301,
                                    "2\nBroadcast completed: result=" + "1" * 4301],
                         ids=["4300", "4300-zeros", "4301", "4301-zeros", "minus-4301", "4301-after-a-second-code"])
def test_a_completion_code_past_pythons_int_digit_limit_exits_one_as_the_python_does(cpp, tmp_path, digits):
    """Python's int() refuses a string of more than 4300 digits (a ValueError, a traceback, exit 1), on any completion
    line, the first one taken or not, a line after a second code too: the C++ exits 1
    too, saying no completion line was read; at the limit both take the first line's code."""
    fake_adb(tmp_path / "bin", out="Broadcast completed: result=1\nBroadcast completed: result=%s\n" % digits)
    status_file(tmp_path)
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "status.json")])
    assert (cc[0], cc[2], cc[3]) == (py[0], py[2], py[3]), (cc[0], py[0], py[1][-300:])
    if b"Traceback" in py[1]:
        assert cc[0] == 1 and cc[1] == (b"app_status: adb failed or printed no completion line (exit 0); keys image_id, scenario, "
                         b"result\n"), cc[1]
    else:
        assert cc[1] == py[1], (cc[1][-200:], py[1][-200:])


SWAP_SHIM = r"""
#define _GNU_SOURCE
#include <fcntl.h>
#include <string.h>
#include <sys/stat.h>
/* stat() reports a path ending in ".as-regular" as a regular file: what a path swapped after the sender's stat and
   before its open shows. fstat() is left alone. */
int stat(const char* path, struct stat* st) {
    int rc = fstatat(AT_FDCWD, path, st, 0);
    size_t n = strlen(path);
    if (rc == 0 && n > 11 && strcmp(path + n - 11, ".as-regular") == 0) st->st_mode = (st->st_mode & 07777) | S_IFREG;
    return rc;
}
"""


def test_the_descriptor_is_checked_again_after_the_open(cpp, tmp_path):
    """A FIFO that stat() reports as a regular file (an LD_PRELOAD shim: the path swapped between the stat and the open)
    is still refused by the descriptor's own check before anything is read. The C++ alone: the
    Python's check is a case of the Python sender's own tests."""
    cc_tool = shutil.which("cc") or shutil.which("gcc")
    if cc_tool is None:
        skip_or_fail("no C compiler for the stat shim")
    (tmp_path / "shim.c").write_text(SWAP_SHIM, encoding="ascii")
    shim = tmp_path / "shim.so"
    subprocess.run([cc_tool, "-shared", "-fPIC", "-O2", "-o", str(shim), str(tmp_path / "shim.c")], check=True,
                   capture_output=True, timeout=120)
    fifo = tmp_path / "status.as-regular"
    os.mkfifo(str(fifo))
    adb = fake_adb(tmp_path / "bin")
    p = subprocess.run([str(cpp["sdv-app-status"]), "--serial", SERIAL, "--adb", str(adb), "--status", str(fifo)],
                       capture_output=True, timeout=30, env=dict(BIN_ENV, LD_PRELOAD=str(shim)), cwd=str(tmp_path))
    assert (p.returncode, p.stdout, p.stderr) == (2, b"", b"app_status: refused, nothing sent: the status file is not a "
                                                          b"regular file\n"), p
    assert calls(tmp_path / "bin") == []


@pytest.mark.parametrize("args", [["--ser", SERIAL, "--stat", "status.json"], ["--serial=" + SERIAL, "--status=status.json"],
                                  ["--serial", "x", "--serial", SERIAL, "--status", "status.json"]])
def test_an_abbreviated_joined_or_repeated_option_is_taken_as_argparse_takes_it(cpp, tmp_path, args):
    status_file(tmp_path)
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, args + ["--adb", str(tmp_path / "bin" / "adb")])
    assert cc == py and cc[0] == 0, (cc, py)


def test_help_and_sources_print_to_stdout_and_exit_zero(cpp):
    for args in (["-h"], ["--help"], ["--serial", SERIAL, "-h"]):
        p = subprocess.run([str(cpp["sdv-app-status"])] + args, capture_output=True, timeout=30, env=BIN_ENV)
        assert p.returncode == 0 and p.stdout.startswith(b"usage: sdv-app-status") and p.stderr == b"", (args, p)


@pytest.mark.parametrize("raw", [
    b'{"cockpit_link":"up","x":1e400}',                      # json.loads takes inf
    b'{"cockpit_link":"up","x":123456789012345678901234567890}',
    b'{"cockpit_link":"up","x":"\\ud800"}',                  # a lone surrogate escape
    b'{"cockpit_link":"up","x":' + b"[" * 65 + b"]" * 65 + b"}",
])
def test_where_its_json_reader_is_stricter_the_cpp_sender_refuses_what_the_python_sends(cpp, tmp_path, raw):
    """A held difference (sdvcpp's reader, json.hpp): the whole send is refused, so nothing reaches the device."""
    (tmp_path / "report.json").write_bytes(raw)
    fake_adb(tmp_path / "bin")
    py, cc = both(cpp, tmp_path, ["--serial", SERIAL, "--adb", str(tmp_path / "bin" / "adb"), "--status",
                                  str(tmp_path / "none.json"), "--report", str(tmp_path / "report.json")])
    assert py[0] == 0 and len(py[3]) == 1, py
    assert cc == (2, b"app_status: refused, nothing sent: the report file is not one JSON object in ASCII with each key "
                     b"once\n", b"", []), cc
