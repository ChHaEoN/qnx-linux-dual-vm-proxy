"""vhal_launch.py -- the AAOS emulator bridge's launcher, form A: the tap in the recorder image piped into the sink (sdv/aaos).

Standard library only; run in WSL with its own python3 (the bridge specification is in the project's design notes):

    python3 sdv/aaos/vhal_launch.py --beside demo|lab [--form F] [--serial S] [--adb PATH] [--meta FILE] [--instance K]
                                    [--per-tick-shell] [--print]

It checks the rule of where the bridge runs, then starts the sink and, once the sink's start checks have passed, one
container, the tap, whose stdout is piped into the sink:

    docker run --rm --pull never --name sdv-aaos-tap --label sdv.aaos.tap=NONCE --label sdv.aaos.launcher=WHO
        --network host <the stack's COMMON flags> --read-only --user UID:GID -v <sdv/aaos/vhal_tap.py>:/vhal_tap.py:ro --entrypoint python <recorder
        image ID> /vhal_tap.py 127.0.0.1:PORT  |  python3 sdv/aaos/vhal_sink.py --serial S ...

NONCE is a random hexadecimal word drawn for each launch: it marks the container as this launcher's own. WHO names the launcher's
process (launcher_word), so that the next one can tell a tap that was left behind.

The recorder image is the stack's own (images.json local.kuksa-csv-provider-recorder): its tag is read from
sdv/stack/images.json and its ID from Docker by that tag, as stack.py's build reads it, and the tap runs by that ID. The
launcher builds, pulls and changes no image. The flags are the stack's for every container (COMMON, which a test holds
equal to stack.py's: every capability dropped, no-new-privileges, a bounded log, a memory cap equal to its swap cap),
with a read-only root and the host user, as the twin connector runs, the host's network namespace, where the
databroker listens on 127.0.0.1, no published port, and one mount, the tap file, read-only. PORT is the stack's 55555,
or a fleet instance's FLEET_BROKER_PORT_BASE + K with --instance K. The pipe is an OS pipe between two child processes
of this launcher, never through PowerShell. --print prints the pipe as one bash line, to be read, and starts nothing:
the line is not for running by hand, since run so it orders nothing (the tap starts before the sink's checks), stops
no container that a sink which has ended leaves subscribed, and checks no rule at the time it is run.

THE RULE (the CARLA check included). The bridge never runs beside an exit test, a step-3 run, a record run or a latency
run, only beside a demo or a lab replay, and never while a CARLA 0.10.0 server runs on Windows. The launcher checks it
for the live mode it starts, once, at its start; the sink's file mode and a sink run by hand check nothing of it: there
the rule, the CARLA check included, is the operator's. Refused, each before anything starts, in this order:
  - not Linux (the launcher runs in WSL, so that no pipe goes through PowerShell);
  - --beside anything but demo or lab (the operator names what the bridge runs beside; nothing else can tell a replay
    meant for a record from a demo replay);
  - root as the host user;
  - no docker, or no tasklist.exe through interop, on PATH;
  - a Windows process whose image name starts with Carla (a server of either version, its launcher included, as
    sdv/carla/gpucheck.py reads them), or a tasklist read that fails or lists nothing;
  - a process (read from /proc) of a run the rule names: step3.py (a step-3 run), stack.py exit-test (an exit test),
    an argument --record (a record run's tooling), a qemu-system-* process (a QNX guest: a latency run, or a step-3
    run's guest monitor);
  - a container already named sdv-aaos-tap, but for one whose own launcher has provably ended (it was killed before it could
    stop its tap): that one is removed. The label sdv.aaos.launcher names the launcher by the boot, the PID namespace, the pid
    and the start time, and a tap without it, or one whose launcher cannot be looked for, refuses the start;
  - the databroker running where the host's loopback does not reach it (the dumpfile feed: loopback only, as the twin connector
    refuses it);
  - no recorder image by its tag, or an ID that is not a sha256 digest.
The checks are made once, at the start; a run started later is not seen.

THE FORM. `--form emulator` (the default; SERIAL by default emulator-5554) or `--form board` (vhal_form.py), which
takes `--serial HOST:PORT` only; a serial of neither kind, one the form does not take, or one at an IPv4 address with
no `--form` (vhal_form.resolve), is a usage error (exit 2) before any check. `--meta FILE` is optional in both forms
and handed to the sink when given; a form that needs it (neither form does) without it is a usage error too. The board
form while a value of its table is unset is refused (exit 1) before any check, and so no container starts. The form
and the serial are handed to the sink (`--form` only for the board or for a serial at an IPv4 address, so the
emulator's own line is unchanged). Which network the address is on (never the home Wi-Fi) is the
operator's: no check here can tell.

THE START. The sink starts first, with `--ready-fd N`: it writes one byte on that pipe once its start checks (adb, the
device, root, the boot, the VHAL, the `--get` of each supported row) have passed. A sink that refuses closes it
unwritten, and no container starts. Only then is the tap started, its stdout the pipe into the sink's stdin.

THE END. SIGTERM, SIGINT and SIGHUP are passed on to the sink and the tap as SIGTERM (handlers set before either
starts; a signal before the tap starts means it never does). The launcher waits for the sink; then it stops the tap
(SIGTERM; the docker CLI passes it on, and --rm removes the container), and a container of its own (by its NONCE label,
never by the name) still there afterwards is stopped and removed by its ID. Exit status: the sink's; 1 when the sink
ended with 0 but the tap had ended by itself with another status (Docker refused the line, say); 1 on a refusal; 2 on
a usage error.

Does not demonstrate: that the checks see every run the rule names (a replay meant to become a record looks like a demo
replay to them: --beside is the operator's word), that Docker accepts the line (the tests read it as text), or any
timing.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, IO, List, Optional, Sequence, Tuple

sys.dont_write_bytecode = True     # no __pycache__ beside the module it imports
import vhal_form as vf  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
IMAGES = REPO / "sdv" / "stack" / "images.json"
TAP_FILE = HERE / "vhal_tap.py"
SINK_FILE = HERE / "vhal_sink.py"

RECORDER = "kuksa-csv-provider-recorder"            # images.json local.<this>: the stack's recorder image
TAP_NAME = "sdv-aaos-tap"
TAP_LABEL = "sdv.aaos.tap"
LAUNCHER_LABEL = "sdv.aaos.launcher"            # launcher_word(): which process started the tap
LAUNCHER_RE = re.compile(r"([0-9a-f-]{36})\.([0-9]{1,20})\.([1-9][0-9]{0,9})\.([0-9]{1,20})\Z")
BROKER_HOST, BROKER_PORT = "127.0.0.1", 55555        # stack.py's
FLEET_BROKER_PORT_BASE = 55560                       # stack.py's: instance k's databroker on base + k
DATABROKER = "sdv-stack-databroker"                  # stack.py's container name; an instance's carries -f<k>
COMMON = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-opt", "max-size=10m",
          "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "512"]  # stack.py's COMMON; sdv/cpp/lib/vhal.cpp has the same
BESIDE = ("demo", "lab")
RULE = ("the bridge never runs beside an exit test, a step-3 run, a record run or a latency run: only beside a demo or "
        "a lab replay (--beside demo or --beside lab)")
QUERY_S = 30.0         # design: one docker or tasklist query
STOP_WAIT_S = 15.0     # design: the tap's end after SIGTERM, before it is killed
DOCKER_STOP_S = 10     # design: docker stop's grace for a tap container left behind
IMAGE_ID_RE = re.compile(r"sha256:[0-9a-f]{64}\Z")
CONTAINER_ID_RE = re.compile(r"[0-9a-f]{12,64}\Z")
NONCE_RE = re.compile(r"[0-9a-f]{16}\Z")
FORWARDED = tuple(s for s in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGHUP", None)) if s is not None)

Runner = Callable[[Sequence[str], float], Tuple[int, str]]


class LaunchRefused(Exception):
    """The launch is refused; nothing has started."""


def _run(argv: Sequence[str], timeout: float) -> Tuple[int, str]:
    p = subprocess.run(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout, check=False)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def _printable(text: str) -> str:
    return "".join(c if " " <= c <= "~" else "?" for c in text)[:200]


# --- the line ----------------------------------------------------------------------------------------------------

def broker_port(instance: Optional[int]) -> int:
    return BROKER_PORT if instance is None else FLEET_BROKER_PORT_BASE + instance


def databroker_name(instance: Optional[int]) -> str:
    return DATABROKER if instance is None else "%s-f%d" % (DATABROKER, instance)


def recorder_tag(images: Path = IMAGES) -> str:
    try:
        doc = json.loads(Path(images).read_bytes())
        tag = doc["local"][RECORDER]["tag"]
    except (OSError, ValueError, KeyError, TypeError):
        raise LaunchRefused("images.json (%s) names no tag for the recorder image %s" % (images, RECORDER)) from None
    if not isinstance(tag, str) or not tag:
        raise LaunchRefused("images.json (%s) names no tag for the recorder image %s" % (images, RECORDER))
    return tag


def new_nonce() -> str:
    return secrets.token_hex(8)


VSS_AUTH_NAME = "aaos-tap"        # the tap's row in sdv/vssauth/access.py


def _start_time(proc_root: Any, pid: int) -> Optional[int]:
    """The start of process `pid` in clock ticks since the boot, None when there is no such process; OSError or ValueError when
    /proc does not say."""
    try:
        text = Path(proc_root, str(pid), "stat").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = text.rpartition(")")[2].split()             # from field 3, the state; the name in brackets may hold spaces
    return None if fields[0] in ("Z", "X") else int(fields[19])


def launcher_word(proc_root: Any = "/proc", pid: Optional[int] = None) -> Optional[str]:
    """This process as nobody else ever is: the boot's id, the PID namespace, the pid and the start time. None when /proc does not
    say all of it: the tap then carries no such label, and no launcher will ever take it away."""
    pid = os.getpid() if pid is None else pid
    try:
        boot = Path(proc_root, "sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        word = "%s.%d.%d.%s" % (boot, os.stat(str(Path(proc_root, "self/ns/pid"))).st_ino, pid, _start_time(proc_root, pid))
    except (OSError, ValueError, IndexError):
        return None
    return word if LAUNCHER_RE.match(word) else None


def launcher_gone(word: str, proc_root: Any = "/proc") -> bool:
    """Whether the launcher of `word` is known to have ended: named in this boot and this PID namespace, where process 1 can be
    read, so that /proc hides nobody, and no process has its pid and its start time. Anything else is not known, so not gone."""
    own, was = launcher_word(proc_root), LAUNCHER_RE.match(word)
    if own is None or was is None or own.split(".")[:2] != [was.group(1), was.group(2)]:
        return False
    try:
        return _start_time(proc_root, 1) is not None and _start_time(proc_root, int(was.group(3))) != int(was.group(4))
    except (OSError, ValueError, IndexError):
        return False


def tap_argv(docker: str, image_id: str, uid: int, gid: int, port: int, tap_file: str, nonce: str,
             vss_auth: Optional[str] = None, started_by: Optional[str] = None, name: str = TAP_NAME, label: str = TAP_LABEL) -> List[str]:
    if not NONCE_RE.match(nonce):
        raise ValueError("a nonce is 16 hexadecimal digits")
    mounts: List[str] = []
    launcher: List[str] = []
    if vss_auth is not None:            # sdv/vssauth/vss_auth.py's client_args, by the same names (a test holds them equal)
        mounts = ["--mount", "type=bind,src=%s/%s,dst=/vss-auth/own,readonly" % (vss_auth, VSS_AUTH_NAME),
                  "-e", "SDV_VSS_TOKEN_FILE=/vss-auth/own/token",
                  "--mount", "type=bind,src=%s/bin/token_run.py,dst=/vss-auth/token_run.py,readonly" % vss_auth]
        launcher = ["/vss-auth/token_run.py"]
    return ([docker, "run", "--rm", "--pull", "never", "--name", name, "--label", "%s=%s" % (label, nonce)]
            + ([] if started_by is None else ["--label", "%s=%s" % (LAUNCHER_LABEL, started_by)])
            + ["--network", "host"]
            + COMMON
            + ["--read-only", "--user", "%d:%d" % (uid, gid), "-v", "%s:/vhal_tap.py:ro" % tap_file]
            + mounts + ["--entrypoint", "python", image_id] + launcher + ["/vhal_tap.py", "%s:%d" % (BROKER_HOST, port)])


def vss_auth_dir() -> Optional[str]:
    """The token deployment SDV_VSS_AUTH names (sdv/vssauth), or None when it is unset; refused when the tap's token, the
    databroker's certificate or the launcher is not in it."""
    directory = os.environ.get("SDV_VSS_AUTH")
    if directory is None:
        return None
    if not re.fullmatch(r"(?:/[A-Za-z0-9_.@-]+)+", directory):
        raise LaunchRefused("SDV_VSS_AUTH is not a plain absolute path")
    for name in (VSS_AUTH_NAME + "/token", VSS_AUTH_NAME + "/broker.pem", "bin/token_run.py"):
        path = Path(directory, name)
        if not path.is_file() or path.stat().st_size == 0:
            raise LaunchRefused("SDV_VSS_AUTH: %s is missing or empty in the deployment (sdv/vssauth/vss_auth.py)" % name)
    return directory


