"""The cockpit agent's launcher on the Orin, sdv-cockpit-orin (sdv/cpp/cockpitorin).

It starts and stops the day's one adb server and the agent's transient unit. No Python reference was written: its checks
are sdvcpp's ports of vhal_orin's, read here against vhal_orin itself on the answers used, and its argv fixtures are
written out below. What is tested, and how:

- Everywhere: the package directory, build_image.py's discovery of the target, images.json's cppbuild.binaries pins of
  both arches, no shell route in the sources, LF and ASCII, the README's command lines.
- In WSL, on the amd64 -test variant of this tree's sources (~/.cache/sdvcpp/amd64/sdv-cockpit-orin/<sources_sha256>/,
  SDVCPP_CACHE moves it), under a root directory of its own (SDV_COCKPIT_TEST_ROOT): a deploy tree that holds the binary,
  one stub that stands for docker, ip, sudo and systemctl and keeps a small state, a fake /proc/net and /sys/class/net,
  and the virtual clock:
  L1 agent start's exact unit line; L2 each refusal before any sudo call; L3 the two directories made through sudo; L4
  the server started, reused, waited for and stopped by its label's word; L5 agent stop and status; L6 on every run of
  this module, no serial, address, digest or path of the host in any line printed (cli() checks each).
- On the deployed amd64 binary: its --sources, NEEDED, highest GLIBC_ version and link maps, its bytes against the pin,
  and that it reads none of the -test variant's SDV_COCKPIT_TEST_ variables.

WHEN IT RUNS. A test that needs the binaries skips with the reason; with SDVCPP_REQUIRED=1 every such skip is a failure.
A tree whose sources digest names no cache entry skips, so a stale binary is never tested as the current code. Hosted CI
builds no C++ and skips those tests.

Every value here is a design value or a documentation value (RFC 5737 addresses); nothing is a result.

What this does NOT show: anything on the Orin or the Pi 5 (the arm64 binary is pinned, never run here); that the real
sudo, systemd-run, docker or adb take these lines; that the unit's login has the docker group; any timing.
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CPP = REPO / "sdv" / "cpp"
PKG = CPP / "cockpitorin"
AAOS = REPO / "sdv" / "aaos"
IMAGES_FILE = REPO / "sdv" / "stack" / "images.json"
REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"
CACHE_ROOT = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
TARGET = "sdv-cockpit-orin"
NAMES = ["checks.cpp", "cockpitorin.hpp", "sdv_cockpit_orin.cpp", "targets.cmake", "targets.json"]

ADDR, SERIAL = "192.0.2.2", "192.0.2.2:5555"
ADB_PIN = json.loads((AAOS / "adb_image.json").read_text(encoding="utf-8"))
ADB_ID = ADB_PIN["image"]["id"]
CID, OTHER_CID = "c1" * 32, "d2" * 32
UNIT = "sdv-cockpit-agent"
RUN_DIR = "/run/sdv-local/cockpit"
WORD_FILE = RUN_DIR + "/adb-server.word"
LOCK_FILE = RUN_DIR + "/adb-server.lock"
DEPLOY = "/opt/deploy"
SERIAL_FILE, STATE_DIR = "/home/login/private/pi5-serial", "/home/login/cockpit-state"
SETTLE_S = 5                                              # SETTLE_NS: how long agent start reads the new unit active
LO4 = "   0: 0100007F:13AD 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1 1"
ANY4 = LO4.replace("0100007F", "00000000")
LAN4 = LO4.replace("0100007F", "020200C0")
TCP_HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"
ROUTE = [{"dst": ADDR, "dev": "eth0", "prefsrc": "192.0.2.1", "flags": [], "uid": 1000, "cache": []}]

STUB = r'''#!%(py)s -I
"""docker, ip, sudo and systemctl of one test: notes each call, keeps the state beside itself."""
import json, os, sys, time
from pathlib import Path
root = Path(__file__).resolve().parents[2]
state_file, notes = root / "state.json", root / "calls.jsonl"
name, args = Path(sys.argv[0]).name, sys.argv[1:]
with open(notes, "a") as f:
    f.write(json.dumps([name] + args) + "\n")
st = json.loads(state_file.read_text())
def save():
    state_file.write_text(json.dumps(st))
def end(rc=0, text=""):
    save()
    if text:
        print(text)
    sys.exit(rc)
def listen(lines):
    (root / "proc/net/tcp").write_text("\n".join([st["head"]] + lines) + "\n")
def systemctl(a):
    if a[0] == "is-active":
        said = st["unit"]
        if said == "active" and st.get("lives"):         # so many more answers, then the unit has ended (--collect)
            st["lives"] -= 1
            if st["lives"] == 0:
                st["unit"] = "inactive"
        end(0 if said == "active" else 3, said)
    if a[0] == "stop":
        if st.get("stop_rc"):
            end(st["stop_rc"], "stop failed at " + st["addr"])
        st["unit"] = st.get("after_stop", "inactive")
        end()
    end(9)
def privileged(a):
    if a[0] == "install":
        if st.get("install_rc"):
            end(st["install_rc"], "install: cannot create directory")
        assert a[1] == "-d", a
        (root / a[-1].lstrip("/")).mkdir(parents=True, exist_ok=True)
        (root / a[-1].lstrip("/")).chmod(int(a[a.index("-m") + 1], 8))
        if st.pop("appears", None):                      # another starter's server, up just after this start looked for one
            st["containers"].append({"id": "d2" * 32, "name": "sdv-aaos-adb", "word": "0" * 16, "image": st["pin"], "state": "running"})
            listen(st["listens"])
        end()
    if a[0] == "systemd-run":
        if st.get("run_rc"):
            end(st["run_rc"], "systemd-run: refused for " + st["addr"])
        st["unit"] = st.get("after_run", "active")
        if st.get("run_hangs"):                          # the start job is with systemd and its client waits
            save()
            time.sleep(60)
        end(0, "Running as unit: sdv-cockpit-agent.service")
    if a[0] == "systemctl":
        systemctl(a[1:])
    end(9)
if name == "sudo":
    assert args[0] == "-n", args
    privileged(args[1:])
elif name == "systemctl":
    systemctl(args)
elif name == "ip":
    end(st.get("ip_rc", 0), st["route"])
elif name == "docker":
    if args[:2] == ["image", "inspect"]:
        end(*((0, args[-1] + " " + st["image_platform"]) if st["image_platform"] else (1, "No such image")))
    if args[0] == "ps":
        if st.get("ps_rc"):
            end(st["ps_rc"], "Cannot connect to the Docker daemon at unix:///var/run/docker.sock")
        filters = [args[k + 1] for k, x in enumerate(args) if x == "--filter"]
        out = []
        for c in st["containers"]:
            if "status=running" in filters and st.get("up_after", 0) > 0 and c["word"]:
                st["up_after"] -= 1
                if st["up_after"] == 0:
                    c["state"] = "running"
                    listen(st["listens"])
                continue
            if all(f == "name=" + c["name"] or f == "label=sdv.aaos.adb=" + (c["word"] or "-")
                   or f == "status=" + c["state"] for f in filters):
                out.append(c["id"] if "-q" in args else "%%s %%s %%s" %% (c["id"], c["name"], c["state"]))
        end(0, "\n".join(out))
    if args[:2] == ["container", "inspect"]:
        for c in st["containers"]:
            if c["id"] == args[-1]:
                end(0, c["image"])
        end(1)
    if args[0] == "run":
        word_file = root / "run/sdv-local/cockpit/adb-server.word"
        st["word_at_run"] = [word_file.read_text(), oct(word_file.stat().st_mode & 0o7777)] if word_file.exists() else None
        word = [a for a in args if a.startswith("sdv.aaos.adb=")][0].split("=", 1)[1]
        if st.get("docker_run_hangs"):
            save()
            time.sleep(60)
        rc = st.get("docker_run_rc", 0)
        st["containers"].append({"id": "c1" * 32, "name": "sdv-aaos-adb", "word": word, "image": st["pin"],
                                 "state": "created" if rc or st.get("up_after") else "running"})
        if not rc and not st.get("up_after"):
            listen(st["listens"])
        end(rc, "docker: no adb for " + st["addr"] if rc else "c1" * 32)
    if args[0] == "exec":
        assert args[2:] == ["test", "-S", "/home/adb/server.sock"], args
        end(0 if st["socket"] and [c for c in st["containers"] if c["id"] == args[1] and c["state"] == "running"] else 1)
    if args[0] in ("stop", "rm"):
        if args[0] == "stop" and st.get("stop_takes"):     # a docker stop that takes its time, and says so only if it ends
            time.sleep(st["stop_takes"])
            st["stop_done"] = True
        if st.get("rm_fails"):
            end(1, "cannot")
        for c in st["containers"]:
            if c["id"] == args[-1]:
                c["state"] = "exited"
                listen([])
        if args[0] == "rm":
            st["containers"] = [c for c in st["containers"] if c["id"] != args[-1]]
        end()
end(9)
'''


def skip_or_fail(why):
    """Every skip in this module goes through here: under SDVCPP_REQUIRED=1 it is a failure."""
    if REQUIRED:
        pytest.fail("SDVCPP_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def sources_sha256():
    """sha256sum's lines over CMakeLists.txt, the protos and every file under lib/ and cockpitorin/, in path order."""
    files = [CPP / "CMakeLists.txt"] + sorted((CPP / "proto").glob("*.proto"))
    files += [p for d in ("lib", "cockpitorin") for p in (CPP / d).rglob("*") if p.is_file()]
    rels = sorted((p.relative_to(REPO).as_posix(), p) for p in files)
    lines = "".join("%s  %s\n" % (hashlib.sha256(p.read_bytes()).hexdigest(), r) for r, p in rels)
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def by_path(path, name):
    """A module by its file, under a name of this module's own."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(AAOS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(AAOS))
        sys.dont_write_bytecode = saved
    return mod


@pytest.fixture(scope="module")
def bi():
    return by_path(CPP / "build_image.py", "_sdv_cpp_build_image_ckw")


@pytest.fixture(scope="module")
def vo():
    return by_path(AAOS / "vhal_orin.py", "_sdv_vhal_orin_ckw")


@pytest.fixture(scope="module")
def cpp():
    """{name: path} of the target, its -test variant and their link maps, amd64, of this tree's sources."""
    if not sys.platform.startswith("linux"):
        skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    d = CACHE_ROOT / "amd64" / TARGET / sources_sha256()
    out = {n: d / n for n in (TARGET, TARGET + "-test", TARGET + ".map", TARGET + "-test.map")}
    for name, p in out.items():
        if not p.is_file():
            skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`" % (name, d))
    return out


class Rig:
    """One root: the deploy tree with the binary in its bin/, the stub tools, /proc/net, /sys/class/net, the login's home."""

    def __init__(self, root, binary):
        self.root = root
        self.env = {}
        self.before = []
        self.slept = 0.0
        aaos = self.at(DEPLOY + "/sdv/aaos")
        aaos.mkdir(parents=True)
        for name in ("adb_image.json", "orin-adb", "cockpit_agent.py"):
            shutil.copyfile(str(AAOS / name), str(aaos / name))
        (aaos / "orin-adb").chmod(0o755)
        self.bin = self.at(DEPLOY + "/bin/" + TARGET)
        self.bin.parent.mkdir()
        shutil.copyfile(str(binary), str(self.bin))
        self.bin.chmod(0o755)
        tools = self.at("/usr/bin")
        tools.mkdir(parents=True)
        for name in ("docker", "ip", "sudo", "systemctl"):
            (tools / name).write_text(STUB % {"py": sys.executable}, encoding="utf-8")
            (tools / name).chmod(0o755)
        (tools / "python3").symlink_to(sys.executable)
        self.at("/proc/net").mkdir(parents=True)
        self.listen([])
        self.at("/sys/class/net/eth0").mkdir(parents=True)
        self.at(STATE_DIR).mkdir(parents=True)
        self.serial((SERIAL + "\n").encode("ascii"))
        self.state = {"head": TCP_HEAD, "addr": SERIAL, "route": json.dumps(ROUTE), "image_platform": "linux/arm64",
                      "containers": [], "unit": "inactive", "pin": ADB_ID, "listens": [], "socket": True}

    def at(self, path):
        return self.root / path.lstrip("/")

    def listen(self, lines):
        self.at("/proc/net/tcp").write_text("\n".join([TCP_HEAD] + lines) + "\n", encoding="ascii")

    def serial(self, raw, mode=0o600):
        p = self.at(SERIAL_FILE)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
        p.chmod(mode)
        return p

    def server(self, state="running", image=ADB_ID, cid=CID, listens=(), socket=True):
        """A server someone else started."""
        self.state["socket"] = socket
        self.state["containers"] = [{"id": cid, "name": "sdv-aaos-adb", "word": None, "image": image, "state": state}]
        self.listen(list(listens))
        return self

    def calls(self):
        p = self.root / "calls.jsonl"
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def sudo(self):
        return [c[2:] for c in self.calls() if c[0] == "sudo"]

    def cli(self, *args, binary=None):
        """(exit status, stdout, stderr) of one run on the virtual clock; L6 on both streams; the calls are this run's."""
        (self.root / "calls.jsonl").unlink(missing_ok=True)
        (self.root / "state.json").write_text(json.dumps(self.state), encoding="utf-8")
        here, there = socket.socketpair()
        now = [1_000_000_000]

        def serve():
            with here, here.makefile("rw", newline="\n") as f:
                for line in f:
                    if line.startswith("sleep "):
                        now[0] += int(line.split()[1])
                        self.slept += int(line.split()[1]) / 1e9
                        f.write("ok\n")
                    else:
                        f.write("%d %d\n" % (now[0], now[0]))
                    f.flush()
        t = threading.Thread(target=serve)
        t.start()
        env = {"SDV_COCKPIT_TEST_ROOT": str(self.root), "SDV_COCKPIT_TEST_MACHINE": "aarch64",
               "SDVCPP_CLOCK_FD": str(there.fileno()), "PATH": "/nowhere", **self.env}
        try:
            p = subprocess.run(self.before + [str(binary or self.bin)] + list(args), capture_output=True, timeout=60, env=env,
                               pass_fds=[there.fileno()], cwd=str(self.root))
        finally:
            there.close()
            t.join(10)
        self.state = json.loads((self.root / "state.json").read_text(encoding="utf-8"))
        out, err = p.stdout.decode("utf-8"), p.stderr.decode("utf-8")
        for text in (out, err):
            for secret in (ADDR, SERIAL, ":5555", ADB_ID[:19], "sha256:", str(self.root), "/home/", DEPLOY, "/run/sdv-local",
                           "docker.sock"):
                assert secret not in text, (args, text)
            for ip in re.findall(r"\d+\.\d+\.\d+\.\d+", text):
                assert ip in ("127.0.0.1", "0.0.0.0"), (args, text)
        return p.returncode, out, err

    def agent_start(self, *more, cpus="3,5"):
        return self.cli("agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", STATE_DIR, *more, "--cpus", cpus)

    def server_start(self):
        return self.cli("server", "start", "--serial-file", SERIAL_FILE)


@pytest.fixture
def rig(cpp, tmp_path):
    return Rig(tmp_path, cpp[TARGET + "-test"])


def login():
    import grp
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name, grp.getgrgid(os.getgid()).gr_name


def refused(got, why):
    rc, out, err = got
    assert (rc, out) == (1, "") and err.startswith("sdv-cockpit-orin: refused: ") and why in err, got


# ============================================================ everywhere

def test_the_package_directory_declares_its_one_target_and_touches_no_shared_file_of_sdv_cpp():
    assert sorted(p.name for p in PKG.iterdir()) == NAMES
    assert json.loads((PKG / "targets.json").read_text(encoding="utf-8")) == {"targets": [TARGET]}
    lines = [ln for ln in (PKG / "targets.cmake").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    assert lines == ["sdvcpp_target(%s SOURCES sdv_cockpit_orin.cpp checks.cpp)" % TARGET], lines
    assert "cockpit" not in (CPP / "CMakeLists.txt").read_text(encoding="utf-8")


def test_build_image_knows_the_target_and_digests_it_as_these_tests_do(bi):
    assert bi.discover_targets().get(TARGET) == "cockpitorin"
    files = bi.project_sources(TARGET)
    assert {"sdv/cpp/cockpitorin/%s" % n for n in NAMES} <= set(files) and "sdv/cpp/lib/vhal.cpp" in files
    assert bi.sources_sha256(TARGET) == sources_sha256()


def test_the_cppbuild_binaries_pin_this_trees_sources_for_both_arches():
    pins = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"]
    for arch in ("amd64", "arm64"):
        assert sorted(pins[arch][TARGET]) == ["sha256", "sources_sha256"], arch
        assert pins[arch][TARGET]["sources_sha256"] == sources_sha256(), (arch, "the pin is not this tree's")
        assert re.fullmatch(r"[0-9a-f]{64}", pins[arch][TARGET]["sha256"]), arch
    assert pins["amd64"][TARGET]["sha256"] != pins["arm64"][TARGET]["sha256"]


def test_the_sources_name_no_shell_route_and_every_test_seam_needs_the_virtual_clock():
    text = {n: (PKG / n).read_text(encoding="utf-8") for n in NAMES}
    for n, src in text.items():
        for word in ("system(", "popen", "/bin/sh", "execl", "execv", "fork(", '"sh"', "bash"):
            assert word not in src, (n, word)
    main = text["sdv_cockpit_orin.cpp"]
    seams = [ln for ln in main.splitlines() if "SDV_COCKPIT_TEST_" in ln and not ln.startswith("//")]
    assert len(seams) == 3 and all("seam(" in ln for ln in seams), seams
    assert 'return std::string(clock::kind()) == "virtual" ? std::getenv(name) : nullptr;' in main
    assert "SDV_COCKPIT_TEST_" not in text["checks.cpp"] + text["cockpitorin.hpp"]


def test_the_sources_are_lf_only_ascii_and_hold_no_address():
    for p in list(PKG.iterdir()) + [Path(__file__)]:
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p
        assert not re.search(rb"(?<![0-9.])(?:10|172|192)\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", raw.replace(b"192.0.2.", b"")), p


def test_the_readme_and_the_usage_text_hold_the_same_commands():
    readme = (AAOS / "README.md").read_text(encoding="utf-8")
    main = (PKG / "sdv_cockpit_orin.cpp").read_text(encoding="utf-8")
    for line in ("server start --serial-file F [--tree T] | server stop | server status [--tree T]",
                 "agent start --serial-file F --state-dir D [--downlink off|dry|apply] --cpus LIST [--tree T]", "agent stop | agent status"):
        assert readme.count("<deploy>/bin/sdv-cockpit-orin " + line) == 1, line
        assert main.count(line) == 2, (line, "the header comment and the usage text")


def test_the_readme_says_what_the_launcher_leaves_to_the_operator():
    readme = " ".join((AAOS / "README.md").read_text(encoding="utf-8").split())
    for words in ("`docker rm sdv-aaos-adb`", "Set `SDV_CONTAINER_CPUSET` before `server start`",
                  "reads the unit `active` over a settle (`SETTLE_NS`)"):
        assert readme.count(words) == 1, words


# ============================================================ the binary (WSL)

def test_the_binary_prints_this_trees_sources_digest(cpp):
    for v in (TARGET, TARGET + "-test"):
        p = subprocess.run([str(cpp[v]), "--sources"], capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin:/bin"})
        assert (p.returncode, p.stdout, p.stderr) == (0, sources_sha256() + "\n", ""), v


def test_the_binary_needs_glibc_only_at_most_2_39_and_its_maps_differ_in_the_clock_alone(cpp, bi):
    if shutil.which("readelf") is None:
        skip_or_fail("no readelf on PATH")
    for v in (TARGET, TARGET + "-test"):
        text = subprocess.run(["readelf", "-d", "-V", "--wide", str(cpp[v])], capture_output=True, text=True, timeout=60).stdout
        got = bi.check_elf(text, "amd64")
        assert "libc.so.6" in got["needed"], v
        assert tuple(int(x) for x in got["glibc_max"].split(".")[:2]) <= (2, 39), v
    dm = cpp[TARGET + ".map"].read_text(encoding="utf-8", errors="replace")
    bi.check_link_maps(dm, cpp[TARGET + "-test.map"].read_text(encoding="utf-8", errors="replace"))
    assert [ln for ln in dm.splitlines() if re.match(r"^\S*lib(grpc|protobuf|ssl|crypto)\S*\.a\(", ln)] == []


def test_the_cached_amd64_binary_is_the_pinned_one(cpp):
    pins = json.loads(IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"]["amd64"]
    assert hashlib.sha256(cpp[TARGET].read_bytes()).hexdigest() == pins[TARGET]["sha256"]


def test_the_deployed_binary_takes_none_of_the_test_variants_variables(cpp, rig):
    """On this amd64 host it refuses the host itself, whatever SDV_COCKPIT_TEST_MACHINE says, and calls no tool."""
    real = rig.at(DEPLOY + "/bin/real")
    shutil.copyfile(str(cpp[TARGET]), str(real))
    real.chmod(0o755)
    for args in (["agent", "status"], ["server", "status"], ["server", "stop"]):
        refused(rig.cli(*args, binary=real), "Linux on aarch64")
    assert rig.calls() == []


# ------------------------------------------------------------ L1: the unit's line

def unit_line(more=()):
    user, group = login()
    return ["systemd-run", "--unit=" + UNIT, "--uid=" + user, "--gid=" + group, "--property=Type=exec",
            "--property=NoNewPrivileges=yes", "--property=AllowedCPUs=3,5", "--collect", "--description=" + UNIT,
            "/usr/bin/python3", "-B", DEPLOY + "/sdv/aaos/cockpit_agent.py", "--serial-file", SERIAL_FILE,
            "--state-dir", STATE_DIR, "--report-dir", RUN_DIR + "/report", "--adb", DEPLOY + "/sdv/aaos/orin-adb"] + list(more)


@pytest.mark.parametrize("mode", [None, "off", "dry", "apply"])
def test_l1_l3_agent_start_makes_the_directories_and_starts_the_unit_with_this_line(rig, mode):
    rig.server()
    rc, out, err = rig.agent_start(*(["--downlink", mode] if mode else []))
    assert (rc, out, err) == (0, "sdv-cockpit-orin: unit %s is active\n" % UNIT, "")
    user, group = login()
    made = [["install", "-d", "-m", "0700", "-o", user, "-g", group, d] for d in (RUN_DIR, RUN_DIR + "/report", RUN_DIR + "/desired")]
    more = ["--downlink", mode, "--desired-dir", RUN_DIR + "/desired", "--docker", "docker"] if mode else []
    assert rig.sudo() == made + [unit_line(more)]
    after = rig.calls()[[c[:3] for c in rig.calls()].index(["sudo", "-n", "systemd-run"]) + 1:]
    assert len(after) > 2 and all(c == ["systemctl", "is-active", UNIT] for c in after), "read back"
    assert SETTLE_S <= rig.slept < SETTLE_S + 1, "over the settle, not once"
    for c in rig.calls():
        assert c[0] == "ip" or not any(ADDR in a for a in c), c
    assert not [c for c in rig.calls() if c[0] == "install"], "never without sudo"


@pytest.mark.parametrize("mode", [None, "off", "dry", "apply"])
def test_l1_the_agents_own_container_gets_the_cpu_list_and_the_tokens_directory(rig, mode):
    """The unit has an environment of its own: without these the agent's subscriber runs on any CPU and has no token."""
    rig.server()
    rig.env.update(SDV_CONTAINER_CPUSET="3,5", SDV_VSS_AUTH="/data/sdv/vss-auth.d")
    assert rig.agent_start(*(["--downlink", mode] if mode else []))[0] == 0
    line = rig.sudo()[-1]
    want = ["--setenv=SDV_CONTAINER_CPUSET=3,5", "--setenv=SDV_VSS_AUTH=/data/sdv/vss-auth.d"] if mode in ("dry", "apply") else []
    assert [a for a in line if a.startswith("--setenv")] == want
    assert line[:line.index("/usr/bin/python3")] == unit_line()[:unit_line().index("/usr/bin/python3")] + want


@pytest.mark.parametrize("path", ["", "/", "auth", "/a b", "/a%n", "/a$HOME", "/a\n", "/\u00e9"])
def test_l1_a_tokens_directory_that_is_no_plain_absolute_path_is_refused(rig, path):
    rig.server()
    rig.env["SDV_VSS_AUTH"] = path
    refused(rig.agent_start("--downlink", "apply"), "SDV_VSS_AUTH is not a plain absolute path")
    assert rig.calls() == []


def test_l1_a_start_with_sigchld_ignored_is_the_same_start(rig):
    """exec hands an ignored SIGCHLD on; the runner would refuse every program, so the launcher takes the default back."""
    rig.server()
    rig.before = ["/usr/bin/env", "--ignore-signal=CHLD"]
    assert rig.agent_start() == (0, "sdv-cockpit-orin: unit %s is active\n" % UNIT, "")


def test_l1_the_agent_takes_the_units_line(rig):
    """The argv of the unit is one cockpit_agent.py parses: no option of it is unknown there (its --help names each)."""
    text = subprocess.run([sys.executable, "-B", str(AAOS / "cockpit_agent.py"), "--help"], capture_output=True, text=True,
                          timeout=30).stdout
    line = unit_line(["--downlink", "apply", "--desired-dir", "/d", "--docker", "docker"])
    for opt in [a for a in line[12:] if a.startswith("--")]:
        assert opt in text, opt


def test_l1_a_unit_that_does_not_come_up_or_a_failed_step_exits_one(rig):
    rig.server()
    rig.state["after_run"] = "failed"
    assert rig.agent_start() == (1, "", "sdv-cockpit-orin: unit %s is failed after its start: its journal says why\n" % UNIT)
    rig.state.update(unit="inactive", run_rc=1)
    assert rig.agent_start() == (1, "", "sdv-cockpit-orin: systemd-run failed (exit 1): no unit started\n")
    rig.state.update(install_rc=1)
    rc, _out, err = rig.agent_start()
    assert rc == 1 and "a directory of the hand-off could not be made through sudo (exit 1)" in err
    assert [c[0] for c in rig.sudo()] == ["install"], "nothing after the failed step"


@pytest.mark.parametrize("lives", [1, 2, 8])
def test_l1_an_agent_that_ends_at_its_own_start_is_no_started_unit(rig, lives):
    """systemd-run (Type=exec) returns once python3 runs: the agent's own refusals (its ledger, what apply needs) come after,
    and --collect then takes the unit away, so the state is read over a settle and never once."""
    rig.server().state["lives"] = lives
    assert rig.agent_start() == (1, "", "sdv-cockpit-orin: unit %s is inactive after its start: its journal says why\n" % UNIT)
    assert rig.slept < SETTLE_S and rig.calls()[-1] == ["systemctl", "is-active", UNIT], "it ends at the first such answer"


@pytest.mark.parametrize("stop_rc, said", [
    (0, "the unit %s was stopped and is inactive" % UNIT),
    (1, "stopping the unit %s is not confirmed (exit 1), it is activating and may still start: read agent status, then agent stop" % UNIT)])
def test_l1_a_systemd_run_with_no_answer_in_its_bound_has_its_unit_stopped_and_the_state_told(rig, stop_rc, said):
    """The bound is SUDO_S of real time: each case takes that long."""
    rig.server().state.update(run_hangs=1, after_run="activating", stop_rc=stop_rc)
    assert rig.agent_start() == (1, "", "sdv-cockpit-orin: systemd-run gave no answer (TimeoutExpired); %s\n" % said)
    assert rig.sudo()[-1] == ["systemctl", "stop", UNIT] and rig.state["unit"] == ("activating" if stop_rc else "inactive")


# ------------------------------------------------------------ L2: the refusals

SERIAL_FAULTS = {
    "missing": "the serial file is missing", "link": "the serial file is a link",
    "directory": "the serial file is not a regular file", "fifo": "the serial file is not a regular file",
    "group": "the serial file's mode is 0640: it must be its owner's only (0600)",
    "others": "the serial file's mode is 0604: it must be its owner's only (0600)",
    "owner": "the serial file is not the login's own",
    "empty": "the serial file is not one IPv4 HOST:PORT line", "two lines": "the serial file is not one IPv4 HOST:PORT line",
    "crlf": "the serial file is not one IPv4 HOST:PORT line", "no port": "the serial file is not one IPv4 HOST:PORT line",
    "a name": "the serial file is not one IPv4 HOST:PORT line", "localhost": "the serial file is not one IPv4 HOST:PORT line",
    "octet": "the serial file is not one IPv4 HOST:PORT line", "too long": "the serial file is not one IPv4 HOST:PORT line",
}


def serial_fault(rig, fault):
    p = rig.at(SERIAL_FILE)
    raw = {"empty": b"", "two lines": (SERIAL + "\n" + SERIAL + "\n").encode(), "crlf": (SERIAL + "\r\n").encode(),
           "no port": b"192.0.2.2\n", "a name": b"pi5.example.invalid:5555\n", "localhost": b"localhost:5555\n",
           "octet": b"192.0.2.256:5555\n", "too long": SERIAL.encode() + b" " * 80 + b"\n"}.get(fault)
    if raw is not None:
        rig.serial(raw)
    elif fault in ("group", "others"):
        p.chmod(0o640 if fault == "group" else 0o604)
    elif fault == "owner":
        rig.env["SDV_COCKPIT_TEST_UID"] = str(os.getuid() + 1)
    else:
        p.rename(p.with_name("whole"))
        if fault == "link":
            p.symlink_to(p.with_name("whole"))
        elif fault == "directory":
            p.mkdir()
        elif fault == "fifo":
            os.mkfifo(p, 0o600)


@pytest.mark.parametrize("fault", sorted(SERIAL_FAULTS))
def test_l2_l6_each_fault_of_the_serial_file_refuses_both_starts_before_any_call(rig, fault):
    rig.server()
    serial_fault(rig, fault)
    for got in (rig.agent_start(), rig.server_start()):
        assert got == (1, "", "sdv-cockpit-orin: refused: %s\n" % SERIAL_FAULTS[fault])
        assert rig.calls() == []


def test_l2_the_serial_files_texts_are_the_agents(rig):
    """One wording in the two languages: the Python's source holds each fixed text."""
    src = (AAOS / "vhal_sink.py").read_text(encoding="utf-8")
    cc = (PKG / "checks.cpp").read_text(encoding="utf-8")
    for words in ("is missing", "is a link", "cannot be opened", "the serial file is not a regular file", "the login's own",
                  "it must be its owner's only (0600)", "the serial file is not one IPv4 HOST:PORT line"):
        assert words in src and words in cc, words


@pytest.mark.parametrize("env, why", [({"SDV_COCKPIT_TEST_MACHINE": "x86_64"}, "run it on the Orin: Linux on aarch64"),
                                      ({"SDV_COCKPIT_TEST_UID": "0"}, "run it as the login, never as root")])
def test_l2_every_subcommand_refuses_another_host_and_root(rig, env, why):
    rig.server()
    rig.env.update(env)
    for got in (rig.agent_start(), rig.server_start(), rig.cli("agent", "stop"), rig.cli("agent", "status"),
                rig.cli("server", "stop"), rig.cli("server", "status")):
        refused(got, why)
        assert rig.calls() == []


def _route(**over):
    return json.dumps([dict(ROUTE[0], **over)])


ROUTES = [
    ("gateway", _route(gateway="192.0.2.9"), "goes through a gateway"),
    ("via", _route(via={"family": "inet", "host": "192.0.2.9"}), "goes through a gateway"),
    ("wireless", _route(dev="wlan0"), "a wireless interface"),
    ("phy80211", _route(dev="wlan1"), "a wireless interface"),
    ("bridge-over-wireless", _route(dev="br0"), "which stands on a wireless interface"),
    ("vlan-over-wireless", _route(dev="vlan7"), "which stands on a wireless interface"),
    ("unknown-interface", _route(dev="eth9"), "/sys/class/net has no such interface"),
    ("blackhole", _route(type="blackhole"), "is not a unicast route"),
    ("interface-named-as-the-address", _route(dev=SERIAL), "/sys/class/net has no such interface"),
    ("no-dev", json.dumps([{"dst": ADDR}]), "names an interface that is not understood"),
    ("two-routes", json.dumps(ROUTE * 2), "is not understood"),
    ("not-json", "RTNETLINK answers: Network is unreachable", "is not understood"),
]


def fake_net(rig):
    net = rig.at("/sys/class/net")
    for d in ("wlan0/wireless", "wlan1/phy80211", "br0/brif/wlan0", "vlan7/lower_wlan1"):
        (net / d).mkdir(parents=True)
    return net


@pytest.mark.parametrize("answer, why", [c[1:] for c in ROUTES], ids=[c[0] for c in ROUTES])
def test_l2_a_route_the_root_adb_must_not_take_refuses_both_starts_with_vhal_orins_text(rig, vo, answer, why):
    net = fake_net(rig)
    with pytest.raises(vo.LaunchRefused) as e:
        vo.route_device(lambda argv, t: (0, answer + "\n"), "ip", ADDR, net)
    want = str(e.value).replace(SERIAL, "an address")
    assert why in want
    rig.state["route"] = answer
    for start in ("server", "agent"):
        if start == "agent":
            rig.server()
        assert (rig.server_start() if start == "server" else rig.agent_start()) == (1, "", "sdv-cockpit-orin: refused: %s\n" % want)
        assert rig.sudo() == [] and not [c for c in rig.calls() if c[:2] == ["docker", "run"]]
        assert ["ip", "-j", "route", "get", ADDR] in rig.calls()


def test_l6_another_address_than_the_serials_is_hidden_too(rig):
    rig.state["route"] = _route(dev="198.51.100.9")
    refused(rig.server_start(), "leaves through an address, but /sys/class/net has no such interface")


@pytest.mark.parametrize("word", ["/home/login/x", "sha256:" + "ab" * 32, "fe80::1", "pi5.example.invalid", "x" * 25])
def test_l6_a_tools_own_word_is_printed_only_when_it_is_a_plain_one(rig, word):
    """The route's type and the container's state come from `ip` and docker: [a-z-], at most 24, or they are not shown."""
    rig.state["route"] = _route(type=word)
    refused(rig.server_start(), "the route to the Pi 5's address is not a unicast route (a type not understood)")
    rig.server(state=word, listens=())
    for got in (rig.server_start(), rig.agent_start()):
        refused(got, "is there but not running (a state not understood): remove it first")
    assert rig.cli("server", "status") == (0, "sdv-cockpit-orin: sdv-aaos-adb is in a state not understood\n", "")


def test_l2_an_ip_that_fails_refuses(rig):
    rig.server().state["ip_rc"] = 2
    refused(rig.agent_start(), "no route to the Pi 5's address (ip exited 2)")
    assert rig.sudo() == []


SERVERS = [
    ("none", lambda r: None, "no sdv-aaos-adb runs: start the day's server first (server start)"),
    ("exited", lambda r: r.server(state="exited", listens=()), "is there but not running (exited)"),
    ("not-pinned", lambda r: r.server(image="sha256:" + "ee" * 32), "is not the pinned adb image"),
    ("no-socket", lambda r: r.server(socket=False), "has no socket of its own"),
    ("loopback", lambda r: r.server(listens=(LO4,)), "listens on port 5037 (loopback)"),
    ("any-address", lambda r: r.server(listens=(LO4, ANY4)), "listens on port 5037 (0.0.0.0, loopback)"),
    ("lan-address", lambda r: r.server(listens=(LAN4,)), "listens on port 5037 (an address of this host)"),
    ("docker-fails", lambda r: r.server().state.update(ps_rc=1), "docker ps failed"),
]


@pytest.mark.parametrize("make, why", [c[1:] for c in SERVERS], ids=[c[0] for c in SERVERS])
def test_l2_agent_start_needs_the_pinned_server_running_with_its_socket_and_no_tcp_port(rig, make, why):
    make(rig)
    refused(rig.agent_start(), why)
    assert rig.sudo() == []


@pytest.mark.parametrize("unit", ["active", "activating", "deactivating", "reloading", "failed", "unknown", "", "x 192.0.2.7"])
def test_l2_a_unit_that_is_not_inactive_refuses_the_start(rig, unit):
    rig.server().state["unit"] = unit
    shown = unit if unit in ("active", "activating", "deactivating", "reloading", "failed") else "in a state not understood"
    refused(rig.agent_start(), "the unit %s is %s" % (UNIT, shown))
    assert rig.sudo() == []


@pytest.mark.parametrize("where, why", [
    ("/run", "is under /run"), ("/tmp", "is under /tmp"), ("/var/lib", "is under /var/lib"), (DEPLOY, "is in the deploy tree"),
    ("/run/cockpit", "is under /run"), ("/tmp/cockpit", "is under /tmp"), ("/var/lib/cockpit", "is under /var/lib"),
    (DEPLOY + "/state", "is in the deploy tree"), ("/home/login/to-run", "is under /run"),
    ("/home/login/to-deploy", "is in the deploy tree"), ("/home/login/gone", "is missing"), ("/home/login/a-file", "is not a directory"),
    ("/home/login/../login/cockpit-state", "is not a plain absolute path"), ("cockpit-state", "is not a plain absolute path"),
    ("/home/login/$HOME", "is not a plain absolute path"), ("/home/login/%h", "is not a plain absolute path"),
])
def test_l2_each_fault_of_the_state_directory_refuses(rig, where, why):
    for d in ("/run", "/tmp", "/var/lib", "/run/cockpit", "/tmp/cockpit", "/var/lib/cockpit", DEPLOY, DEPLOY + "/state",
              "/home/login/$HOME", "/home/login/%h"):
        rig.at(d).mkdir(parents=True, exist_ok=True)
    rig.at("/home/login/to-run").symlink_to(rig.at("/run/cockpit"), target_is_directory=True)
    rig.at("/home/login/to-deploy").symlink_to(rig.at(DEPLOY + "/state"), target_is_directory=True)
    rig.at("/home/login/a-file").write_text("", encoding="utf-8")
    rig.server()
    refused(rig.cli("agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", where, "--cpus", "3"), "the state directory " + why)
    assert rig.calls() == []


def test_l2_a_state_directory_that_only_shares_a_prefix_with_a_barred_one_is_taken(rig):
    for d in ("/runner", "/tmpfiles", "/var/library", DEPLOY + "-state"):
        rig.at(d).mkdir(parents=True)
        rig.server().state["unit"] = "inactive"
        rc, out, err = rig.cli("agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", d, "--cpus", "3,5")
        assert (rc, out, err) == (0, "sdv-cockpit-orin: unit %s is active\n" % UNIT, ""), d


def test_l2_a_tree_without_the_agent_a_wrapper_not_executable_a_tool_missing_or_a_pin_unset_refuses(rig):
    rig.server()
    rig.at(DEPLOY + "/sdv/aaos/cockpit_agent.py").rename(rig.root / "agent")
    refused(rig.agent_start(), "the deploy tree holds no sdv/aaos/cockpit_agent.py")
    (rig.root / "agent").rename(rig.at(DEPLOY + "/sdv/aaos/cockpit_agent.py"))
    rig.at(DEPLOY + "/sdv/aaos/orin-adb").chmod(0o644)
    refused(rig.agent_start(), "orin-adb is not executable")
    rig.at(DEPLOY + "/sdv/aaos/orin-adb").chmod(0o755)
    for tool in ("docker", "ip", "sudo", "systemctl", "python3"):
        rig.at("/usr/bin/" + tool).rename(rig.root / tool)
        refused(rig.agent_start(), "%s not found" % tool)
        assert rig.sudo() == []
        (rig.root / tool).rename(rig.at("/usr/bin/" + tool))
    for tool in ("docker", "ip", "sudo", "systemctl"):               # present but not executable is not found
        rig.at("/usr/bin/" + tool).chmod(0o644)
        refused(rig.agent_start(), "%s not found" % tool)
        assert rig.sudo() == []
        rig.at("/usr/bin/" + tool).chmod(0o755)
    pins = rig.at(DEPLOY + "/sdv/aaos/adb_image.json")
    whole = json.loads(pins.read_text(encoding="utf-8"))
    for change, why in (({"format": 2}, "format"), ({"image": dict(whole["image"], id=None)}, "image.id"),
                        ({"image": dict(whole["image"], id="sdv-local/aaos-adb:latest")}, "image.id"),
                        ({"image": dict(whole["image"], config_digest="x")}, "image.config_digest"),
                        ({"image": dict(whole["image"], tag="")}, "image.tag"), ({"user": dict(whole["user"], uid=65534)}, "user.uid"),
                        ({"user": dict(whole["user"], uid=0)}, "user.uid"), ({"user": dict(whole["user"], gid=True)}, "user.gid"),
                        ({"user": dict(whole["user"], home="/home/../adb")}, "user.home")):
        pins.write_text(json.dumps(dict(whole, **change)), encoding="utf-8")
        for got in (rig.agent_start(), rig.server_start()):
            refused(got, "adb_image.json is refused: " + why)
            assert rig.calls() == []
    pins.write_text("{", encoding="utf-8")
    refused(rig.agent_start(), "adb_image.json cannot be read")


CPUS = [("", "is empty"), ("3,", "is not a CPU list"), ("3-5", "is not a CPU list"), ("3, 5", "is not a CPU list"), ("03", "is not a CPU list"),
        ("3,3", "names a CPU twice"), ("3,0", "holds CPU 0"), ("1,3", "holds CPU 1"), ("5,2", "holds CPU 2"), ("4", "holds CPU 4"),
        ("99999999999999999999", "is not a CPU list")]


@pytest.mark.parametrize("cpus, why", CPUS)
def test_l1_the_cpu_lists_rule_is_the_stacks_for_the_agent_and_for_the_server(rig, cpus, why):
    rig.server()
    assert rig.agent_start(cpus=cpus)[0] == 2 and rig.calls() == []
    assert "--cpus " + why in rig.agent_start(cpus=cpus)[2]
    rig.env["SDV_CONTAINER_CPUSET"] = cpus
    refused(rig.server_start(), "SDV_CONTAINER_CPUSET " + why)
    refused(rig.agent_start(), "SDV_CONTAINER_CPUSET " + why)
    assert rig.calls() == []


@pytest.mark.parametrize("args", [
    [], ["agent"], ["server", "restart"], ["agent", "stop", "now"], ["server", "status", "--serial-file", SERIAL_FILE],
    ["agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", STATE_DIR],
    ["agent", "start", "--serial-file", SERIAL_FILE, "--cpus", "3"], ["agent", "start", "--state-dir", STATE_DIR, "--cpus", "3"],
    ["agent", "start", "--serial", SERIAL, "--state-dir", STATE_DIR, "--cpus", "3"],
    ["agent", "start", "--serial-file", SERIAL_FILE, "--serial-file", SERIAL_FILE, "--state-dir", STATE_DIR, "--cpus", "3"],
    ["agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", STATE_DIR, "--cpus", "3", "--downlink", "on"],
    ["agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", STATE_DIR, "--cpus"], ["server", "start"],
    ["server", "start", SERIAL], ["server", "stop", "--tree", DEPLOY], ["agent", "stop", "--tree", DEPLOY],
    ["server", "status", "--tree"], ["server", "status", "--tree", ""],
])
def test_l2_l6_a_wrong_command_line_exits_two_and_echoes_none_of_it(rig, args):
    rc, out, err = rig.cli(*args)
    assert (rc, out) == (2, "") and "sdv-cockpit-orin: error: " in err and "usage:" in err, err
    assert rig.calls() == []


def test_l2_a_binary_installed_apart_from_the_tree_reads_the_tree_it_is_given(rig):
    apart = rig.at("/home/login/tools/bin/" + TARGET)
    apart.parent.mkdir(parents=True)
    shutil.copyfile(str(rig.bin), str(apart))
    apart.chmod(0o755)
    server, tree = ("server", "start", "--serial-file", SERIAL_FILE), ("--tree", DEPLOY)
    agent = ("agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", STATE_DIR, "--cpus", "3")
    for args in (server, ("server", "status")):
        refused(rig.cli(*args, binary=apart), "adb_image.json cannot be read as a JSON object in the deploy tree")
        assert rig.calls() == []
    refused(rig.cli(*agent, binary=apart), "the deploy tree holds no sdv/aaos/cockpit_agent.py")
    assert rig.cli(*server, *tree, binary=apart)[0] == 0
    assert "running from the pinned image" in rig.cli("server", "status", *tree, binary=apart)[1]
    assert rig.cli(*agent, *tree, binary=apart)[0] == 0
    unit = [c for c in rig.sudo() if c[0] == "systemd-run"][0]
    assert DEPLOY + "/sdv/aaos/cockpit_agent.py" in unit and unit[unit.index("--adb") + 1] == DEPLOY + "/sdv/aaos/orin-adb"


def test_l2_the_tree_that_is_given_holds_the_pin_and_a_server_of_another_image_is_refused(rig):
    other = rig.at("/home/login/other/sdv/aaos")
    shutil.copytree(str(rig.at(DEPLOY + "/sdv/aaos")), str(other))
    pins = json.loads((other / "adb_image.json").read_text(encoding="utf-8"))
    pins["image"]["id"] = "sha256:" + "0" * 64
    (other / "adb_image.json").write_text(json.dumps(pins), encoding="utf-8")
    rig.server()
    refused(rig.cli("server", "start", "--serial-file", SERIAL_FILE, "--tree", "/home/login/other"), "not the pinned adb image")
    assert rig.sudo() == []


@pytest.mark.parametrize("tree", ["opt/x", "/opt/../opt", "/home/login/gone", "/home/login/$X", "/home/login/to-odd"])
def test_l2_a_tree_that_is_no_plain_absolute_path_to_a_directory_is_refused(rig, tree):
    rig.at("/home/login/odd one").mkdir(parents=True)
    rig.at("/home/login/to-odd").symlink_to(rig.at("/home/login/odd one"))
    refused(rig.cli("server", "start", "--serial-file", SERIAL_FILE, "--tree", tree), "--tree is not a directory's plain absolute path")
    assert rig.calls() == []


def test_l2_the_state_directory_lies_in_neither_tree(rig):
    rig.at("/home/login/tree").mkdir(parents=True)
    shutil.copytree(str(rig.at(DEPLOY + "/sdv")), str(rig.at("/home/login/tree/sdv")))
    rig.at("/home/login/to-tree").symlink_to(rig.at("/home/login/tree"))
    for state, tree in (("/home/login/tree/sdv", "/home/login/to-tree"), (DEPLOY + "/sdv", "/home/login/tree")):
        refused(rig.cli("agent", "start", "--serial-file", SERIAL_FILE, "--state-dir", state, "--cpus", "3", "--tree", tree),
                "the state directory is in the deploy tree")
    assert rig.calls() == []


@pytest.mark.parametrize("path", ["pi5-serial", "/home/login/private/../private/pi5-serial", "/home/login/$X/pi5-serial"])
def test_l2_a_serial_file_named_by_another_path_than_a_plain_absolute_one_refuses(rig, path):
    refused(rig.cli("server", "start", "--serial-file", path), "the serial file's path is not a plain absolute path")
    assert rig.calls() == []


# ------------------------------------------------------------ L4: the server

def word_of(rig):
    p = rig.at(WORD_FILE)
    return p.read_text(encoding="ascii") if p.exists() else None


@pytest.mark.parametrize("cpuset", [None, "3,5"])
def test_l4_server_start_runs_vhal_orins_line_with_its_word_noted_before_and_waits_for_it(rig, vo, cpuset):
    if cpuset:
        rig.env["SDV_CONTAINER_CPUSET"] = cpuset
    rig.state["up_after"] = 3
    rc, out, err = rig.server_start()
    assert (rc, out, err) == (0, "sdv-cockpit-orin: the adb server sdv-aaos-adb runs, on a socket of its own\n", "")
    word = word_of(rig)
    assert word is not None and re.fullmatch(r"[0-9a-f]{16}\n", word)
    assert rig.at(WORD_FILE).stat().st_mode & 0o7777 == 0o600
    assert rig.state["word_at_run"] == [word, "0o600"], "noted before the server starts"
    (line,) = [c for c in rig.calls() if c[:2] == ["docker", "run"]]
    u = ADB_PIN["user"]
    base = vo.server_argv("docker", ADB_ID, word.strip(), u["uid"], u["gid"], u["home"], cpuset)
    assert line[1:] == vo.private_argv(base, u["home"])[1:]
    user, group = login()
    assert rig.sudo() == [["install", "-d", "-m", "0700", "-o", user, "-g", group, RUN_DIR]]
    assert rig.slept > 0 and sorted(os.listdir(rig.at(RUN_DIR))) == ["adb-server.lock", "adb-server.word"]
    for c in rig.calls():
        assert c[0] == "ip" or not any(ADDR in a for a in c), c


def test_l4_a_start_or_a_stop_beside_another_one_is_refused_and_touches_nothing(rig):
    import fcntl
    rig.at(RUN_DIR).mkdir(parents=True)
    rig.at(WORD_FILE).write_text("a" * 16 + "\n", encoding="ascii")
    rig.at(WORD_FILE).chmod(0o600)
    with open(rig.at(LOCK_FILE), "w", encoding="ascii") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        for got in (rig.server_start(), rig.cli("server", "stop")):
            refused(got, "another server start or server stop is running")
            assert word_of(rig) == "a" * 16 + "\n" and not [c for c in rig.calls() if c[1] in ("run", "stop", "rm")]
    assert rig.server_start()[0] == 0


def test_l4_a_server_that_came_up_after_the_look_keeps_its_word_and_no_second_one_starts(rig):
    """The other start wrote its word, brought its server up and ended while this one made the directory."""
    rig.at(RUN_DIR).mkdir(parents=True)
    rig.at(WORD_FILE).write_text("0" * 16 + "\n", encoding="ascii")
    rig.at(WORD_FILE).chmod(0o600)
    rig.state["appears"] = True
    refused(rig.server_start(), "an adb server came up meanwhile")
    assert word_of(rig) == "0" * 16 + "\n" and [c["id"] for c in rig.state["containers"]] == [OTHER_CID]
    assert not [c for c in rig.calls() if c[:2] == ["docker", "run"]]
    assert rig.cli("server", "stop")[0] == 0 and rig.state["containers"] == [] and word_of(rig) is None


def test_l4_two_starts_draw_two_words(rig):
    words = []
    for _ in range(2):
        assert rig.server_start()[0] == 0
        words.append(word_of(rig))
        assert rig.cli("server", "stop")[0] == 0
    assert words[0] != words[1]


def test_l4_a_running_pinned_server_is_reused_with_no_word_file_and_stop_leaves_it(rig):
    rig.server()
    rc, out, err = rig.server_start()
    assert (rc, out, err) == (0, "sdv-cockpit-orin: the adb server sdv-aaos-adb already runs from the pinned image: reused, and left "
                                 "running by server stop\n", "")
    assert word_of(rig) is None and rig.sudo() == [] and not [c for c in rig.calls() if c[:2] == ["docker", "run"]]
    rc, out, err = rig.cli("server", "stop")
    assert rc == 0 and out == "sdv-cockpit-orin: no word file: no server of this launcher's to stop\n", (out, err)
    assert rig.calls() == [] and len(rig.state["containers"]) == 1


def test_l4_a_second_start_says_that_server_stop_stops_this_launchers_own_server(rig):
    assert rig.server_start()[0] == 0
    word = word_of(rig)
    assert rig.server_start() == (0, "sdv-cockpit-orin: this launcher's adb server sdv-aaos-adb already runs from the pinned image: "
                                     "reused, and server stop stops it\n", "")
    assert word_of(rig) == word and len(rig.state["containers"]) == 1
    assert rig.cli("server", "stop") == (0, "sdv-cockpit-orin: the adb server is stopped and removed\n", "")
    assert rig.state["containers"] == [] and word_of(rig) is None


@pytest.mark.parametrize("word", ["a" * 16 + "\n", "not a word\n"])
def test_l4_a_word_file_that_does_not_name_the_running_server_leaves_it_another_starters(rig, word):
    """A word file left from before (or not of this launcher's) beside a server it does not label: stop leaves that server."""
    rig.server()
    rig.at(RUN_DIR).mkdir(parents=True)
    rig.at(WORD_FILE).write_text(word, encoding="ascii")
    rig.at(WORD_FILE).chmod(0o600)
    rc, out, _err = rig.server_start()
    assert rc == 0 and out.endswith("already runs from the pinned image: reused, and left running by server stop\n"), out
    rig.cli("server", "stop")
    assert len(rig.state["containers"]) == 1


def test_l4_server_stop_stops_its_words_server_by_id_never_by_name_and_deletes_the_file(rig):
    assert rig.server_start()[0] == 0
    word = (word_of(rig) or "").strip()
    other = {"id": OTHER_CID, "name": "sdv-aaos-adb", "word": "0" * 16, "image": ADB_ID, "state": "running"}
    rig.state["containers"].append(other)
    rc, out, err = rig.cli("server", "stop")
    assert (rc, out, err) == (0, "sdv-cockpit-orin: the adb server is stopped and removed\n", "")
    assert word_of(rig) is None and rig.state["containers"] == [other]
    find = ["docker", "ps", "-a", "-q", "--no-trunc", "--filter", "label=sdv.aaos.adb=" + word]
    assert rig.calls() == [find, ["docker", "stop", "-t", "10", CID], ["docker", "rm", "-f", CID], find]


def test_l4_server_stop_keeps_the_word_when_the_server_stays_or_docker_does_not_answer(rig):
    assert rig.server_start()[0] == 0
    for fault, why in (("rm_fails", "is still there"), ("ps_rc", "docker ps failed")):
        rig.state[fault] = 1
        rc, out, err = rig.cli("server", "stop")
        assert (rc, out) == (1, "") and why in err and word_of(rig) is not None, err
        rig.state[fault] = 0
    assert rig.cli("server", "stop")[0] == 0 and word_of(rig) is None


def test_l4_a_server_gone_by_itself_is_no_fault_of_the_stop(rig):
    assert rig.server_start()[0] == 0
    rig.state["containers"] = []
    assert rig.cli("server", "stop")[0] == 0 and word_of(rig) is None


@pytest.mark.parametrize("make", ["short", "upper", "two", "link", "fifo", "wide", "owner"])
def test_l4_a_word_file_that_is_not_this_launchers_stops_nothing(rig, make):
    d = rig.at(RUN_DIR)
    d.mkdir(parents=True)
    p = rig.at(WORD_FILE)
    if make == "link":
        (d / "w").write_text("a" * 16 + "\n", encoding="ascii")
        (d / "w").chmod(0o600)
        p.symlink_to(d / "w")
    elif make == "fifo":
        os.mkfifo(p, 0o600)
    else:
        p.write_text({"short": "abc\n", "upper": "A" * 16 + "\n", "two": ("a" * 16 + "\n") * 2}.get(make, "a" * 16 + "\n"), encoding="ascii")
        p.chmod(0o644 if make == "wide" else 0o600)
    if make == "owner":
        rig.env["SDV_COCKPIT_TEST_UID"] = str(os.getuid() + 1)
    refused(rig.cli("server", "stop"), "the server's word file is not this launcher's")
    assert rig.calls() == [] and os.path.lexists(p)


def test_l4_a_server_that_does_not_come_up_is_removed_with_its_word_and_the_wait_is_bounded(rig):
    rig.state["up_after"] = 10 ** 6
    refused(rig.server_start(), "the adb server did not come up within 10 s (its container running, its socket there)")
    assert word_of(rig) is None and rig.state["containers"] == [] and 10 <= rig.slept <= 10.5


def test_l4_a_docker_run_that_fails_leaves_no_container_and_no_word(rig):
    rig.state["docker_run_rc"] = 125
    refused(rig.server_start(), "the adb server did not start: docker run exited 125")
    assert word_of(rig) is None and rig.state["containers"] == []


def test_l4_a_docker_run_with_no_answer_keeps_the_word_for_a_container_still_to_come(rig):
    """The daemon may have the request already: a container made after the clean-up is still found by its word."""
    rig.state["docker_run_hangs"] = 1
    refused(rig.server_start(), "docker may still make the container: its word file is kept, and server stop tries again")
    word = (word_of(rig) or "").strip()
    assert re.fullmatch(r"[0-9a-f]{16}", word)
    rig.state["containers"] = [{"id": CID, "name": "sdv-aaos-adb", "word": word, "image": ADB_ID, "state": "running"}]
    assert rig.cli("server", "stop")[0] == 0 and rig.state["containers"] == [] and word_of(rig) is None


@pytest.mark.parametrize("at, word", [(ANY4, "0.0.0.0"), (LO4, "loopback")])
def test_l4_a_server_that_listens_on_the_port_is_removed(rig, at, word):
    rig.state["listens"] = [at]
    refused(rig.server_start(), "listens on port 5037 (%s)" % word)
    assert word_of(rig) is None and rig.state["containers"] == []


def test_l4_a_failed_start_whose_server_stays_keeps_the_word_for_a_later_stop(rig):
    rig.state.update(listens=[ANY4], rm_fails=1)
    rc, _out, err = rig.server_start()
    assert rc == 1 and "server stop tries again" in err and word_of(rig) is not None
    rig.state["rm_fails"] = 0
    assert rig.cli("server", "stop")[0] == 0 and rig.state["containers"] == [] and word_of(rig) is None


def test_l4_a_word_file_that_cannot_be_written_starts_no_server(rig):
    rig.at(WORD_FILE).mkdir(parents=True)
    refused(rig.server_start(), "the server's word file cannot be written")
    assert rig.state["containers"] == [] and not [c for c in rig.calls() if c[:2] == ["docker", "run"]]


@pytest.mark.parametrize("make, why", [
    (lambda r: r.state.update(image_platform=""), "the adb image is not here by its pinned ID as linux/arm64"),
    (lambda r: r.state.update(image_platform="linux/amd64"), "the adb image is not here by its pinned ID as linux/arm64"),
    (lambda r: r.listen([LO4]), "something listens on port 5037 (loopback)"),
    (lambda r: r.server(state="exited", listens=()), "is there but not running (exited)"),
    (lambda r: r.server(image="sha256:" + "ee" * 32), "is not the pinned adb image"),
    (lambda r: r.server(listens=(ANY4,)), "listens on port 5037"), (lambda r: r.server(socket=False), "has no socket"),
])
def test_l4_server_start_refuses_before_anything_starts(rig, make, why):
    make(rig)
    refused(rig.server_start(), why)
    assert rig.sudo() == [] and word_of(rig) is None and not [c for c in rig.calls() if c[:2] == ["docker", "run"]]


def test_l4_server_status_reads_and_changes_nothing(rig):
    def status():
        rc, out, err = rig.cli("server", "status")
        assert not [c for c in rig.calls() if c[0] == "sudo" or c[1] in ("run", "stop", "rm")]
        return rc, out + err
    head = "sdv-cockpit-orin: sdv-aaos-adb "
    assert status() == (0, head + "is not there\n")
    rig.server()
    assert status() == (0, head + "is running from the pinned image, on a socket of its own\n")
    rig.server(image="sha256:" + "ee" * 32)
    assert status() == (0, head + "is running, not from the pinned image\n")
    rig.server(state="exited", listens=())
    assert status() == (0, head + "is exited\n")
    rig.server(listens=(LAN4,))
    rc, text = status()
    assert rc == 1 and "listens on port 5037" in text
    rig.server(socket=False)
    assert status() == (0, head + "is running from the pinned image, with no socket of its own\n")
    rig.state["ps_rc"] = 1
    assert status()[0] == 1


# ------------------------------------------------------------ L5: the unit's end

def test_l4_a_deploy_tree_at_a_path_that_is_not_plain_is_refused(rig):
    odd = rig.at("/opt/dep loy/bin/" + TARGET)
    odd.parent.mkdir(parents=True)
    shutil.copyfile(str(rig.bin), str(odd))
    odd.chmod(0o755)
    refused(rig.cli("server", "status", binary=odd), "it runs from the deploy tree's bin/, at a plain absolute path")
    assert rig.calls() == []


def test_l4_server_stop_gives_docker_stop_its_grace_before_the_removal(rig):
    """docker stop may take longer than a query's own time bound but less than its grace: it is waited for, then the rm."""
    assert rig.server_start()[0] == 0
    rig.state["stop_takes"] = 2
    assert rig.cli("server", "stop") == (0, "sdv-cockpit-orin: the adb server is stopped and removed\n", "")
    assert rig.state["stop_done"] is True and rig.state["containers"] == [] and word_of(rig) is None
    assert [c[1] for c in rig.calls() if c[0] == "docker"] == ["ps", "stop", "rm", "ps"]


@pytest.mark.parametrize("unit", ["active", "activating", "deactivating", "reloading", "failed", "odd-word"])
def test_l5_agent_stop_goes_through_sudo_and_reads_back_inactive(rig, unit):
    """Whatever state the unit is in but inactive, it is stopped through sudo and read back."""
    rig.state["unit"] = unit
    assert rig.cli("agent", "stop") == (0, "sdv-cockpit-orin: unit %s is inactive\n" % UNIT, "")
    state = ["systemctl", "is-active", UNIT]
    assert rig.calls() == [state, ["sudo", "-n", "systemctl", "stop", UNIT], state]
    assert rig.cli("agent", "stop")[0] == 0 and rig.sudo() == [], "nothing to stop: no sudo call"


def test_l5_a_stop_that_fails_or_leaves_the_unit_exits_one(rig):
    rig.state.update(unit="active", stop_rc=1)
    rc, out, err = rig.cli("agent", "stop")
    assert (rc, out) == (1, "") and "systemctl stop failed (exit 1)" in err
    rig.state.update(stop_rc=0, after_stop="deactivating")
    rc, out, err = rig.cli("agent", "stop")
    assert (rc, out, err) == (1, "", "sdv-cockpit-orin: unit %s is deactivating\n" % UNIT)


@pytest.mark.parametrize("unit", ["active", "inactive", "failed"])
def test_l5_agent_status_prints_the_units_state_only(rig, unit):
    rig.state["unit"] = unit
    assert rig.cli("agent", "status") == (0, unit + "\n", "")
    assert rig.calls() == [["systemctl", "is-active", UNIT]]
    rig.state["unit"] = "odd 192.0.2.7"
    assert rig.cli("agent", "status") == (1, "", "sdv-cockpit-orin: unit %s is in a state not understood\n" % UNIT)