def sink_argv(python: str, sink_file: str, serial: str, adb: Optional[str], meta: Optional[str], per_tick: bool,
              form: str = "emulator") -> List[str]:
    argv = [python, sink_file, "--serial", serial]
    if adb:
        argv += ["--adb", adb]
    if meta:
        argv += ["--meta", meta]
    if per_tick:
        argv.append("--per-tick-shell")
    if form != "emulator" or vf.needs_form(serial):      # the emulator's own line stays unchanged
        argv += ["--form", form]
    return argv


# --- the checks --------------------------------------------------------------------------------------------------

def check_beside(beside: str) -> None:
    if beside not in BESIDE:
        raise LaunchRefused("--beside %r: %s" % (_printable(beside), RULE))


def carla_processes(tasklist_csv: str) -> List[str]:
    """The image names starting Carla (any case) in tasklist's CSV output."""
    return [n for n in _tasklist_names(tasklist_csv) if n.lower().startswith("carla")]


def _tasklist_names(text: str) -> List[str]:
    names = []
    for row in csv.reader(text.splitlines()):
        if len(row) >= 2 and row[1].strip().isdigit():
            names.append(row[0])
    return names


def check_windows(run: Runner, tasklist: str) -> None:
    """The CARLA check: no CARLA server on Windows. A read that fails, or lists no process, refuses."""
    try:
        rc, text = run([tasklist, "/FO", "CSV", "/NH"], QUERY_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise LaunchRefused("tasklist.exe failed (%s): the CARLA check cannot be made"
                            % exc.__class__.__name__) from None
    if rc != 0:
        raise LaunchRefused("tasklist.exe exited %d (%s): the CARLA check cannot be made"
                            % (rc, _printable(" ".join(text.split()))))
    if not _tasklist_names(text):
        raise LaunchRefused("tasklist.exe listed no process: the CARLA check cannot be made")
    found = carla_processes(text)
    if found:
        raise LaunchRefused("a CARLA server process runs on Windows (%s): never beside it"
                            % ", ".join(_printable(n) for n in found))


def _why(argv: List[str]) -> Optional[str]:
    names = [os.path.basename(a) for a in argv]
    if names and names[0].startswith("qemu-system-"):
        return "a QEMU guest (a latency run, or a step-3 run's guest monitor)"
    if "step3.py" in names:
        return "a step-3 run (step3.py)"
    if "stack.py" in names and "exit-test" in argv:
        return "an exit test (stack.py exit-test)"
    if any(a == "--record" or a.startswith("--record=") for a in argv):
        return "a record run (an argument --record)"
    return None


def scan_processes(proc_root: Any = "/proc", own_pid: Optional[int] = None) -> List[Tuple[int, str]]:
    """(pid, why) for each process of a run the rule names; a process that cannot be read is passed over."""
    own = os.getpid() if own_pid is None else own_pid
    found = []
    root = Path(proc_root)
    for d in sorted(root.iterdir(), key=lambda p: p.name):
        if not d.name.isdigit() or int(d.name) == own:
            continue
        try:
            raw = (d / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        why = _why(argv)
        if why is not None:
            found.append((int(d.name), why))
    return found


def check_processes(proc_root: Any, own_pid: Optional[int] = None) -> None:
    found = scan_processes(proc_root, own_pid)
    if found:
        raise LaunchRefused("%s: %s" % ("; ".join("%s, pid %d" % (why, pid) for pid, why in found), RULE))


def tap_containers(run: Runner, docker: str) -> List[str]:
    rc, text = run([docker, "ps", "-a", "--filter", "name=" + TAP_NAME, "--format", "{{.Names}}"], QUERY_S)
    if rc != 0:
        raise LaunchRefused("docker ps failed (%s)" % _printable(" ".join(text.split())))
    return [n for n in text.split() if n == TAP_NAME]


def clear_left_tap(run: Runner, docker: str, proc_root: Any, err: IO[str]) -> None:
    """A tap whose own launcher was killed before it could stop it is removed, by its ID. Any other tap refuses the start."""
    if not tap_containers(run, docker):
        return
    rc, text = run([docker, "ps", "-a", "--no-trunc", "--filter", "name=" + TAP_NAME, "--filter", "label=" + LAUNCHER_LABEL,
                    "--format", '{{.ID}} {{.Names}} {{.Label "%s"}}' % LAUNCHER_LABEL], QUERY_S)
    for row in (line.split() for line in text.splitlines()) if rc == 0 else ():
        if len(row) == 3 and row[1] == TAP_NAME and CONTAINER_ID_RE.match(row[0]) and launcher_gone(row[2], proc_root):
            print("vhal_launch: the tap container %s is left from a launcher that has ended: stopping and removing it" % row[0][:12],
                  file=err, flush=True)
            run([docker, "stop", "-t", str(DOCKER_STOP_S), row[0]], QUERY_S + DOCKER_STOP_S)
            run([docker, "rm", "-f", row[0]], QUERY_S)
    if tap_containers(run, docker):
        raise LaunchRefused("a container named %s is already there, and its launcher is not known to have ended (another tap?): "
                            "remove it first" % TAP_NAME)


def own_containers(run: Runner, docker: str, nonce: str) -> List[str]:
    """The IDs of the containers that carry this launch's label: its own, never another launcher's."""
    rc, text = run([docker, "ps", "-a", "-q", "--no-trunc", "--filter", "label=%s=%s" % (TAP_LABEL, nonce)], QUERY_S)
    if rc != 0:
        raise LaunchRefused("docker ps failed (%s)" % _printable(" ".join(text.split())))
    return [w for w in text.split() if CONTAINER_ID_RE.match(w)]


def check_broker_namespace(run: Runner, docker: str, instance: Optional[int]) -> None:
    name = databroker_name(instance)
    rc, text = run([docker, "container", "inspect", "-f", "{{.HostConfig.NetworkMode}}", name], QUERY_S)
    if rc != 0:
        return                      # no databroker yet: the tap waits for it
    mode = text.strip()
    if mode not in ("host", name + "-net"):          # the second is its own of `stack.py up --standing`, its port published on this host's loopback
        raise LaunchRefused("the databroker %s runs in network mode %r, not the host's: the dumpfile feed has loopback "
                            "only, and the bridge refuses it" % (name, _printable(mode)))


def recorder_id(run: Runner, docker: str, tag: str) -> str:
    rc, text = run([docker, "image", "inspect", "-f", "{{.Id}}", tag], QUERY_S)
    iid = text.strip()
    if rc != 0 or not IMAGE_ID_RE.match(iid):
        raise LaunchRefused("the recorder image %s is not here by an ID (%s): stack.py builds it; the launcher builds "
                            "nothing" % (tag, _printable(" ".join(text.split()))))
    return iid


# --- the run -----------------------------------------------------------------------------------------------------

def _signal_all(procs: Sequence[Any]) -> None:
    for p in procs:
        try:
            p.send_signal(signal.SIGTERM)
        except OSError:
            pass


def _stop(p: Any) -> None:
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def run_pipe(tap: List[str], sink: List[str], popen: Callable[..., Any], run: Runner, docker: str, nonce: str,
             install_signals: bool, err: IO[str], pipe: Callable[[], Tuple[int, int]] = os.pipe) -> int:
    """The sink first, the tap once the sink's start checks have passed; the end, the clean-up and the exit status."""
    started: List[Any] = []
    stopping: List[int] = []

    def forward(signum: int, _frame: Any) -> None:
        stopping.append(signum)
        _signal_all(list(started))
    old = {}
    if install_signals:
        for s in FORWARDED:
            old[s] = signal.signal(s, forward)
    tap_p: Any = None
    tap_rc: Optional[int] = None
    try:
        data_r, data_w = pipe()
        ready_r, ready_w = pipe()
        try:
            sink_p = popen(sink + ["--ready-fd", str(ready_w)], stdin=data_r, pass_fds=(ready_w,))
        except BaseException:
            for fd in (data_r, data_w, ready_r, ready_w):
                os.close(fd)
            raise
        os.close(data_r)
        os.close(ready_w)
        started.append(sink_p)
        if stopping:
            _signal_all([sink_p])
        try:
            ready = os.read(ready_r, 1) == b"1"
        finally:
            os.close(ready_r)
        try:
            if ready and not stopping:
                tap_p = popen(tap, stdin=subprocess.DEVNULL, stdout=data_w)
                started.append(tap_p)
                if stopping:
                    _signal_all([tap_p])
        except BaseException:
            _signal_all([sink_p])
            raise
        finally:
            os.close(data_w)        # the sink sees the end of its input when the tap ends, or at once without one
        rc = int(sink_p.wait())
    finally:
        if tap_p is not None:
            tap_rc = tap_p.poll()   # not None: the tap ended by itself, before the launcher stopped it
            _stop(tap_p)
            try:
                for cid in own_containers(run, docker, nonce):
                    print("vhal_launch: the tap container %s is still there: stopping and removing it" % cid[:12], file=err)
                    run([docker, "stop", "-t", str(DOCKER_STOP_S), cid], QUERY_S + DOCKER_STOP_S)
                    run([docker, "rm", "-f", cid], QUERY_S)
            except (LaunchRefused, OSError, subprocess.SubprocessError) as exc:
                print("vhal_launch: could not check for a tap container left behind: %s" % exc, file=err)
        for s, h in old.items():
            signal.signal(s, h)
    if tap_rc is not None and tap_rc != 0:
        print("vhal_launch: the tap ended by itself with status %d" % tap_rc, file=err, flush=True)
        if rc == 0:
            return 1
    return rc


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vhal_launch.py", description="The AAOS emulator bridge's launcher, form A (sdv/aaos).")
    ap.add_argument("--beside", required=True, help="what the bridge runs beside: demo or lab (%s)" % RULE)
    ap.add_argument("--form", choices=vf.FORMS, default=None,
                    help="the sink's form: emulator (the default for an emulator's serial) or board; a serial at an IPv4 "
                         "address needs it named")
    ap.add_argument("--serial", default=None,
                    help="the adb serial: the emulator's (default emulator-5554) or HOST:PORT; the board form needs HOST:PORT")
    ap.add_argument("--adb", default=None, help="adb's path, handed to the sink")
    ap.add_argument("--meta", default=None, help="the image's types-meta JSON, handed to the sink")
    ap.add_argument("--instance", type=int, default=None, help="a fleet instance's databroker (port %d + K)" % FLEET_BROKER_PORT_BASE)
    ap.add_argument("--per-tick-shell", action="store_true", help="the sink's per-tick adb shell")
    ap.add_argument("--print", action="store_true", help="print the pipe as one bash line, to be read, and start nothing")
    return ap


def main(argv: Optional[Sequence[str]] = None, run: Optional[Runner] = None, popen: Optional[Callable[..., Any]] = None,
         proc_root: Any = "/proc", system: Callable[[], str] = platform.system,
         ids: Optional[Callable[[], Tuple[int, int]]] = None, which: Callable[[str], Optional[str]] = shutil.which,
         out: Optional[IO[str]] = None, err: Optional[IO[str]] = None, install_signals: bool = True,
         nonce: Callable[[], str] = new_nonce) -> int:
    ap = parser()
    args = ap.parse_args(argv)
    if args.instance is not None and args.instance < 0:
        ap.error("--instance K: a fleet instance is 0 or more")
    try:
        args.form, args.serial = vf.resolve(args.form, args.serial, "emulator-5554")
    except vf.FormRefused as exc:
        ap.error(str(exc))
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    try:
        form = vf.form_named(args.form)
    except vf.FormRefused as exc:
        print("vhal_launch: refused: %s" % exc, file=err, flush=True)
        return 1
    if form.needs_meta and args.meta is None:
        ap.error("--form %s needs --meta FILE, the %s build's own vehicle-types-meta.json" % (form.name, form.name))
    run = run or _run
    popen = popen or subprocess.Popen
    try:
        if system() != "Linux":
            raise LaunchRefused("run it in WSL's bash: the pipe from the tap to the sink never goes through PowerShell")
        check_beside(args.beside)
        uid, gid = ids() if ids is not None else (os.getuid(), os.getgid())
        if uid == 0:
            raise LaunchRefused("run it as the host user, never root: the tap runs as the host user")
        docker = which("docker")
        if docker is None:
            raise LaunchRefused("docker not found on PATH")
        tasklist = which("tasklist.exe")
        if tasklist is None:
            raise LaunchRefused("tasklist.exe not found on PATH (WSL interop): the CARLA check cannot be made")
        check_windows(run, tasklist)
        check_processes(proc_root)
        clear_left_tap(run, docker, proc_root, err)
        check_broker_namespace(run, docker, args.instance)
        image_id = recorder_id(run, docker, recorder_tag())
        auth = vss_auth_dir()
    except LaunchRefused as exc:
        print("vhal_launch: refused: %s" % exc, file=err, flush=True)
        return 1
    word = nonce()
    tap = tap_argv(docker, image_id, uid, gid, broker_port(args.instance), str(TAP_FILE), word, auth, launcher_word(proc_root))
    sink = sink_argv(sys.executable, str(SINK_FILE), args.serial, args.adb, args.meta, args.per_tick_shell, args.form)
    if args.print:
        print(shlex.join(tap) + " | " + shlex.join(sink), file=out, flush=True)
        print("vhal_launch: the line is for reading, not for running by hand: run so, the tap starts before the sink's "
              "checks, a tap whose sink has ended stays subscribed, and the rule is not checked again", file=err, flush=True)
        return 0
    return run_pipe(tap, sink, popen, run, docker, word, install_signals, err)


if __name__ == "__main__":
    sys.exit(main())
