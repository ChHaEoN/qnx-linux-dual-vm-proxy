"""The shared measurement controls in orin-native/gpu-concurrency/lib-measure.sh.

These pin the one rule that file exists to enforce -- a control is APPLIED AND
VERIFIED, RECORDED AS ABSENT, or the run REFUSES; never skipped in silence --
against fake sysfs trees and fake result files, so no board is needed.

The tests are organised by failure mode, so a regression names the defect
it has brought back.

Each test was also checked the other way: the property must FAIL against the
code it replaced. A test that only passes proves nothing.

"sdv Phase 2", "WP5" and "kind4-spec" name a phase, a package and a wire
specification of the project's design notes.

KVM here boots our startup-qemu-virt; this is not a QNX-supported
configuration, and no timing claim attaches to the boot.
"""
import itertools
import json
import re
import os
import shutil
import subprocess
import textwrap
import time

import pytest

HERE = os.path.dirname(__file__)
LIB = os.environ.get("MEASURE_LIB") or os.path.join(
    HERE, "..", "orin-native", "gpu-concurrency", "lib-measure.sh")
PROBE = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "latency_probe.py")
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")


def _posix(p):
    return os.path.abspath(p).replace("\\", "/")


def _stub(path, body):
    """An executable `#!/usr/bin/env bash` script with LF endings, whatever the host."""
    with open(path, "w", newline="\n") as f:
        f.write("#!/usr/bin/env bash\n" + body + "\n")
    os.chmod(path, 0o755)


def _sysfs(tmp_path, governors):
    root = tmp_path / "cpu"
    for i, gov in enumerate(governors):
        d = root / ("cpu%d" % i) / "cpufreq"
        d.mkdir(parents=True, exist_ok=True)
        (d / "scaling_governor").write_text(gov + "\n")
        (d / "scaling_cur_freq").write_text("1344000\n")
    if not governors:
        # exist_ok: a test may call _run more than once in one tmp_path. The
        # first such test only ran where gcc exists -- CI -- and failed there.
        (root / "cpu0").mkdir(parents=True, exist_ok=True)
    return root


def _stub_sudo(tmp_path, body):
    """A `sudo` on PATH that does `body` instead of escalating, plus a `python3`.

    The python3 shim exists because the library shells out to python3 for its
    JSON checks, and under Git Bash on Windows `python3` resolves to the
    Microsoft Store placeholder. CI, the Orin and a1.metal all have a real one.
    The shim points at the interpreter running the tests, so the checks run for
    real everywhere. (Without it the library fails CLOSED -- it refuses the run
    -- which is the right behaviour but not what these tests are about.)
    """
    import sys
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    s = b / "sudo"
    s.write_text("#!/usr/bin/env bash\n" + body + "\n")
    s.chmod(0o755)
    py = b / "python3"
    py.write_text('#!/usr/bin/env bash\nexec "%s" "$@"\n' % _posix(sys.executable))
    py.chmod(0o755)
    return b


def _run(tmp_path, snippet, governors=(), sudo='exec "$@"', only=None, strict=False):
    """`only`: directories that make up PATH beside the stub bin (the host's PATH is NOT
    inherited), so a test can say which tools exist. `strict`: set -euo pipefail, as
    launch-qnx-kvm-bridged.sh runs the library."""
    sysfs = _sysfs(tmp_path, list(governors))
    sudo_bin = _stub_sudo(tmp_path, sudo)
    env = dict(os.environ)
    env["SYSFS_CPU"] = _posix(sysfs)
    # A stamp reads the host's process table, /sys/module and systemd (2026-09-30) and
    # refuses while dockerd runs outside cores 3,5 or docker.socket is active: a test
    # that writes one must not see the CI runner's dockerd, nor its systemctl. Neither
    # tree exists here and the default systemctl knows no unit (every word "unknown"); a
    # test wanting a fake host assigns PROC_ROOT / SYS_ROOT in its snippet, like the
    # guest-identity tests, and writes its own systemctl (_platform does).
    env["PROC_ROOT"] = _posix(tmp_path / "noproc")
    env["SYS_ROOT"] = _posix(tmp_path / "nosys")
    if only is None:
        if not (sudo_bin / "systemctl").exists():
            _stub(sudo_bin / "systemctl", "exit 1")
        env["PATH"] = _posix(sudo_bin) + os.pathsep + env.get("PATH", "")
    else:
        env["PATH"] = os.pathsep.join([_posix(sudo_bin)] + [_posix(p) for p in only])
    script = textwrap.dedent("""
        set %s
        . "%s"
        %s
    """) % ("-euo pipefail" if strict else "-u", _posix(LIB), snippet)
    r = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True)
    r.sysfs = sysfs
    return r


# ============================================================ the governor

def test_governor_present_is_pinned_and_verified(tmp_path):
    r = _run(tmp_path, 'm_governor_pin; echo "STATE=$GOV_STATE BEFORE=$PRE_GOV"', ["schedutil"] * 6)
    assert r.returncode == 0, r.stderr
    assert "STATE=pinned BEFORE=schedutil" in r.stdout
    for i in range(6):
        assert (r.sysfs / ("cpu%d" % i) / "cpufreq" / "scaling_governor").read_text().strip() == "performance"


def test_governor_absent_is_recorded_not_skipped(tmp_path):
    """The a1.metal case: no cpufreq sysfs at all."""
    r = _run(tmp_path, 'm_governor_pin; echo "STATE=$GOV_STATE"')
    assert r.returncode == 0, r.stderr
    assert "STATE=absent" in r.stdout and "recorded as absent" in r.stdout


def test_governor_that_will_not_pin_refuses_the_run(tmp_path):
    r = _run(tmp_path, 'm_governor_pin; echo "SHOULD NOT REACH"', ["schedutil"] * 6, sudo="cat >/dev/null")
    assert r.returncode != 0
    assert "SHOULD NOT REACH" not in r.stdout
    assert "would not pin" in r.stderr


def test_governor_restore_puts_back_what_was_there(tmp_path):
    r = _run(tmp_path, "m_governor_pin; m_governor_restore", ["schedutil"] * 4)
    assert r.returncode == 0, r.stderr
    for i in range(4):
        assert (r.sysfs / ("cpu%d" % i) / "cpufreq" / "scaling_governor").read_text().strip() == "schedutil"


# A `sudo tee <core>` that writes the value to every core of that core's policy, as the Orin's two
# cpufreq policies (0-3 and 4-5) do: one core's governor is its whole policy's.
SHARED_POLICY_SUDO = (
    'v="$(cat)"; case "$2" in */cpu[0-3]/*) set -- 0 1 2 3 ;; *) set -- 4 5 ;; esac; '
    'for i in "$@"; do echo "$v" > "$SYSFS_CPU/cpu$i/cpufreq/scaling_governor"; done')


def test_governor_pin_records_every_core_before_a_shared_policy_moves_it(tmp_path):
    """A shared cpufreq policy moves sibling cores; record them before any pin."""
    r = _run(tmp_path, 'm_governor_pin; for c in "${!GOV_ORIG[@]}"; do echo "ORIG ${c##*/cpu/} ${GOV_ORIG[$c]}"; done',
             ["schedutil"] * 6, sudo=SHARED_POLICY_SUDO)
    assert r.returncode == 0, r.stderr
    orig = sorted(line.split()[1:] for line in r.stdout.splitlines() if line.startswith("ORIG "))
    assert orig == [["cpu%d/cpufreq/scaling_governor" % i, "schedutil"] for i in range(6)], orig


def test_governor_restore_under_shared_policies_puts_back_what_was_there(tmp_path):
    r = _run(tmp_path, "m_governor_pin; m_governor_restore", ["schedutil"] * 6, sudo=SHARED_POLICY_SUDO)
    assert r.returncode == 0, r.stderr
    for i in range(6):
        assert (r.sysfs / ("cpu%d" % i) / "cpufreq" / "scaling_governor").read_text().strip() == "schedutil"


def test_restore_is_a_noop_when_nothing_was_pinned(tmp_path):
    r = _run(tmp_path, "m_governor_pin; m_governor_restore; echo OK", sudo="echo SUDO_CALLED >&2; exit 1")
    assert r.returncode == 0, r.stderr
    assert "SUDO_CALLED" not in r.stderr


def test_partial_pin_restores_exactly_the_cores_it_changed(tmp_path):
    """REVIEW: a pin that died part-way left changed cores at performance."""
    # sudo succeeds on cores 0-2 and silently swallows the write from core 3 on.
    sudo = ('case "$*" in *cpu[3-9]/*) cat >/dev/null ;; *) exec "$@" ;; esac')
    r = _run(tmp_path, "trap m_governor_restore EXIT; m_governor_pin",
             ["schedutil"] * 6, sudo=sudo)
    assert r.returncode != 0 and "would not pin" in r.stderr
    for i in range(6):
        got = (r.sysfs / ("cpu%d" % i) / "cpufreq" / "scaling_governor").read_text().strip()
        assert got == "schedutil", "cpu%d left at %r after a failed pin" % (i, got)


def test_governor_drift_during_the_run_is_caught(tmp_path):
    r = _run(tmp_path,
             'm_governor_pin; echo powersave > "$SYSFS_CPU/cpu2/cpufreq/scaling_governor"; '
             'm_governor_recheck; echo "SHOULD NOT REACH"',
             ["schedutil"] * 6)
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "drifted" in r.stderr


# ============================================================ QEMU affinity readback

@pytest.mark.parametrize("asked,readback", [
    ("0-2", "0-2"), ("0-2", "0,1,2"), ("0-1", "0,1"), ("0,1", "0-1"), ("3", "3"), ("0-2,5", "0,1,2,5"),
])
def test_affinity_readback_compares_cpu_sets_not_strings(tmp_path, asked, readback):
    """REVIEW (regression): an exact-string compare killed every valid 0,1 vs 0-1 pin."""
    r = _run(tmp_path, '[ "$(_cpuset "%s")" = "$(_cpuset "%s")" ] && echo SAME' % (asked, readback))
    assert r.stdout.strip() == "SAME", r.stderr


def test_affinity_readback_still_rejects_a_different_set(tmp_path):
    r = _run(tmp_path, '[ "$(_cpuset "0-2")" = "$(_cpuset "0-3")" ] && echo SAME || echo DIFFERENT')
    assert r.stdout.strip() == "DIFFERENT"


# ============================================================ Williams counterbalancing

ARM_SETS = {
    2: ["idle", "gpu", "cpu", "idle2"],
    5: ["idle", "cpu2", "cpu4", "cpu6", "cpu6_prio", "gpu_cpu6", "idle2"],
}


def _orders(tmp_path, arms, rounds):
    snippet = "; ".join('m_round_order %d %s' % (r, " ".join(arms)) for r in range(1, rounds + 1))
    return [line.split() for line in _run(tmp_path, snippet).stdout.strip().splitlines()]


@pytest.mark.parametrize("n,period", [(2, 2), (5, 10)])
def test_williams_design_balances_first_order_carryover(tmp_path, n, period):
    """REVIEW: mirror reversal balanced POSITION but not CARRYOVER for 5 arms.

    Every ordered pair of distinct loaded arms must be adjacent equally often.
    """
    arms = ARM_SETS[n]
    loaded = arms[1:-1]
    orders = _orders(tmp_path, arms, period)
    adj = {}
    for o in orders:
        assert o[0] == "idle" and o[-1] == "idle2", "the brackets moved: %r" % o
        mid = o[1:-1]
        assert sorted(mid) == sorted(loaded), "an arm was dropped or repeated: %r" % o
        for p, q in zip(mid, mid[1:]):
            adj[(p, q)] = adj.get((p, q), 0) + 1
    counts = [adj.get(pq, 0) for pq in itertools.permutations(loaded, 2)]
    assert len(set(counts)) == 1, "carryover unbalanced: %r" % adj


@pytest.mark.parametrize("n", [2, 5])
def test_williams_design_balances_position(tmp_path, n):
    arms = ARM_SETS[n]
    period = 2 if n == 2 else 10
    pos = {}
    for o in _orders(tmp_path, arms, period):
        for i, a in enumerate(o[1:-1]):
            pos.setdefault(a, []).append(i)
    means = {a: sum(v) / len(v) for a, v in pos.items()}
    assert len(set(means.values())) == 1, means


def test_mirror_reversal_would_have_failed_the_carryover_test():
    """The property the first draft claimed, checked against its own construction."""
    loaded = ["cpu2", "cpu4", "cpu6", "cpu6_prio", "gpu_cpu6"]
    adj = {}
    for r in range(1, 11):
        seq = loaded if r % 2 else loaded[::-1]
        for p, q in zip(seq, seq[1:]):
            adj[(p, q)] = adj.get((p, q), 0) + 1
    counts = [adj.get(pq, 0) for pq in itertools.permutations(loaded, 2)]
    assert len(set(counts)) > 1


@pytest.mark.parametrize("k,n,ok", [(12, 2, True), (13, 2, False), (20, 5, True), (12, 5, False), (10, 5, True)])
def test_k_must_be_a_multiple_of_the_williams_period(tmp_path, k, n, ok):
    r = _run(tmp_path, "m_require_balanced_k %d %d; echo PASSED" % (k, n))
    assert ("PASSED" in r.stdout) is ok, r.stderr


# ============================================================ run directory

def test_prepare_out_refuses_a_directory_that_already_holds_results(tmp_path):
    """REVIEW: a failed arm was silently backfilled from the previous run's file."""
    d = tmp_path / "run"
    d.mkdir()
    (d / "lat-idle_r1.json").write_text("{}")
    r = _run(tmp_path, 'm_prepare_out "%s" /unused; echo "SHOULD NOT REACH"' % _posix(d))
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "refusing to mix runs" in r.stderr


def test_prepare_out_sets_the_global_and_can_really_die(tmp_path):
    """It must not be written as `OUT=$(...)`: a die inside $(...) exits only the subshell."""
    base = tmp_path / "base"
    r = _run(tmp_path, 'm_prepare_out "" "%s"; echo "OUT=$OUT"' % _posix(base))
    assert r.returncode == 0, r.stderr
    got = r.stdout.strip().split("OUT=", 1)[1]
    assert got.startswith(_posix(base) + "/") and os.path.isdir(got)


# ============================================================ completeness and validity

def _summary(tag, n=1000, warmup=200, bad=0, rejected=0,
             policy="SCHED_OTHER", priority=0, affinity=(4,)):
    return {"summary": {"tag": tag, "proto": "tcp", "n": n, "warmup_discarded": warmup, "bad": bad,
                        "sched_policy": policy, "sched_priority": priority,
                        "cpu_affinity": list(affinity) if affinity is not None else None,
                        "rejected_by_monitor": rejected, "p50_ms": 0.2, "p99_ms": 0.3,
                        "max_ms": 0.4, "mean_ms": 0.21}}


def _run_dir(tmp_path, k=12, arms=("idle", "gpu"), stamp_first=True, mutate=None):
    d = tmp_path / "run"
    d.mkdir(exist_ok=True)
    stamp = d / "stamp.json"
    start = d / ".run-start"
    if stamp_first:
        stamp.write_text("{}")
        start.write_text("")
        past = time.time() - 60
        os.utime(stamp, (past, past))
        os.utime(start, (past, past))
    for a in arms:
        for r in range(1, k + 1):
            tag = "%s_r%d" % (a, r)
            body = _summary(tag)
            if mutate:
                body = mutate(a, r, body)
            if body is not None:
                (d / ("lat-%s.json" % tag)).write_text(json.dumps(body))
    return d


def _complete(tmp_path, d, k=12):
    return _run(tmp_path, 'K=%d; N=1000; WARMUP=200; CORE_PROBE=4; m_require_complete "%s" idle gpu; echo PASSED'
                % (k, _posix(d)))


def test_complete_clean_run_passes(tmp_path):
    r = _complete(tmp_path, _run_dir(tmp_path))
    assert "PASSED" in r.stdout, r.stderr


def test_missing_round_refuses(tmp_path):
    d = _run_dir(tmp_path, mutate=lambda a, r, b: None if (a, r) == ("gpu", 5) else b)
    r = _complete(tmp_path, d)
    assert "PASSED" not in r.stdout and "gpu_r5: missing" in r.stderr


def test_file_older_than_the_stamp_refuses(tmp_path):
    """REVIEW: the core of the backfill bug -- a file from before this run began."""
    d = _run_dir(tmp_path)
    old = d / "lat-gpu_r5.json"
    past = time.time() - 3600
    os.utime(old, (past, past))
    r = _complete(tmp_path, d)
    assert "PASSED" not in r.stdout and "gpu_r5: older than" in r.stderr


@pytest.mark.parametrize("field,value,message", [
    ("n", 137, "n=137"),
    ("bad", 183, "bad=183"),
    ("rejected_by_monitor", 1, "rejected_by_monitor=1"),
    ("warmup_discarded", 20, "warmup_discarded=20"),
    ("tag", "gpu_r9", "tag='gpu_r9'"),
])
def test_degraded_arm_file_refuses(tmp_path, field, value, message):
    """REVIEW: a truncated or corrupted arm used to count as a full run-median.

    The malformed counts are chosen below to exercise incomplete and bad arms.
    """
    def mutate(a, r, b):
        if (a, r) == ("gpu", 5):
            b["summary"][field] = value
        return b
    r = _complete(tmp_path, _run_dir(tmp_path, mutate=mutate))
    assert "PASSED" not in r.stdout
    assert message in r.stderr, r.stderr


def _complete_claims(tmp_path, d, vlm_arms, arms=("mnist", "vlm"), k=12):
    return _run(tmp_path, 'K=%d; N=1000; WARMUP=200; CORE_PROBE=4; VLM_ARMS="%s"; m_require_complete "%s" %s; echo PASSED'
                % (k, vlm_arms, _posix(d), " ".join(arms)))


def _claimed(want):
    """mutate(): label every file with the claim `want(arm)` says it carried."""
    def m(a, r, b):
        c = want(a)
        if c is not None:
            b["summary"]["claim"] = c
        return b
    return m


def test_claim_gate_passes_arms_that_carried_what_they_say(tmp_path):
    d = _run_dir(tmp_path, arms=("mnist", "vlm"), mutate=_claimed(lambda a: a))
    r = _complete_claims(tmp_path, d, "vlm")
    assert "PASSED" in r.stdout, r.stderr


def test_claim_gate_accepts_files_from_before_the_claim_was_recorded(tmp_path):
    # Every A6 file written before OD13 has no "claim" key and carried the
    # mnist claim; the gate must keep accepting them, or no older run re-checks.
    r = _complete(tmp_path, _run_dir(tmp_path))
    assert "PASSED" in r.stdout, r.stderr


@pytest.mark.parametrize("arm,labelled,message", [
    ("vlm", "mnist", "claim='mnist', expected 'vlm'"),
    ("vlm", None, "claim='mnist', expected 'vlm'"),      # absent means mnist
    ("mnist", "vlm", "claim='vlm', expected 'mnist'"),
])
def test_claim_gate_refuses_an_arm_that_carried_the_other_claim(tmp_path, arm, labelled, message):
    # proto_problems' argument again: a vlm arm run with mnist frames pairs a
    # claim with itself and reports a difference of zero as a finding.
    def m(a, r, b):
        c = a if (a, r) != (arm, 5) else labelled
        if c is not None:
            b["summary"]["claim"] = c
        return b
    r = _complete_claims(tmp_path, _run_dir(tmp_path, arms=("mnist", "vlm"), mutate=m), "vlm")
    assert "PASSED" not in r.stdout
    assert ("%s_r5: %s" % (arm, message)) in r.stderr, r.stderr


def test_round_outside_one_to_k_refuses(tmp_path):
    d = _run_dir(tmp_path)
    (d / "lat-gpu_r13.json").write_text(json.dumps(_summary("gpu_r13")))
    r = _complete(tmp_path, d)
    assert "PASSED" not in r.stdout and "outside 1..12" in r.stderr


# ============================================================ the probe itself

def test_probe_aborts_on_a_stall_and_writes_nothing(tmp_path):
    """REVIEW: after a recv timeout the old probe read every later reply one
    frame late, counted the rest of the arm as bad, exited 0, and left the
    stall out of max. The fake monitor stalls longer than the probe's timeout."""
    import socket
    import sys
    import threading

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def serve():
        c, _ = srv.accept()
        n = 0
        while not stop.is_set():
            buf = b""
            while len(buf) < 64:
                chunk = c.recv(64 - len(buf))
                if not chunk:
                    return
                buf += chunk
            n += 1
            if n == 50:
                stop.wait(11)
            try:
                c.sendall(buf)
            except OSError:
                return

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    out = tmp_path / "lat.json"
    r = subprocess.run([sys.executable, PROBE, "--host", "127.0.0.1", "--port", str(port),
                        "--n", "100", "--warmup", "10", "--interval-ms", "1",
                        "--tag", "stall", "--out", str(out)],
                       capture_output=True, text=True, timeout=60)
    stop.set()
    srv.close()
    assert r.returncode == 3, r.stdout + r.stderr
    assert "FATAL desync" in r.stdout
    assert not out.exists(), "an aborted arm must not leave a result file"


def test_full_sequence_passes_even_though_stamp_after_rewrites_the_stamp(tmp_path):
    """FOUND BY THE FIRST REAL RUN, 2026-09-21, not by the unit tests.

    m_stamp_after rewrites stamp.json at the end of a run. The first version of
    the freshness check compared result files against stamp.json's mtime, so
    after that rewrite every file looked older than the run and a clean Orin
    run was refused. The unit tests above call m_require_complete against a
    pre-dated stamp and never run m_stamp_after first -- the two only met in a
    real run. This drives the actual order a script uses.
    """
    base = tmp_path / "base"
    tags = " ".join('%s_r%d' % (a, r) for a in ("idle", "gpu") for r in (1, 2))
    snippet = textwrap.dedent("""
        N=1000; K=2; WARMUP=200; INTERVAL_MS=2; CORE_PROBE=4
        m_prepare_out "" "%s"
        m_write_stamp "$OUT/stamp.json" '"experiment": "test"'
        sleep 1
        F='{"summary":{"tag":"%%s","n":1000,"warmup_discarded":200,"bad":0,'
        F="$F"'"rejected_by_monitor":0,"p50_ms":0.2,"p99_ms":0.3,"max_ms":0.4,'
        F="$F"'"sched_policy":"SCHED_OTHER","sched_priority":0,"cpu_affinity":[4],"proto":"tcp"}}'
        for t in %s; do
            printf "$F" "$t" > "$OUT/lat-$t.json"
        done
        sleep 1
        m_stamp_after "$OUT/stamp.json"
        m_require_complete "$OUT" idle gpu
        echo PASSED
    """) % (_posix(base), tags)
    r = _run(tmp_path, snippet)
    assert "PASSED" in r.stdout, r.stdout + r.stderr


# ============================================================ the GPU load check

# Synthetic JetPack 6-shaped input, with newly chosen numbers, not a capture.
TEGRA_LINE = ("01-01-2026 00:00:00 RAM 1200/8000MB (lfb 6x4MB) SWAP 0/4000MB (cached 0MB) "
              "CPU [1%@700,2%@700,3%@700,4%@700,0%@700,0%@700] GR3D_FREQ {pct}% "
              "cpu@40.125C soc2@41.25C soc0@42.5C gpu@43.75C tj@44.5C soc1@45C "
              "VDD_IN 4200mW/4200mW VDD_CPU_GPU_CV 600mW/600mW VDD_SOC 1400mW/1400mW")
# Synthetic root-shaped input: EMC_FREQ and the GR3D clock suffix are present.
# The user-shaped input above omits both. These test the accepted forms.
TEGRA_LINE_ROOT = ("01-01-2026 00:00:00 RAM 1300/8000MB (lfb 7x4MB) SWAP 0/4000MB (cached 0MB) "
                   "CPU [0%@800,0%@800,0%@800,0%@800,0%@700,0%@700] EMC_FREQ 0%@2200 GR3D_FREQ {pct}%@[320] "
                   "NVDEC off NVJPG off NVJPG1 off VIC off OFA off APE 200 cpu@40.25C soc2@41.5C "
                   "soc0@42.75C gpu@43.125C tj@44.25C soc1@45.5C VDD_IN 4300mW/4300mW "
                   "VDD_CPU_GPU_CV 600mW/600mW VDD_SOC 1400mW/1400mW")


def _stub_tegrastats(tmp_path, pct):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    s = b / "tegrastats"
    s.write_text("#!/usr/bin/env bash\necho '%s'\n" % TEGRA_LINE.format(pct=pct))
    s.chmod(0o755)


@pytest.mark.parametrize("pct", [99, 7, 0, 100, 3, 33])
def test_gpu_busy_reads_the_value_not_the_digit_in_the_label(tmp_path, pct):
    """FOUND ON THE FIRST REAL RUN: '[0-9]+' also matched the 3 in 'GR3D'.

    pct=3 and pct=33 are here on purpose: they are the values most easily
    confused with that stray digit.
    """
    _stub_tegrastats(tmp_path, pct)
    r = _run(tmp_path, "m_gpu_busy_pct")
    assert r.stdout.strip() == str(pct), "read %r from a %d%% line" % (r.stdout, pct)


def test_gpu_arm_passes_when_the_gpu_is_loaded(tmp_path):
    _stub_tegrastats(tmp_path, 99)
    r = _run(tmp_path, 'm_require_gpu_busy 50; echo "OK $GPU_PCT"')
    assert r.returncode == 0 and "OK 99" in r.stdout, r.stderr


def test_gpu_arm_refuses_when_the_gpu_is_idle(tmp_path):
    _stub_tegrastats(tmp_path, 7)
    r = _run(tmp_path, 'm_require_gpu_busy 50; echo "SHOULD NOT REACH"')
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "GR3D is 7%" in r.stderr


# ============================================================ CPU idle states

# Kernel-advertised idle-state metadata used by the fixture. These values
# are not measured wake-up costs.
ORIN_IDLE = [("WFI", 1), ("c7", 5000)]


def _cpuidle(tmp_path, ncpu=6, states=ORIN_IDLE):
    for c in range(ncpu):
        for i, (name, lat) in enumerate(states):
            d = tmp_path / "cpu" / ("cpu%d" % c) / "cpuidle" / ("state%d" % i)
            d.mkdir(parents=True, exist_ok=True)
            (d / "name").write_text(name + "\n")
            (d / "latency").write_text("%d\n" % lat)
            (d / "disable").write_text("0\n")


def _run_idle(tmp_path, snippet, sudo='exec "$@"', states=ORIN_IDLE, ncpu=6):
    """Like _run, but with a cpuidle tree built before the snippet runs."""
    sudo_bin = _stub_sudo(tmp_path, sudo)
    if states:
        _cpuidle(tmp_path, ncpu, states)
    else:
        (tmp_path / "cpu" / "cpu0").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["SYSFS_CPU"] = _posix(tmp_path / "cpu")
    env["PATH"] = _posix(sudo_bin) + os.pathsep + env.get("PATH", "")
    script = 'set -u\n. "%s"\n%s\n' % (_posix(LIB), snippet)
    return subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True)


def _disabled(tmp_path, cpu, state):
    return (tmp_path / "cpu" / ("cpu%d" % cpu) / "cpuidle" / ("state%d" % state) / "disable").read_text().strip()


def test_idle_states_default_is_recorded_as_found_and_untouched(tmp_path):
    """The default is the realistic system -- recorded in detail, not controlled.

    'cpuidle: present' alone is how c7 went unnoticed through a whole campaign.
    """
    r = _run_idle(tmp_path, 'CSTATE=""; m_cstate_apply; echo "S=$CSTATE_STATE E=$CSTATE_EXPOSED"')
    assert r.returncode == 0, r.stderr
    assert "S=as-found" in r.stdout
    assert "c7:5000us:on" in r.stdout and "WFI:1us:on" in r.stdout
    assert all(_disabled(tmp_path, c, 1) == "0" for c in range(6))


def test_shallow_disables_only_the_deep_states_and_verifies(tmp_path):
    r = _run_idle(tmp_path, 'CSTATE=shallow; m_cstate_apply; echo "S=$CSTATE_STATE"')
    assert r.returncode == 0, r.stderr
    assert "S=shallow" in r.stdout
    for c in range(6):
        assert _disabled(tmp_path, c, 1) == "1", "c7 still enabled on cpu%d" % c
        assert _disabled(tmp_path, c, 0) == "0", "WFI was disabled on cpu%d" % c


def test_shallow_restore_puts_back_exactly_what_was_there(tmp_path):
    r = _run_idle(tmp_path, "CSTATE=shallow; m_cstate_apply; m_cstate_restore")
    assert r.returncode == 0, r.stderr
    assert all(_disabled(tmp_path, c, s) == "0" for c in range(6) for s in (0, 1))


def test_shallow_that_will_not_disable_refuses_the_run(tmp_path):
    r = _run_idle(tmp_path, 'CSTATE=shallow; m_cstate_apply; echo "SHOULD NOT REACH"', sudo="cat >/dev/null")
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "would not disable" in r.stderr


def test_no_cpuidle_is_recorded_as_absent(tmp_path):
    """The a1.metal case."""
    r = _run_idle(tmp_path, 'CSTATE=shallow; m_cstate_apply; echo "S=$CSTATE_STATE"', states=None)
    assert r.returncode == 0, r.stderr
    assert "S=absent" in r.stdout


def test_unknown_policy_refuses(tmp_path):
    r = _run_idle(tmp_path, 'CSTATE=deep; m_cstate_apply; echo "SHOULD NOT REACH"')
    assert r.returncode != 0 and "not a policy" in r.stderr


# ============================================================ the probe's own scheduling report

def _sched_dir(tmp_path, arms, mutate):
    """A clean two-round run directory for `arms`; `mutate(arm, round, summary)` edits in place."""
    d = tmp_path / "run"
    d.mkdir(exist_ok=True)
    (d / "stamp.json").write_text("{}")
    (d / ".run-start").write_text("")
    past = time.time() - 60
    for f in ("stamp.json", ".run-start"):
        os.utime(d / f, (past, past))
    for a in arms:
        for r in (1, 2):
            tag = "%s_r%d" % (a, r)
            body = _summary(tag)
            mutate(a, r, body["summary"])
            (d / ("lat-%s.json" % tag)).write_text(json.dumps(body))
    return d


def _gate(tmp_path, d, arms, fifo=""):
    return _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS="%s"; '
                'm_require_complete "%s" %s; echo PASSED' % (fifo, _posix(d), " ".join(arms)))


def _fifo_on(*which):
    def m(a, r, s):
        if a in which:
            s["sched_policy"], s["sched_priority"] = "SCHED_FIFO", 50
    return m


def _untouched(a, r, s):
    pass


def test_sched_gate_passes_fifo_where_asked_and_other_elsewhere(tmp_path):
    arms = ["idle", "cpu6", "cpu6_prio"]
    r = _gate(tmp_path, _sched_dir(tmp_path, arms, _fifo_on("cpu6_prio")), arms, fifo="cpu6_prio")
    assert "PASSED" in r.stdout, r.stderr


def test_sched_gate_refuses_a_priority_arm_that_ran_at_normal_priority(tmp_path):
    """The case the 2026-09-21 analysis could not rule out: chrt was asked, FIFO did not hold."""
    arms = ["idle", "cpu6_prio"]
    r = _gate(tmp_path, _sched_dir(tmp_path, arms, _untouched), arms, fifo="cpu6_prio")
    assert "PASSED" not in r.stdout
    assert "sched_policy='SCHED_OTHER', expected 'SCHED_FIFO'" in r.stderr


def test_sched_gate_refuses_fifo_leaking_into_an_ordinary_arm(tmp_path):
    arms = ["idle", "cpu6"]
    r = _gate(tmp_path, _sched_dir(tmp_path, arms, _fifo_on("cpu6")), arms, fifo="")
    assert "PASSED" not in r.stdout and "expected 'SCHED_OTHER'" in r.stderr


def test_sched_gate_refuses_the_wrong_priority(tmp_path):
    def low(a, r, s):
        if a == "cpu6_prio":
            s["sched_policy"], s["sched_priority"] = "SCHED_FIFO", 1
    arms = ["idle", "cpu6_prio"]
    r = _gate(tmp_path, _sched_dir(tmp_path, arms, low), arms, fifo="cpu6_prio")
    assert "PASSED" not in r.stdout and "sched_priority=1, expected 50" in r.stderr


def test_sched_gate_refuses_a_probe_off_its_core(tmp_path):
    def moved(a, r, s):
        if (a, r) == ("idle", 2):
            s["cpu_affinity"] = [0, 1, 2, 3, 4, 5]
    r = _gate(tmp_path, _sched_dir(tmp_path, ["idle"], moved), ["idle"])
    assert "PASSED" not in r.stdout and "cpu_affinity=[0, 1, 2, 3, 4, 5], expected [4]" in r.stderr


def test_sched_gate_refuses_a_probe_that_could_not_report(tmp_path):
    """A null reading is not a pass -- it is the gap this check exists to close."""
    def blind(a, r, s):
        s["sched_policy"] = s["sched_priority"] = s["cpu_affinity"] = None
    r = _gate(tmp_path, _sched_dir(tmp_path, ["idle"], blind), ["idle"])
    assert "PASSED" not in r.stdout and "sched_policy=None" in r.stderr


def test_sched_gate_refuses_a_file_written_before_the_fields_existed(tmp_path):
    def old(a, r, s):
        for k in ("sched_policy", "sched_priority", "cpu_affinity"):
            del s[k]
    r = _gate(tmp_path, _sched_dir(tmp_path, ["idle"], old), ["idle"])
    assert "PASSED" not in r.stdout and "cpu_affinity=None" in r.stderr


def test_sched_gate_refuses_to_run_without_a_probe_core(tmp_path):
    d = _sched_dir(tmp_path, ["idle"], _untouched)
    r = _run(tmp_path, 'K=2; N=1000; WARMUP=200; unset CORE_PROBE; '
             'm_require_complete "%s" idle; echo PASSED' % _posix(d))
    assert "PASSED" not in r.stdout and "needs CORE_PROBE" in r.stderr


# ============================================================ the pinned arm sets of 2026-09-21

PINNED_SETS = {
    "interference": ["idle", "gpu", "cpu_q", "cpu_nq", "idle2"],
    "saturation": ["idle", "cpu2_q", "cpu2_nq", "cpu3_q", "cpu6", "cpu6_prio", "gpu_cpu6", "idle2"],
}


@pytest.mark.parametrize("name", sorted(PINNED_SETS))
def test_williams_balances_the_pinned_arm_sets(tmp_path, name):
    """Three and six loaded arms both have period 6: every ordered pair adjacent equally often,
    every arm in every position equally often."""
    arms = PINNED_SETS[name]
    loaded = arms[1:-1]
    adj, pos = {}, {}
    for o in _orders(tmp_path, arms, 6):
        assert o[0] == "idle" and o[-1] == "idle2", o
        mid = o[1:-1]
        assert sorted(mid) == sorted(loaded), o
        for p, q in zip(mid, mid[1:]):
            adj[(p, q)] = adj.get((p, q), 0) + 1
        for i, a in enumerate(mid):
            pos.setdefault(a, []).append(i)
    counts = [adj.get(pq, 0) for pq in itertools.permutations(loaded, 2)]
    assert len(set(counts)) == 1, adj
    assert len({sum(v) / len(v) for v in pos.values()}) == 1, pos


@pytest.mark.parametrize("k,n,ok", [(12, 3, True), (12, 6, True), (6, 3, True), (10, 6, False), (9, 3, False)])
def test_default_k_fits_both_pinned_arm_sets(tmp_path, k, n, ok):
    r = _run(tmp_path, "m_require_balanced_k %d %d; echo PASSED" % (k, n))
    assert ("PASSED" in r.stdout) is ok, r.stderr


# ============================================================ the window sampler

def _sampler(tmp_path, snippet, emc_bpmp="2000000000", gpu_hz="300000000", tegra=True, gpu_node=True,
             sudo='[ "$1" = -n ] && shift; exec "$@"'):
    # Bytes, not text: on Windows write_text emits CRLF, and a sysfs value read
    # back with a trailing carriage return is a fixture artefact, not a finding.
    def put(path, text):
        path.write_bytes(text.encode())
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    t = b / "tegrastats"
    line = {True: TEGRA_LINE_ROOT.format(pct=0), False: "RAM 1200/8000MB",
            "user": TEGRA_LINE.format(pct=0)}[tegra]
    put(t, "#!/usr/bin/env bash\nwhile :; do echo '%s'; sleep 0.2; done\n" % line)
    t.chmod(0o755)
    clk = tmp_path / "clk"
    clk.mkdir(exist_ok=True)
    put(clk / "bpmp", emc_bpmp + "\n")
    put(clk / "ccf", "200000000\n")
    devfreq = tmp_path / "devfreq"
    node = devfreq / ("17000000.gpu" if gpu_node else "15340000.vic")
    node.mkdir(parents=True, exist_ok=True)
    put(node / "name", node.name + "\n")
    put(node / "cur_freq", gpu_hz + "\n")
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return _run(tmp_path, 'EMC_BPMP="%s"; EMC_CCF="%s"; DEVFREQ_ROOT="%s"; OUT="%s"; %s'
                % (_posix(clk / "bpmp"), _posix(clk / "ccf"), _posix(devfreq), _posix(out), snippet),
                sudo=sudo)   # the clock loop runs under sudo -n


def test_sampler_preflight_passes_and_records_both_emc_sources(tmp_path):
    r = _sampler(tmp_path, 'm_sampler_preflight; cat "$OUT/clk-preflight.log"')
    assert r.returncode == 0, r.stderr
    assert "emc_bpmp_hz=2000000000" in r.stdout and "emc_ccf_hz=200000000" in r.stdout
    assert "gpu_hz=300000000" in r.stdout
    assert "window sampler verified" in r.stdout


def test_sampler_preflight_refuses_when_emc_cannot_be_read(tmp_path):
    """sudo -n denied or debugfs absent: the EMC gap would silently reopen."""
    r = _sampler(tmp_path, 'm_sampler_preflight; echo SHOULD NOT REACH', emc_bpmp="")
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "no BPMP reading" in r.stderr


def test_sampler_preflight_refuses_when_sudo_is_denied(tmp_path):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    r = _sampler(tmp_path, 'cat > "%s/sudo" <<"EOF"\n#!/usr/bin/env bash\n'
                 'echo "sudo: a password is required" >&2; exit 1\nEOF\n'
                 'm_sampler_preflight; echo SHOULD NOT REACH' % _posix(b))
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "no BPMP reading" in r.stderr


def test_sampler_preflight_refuses_without_a_gpu_clock_node(tmp_path):
    r = _sampler(tmp_path, 'm_sampler_preflight; echo SHOULD NOT REACH', gpu_node=False)
    assert r.returncode != 0 and "no GPU devfreq node" in r.stderr


def test_sampler_preflight_refuses_without_per_core_cpu(tmp_path):
    r = _sampler(tmp_path, 'm_sampler_preflight; echo SHOULD NOT REACH', tegra=False)
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "printed no EMC_FREQ" in r.stderr


def test_sampler_preflight_refuses_a_tegrastats_that_is_not_root(tmp_path):
    """FOUND BY REVIEW: as the user, tegrastats omits EMC_FREQ -- the field the
    GPU-speedup hypothesis needs. The preflight names the likely cause."""
    r = _sampler(tmp_path, 'm_sampler_preflight; echo SHOULD NOT REACH', tegra="user")
    assert r.returncode != 0 and "printed no EMC_FREQ -- it only does as root" in r.stderr


def test_sampler_brackets_the_probe_only_when_asked(tmp_path):
    """SAMPLE_WINDOW=1 leaves a trace per tag; 0 (the ladder) leaves none."""
    fake = tmp_path / "fakeprobe.py"
    fake.write_text("import sys, json\nout = sys.argv[sys.argv.index('--out') + 1]\n"
                    "open(out, 'w').write(json.dumps({'summary': {}}))\n")
    snippet = ('N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; PROBE="%s"; '
               'taskset() { shift 2; "$@"; }; m_sampler_preflight; '
               'SAMPLE_WINDOW=1 m_probe "$OUT" on_r1 127.0.0.1 1; '
               'SAMPLE_WINDOW=0 m_probe "$OUT" off_r1 127.0.0.1 1; '
               'ls "$OUT"; echo "left=[$SAMPLER_ROOT]"' % _posix(fake))
    r = _sampler(tmp_path, snippet)
    assert r.returncode == 0, r.stderr
    assert "clk-on_r1.log" in r.stdout and "tegra-on_r1.log" in r.stdout
    assert "clk-off_r1.log" not in r.stdout and "tegra-off_r1.log" not in r.stdout
    assert "left=[]" in r.stdout


# ============================================================ the probe reports itself

def test_probe_writes_its_scheduling_fields(tmp_path):
    """Present on every platform; real values where the OS has the calls, null elsewhere."""
    import socket
    import sys
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        c, _ = srv.accept()
        while True:
            buf = b""
            while len(buf) < 64:
                chunk = c.recv(64 - len(buf))
                if not chunk:
                    return
                buf += chunk
            c.sendall(buf)
    threading.Thread(target=serve, daemon=True).start()
    out = tmp_path / "lat.json"
    r = subprocess.run([sys.executable, PROBE, "--host", "127.0.0.1", "--port", str(port),
                        "--n", "20", "--warmup", "2", "--interval-ms", "0",
                        "--tag", "t", "--out", str(out)], capture_output=True, text=True, timeout=60)
    srv.close()
    assert r.returncode == 0, r.stdout + r.stderr
    s = json.loads(out.read_text())["summary"]
    for k in ("sched_policy", "sched_priority", "cpu_affinity"):
        assert k in s
    if hasattr(os, "sched_getscheduler"):
        assert s["sched_policy"] == "SCHED_OTHER" and s["sched_priority"] == 0
        assert s["cpu_affinity"] == sorted(os.sched_getaffinity(0))
    else:
        assert s["sched_policy"] is None and s["cpu_affinity"] is None


# ============================================================ cpuload pinning (needs gcc)

CPULOAD_C = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "cpuload.c")


@pytest.fixture(scope="module")
def cpuload_bin(tmp_path_factory):
    gcc = shutil.which("gcc")
    if gcc is None or not hasattr(os, "sched_getaffinity"):
        pytest.skip("needs gcc on Linux: runs in CI's tooling job, and the run scripts build it on the board")
    out = tmp_path_factory.mktemp("cpuload") / "cpuload"
    subprocess.run([gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(out), CPULOAD_C,
                    "-lpthread", "-lm"], check=True, capture_output=True)
    return str(out)


def test_cpuload_pins_and_verifies_each_thread(cpuload_bin):
    cores = sorted(os.sched_getaffinity(0))
    use = [cores[0], cores[-1]]
    r = subprocess.run([cpuload_bin, "1", "2", "%d,%d" % tuple(use)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    for i, c in enumerate(use):
        assert "thread %d pinned to core %d (verified)" % (i, c) in r.stdout


@pytest.mark.parametrize("cores", ["0", "0,0,0", "0,x", "4096,0", "", "-1,0", "0,,1"])
def test_cpuload_refuses_a_core_list_that_does_not_fit(cpuload_bin, cores):
    """Two threads need exactly two valid cores -- no cycling, no guessing, no default."""
    r = subprocess.run([cpuload_bin, "1", "2", cores], capture_output=True, text=True, timeout=30)
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)


def test_cpuload_without_cores_stays_unpinned(cpuload_bin):
    r = subprocess.run([cpuload_bin, "1", "1"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "(verified)" not in r.stdout


# ============================================================ the pins, read back from cpuload's own log

def _pinlog(tmp_path, lines):
    p = tmp_path / "load.log"
    p.write_bytes(("\n".join(lines) + "\n").encode())
    return _posix(p)


PINNED_OK = ["cpuload: 2 thread(s) for 30 s (no GPU, no memory streaming), PINNED",
             "cpuload: thread 0 pinned to core 3 (verified)",
             "cpuload: thread 1 pinned to core 5 (verified)"]


def test_pins_confirmed_by_cpuload_pass(tmp_path):
    r = _run(tmp_path, 'm_load_require_pinned "%s" 3,5; echo PASSED' % _pinlog(tmp_path, PINNED_OK))
    assert "PASSED" in r.stdout, r.stderr


@pytest.mark.parametrize("lines,cores,why", [
    (["cpuload: 2 thread(s) for 30 s (no GPU, no memory streaming), unpinned"], "3,5",
     "a stale binary ignores CORES"),
    (PINNED_OK, "5,3", "thread 0 on core 5"),
    (PINNED_OK[:2], "3,5", "thread 1 on core 5"),
    (PINNED_OK, "3", "different number of pins"),
    ([], "0", "thread 0 on core 0"),
])
def test_pins_not_confirmed_refuse_the_arm(tmp_path, lines, cores, why):
    """The shape this closes: a pre-2026-09-21 cpuload runs unpinned, stays alive,
    and passes the liveness check -- only its own log says it never pinned."""
    r = _run(tmp_path, 'm_load_require_pinned "%s" %s; echo SHOULD NOT REACH'
             % (_pinlog(tmp_path, lines), cores))
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert why in r.stderr, r.stderr


# ============================================================ review of the gap-fill, 2026-09-21

@pytest.mark.parametrize("specs,ok,why", [
    (["qemu=0-2", "probe=4"], True, ""),
    (["qemu=0-2", "monitor=3", "probe=4"], True, ""),
    (["qemu=0-2", "probe=2"], False, "core 2 is both qemu's and probe's"),
    (["qemu=0-2", "monitor=3", "probe=3"], False, "core 3 is both monitor's and probe's"),
    (["qemu=0,2", "probe=1"], True, ""),
])
def test_probe_must_not_share_a_core_with_what_it_measures(tmp_path, specs, ok, why):
    """FOUND BY REVIEW: CORE_PROBE=2 passed every check and put the probe -- at
    SCHED_FIFO in cpu6_prio -- beside a vCPU in every arm, idle included."""
    r = _run(tmp_path, "m_require_disjoint %s; echo PASSED" % " ".join('"%s"' % s for s in specs))
    assert ("PASSED" in r.stdout) is ok, r.stderr
    if not ok:
        assert why in r.stderr


def test_sampler_preflight_refuses_without_the_second_emc_source(tmp_path):
    """FOUND BY REVIEW: the header says BOTH EMC sources are recorded, but only
    BPMP was checked; a missing CCF path ran with a blank field in every window."""
    r = _sampler(tmp_path, 'EMC_CCF=/nonexistent/clk_rate; m_sampler_preflight; echo SHOULD NOT REACH')
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "no clock-framework reading" in r.stderr


def test_sampler_preflight_refuses_when_the_gpu_clock_cannot_be_read(tmp_path):
    """FOUND BY REVIEW: a node that exists but reads empty was never tested."""
    r = _sampler(tmp_path, 'm_sampler_preflight; echo SHOULD NOT REACH', gpu_hz="")
    assert r.returncode != 0 and "no reading from" in r.stderr


def test_sampler_preflight_announces_an_overridden_path(tmp_path):
    r = _sampler(tmp_path, 'm_sampler_preflight')
    assert r.returncode == 0, r.stderr
    assert "WARNING: EMC_BPMP overridden" in r.stdout


# Synthetic sampler lines, not a capture.
@pytest.mark.parametrize("line,ok", [
    ("1000000000.000001 emc_bpmp_hz=2000000000 emc_ccf_hz=200000000 gpu_hz=300000000", True),
    ("1000000000.000001 emc_bpmp_hz= emc_ccf_hz=200000000 gpu_hz=300000000", False),
    ("1000000000.000001 emc_bpmp_hz=2000000000 emc_ccf_hz= gpu_hz=300000000", False),
    ("1000000000.000001 emc_bpmp_hz=2000000000 emc_ccf_hz=200000000 gpu_hz=", False),
    ("1000000000,000001 emc_bpmp_hz=2000000000 emc_ccf_hz=200000000 gpu_hz=300000000", False),
])
def test_every_window_must_hold_a_complete_clock_reading(tmp_path, line, ok):
    """FOUND BY REVIEW: only the preflight was checked, so a credential or node
    lost mid-run would have left windows unrecorded with nothing refusing."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "clk-a_r1.log").write_bytes((line + "\n").encode())
    (out / "tegra-a_r1.log").write_bytes((TEGRA_LINE_ROOT.format(pct=0) + "\n").encode())
    r = _run(tmp_path, 'OUT="%s"; m_sampler_require a_r1; echo PASSED' % _posix(out))
    assert ("PASSED" in r.stdout) is ok, r.stderr


def test_a_window_without_a_cpu_line_is_refused(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "clk-a_r1.log").write_bytes(
        b"1000000000.000001 emc_bpmp_hz=2000000000 emc_ccf_hz=200000000 gpu_hz=300000000\n")
    (out / "tegra-a_r1.log").write_bytes(b"")
    r = _run(tmp_path, 'OUT="%s"; m_sampler_require a_r1; echo PASSED' % _posix(out))
    assert "PASSED" not in r.stdout and "0 line(s) with per-core CPU and EMC_FREQ during a_r1" in r.stderr


def test_a_read_that_fails_mid_run_records_empty_not_the_last_value(tmp_path):
    """The loop clears each field before reading it. Without that, a debugfs node
    that vanished mid-run would repeat its last value and look like a reading."""
    snippet = ('m_sampler_preflight; m_sampler_start mid; sleep 1.3; rm -f "$EMC_BPMP"; '
               'sleep 1.3; m_sampler_stop; tail -n 1 "$OUT/clk-mid.log"')
    r = _sampler(tmp_path, snippet)
    assert r.returncode == 0, r.stderr
    last = r.stdout.strip().splitlines()[-1]
    assert " emc_bpmp_hz= emc_ccf_hz=200000000 " in last, last


def test_stamp_records_the_sampler_and_the_fifo_arms(tmp_path):
    """FOUND BY REVIEW: a comment said the stamp records the sampler's paths; it did not."""
    snippet = ('N=1000; K=12; WARMUP=200; INTERVAL_MS=2; SAMPLE_WINDOW=1; FIFO_ARMS="cpu6_prio"; '
               'm_sampler_preflight; m_write_stamp "$OUT/stamp.json" \'"experiment": "t"\'; '
               'cat "$OUT/stamp.json"')
    r = _sampler(tmp_path, snippet)
    assert r.returncode == 0, r.stderr
    j = json.loads(r.stdout[r.stdout.index("{"):])
    assert j["sample_window"] == 1 and j["fifo_arms"] == "cpu6_prio"
    assert j["sampler_paths"]["emc_bpmp"].endswith("clk/bpmp")
    assert j["sampler_paths"]["gpu_devfreq"].endswith("17000000.gpu/cur_freq")


def test_stamp_records_no_sampler_when_there_is_none(tmp_path):
    snippet = ('N=1000; K=12; WARMUP=200; INTERVAL_MS=2; SAMPLE_WINDOW=0; FIFO_ARMS=""; '
               'OUT="%s"; m_write_stamp "$OUT/stamp.json" \'"experiment": "t"\'; cat "$OUT/stamp.json"'
               % _posix(tmp_path))
    r = _run(tmp_path, snippet)
    assert r.returncode == 0, r.stderr
    j = json.loads(r.stdout[r.stdout.index("{"):])
    assert j["sample_window"] == 0 and "sampler_paths" not in j


# ============================================================ the platform state
#
# The stamp records what else the host was running -- nvpmodel, the Docker units,
# dockerd and containerd with the cores they may use, containerd's shims, running
# containers, vcan -- and REFUSES to start a run while dockerd or containerd is
# allowed on a core outside {3,5}, or while docker.socket is active. Baseline is the
# board as inventoried (Docker installed and enabled); A6 runs stop docker.socket,
# docker and containerd (platform-quiesce.sh) and restore them. m_stamp_after reads
# the same things again into "platform_after" and never refuses.
# Every input is faked: /proc and /sys/module by PROC_ROOT and SYS_ROOT, the rest
# by stubs first on PATH, so no test depends on what the machine running it has.

PLATFORM_KEYS = {"policy", "proc_root", "sys_root", "nvpmodel", "docker", "docker_socket", "containerd",
                 "dockerd_cpus", "containerd_cpus", "containerd_shims", "containers_running", "vcan_loaded"}
UNITS_AS_INVENTORIED = {"docker": ("enabled", "inactive"), "docker.socket": ("enabled", "inactive"),
                        "containerd": ("enabled", "inactive")}
# sudo as the board has it: only `sudo -n` is accepted (97 otherwise, so a call that could
# prompt for a password is a failure), and VIA_SUDO marks whatever runs through it.
SUDO_N = '[ "$1" = -n ] || exit 97\nshift\nVIA_SUDO=1 exec "$@"'


def _fake_proc(root, procs):
    root.mkdir(exist_ok=True)
    for pid, argv0, cpus in procs:
        d = root / str(pid)
        d.mkdir(exist_ok=True)
        (d / "cmdline").write_bytes(argv0.encode() + (b"\0-x\0" if argv0 else b""))
        status = "Name:\t%s\n" % os.path.basename(argv0) + ("Cpus_allowed_list:\t%s\n" % cpus if cpus else "")
        (d / "status").write_bytes(status.encode())


def _fake_units(root, units):
    root.mkdir(exist_ok=True)
    for unit, (enabled, active) in units.items():
        for verb, text in (("is-enabled", enabled), ("is-active", active)):
            if text is not None:
                (root / ("%s.%s" % (unit, verb))).write_bytes((text + "\n").encode())


def _platform(tmp_path, procs=(), units=None, docker=None, docker_sudo_only=False,
              nvpmodel="NV Power Mode: 25W\n1\n", vcan=False, policy=None, real_roots=False,
              then=None, between="", client_env=None):
    """m_write_stamp against a fake host; the result carries .stamp (None if none was written),
    .timeouts (the first argument of every `timeout` call), .sudo_calls (every `sudo` call),
    .docker_calls (the arguments of every call of the docker stub, direct or through sudo) and
    .docker_envs (what each of those calls saw of DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG).

    client_env  {name: value} exported before the stamp is written: the caller's docker client
            configuration, which the library must keep out of its docker call

    procs   (pid, argv0, Cpus_allowed_list or None) rows of the fake /proc; None writes a status
            file with no such line
    units   {unit: (is-enabled text, is-active text)}; None for a text means systemctl prints nothing
    docker  ids `docker ps -q` prints; None makes docker fail
    nvpmodel  what `nvpmodel -q` prints (str or the raw bytes); it works only through sudo
    real_roots  PROC_ROOT=/proc and SYS_ROOT=/sys, as when nothing overrides them (use with
            policy="record": the host's own processes are then what is read)
    then    {"procs": rows, "units": {...}} that appear AFTER the stamp is written, before
            m_stamp_after runs (which then also runs); between: shell run at that point too
    """
    proc = tmp_path / "proc"
    _fake_proc(proc, procs)
    (tmp_path / "sys" / "module").mkdir(parents=True)
    if vcan:
        (tmp_path / "sys" / "module" / "vcan").mkdir()
    ud = tmp_path / "units"
    _fake_units(ud, units or UNITS_AS_INVENTORIED)
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    tlog, slog, dlog = tmp_path / "timeout.log", tmp_path / "sudo.log", tmp_path / "docker.log"
    # is-enabled / is-active print the unit's file. `show -p LoadState --value UNIT`, which the library
    # does not ask but a real systemctl answers, says `loaded` for a unit that has a file and
    # `not-found` for one that has none, so that a call of that shape is not read as a unit named -p.
    _stub(b / "systemctl", 'if [ "$1" = show ]; then\n'
                           '  u="${!#}"\n'
                           '  if [ -e "%(u)s/$u.is-enabled" ] || [ -e "%(u)s/$u.is-active" ]; then echo loaded; else echo not-found; fi\n'
                           '  exit 0\nfi\n'
                           '[ -r "%(u)s/$2.$1" ] || exit 1\ncat "%(u)s/$2.$1"' % {"u": _posix(ud)})
    # `timeout` as a guard: it fails unless it is asked for the 10 s deadline, then runs the rest
    _stub(b / "timeout", 'echo "$1" >> "%s"\n[ "$1" = 10 ] || exit 98\nshift\nexec "$@"' % _posix(tlog))
    # every call to docker is logged (its arguments, and what it sees of the client configuration in the
    # environment), so a test can say it was never asked, and which daemon it was pointed at
    denv = tmp_path / "docker-env.log"
    dlogs = 'echo "$*" >> "%s"\necho "host=${DOCKER_HOST-unset} context=${DOCKER_CONTEXT-unset} config=${DOCKER_CONFIG-unset}" >> "%s"\n' % (
        _posix(dlog), _posix(denv))
    if docker is None:
        _stub(b / "docker", dlogs + "exit 1")
    else:
        _stub(b / "docker", dlogs
              + ('[ -z "${VIA_SUDO:-}" ] && exit 1\n' if docker_sudo_only else "")
              + "".join("echo %s\n" % i for i in docker))
    if nvpmodel is None:
        _stub(b / "nvpmodel", "exit 1")
    else:
        (tmp_path / "nvpmodel.txt").write_bytes(nvpmodel if isinstance(nvpmodel, bytes) else nvpmodel.encode())
        _stub(b / "nvpmodel", '[ -n "${VIA_SUDO:-}" ] || exit 1\ncat "%s"' % _posix(tmp_path / "nvpmodel.txt"))
    out = tmp_path / "out"
    out.mkdir()
    steps = ["export " + " ".join('%s="%s"' % kv for kv in client_env.items()) if client_env else "",
             "" if policy is None else "PLATFORM_POLICY=%s" % policy,
             "PROC_ROOT=/proc; SYS_ROOT=/sys" if real_roots
             else 'PROC_ROOT="%s"; SYS_ROOT="%s"' % (_posix(proc), _posix(tmp_path / "sys")),
             'OUT="%s"; N=1000; K=12; WARMUP=200; INTERVAL_MS=2' % _posix(out),
             'm_write_stamp "$OUT/stamp.json" \'"experiment": "t"\' \'"nvpmodel": "25W"\'']
    if then is not None:
        _fake_proc(tmp_path / "proc_then", then.get("procs", ()))
        _fake_units(tmp_path / "units_then", then.get("units", {}))
        steps += ['cp -R "%s/." "%s/"' % (_posix(tmp_path / "proc_then"), _posix(proc)),
                  'cp -R "%s/." "%s/"' % (_posix(tmp_path / "units_then"), _posix(ud))]
    if between:
        steps.append(between)
    if then is not None or between:
        steps.append('m_stamp_after "$OUT/stamp.json"')
    steps.append("echo REACHED")
    r = _run(tmp_path, "\n".join(steps), sudo="echo \"$*\" >> \"%s\"\n%s" % (_posix(slog), SUDO_N))
    stamp = out / "stamp.json"
    r.stamp = json.loads(stamp.read_text(encoding="utf-8")) if stamp.exists() else None
    r.timeouts = tlog.read_text().split() if tlog.exists() else []
    r.sudo_calls = slog.read_text().splitlines() if slog.exists() else []
    r.docker_calls = dlog.read_text().splitlines() if dlog.exists() else []
    r.docker_envs = denv.read_text().splitlines() if denv.exists() else []
    return r


def _refused(r, *names):
    assert r.returncode != 0 and "REACHED" not in r.stdout, r.stdout
    assert r.stamp is None, "a refused run must not leave a stamp"
    for n in names:
        assert n in r.stderr, r.stderr


def test_platform_with_no_daemons_is_recorded_as_not_running(tmp_path):
    r = _platform(tmp_path, procs=[(1, "/sbin/init", "0-5"), (2, "", None)])
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    p = r.stamp["platform"]
    assert p["dockerd_cpus"] == "not running" and p["containerd_cpus"] == "not running"
    assert p["containers_running"] == "n/a" and p["policy"] == "refuse" and p["vcan_loaded"] is False
    assert p["nvpmodel"] == "NV Power Mode: 25W 1"
    assert p["docker"] == {"enabled": "enabled", "active": "inactive"}
    assert p["containerd_shims"] == 0 and isinstance(p["containerd_shims"], int)


def test_dockerd_on_every_core_refuses_the_run(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "0-5")])
    _refused(r, "dockerd is running on cores '0-5', outside {3,5}", "docker.socket", "containerd", "S6",
             "PLATFORM_POLICY=record")


def test_record_policy_writes_the_stamp_with_dockerd_on_every_core(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "0-5")], policy="record")
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    p = r.stamp["platform"]
    assert p["dockerd_cpus"] == "0-5" and p["policy"] == "record"
    assert p["containers_running"] == "unknown"     # dockerd runs and the stub docker cannot answer


@pytest.mark.parametrize("cpus", ["3,5", "3", "5"])
def test_dockerd_confined_to_a_subset_of_3_5_passes(tmp_path, cpus):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", cpus)], docker=[])
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    assert r.stamp["platform"]["dockerd_cpus"] == cpus and r.stamp["platform"]["policy"] == "refuse"


@pytest.mark.parametrize("cpus", ["3-5", "0-5", "4", "0-2,5", "3,5,6"])
def test_dockerd_allowed_on_any_other_core_refuses_the_run(tmp_path, cpus):
    """3-5 is core 4 as well: a range is expanded, not compared as text."""
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", cpus)])
    _refused(r, "dockerd is running on cores '%s'" % cpus)


def test_containerd_outside_the_host_cores_refuses_the_run(tmp_path):
    r = _platform(tmp_path, procs=[(700, "/usr/bin/containerd", "0-3"), (812, "/usr/bin/dockerd", "3,5")],
                  docker=[])
    _refused(r, "containerd is running on cores '0-3'")
    assert "dockerd is running" not in r.stderr


def test_containerd_confined_beside_a_confined_dockerd_passes(tmp_path):
    r = _platform(tmp_path, procs=[(700, "/usr/bin/containerd", "5"), (812, "/usr/bin/dockerd", "3,5")],
                  docker=[])
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["containerd_cpus"] == "5"


def test_containerd_alone_on_every_core_refuses_the_run(tmp_path):
    _refused(_platform(tmp_path, procs=[(700, "/usr/bin/containerd", "0-5")]), "containerd", "0-5")


def test_containerd_on_every_core_is_recorded_under_the_record_policy(tmp_path):
    r = _platform(tmp_path, procs=[(700, "/usr/bin/containerd", "0-5")], policy="record")
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["containerd_cpus"] == "0-5"
    assert r.stamp["platform"]["dockerd_cpus"] == "not running"


def test_only_a_daemons_own_argv0_counts_as_the_daemon(tmp_path):
    """The shim, the proxy, the CLI, a longer name and a shell that merely mentions it are not it."""
    procs = [(10, "/usr/bin/containerd-shim-runc-v2", "0-5"), (11, "/usr/bin/docker-proxy", "0-5"),
             (12, "/opt/not-dockerd", "0-5"), (13, "/usr/bin/docker", "0-5"),
             (14, "bash\0-c\0dockerd", "0-5"), (15, "/usr/bin/containerd-stress", "0-5")]
    r = _platform(tmp_path, procs=procs)
    assert r.returncode == 0, r.stderr
    p = r.stamp["platform"]
    assert p["dockerd_cpus"] == "not running" and p["containerd_cpus"] == "not running"
    assert p["containerd_shims"] == 1


# ------------------------------------------------------------ every daemon, not the first

def test_a_second_dockerd_outside_the_host_cores_refuses_the_run(tmp_path):
    """One confined dockerd must not vouch for another: /proc order has no meaning."""
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5"), (900, "/usr/bin/dockerd", "0-5")])
    _refused(r, "dockerd is running on cores '3,5;0-5', outside {3,5}")


def test_the_unconfined_dockerd_is_found_whichever_pid_comes_first(tmp_path):
    r = _platform(tmp_path, procs=[(99, "/usr/bin/dockerd", "0-5"), (812, "/usr/bin/dockerd", "3,5")])
    _refused(r, "dockerd is running on cores '0-5;3,5', outside {3,5}")


def test_a_second_containerd_outside_the_host_cores_refuses_the_run(tmp_path):
    r = _platform(tmp_path, procs=[(700, "/usr/bin/containerd", "5"), (701, "/usr/bin/containerd", "0-3")])
    _refused(r, "containerd is running on cores '5;0-3', outside {3,5}")


def test_every_dockerd_is_recorded_in_pid_order_joined_with_semicolons(tmp_path):
    """99 comes before 812 by number, not by the /proc directory's text order."""
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3"), (99, "/usr/bin/dockerd", "5"),
                                   (1500, "/usr/bin/dockerd", "3,5")], docker=[])
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["dockerd_cpus"] == "5;3;3,5"


def test_every_dockerd_is_recorded_under_the_record_policy(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5"), (900, "/usr/bin/dockerd", "0-5")],
                  policy="record")
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["dockerd_cpus"] == "3,5;0-5"


def test_a_second_dockerd_whose_core_list_cannot_be_read_refuses_the_run(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5"), (900, "/usr/bin/dockerd", None)])
    _refused(r, "dockerd is running on cores '3,5;unknown', its allowed cores could not be read")


# ------------------------------------------------------------ a list that cannot be read

def test_a_daemon_whose_core_list_cannot_be_read_is_refused_not_assumed_confined(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", None)])
    _refused(r, "dockerd is running on cores 'unknown', its allowed cores could not be read")
    assert "outside {3,5}" not in r.stderr, "it was not shown to be outside anything"


def test_a_containerd_whose_core_list_cannot_be_read_says_so_too(tmp_path):
    r = _platform(tmp_path, procs=[(700, "/usr/bin/containerd", None)])
    _refused(r, "containerd is running on cores 'unknown', its allowed cores could not be read")
    assert "outside {3,5}" not in r.stderr


def test_a_daemon_whose_core_list_cannot_be_read_is_recorded_as_unknown_under_record(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", None)], policy="record")
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["dockerd_cpus"] == "unknown"


def test_one_refusal_names_every_reason(tmp_path):
    procs = [(700, "/usr/bin/containerd", "0-3"), (812, "/usr/bin/dockerd", None)]
    r = _platform(tmp_path, procs=procs, units={"docker.socket": ("enabled", "active")})
    _refused(r, "dockerd is running on cores 'unknown', its allowed cores could not be read",
             "containerd is running on cores '0-3', outside {3,5}", "docker.socket is active")


# ------------------------------------------------------------ docker.socket

def test_an_active_docker_socket_refuses_the_run_though_no_daemon_runs(tmp_path):
    """Socket activation would start dockerd mid-run, on whatever core the scheduler picks."""
    r = _platform(tmp_path, units={"docker": ("enabled", "inactive"), "docker.socket": ("enabled", "active"),
                                   "containerd": ("enabled", "inactive")})
    _refused(r, "docker.socket is active", "socket activation", "S6", "PLATFORM_POLICY=record")
    assert "is running on cores" not in r.stderr


def test_an_active_docker_socket_is_recorded_under_the_record_policy(tmp_path):
    r = _platform(tmp_path, units={"docker.socket": ("enabled", "active")}, policy="record")
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    assert r.stamp["platform"]["docker_socket"] == {"enabled": "enabled", "active": "active"}


@pytest.mark.parametrize("active", ["inactive", "failed", None])
def test_a_docker_socket_that_is_not_active_does_not_refuse_the_run(tmp_path, active):
    r = _platform(tmp_path, units={"docker.socket": ("enabled", active)})
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    assert r.stamp["platform"]["docker_socket"]["active"] == (active or "unknown")


@pytest.mark.parametrize("active", ["activating", "reloading"])
def test_a_docker_socket_on_its_way_up_or_being_reloaded_refuses_the_run_too(tmp_path, active):
    """Neither is `active` yet or any more, and either can take the connection that starts dockerd."""
    r = _platform(tmp_path, units={"docker": ("enabled", "inactive"), "docker.socket": ("enabled", active),
                                   "containerd": ("enabled", "inactive")})
    _refused(r, "docker.socket is %s" % active, "socket activation", "S6", "PLATFORM_POLICY=record")
    assert "is running on cores" not in r.stderr


@pytest.mark.parametrize("active", ["activating", "reloading"])
def test_a_docker_socket_on_its_way_up_or_being_reloaded_is_recorded_under_the_record_policy(tmp_path, active):
    r = _platform(tmp_path, units={"docker.socket": ("enabled", active)}, policy="record")
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    assert r.stamp["platform"]["docker_socket"] == {"enabled": "enabled", "active": active}


def test_a_docker_socket_in_transition_at_the_end_of_a_run_is_recorded_not_refused(tmp_path):
    r = _platform(tmp_path, then={"units": {"docker.socket": ("enabled", "activating")}})
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    assert r.stamp["platform"]["docker_socket"]["active"] == "inactive"
    assert r.stamp["platform_after"]["docker_socket"]["active"] == "activating"


@pytest.mark.parametrize("procs,units", [
    ([(812, "/usr/bin/dockerd", "0-5")], None),                                   # dockerd on every core
    ([(812, "/usr/bin/dockerd", "3,5")], {"docker.socket": ("enabled", "active")}),   # a confined dockerd, an active socket
    ([(812, "/usr/bin/dockerd", "3,5"), (900, "/usr/bin/dockerd", None)], None),      # a dockerd whose cores are unreadable
])
def test_a_refused_run_never_asks_docker_what_it_runs(tmp_path, procs, units):
    """`docker ps` under its deadline is for a run that goes ahead: a refused one must not wait for a
    wedged dockerd first. The docker stub would answer, and logs every call; `timeout` and every sudo call
    are looked at too, so neither the direct try nor the sudo one is made."""
    r = _platform(tmp_path, procs=procs, units=units, docker=["a1", "b2"], docker_sudo_only=False)
    _refused(r)
    assert r.docker_calls == [] and r.timeouts == []
    assert not any("docker" in c or "timeout" in c for c in r.sudo_calls), r.sudo_calls


def test_a_unit_word_with_a_quote_or_a_backslash_cannot_break_the_stamp(tmp_path):
    """The words are cut to a safe alphabet before they reach the JSON, at the start and at the end."""
    units = {"docker": ('ena"bled', 'inact"ive'), "docker.socket": ("enabled", "inactive"),
             "containerd": ("ena\\bled", "active")}
    r = _platform(tmp_path, units=units, then={"units": {"docker": ('en"abled', 'act"ive')}})
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr      # _platform parsed the stamp as JSON
    assert r.stamp["platform"]["docker"] == {"enabled": "enabled", "active": "inactive"}
    assert r.stamp["platform"]["containerd"] == {"enabled": "enabled", "active": "active"}
    assert r.stamp["platform_after"]["docker"] == {"enabled": "enabled", "active": "active"}


def test_active_docker_and_containerd_units_with_confined_daemons_pass(tmp_path):
    """Only the socket is a reason of its own: a confined daemon under an active service is
    allowed (the choice to run beside it)."""
    units = {"docker": ("enabled", "active"), "docker.socket": ("enabled", "inactive"),
             "containerd": ("enabled", "active")}
    r = _platform(tmp_path, units=units, procs=[(700, "/usr/bin/containerd", "5"), (812, "/usr/bin/dockerd", "3,5")],
                  docker=[])
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["docker"]["active"] == "active"


# ------------------------------------------------------------ what is recorded

@pytest.mark.parametrize("policy", ["bogus", "off", "RECORD"])
def test_an_unknown_platform_policy_dies_even_with_nothing_running(tmp_path, policy):
    r = _platform(tmp_path, policy=policy)
    _refused(r, "PLATFORM_POLICY='%s' is not a policy" % policy)


@pytest.mark.parametrize("loaded", [True, False])
def test_vcan_loaded_is_read_from_sys_module(tmp_path, loaded):
    r = _platform(tmp_path, vcan=loaded)
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["vcan_loaded"] is loaded


def test_the_platform_object_has_every_key_and_the_stamp_stays_valid_json(tmp_path):
    units = {"docker": ("disabled", "failed"), "docker.socket": ("masked", "inactive"),
             "containerd": ("enabled-runtime and more", "active")}
    procs = [(812, "/usr/bin/dockerd", "3,5"), (700, "/usr/bin/containerd", "5"),
             (701, "/usr/bin/containerd-shim-runc-v2", "0-5"), (702, "/usr/bin/containerd-shim-runc-v2", "0-5")]
    r = _platform(tmp_path, procs=procs, units=units, docker=["a1", "b2"], vcan=True)
    assert r.returncode == 0, r.stderr
    j = r.stamp
    p = j["platform"]
    assert set(p) == PLATFORM_KEYS
    assert p == {"policy": "refuse", "proc_root": _posix(tmp_path / "proc"), "sys_root": _posix(tmp_path / "sys"),
                 "nvpmodel": "NV Power Mode: 25W 1",
                 "docker": {"enabled": "disabled", "active": "failed"},
                 "docker_socket": {"enabled": "masked", "active": "inactive"},
                 "containerd": {"enabled": "enabled-runtime", "active": "active"},
                 "dockerd_cpus": "3,5", "containerd_cpus": "5", "containerd_shims": 2, "containers_running": "2",
                 "vcan_loaded": True}
    # the harnesses' own "nvpmodel" line is a different key at the top level, and neither eats the other
    assert j["nvpmodel"] == "25W" and j["experiment"] == "t" and j["n"] == 1000


def test_a_unit_systemctl_prints_nothing_for_is_recorded_as_unknown(tmp_path):
    r = _platform(tmp_path, units={"docker": (None, "inactive")})
    assert r.returncode == 0, r.stderr
    p = r.stamp["platform"]
    assert p["docker"] == {"enabled": "unknown", "active": "inactive"}
    assert p["docker_socket"] == {"enabled": "unknown", "active": "unknown"}


# ------------------------------------------------------------ containerd's shims (recorded only)

def test_containerd_shims_are_counted_by_argv0_prefix(tmp_path):
    procs = [(10, "/usr/bin/containerd-shim-runc-v2", "0-5"), (11, "/usr/bin/containerd-shim-runc-v2", "0-5"),
             (12, "containerd-shim", "0-5"), (13, "/usr/bin/containerd-shim-runsc-v1", None),
             (20, "/usr/bin/containerd", "5"),                        # the daemon is not a shim
             (21, "/usr/bin/xcontainerd-shim-runc-v2", "0-5"),        # the prefix is of the basename
             (22, "bash\0-c\0containerd-shim-x", "0-5"),              # a shell that names one
             (23, "", None)]                                          # a kernel thread
    r = _platform(tmp_path, procs=procs)
    assert r.returncode == 0, r.stderr
    p = r.stamp["platform"]
    assert p["containerd_shims"] == 4
    assert p["containerd_cpus"] == "5"


def test_shims_outside_the_host_cores_are_recorded_not_refused(tmp_path):
    procs = [(10, "/usr/bin/containerd-shim-runc-v2", "0-5"), (812, "/usr/bin/dockerd", "3,5"),
             (700, "/usr/bin/containerd", "3,5")]
    r = _platform(tmp_path, procs=procs, docker=[])
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["containerd_shims"] == 1 and r.stamp["platform"]["policy"] == "refuse"


# ------------------------------------------------------------ the roots the check read

def test_the_stamp_records_the_proc_and_sys_roots_it_read(tmp_path):
    r = _platform(tmp_path)
    assert r.returncode == 0, r.stderr
    p = r.stamp["platform"]
    assert p["proc_root"] == _posix(tmp_path / "proc") and p["sys_root"] == _posix(tmp_path / "sys")
    assert "WARNING: PROC_ROOT overridden" in r.stdout and "WARNING: SYS_ROOT overridden" in r.stdout


def test_roots_that_nothing_overrides_are_recorded_as_proc_and_sys(tmp_path):
    r = _platform(tmp_path, policy="record", real_roots=True)
    assert r.returncode == 0, r.stderr
    p = r.stamp["platform"]
    assert p["proc_root"] == "/proc" and p["sys_root"] == "/sys" and set(p) == PLATFORM_KEYS
    assert "overridden" not in r.stdout


def test_a_string_going_into_the_stamp_is_printable_ascii_with_quotes_escaped(tmp_path):
    snippet = ("_json_safe 'a\"b\\c'; echo\n"
               "_json_safe \"$(printf 'x\\001y\\377z\\033')\"; echo")
    r = _run(tmp_path, snippet)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("\n")[:2] == ['a\\"b\\\\c', "xyz"]


# ------------------------------------------------------------ containers, nvpmodel and the guards

@pytest.mark.parametrize("ids,count", [([], "0"), (["a1"], "1"), (["a1", "b2", "c3"], "3")])
def test_containers_running_counts_the_lines_docker_ps_prints(tmp_path, ids, count):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=ids)
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["containers_running"] == count


def test_containers_running_falls_back_to_sudo(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=["a1", "b2"],
                  docker_sudo_only=True)
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["containers_running"] == "2"


def test_containers_running_is_unknown_when_docker_ps_fails_both_ways(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=None)
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["containers_running"] == "unknown"


@pytest.mark.parametrize("via_sudo,expected", [(False, ["10"]), (True, ["10", "10"])])
def test_docker_ps_always_runs_under_a_ten_second_deadline(tmp_path, via_sudo, expected):
    """A wedged dockerd must not hang the start of an unattended run: the `timeout` stub fails
    (98) unless asked for 10, and the log shows it was asked, on the direct try and the sudo one."""
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=["a1"], docker_sudo_only=via_sudo)
    assert r.returncode == 0, r.stderr
    assert r.timeouts == expected
    assert r.docker_calls == ["-H unix:///run/docker.sock ps -q --no-trunc"] * len(expected)
    assert r.stamp["platform"]["containers_running"] == "1"


DOCKER_CLIENT_ELSEWHERE = {"DOCKER_HOST": "tcp://203.0.113.9:2375", "DOCKER_CONTEXT": "remote-elsewhere",
                           "DOCKER_CONFIG": "/nonexistent/docker-config-elsewhere"}
DOCKER_SYSTEM_CMD = "env -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_CONFIG docker -H unix:///run/docker.sock ps -q --no-trunc"


@pytest.mark.parametrize("via_sudo", [False, True])
def test_docker_ps_asks_the_system_daemon_whatever_the_callers_client_configuration_says(tmp_path, via_sudo):
    """The caller's DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG point elsewhere: on every call -- the
    start's and the end state's (m_stamp_after), direct and through sudo -n, the fallback whose sudo
    passes the environment on here -- the docker stub sees all three unset and -H unix:///run/docker.sock,
    the daemon platform-quiesce.sh stops. The control: the same stub run with nothing removing them sees them."""
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=["a1"], docker_sudo_only=via_sudo,
                  client_env=DOCKER_CLIENT_ELSEWHERE, then={})
    assert r.returncode == 0, r.stderr
    n = 2 * (2 if via_sudo else 1)              # the start and the end state, each a direct call and, if it fails, a sudo one
    assert r.docker_calls == ["-H unix:///run/docker.sock ps -q --no-trunc"] * n
    assert r.docker_envs == ["host=unset context=unset config=unset"] * n
    assert r.timeouts == ["10"] * n
    assert [c for c in r.sudo_calls if "docker" in c] == ["-n timeout 10 " + DOCKER_SYSTEM_CMD] * (n // 2 if via_sudo else 0)
    assert r.stamp["platform"]["containers_running"] == "1" and r.stamp["platform_after"]["containers_running"] == "1"
    control = subprocess.run([BASH, _posix(tmp_path / "bin" / "docker"), "-H", "unix:///run/docker.sock", "ps", "-q", "--no-trunc"],
                             capture_output=True, text=True, env=dict(os.environ, VIA_SUDO="1", **DOCKER_CLIENT_ELSEWHERE))
    assert control.returncode == 0
    envs = (tmp_path / "docker-env.log").read_text().splitlines()
    assert envs[-1] == "host=tcp://203.0.113.9:2375 context=remote-elsewhere config=/nonexistent/docker-config-elsewhere"


def test_no_container_query_is_made_without_a_dockerd(tmp_path):
    r = _platform(tmp_path, docker=["a1"])
    assert r.returncode == 0, r.stderr
    assert r.timeouts == [] and r.stamp["platform"]["containers_running"] == "n/a"


def test_every_sudo_call_of_the_platform_check_is_non_interactive(tmp_path):
    """The stub refuses a sudo without -n (97), and the nvpmodel stub works only through sudo:
    an nvpmodel that reads back proves the -n call was made; the log proves no other kind was."""
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=["a1"], docker_sudo_only=True)
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["nvpmodel"] == "NV Power Mode: 25W 1"
    assert r.stamp["python3_under_sudo"].endswith("python3")
    assert len(r.sudo_calls) >= 3 and all(c.startswith("-n ") for c in r.sudo_calls), r.sudo_calls


def test_nvpmodel_that_cannot_be_read_is_recorded_as_unavailable(tmp_path):
    r = _platform(tmp_path, nvpmodel=None)
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["nvpmodel"] == "unavailable"


def test_a_hostile_nvpmodel_line_cannot_break_the_stamp(tmp_path):
    r = _platform(tmp_path, nvpmodel='NV "Power"\tMode\\ 25W\r\n1\n')
    assert r.returncode == 0, r.stderr
    assert r.stamp["platform"]["nvpmodel"] == 'NV "Power" Mode\\ 25W 1'


def test_nvpmodel_output_is_cut_to_printable_ascii_before_it_reaches_the_stamp(tmp_path):
    """Colour escapes and a byte that is no UTF-8 would each make the stamp unparseable, and a
    stamp that does not parse refuses the run. The stamp is read back as UTF-8 here."""
    r = _platform(tmp_path, nvpmodel=b"\x1b[1mNV Power Mode: 25W\x1b[0m\n1\n\xff")
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    nv = r.stamp["platform"]["nvpmodel"]
    assert "NV Power Mode: 25W" in nv and nv.endswith(" 1")
    assert nv.isascii() and nv.isprintable() and "\x1b" not in nv


# ------------------------------------------------------------ no systemctl, no docker, no nvpmodel

# Found by removing each in turn: without any of these the stamp fails or, for sh, silently
# records python3_under_sudo as "unavailable". `env` by name is needed only for the docker call
# (`timeout 10 env -u ... docker`; the stubs' shebang names /usr/bin/env, which finds `bash` here). grep,
# timeout and env are used only when a dockerd is to be asked what it runs; without them that answer
# is "unknown" either way.
TOOLS_THE_STAMP_NEEDS = ["bash", "sh", "date", "basename", "uname", "sha256sum", "cut", "tr", "sed", "awk",
                         "sort", "uniq", "grep", "timeout", "env"]


def _tools_only(tmp_path, names):
    """A PATH directory of symlinks to just these tools (a copy of each where symlinks cannot be made)."""
    d = tmp_path / "tools"
    d.mkdir()
    for n in names:
        src = shutil.which(n)
        if src is None:
            pytest.skip("no %s on this machine" % n)
        try:
            os.symlink(src, str(d / n))
        except (OSError, NotImplementedError):
            pytest.skip("cannot make symlinks here")
    return d


@pytest.mark.parametrize("with_dockerd", [False, True])
def test_a_host_without_systemctl_docker_or_nvpmodel_still_stamps_under_errexit_and_pipefail(tmp_path,
                                                                                            with_dockerd):
    """The a1.metal shape, and the shape launch-qnx-kvm-bridged.sh runs the library in. A tool the
    library needs and this list lacks surfaces as 'command not found' -- a `|| true` would hide it
    behind 'unavailable' or 'unknown' and the stamp would still parse, so stderr is checked too."""
    tools = _tools_only(tmp_path, TOOLS_THE_STAMP_NEEDS)
    proc = tmp_path / "proc"
    _fake_proc(proc, [(812, "/usr/bin/dockerd", "3,5"), (700, "/usr/bin/containerd", "5"),
                      (701, "/usr/bin/containerd-shim-runc-v2", "0-5")] if with_dockerd else [(1, "/sbin/init", "0-5")])
    (tmp_path / "sys" / "module").mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir()
    snippet = ('PROC_ROOT="%s"; SYS_ROOT="%s"; OUT="%s"; N=1000; K=12; WARMUP=200; INTERVAL_MS=2\n'
               'm_write_stamp "$OUT/stamp.json" \'"experiment": "t"\'\n'
               'm_stamp_after "$OUT/stamp.json"\n'
               'echo REACHED' % (_posix(proc), _posix(tmp_path / "sys"), _posix(out)))
    r = _run(tmp_path, snippet, only=[tools], strict=True, sudo=SUDO_N)
    path = os.pathsep.join([_posix(tmp_path / "bin"), _posix(tools)])
    assert all(shutil.which(n, path=path) is None for n in ("systemctl", "docker", "nvpmodel"))
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stdout + r.stderr
    assert "not found" not in r.stderr and "No such file" not in r.stderr, r.stderr
    j = json.loads((out / "stamp.json").read_text(encoding="utf-8"))
    assert j["python3_under_sudo"].endswith("python3")      # sh was found, or this would say "unavailable"
    for key in ("platform", "platform_after"):
        p = j[key]
        assert set(p) == PLATFORM_KEYS
        assert p["nvpmodel"] == "unavailable"
        for unit in ("docker", "docker_socket", "containerd"):
            assert p[unit] == {"enabled": "absent", "active": "absent"}, (key, unit)
        assert p["dockerd_cpus"] == ("3,5" if with_dockerd else "not running")
        assert p["containers_running"] == ("unknown" if with_dockerd else "n/a")
        assert p["containerd_shims"] == (1 if with_dockerd else 0)


# ------------------------------------------------------------ the end state (m_stamp_after)

def test_the_end_state_is_recorded_beside_the_start_with_the_same_keys(tmp_path):
    r = _platform(tmp_path, then={"procs": [(812, "/usr/bin/dockerd", "0-5"), (813, "/usr/bin/containerd-shim-runc-v2", "0-5")],
                                  "units": {"docker.socket": ("enabled", "active")}},
                  docker=["a1", "b2"])
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    j = r.stamp
    p, a = j["platform"], j["platform_after"]
    assert set(p) == PLATFORM_KEYS and set(a) == PLATFORM_KEYS
    assert p["dockerd_cpus"] == "not running" and p["docker_socket"]["active"] == "inactive"
    assert p["containers_running"] == "n/a" and p["containerd_shims"] == 0 and p["policy"] == "refuse"
    assert a["dockerd_cpus"] == "0-5" and a["docker_socket"] == {"enabled": "enabled", "active": "active"}
    assert a["containers_running"] == "2" and a["containerd_shims"] == 1
    assert a["proc_root"] == p["proc_root"] and a["nvpmodel"] == "NV Power Mode: 25W 1"
    # the older keys m_stamp_after writes are still there, and the run's own were not disturbed
    assert "governor_after" in j and "cur_freq_khz_after" in j and j["experiment"] == "t" and j["n"] == 1000


def test_the_end_state_never_refuses_and_records_its_policy_as_record(tmp_path):
    """dockerd on every core and an active socket would refuse a START; at the END they are recorded."""
    r = _platform(tmp_path, then={"procs": [(812, "/usr/bin/dockerd", "0-5"), (700, "/usr/bin/containerd", None)],
                                  "units": {"docker.socket": ("enabled", "active")}})
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    a = r.stamp["platform_after"]
    assert a["policy"] == "record" and r.stamp["platform"]["policy"] == "refuse"
    assert a["containerd_cpus"] == "unknown" and a["docker_socket"]["active"] == "active"
    assert "FATAL" not in r.stderr


def test_the_end_state_keeps_the_stamp_valid_json_even_if_it_cannot_be_read(tmp_path):
    r = _platform(tmp_path, between='_platform_json() { printf "{not json"; }')
    assert r.returncode == 0 and "REACHED" in r.stdout, r.stderr
    assert "error" in r.stamp["platform_after"] and "policy" in r.stamp["platform"]


def test_the_end_state_of_an_unchanged_host_matches_the_start(tmp_path):
    r = _platform(tmp_path, procs=[(812, "/usr/bin/dockerd", "3,5")], docker=["a1"], between="true")
    assert r.returncode == 0, r.stderr
    p, a = r.stamp["platform"], r.stamp["platform_after"]
    assert {k: v for k, v in a.items() if k != "policy"} == {k: v for k, v in p.items() if k != "policy"}


def test_probe_refuses_a_window_the_sampler_did_not_record(tmp_path):
    """The per-window check must run inside m_probe, not only in the preflight:
    here the preflight passes, then the CCF node disappears before the arm."""
    fake = tmp_path / "fakeprobe.py"
    fake.write_bytes(b"import sys, json, time\nout = sys.argv[sys.argv.index('--out') + 1]\n"
                     b"time.sleep(1.5)\nopen(out, 'w').write(json.dumps({'summary': {}}))\n")
    snippet = ('N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; PROBE="%s"; '
               'taskset() { shift 2; "$@"; }; m_sampler_preflight; rm -f "$EMC_CCF"; '
               'SAMPLE_WINDOW=1 m_probe "$OUT" gone_r1 127.0.0.1 1; echo SHOULD NOT REACH' % _posix(fake))
    r = _sampler(tmp_path, snippet)
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "complete reading(s) during gone_r1" in r.stderr


# A sudo that behaves like the real one where it matters: it runs the command as
# its child and does NOT pass on a TERM sent to it. Real sudo declines to relay a
# signal that comes from the command's own process group, which is where the
# harness's `sudo -n kill` sat -- so on the board the stop was simply ignored.
SUDO_NO_RELAY = """[ "$1" = -n ] && shift
trap ':' TERM
"$@" & c=$!
while kill -0 "$c" 2>/dev/null; do wait "$c"; done
wait "$c"
"""


def test_sampler_stop_really_stops_when_sudo_will_not_relay(tmp_path):
    """A sudo that does not relay a stop must not leave the sampler running.

    An exec-style stub would hide the wrapper process and miss this case.
    """
    snippet = ('m_sampler_preflight; t0=$SECONDS; m_sampler_start s; sleep 1.2; m_sampler_stop; echo "rc=$?"; '
               'echo "took=$((SECONDS - t0))"; a=$(wc -l < "$OUT/clk-s.log"); sleep 1.3; '
               'b=$(wc -l < "$OUT/clk-s.log"); echo "lines $a $b"')
    r = _sampler(tmp_path, snippet, sudo=SUDO_NO_RELAY)
    assert r.returncode == 0, r.stderr
    assert "rc=0" in r.stdout, r.stdout
    took = int(r.stdout.split("took=")[1].split()[0])
    assert took <= 6, "stop took %d s -- it waited for the ceiling" % took
    a, b = r.stdout.split("lines ")[1].split()[:2]
    assert a == b and int(a) >= 1, "the clock loop kept writing after stop: %s -> %s" % (a, b)



# ============================================================ a window must be traced across its length

CLK_OK = "1000000000.000001 emc_bpmp_hz=2000000000 emc_ccf_hz=200000000 gpu_hz=300000000"     # made up, as above


@pytest.mark.parametrize("clk,tg,ms,ok", [
    (5, 4, 5000, True),      # 5 s window: needs 5 clock and 4 tegrastats lines
    (1, 4, 5000, False),     # the review's case: one sample, then a wedged read
    (5, 3, 5000, False),
    (1, 1, 1600, True),      # the preflight's 1.6 s
    (1, 1, 0, True),         # length unknown: at least one of each
    (12, 11, 12500, True),   # a stalled window runs past the probe's timeout
    (6, 11, 12500, False),
])
def test_a_window_needs_half_its_nominal_samples(tmp_path, clk, tg, ms, ok):
    """FOUND BY REVIEW: one sample passed for a 3 s window the stamp called traced every 500 ms."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "clk-a_r1.log").write_bytes(("\n".join([CLK_OK] * clk) + "\n").encode())
    (out / "tegra-a_r1.log").write_bytes(("\n".join([TEGRA_LINE_ROOT.format(pct=0)] * tg) + "\n").encode())
    r = _run(tmp_path, 'OUT="%s"; m_sampler_require a_r1 %d; echo PASSED' % (_posix(out), ms))
    assert ("PASSED" in r.stdout) is ok, r.stderr


def test_a_user_tegrastats_line_does_not_count(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "clk-a_r1.log").write_bytes((CLK_OK + "\n").encode())
    (out / "tegra-a_r1.log").write_bytes((TEGRA_LINE.format(pct=0) + "\n").encode())
    r = _run(tmp_path, 'OUT="%s"; m_sampler_require a_r1; echo PASSED' % _posix(out))
    assert "PASSED" not in r.stdout and "is it running as root?" in r.stderr


# ============================================================ stalls, recorded

def _stall_server(stall_at, stall_s):
    """An echo server that stops answering at frame `stall_at` for `stall_s` seconds."""
    import socket
    import threading
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                c, _ = srv.accept()
            except OSError:
                return
            n = 0
            while not stop.is_set():
                buf = b""
                try:
                    while len(buf) < 64:
                        chunk = c.recv(64 - len(buf))
                        if not chunk:
                            break
                        buf += chunk
                except OSError:
                    break
                if len(buf) < 64:
                    break
                n += 1
                if n == stall_at:
                    stop.wait(stall_s)
                try:
                    c.sendall(buf)
                except OSError:
                    break
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1], stop


def _probe_cmd(port, *extra):
    import sys
    return [sys.executable, PROBE, "--host", "127.0.0.1", "--port", str(port)] + list(extra)


def test_probe_writes_a_stall_record_and_still_no_result(tmp_path):
    srv, port, stop = _stall_server(stall_at=50, stall_s=3)
    out, st = tmp_path / "lat.json", tmp_path / "stall.json"
    r = subprocess.run(_probe_cmd(port, "--n", "100", "--warmup", "10", "--interval-ms", "1",
                                  "--timeout-s", "1", "--tag", "s_r1", "--out", str(out),
                                  "--stall-out", str(st)),
                       capture_output=True, text=True, timeout=60)
    stop.set()
    srv.close()
    assert r.returncode == 3, r.stdout + r.stderr
    assert not out.exists(), "a stalled arm must not leave a result file"
    rec = json.loads(st.read_text())
    s = rec["stall"]
    assert s["tag"] == "s_r1" and s["kind"] == "timeout" and s["timeout_s"] == 1.0
    assert s["at_sample"] == 49 and s["of"] == 110 and s["warmup"] == 10
    assert len(rec["samples_before_ms"]) == 39, "the timed samples before the stall, in order"
    for k in ("sched_policy", "sched_priority", "cpu_affinity"):
        assert k in s


def test_probe_measures_recovery(tmp_path):
    """Nothing listens for ~1 s, then an echo server does: recovered, after about that long."""
    import socket
    import threading
    import time as _t
    probe_port = socket.socket()
    probe_port.bind(("127.0.0.1", 0))
    port = probe_port.getsockname()[1]
    probe_port.close()

    def late():
        _t.sleep(1.0)
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        c, _ = srv.accept()
        c.sendall(c.recv(64))
        c.close()
        srv.close()
    threading.Thread(target=late, daemon=True).start()
    out = tmp_path / "rec.json"
    r = subprocess.run(_probe_cmd(port, "--tag", "s_r1", "--await-recovery", "20", "--out", str(out)),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    rec = json.loads(out.read_text())
    assert rec["recovered"] is True and rec["tag"] == "s_r1" and 0.5 <= rec["after_s"] < 10


def test_probe_reports_no_recovery_on_the_deadline(tmp_path):
    """A listener that accepts and never answers -- a guest still stalled."""
    import socket
    sk = socket.socket()
    sk.bind(("127.0.0.1", 0))
    sk.listen(16)
    port = sk.getsockname()[1]
    out = tmp_path / "rec.json"
    r = subprocess.run(_probe_cmd(port, "--tag", "s_r1", "--await-recovery", "2.5", "--out", str(out)),
                       capture_output=True, text=True, timeout=60)
    sk.close()
    assert r.returncode == 4 and "NOT RECOVERED" in r.stdout, r.stdout
    assert json.loads(out.read_text())["recovered"] is False


def _fake_probe(tmp_path, rc, stall=True):
    """A probe that exits `rc`, writing a stall record where --stall-out asks when `stall`."""
    fake = tmp_path / "fakeprobe.py"
    fake.write_bytes(("import sys, json\n"
                      "a = sys.argv\n"
                      "if '--stall-out' in a and %r:\n"
                      "    open(a[a.index('--stall-out') + 1], 'w').write(json.dumps({'stall': {}}))\n"
                      "if %d == 0:\n"
                      "    open(a[a.index('--out') + 1], 'w').write('{}')\n"
                      "print('FATAL desync tag=' + a[a.index('--tag') + 1] + ' at sample 7 of 1200: x')\n"
                      "sys.exit(%d)\n" % (stall, rc, rc)).encode())
    return _posix(fake)


@pytest.mark.parametrize("policy,rc,stall,expect", [
    ("record", 3, True, "returned 3"),                          # a recorded stall is an outcome
    ("record", 3, False, "wrote no stall record"),              # a stall with no record stops the run
    ("record", 2, True, "probe failed on s_r1 (exit 2)"),       # any other failure stops the run
    ("record", 5, True, "probe failed on s_r1 (exit 5)"),       # a broken stream is not a stall
    ("", 3, True, "probe failed on s_r1 (exit 3)"),             # without the policy, a stall stops the run
    ("record", 0, False, "returned 0"),
])
def test_m_probe_treats_only_a_recorded_stall_as_an_outcome(tmp_path, policy, rc, stall, expect):
    """FOUND BY REVIEW: the first version only looked for "FATAL", which the fake
    probe's own output supplied, so two mutants that broke the rule passed."""
    out = tmp_path / "out"
    out.mkdir()
    snippet = ('N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; STALL_POLICY="%s"; PROBE="%s"; '
               'taskset() { shift 2; "$@"; }; m_probe "%s" s_r1 127.0.0.1 1; echo "returned $?"; '
               'cat "%s/stalls.log" 2>/dev/null; true'
               % (policy, _fake_probe(tmp_path, rc, stall), _posix(out), _posix(out)))
    r = _run(tmp_path, snippet)
    if expect.startswith("returned"):
        assert r.returncode == 0 and expect in r.stdout, r.stdout + r.stderr
    else:
        assert r.returncode != 0 and "returned" not in r.stdout, r.stdout + r.stderr
        assert expect in r.stderr, r.stderr
    if expect == "returned 3":
        assert "s_r1 stalled after" in r.stdout and "FATAL desync tag=s_r1" in r.stdout


@pytest.mark.parametrize("rc,ok", [(0, True), (4, False)])
def test_await_recovery_goes_on_only_if_the_guest_answers(tmp_path, rc, ok):
    fake = tmp_path / "rec.py"
    fake.write_bytes(("import sys\nprint('RECOVERED after 1.20 s (attempts=3)' if %d == 0 "
                      "else 'NOT RECOVERED within 120 s')\nsys.exit(%d)\n" % (rc, rc)).encode())
    out = tmp_path / "out"
    out.mkdir()
    (out / "probe.log").write_text("")
    r = _run(tmp_path, 'CORE_PROBE=0; PROBE="%s"; taskset() { shift 2; "$@"; }; '
             'm_await_recovery "%s" s_r1 127.0.0.1 1; echo WENT_ON' % (_posix(fake), _posix(out)))
    assert ("WENT_ON" in r.stdout) is ok, r.stdout + r.stderr
    assert "s_r1 recovery:" in (out / "stalls.log").read_text()


def _stall_record(tag, policy="SCHED_OTHER", priority=0, timeout=10.0):
    return {"stall": {"tag": tag, "proto": "tcp", "kind": "timeout", "at_sample": 391, "of": 1200, "warmup": 200,
                      "timeout_s": timeout, "why": "timed out", "bad": 1, "rejected_by_monitor": 0,
                      "sched_policy": policy, "sched_priority": priority, "cpu_affinity": [4]},
            "samples_before_ms": [0.3] * 191}


def _stall_dir(tmp_path, arms, stalled, recovered=True, both=False, record=None):
    d = _sched_dir(tmp_path, arms, _fifo_on("cpu6_prio"))
    for tag in stalled:
        a = tag.rsplit("_r", 1)[0]
        rec = record(tag) if record else _stall_record(
            tag, *(("SCHED_FIFO", 50) if a == "cpu6_prio" else ("SCHED_OTHER", 0)))
        (d / ("stall-%s.json" % tag)).write_text(json.dumps(rec))
        if not both:
            (d / ("lat-%s.json" % tag)).unlink()
        if recovered is not None:
            (d / ("recovery-%s.json" % tag)).write_text(json.dumps({"tag": tag, "recovered": recovered}))
    return d


def _stall_gate(tmp_path, d, arms, policy="record"):
    return _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS="cpu6_prio"; STALL_POLICY="%s"; '
                'm_require_complete "%s" %s; echo PASSED' % (policy, _posix(d), " ".join(arms)))


def test_gate_accepts_a_recorded_stall_in_place_of_a_result(tmp_path):
    arms = ["idle", "cpu2_q", "cpu6_prio"]
    d = _stall_dir(tmp_path, arms, ["cpu2_q_r2", "cpu6_prio_r1"])
    r = _stall_gate(tmp_path, d, arms)
    assert "PASSED" in r.stdout, r.stderr
    assert "STALLED: cpu2_q in 1 of 2 rounds (r2)" in r.stdout


@pytest.mark.parametrize("kwargs,why", [
    (dict(both=True), "both a result and a stall record"),
    (dict(recovered=False), "does not say the guest answered again"),
    (dict(recovered=None), "no readable recovery record"),
    (dict(record=lambda t: _stall_record(t, timeout=5.0)), "stall timeout_s=5.0, expected 10.0"),
    (dict(record=lambda t: _stall_record(t, policy="SCHED_FIFO", priority=50)), "expected 'SCHED_OTHER'"),
    (dict(record=lambda t: {"stall": dict(_stall_record(t)["stall"], kind="odd")}), "stall kind='odd'"),
    (dict(record=lambda t: {"stall": dict(_stall_record(t)["stall"], kind="framing")}), "stall kind='framing'"),
])
def test_gate_refuses_a_stall_record_that_does_not_hold_up(tmp_path, kwargs, why):
    arms = ["idle", "cpu2_q"]
    d = _stall_dir(tmp_path, arms, ["cpu2_q_r2"], **kwargs)
    r = _stall_gate(tmp_path, d, arms)
    assert "PASSED" not in r.stdout and why in r.stderr, r.stderr


def test_gate_refuses_a_stall_record_without_the_policy(tmp_path):
    arms = ["idle", "cpu2_q"]
    d = _stall_dir(tmp_path, arms, ["cpu2_q_r2"])
    r = _stall_gate(tmp_path, d, arms, policy="")
    assert "PASSED" not in r.stdout and "STALL_POLICY is not 'record'" in r.stderr


def test_summary_reports_stalls_beside_k(tmp_path):
    arms = ["idle", "cpu2_q"]
    d = _stall_dir(tmp_path, arms, ["cpu2_q_r2"])
    r = _run(tmp_path, 'K=2; m_summary "%s" idle idle cpu2_q' % _posix(d))
    assert r.returncode == 0, r.stderr
    line = [l for l in r.stdout.splitlines() if l.strip().startswith("cpu2_q")][0]
    assert " 1 " in line and "STALLED in 1 round(s), not in k" in line
    assert "k counts complete rounds only" in r.stdout



def test_gate_accepts_a_stall_that_began_before_the_connect(tmp_path):
    arms = ["idle", "cpu2_q"]
    d = _stall_dir(tmp_path, arms, ["cpu2_q_r1"],
                   record=lambda t: {"stall": dict(_stall_record(t)["stall"], kind="connect", at_sample=0),
                                     "samples_before_ms": []})
    r = _stall_gate(tmp_path, d, arms)
    assert "PASSED" in r.stdout, r.stderr


# ============================================================ what is and is not a stall (review, 2026-09-21)

def _run_probe_with(tmp_path, patch, *args):
    """Run the real probe with socket.create_connection replaced by `patch` (source text)."""
    import sys
    runner = tmp_path / "runner.py"
    runner.write_bytes(("import runpy, socket, sys\n%s\n"
                        "sys.argv = [%r] + sys.argv[1:]\n"
                        "runpy.run_path(%r, run_name='__main__')\n" % (patch, PROBE, PROBE)).encode())
    return subprocess.run([sys.executable, str(runner)] + list(args), capture_output=True, text=True, timeout=60)


CONNECT_TIMES_OUT = ("def _ct(*a, **k):\n    raise socket.timeout('timed out')\n"
                     "socket.create_connection = _ct")
CONNECT_REFUSED = ("def _cr(*a, **k):\n    raise ConnectionRefusedError(111, 'Connection refused')\n"
                   "socket.create_connection = _cr")


def test_a_connect_timeout_is_a_stall_when_stalls_are_recorded(tmp_path):
    """A load starts before the probe connects, so a stall can
    already be under way; the connect then timed out, the probe exited 2, and the
    run stopped -- while the same stall one frame later was recorded."""
    st = tmp_path / "stall.json"
    r = _run_probe_with(tmp_path, CONNECT_TIMES_OUT, "--host", "127.0.0.1", "--port", "1", "--n", "10",
                        "--warmup", "2", "--tag", "c_r1", "--out", str(tmp_path / "lat.json"),
                        "--stall-out", str(st))
    assert r.returncode == 3, r.stdout + r.stderr
    rec = json.loads(st.read_text())
    assert rec["stall"]["kind"] == "connect" and rec["stall"]["at_sample"] == 0
    assert rec["samples_before_ms"] == []


@pytest.mark.parametrize("patch,stall_out", [(CONNECT_TIMES_OUT, False), (CONNECT_REFUSED, True)])
def test_other_connect_failures_are_not_stalls(tmp_path, patch, stall_out):
    """No --stall-out: a connect timeout is the old exit 2. Refused: never a stall."""
    st = tmp_path / "stall.json"
    extra = ["--stall-out", str(st)] if stall_out else []
    r = _run_probe_with(tmp_path, patch, "--host", "127.0.0.1", "--port", "1", "--tag", "c_r1",
                        "--out", str(tmp_path / "lat.json"), *extra)
    assert r.returncode == 2 and "FATAL connect" in r.stdout, r.stdout + r.stderr
    assert not st.exists()


def test_a_dropped_connection_is_broken_not_stalled(tmp_path):
    """FOUND BY REVIEW: a reset or a close used to leave by the stall's door, so a
    connection the guest dropped would have been filed as a 10 s stall."""
    import socket
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        c, _ = srv.accept()
        for _ in range(20):
            buf = b""
            while len(buf) < 64:
                chunk = c.recv(64 - len(buf))
                if not chunk:
                    return
                buf += chunk
            c.sendall(buf)
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    st, out = tmp_path / "stall.json", tmp_path / "lat.json"
    r = subprocess.run(_probe_cmd(port, "--n", "100", "--warmup", "5", "--interval-ms", "0",
                                  "--timeout-s", "5", "--tag", "d_r1", "--out", str(out),
                                  "--stall-out", str(st)),
                       capture_output=True, text=True, timeout=60)
    srv.close()
    assert r.returncode == 5 and "FATAL broken stream tag=d_r1" in r.stdout, r.stdout + r.stderr
    assert not st.exists() and not out.exists()


# ============================================================ cpuload is built by the run

def test_the_run_builds_cpuload_and_refuses_a_bad_source(tmp_path, cpuload_bin):
    good = _posix(CPULOAD_C)
    bad = tmp_path / "bad.c"
    bad.write_bytes(b"int main(void) { int unused; return 0; }\n")   # -Werror: unused variable
    out = tmp_path / "cpuload"
    r = _run(tmp_path, 'm_build_cpuload "%s" "%s"; echo BUILT' % (good, _posix(out)))
    assert "BUILT" in r.stdout and out.exists(), r.stderr
    r = _run(tmp_path, 'm_build_cpuload "%s" "%s"; echo SHOULD NOT REACH' % (_posix(bad), _posix(tmp_path / "x")))
    assert r.returncode != 0 and "did not build" in r.stderr


def test_a_garbled_reply_is_broken_not_stalled(tmp_path):
    """The framing path, reached without any socket error: frame 21 comes back
    with the wrong sequence number. Found by mutation: the dropped-connection
    test ends in a reset on some platforms and never reaches this check."""
    import socket
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        c, _ = srv.accept()
        n = 0
        while True:
            buf = b""
            while len(buf) < 64:
                chunk = c.recv(64 - len(buf))
                if not chunk:
                    return
                buf += chunk
            n += 1
            if n == 21:
                buf = bytes([buf[0] ^ 0xFF]) + buf[1:]
            try:
                c.sendall(buf)
            except OSError:
                return
    threading.Thread(target=serve, daemon=True).start()
    st, out = tmp_path / "stall.json", tmp_path / "lat.json"
    r = subprocess.run(_probe_cmd(port, "--n", "100", "--warmup", "5", "--interval-ms", "0",
                                  "--timeout-s", "5", "--tag", "g_r1", "--out", str(out),
                                  "--stall-out", str(st)),
                       capture_output=True, text=True, timeout=60)
    srv.close()
    assert r.returncode == 5, r.stdout + r.stderr
    assert "framing lost" in r.stdout and "seq MISMATCH" in r.stdout
    assert not st.exists() and not out.exists()


# ============================================================ UDP arms (OD12)

def _probe_mod():
    import importlib.util
    spec = importlib.util.spec_from_file_location("latency_probe_mod", PROBE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _udp_server(behaviour):
    """A UDP echo on loopback. behaviour(n, datagram) returns a list of datagrams
    to send back for the n-th datagram received (1-based)."""
    import socket
    import threading
    srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    srv.bind(("127.0.0.1", 0))
    srv.settimeout(0.2)
    stop = threading.Event()

    def serve():
        n = 0
        while not stop.is_set():
            try:
                data, peer = srv.recvfrom(4096)
            except OSError:
                continue
            n += 1
            for out in behaviour(n, data):
                srv.sendto(out, peer)
    threading.Thread(target=serve, daemon=True).start()
    return srv, srv.getsockname()[1], stop


def _udp_probe(port, tmp_path, *extra):
    out, st = tmp_path / "lat.json", tmp_path / "stall.json"
    r = subprocess.run(_probe_cmd(port, "--proto", "udp", "--n", "60", "--warmup", "5", "--interval-ms", "0",
                                  "--timeout-s", "1", "--tag", "u_r1", "--out", str(out),
                                  "--stall-out", str(st), *extra),
                       capture_output=True, text=True, timeout=60)
    return r, out, st


def test_udp_probe_times_a_clean_arm(tmp_path):
    kinds = set()

    def echo(n, d):
        kinds.add(d[16 + 24])
        return [d]
    srv, port, stop = _udp_server(echo)
    r, out, st = _udp_probe(port, tmp_path)
    stop.set()
    srv.close()
    assert r.returncode == 0, r.stdout + r.stderr
    s = json.loads(out.read_text())["summary"]
    assert s["proto"] == "udp" and s["n"] == 60 and not st.exists()
    # FOUND BY REVIEW (OD13): with no --claim, every frame on the wire is still the
    # kind-0 mnist claim and the file says so -- a flipped default failed only on
    # the board, at the gate, after a full run.
    assert s["claim"] == "mnist" and kinds == {0}, (s.get("claim"), kinds)


@pytest.mark.parametrize("interval_ms", ["0", "5"])
def test_the_probe_reports_the_period_it_achieved(tmp_path, interval_ms):
    # ADDED 2026-09-24 (the offered-rate sweep, FOUND BY REVIEW): the period is
    # taken from the probe's own send times, not from a bracket around the whole
    # process, which charged start-up and the file write to every frame.
    srv, port, stop = _udp_server(lambda n, d: [d])
    out, st = tmp_path / "lat.json", tmp_path / "stall.json"
    r = subprocess.run(_probe_cmd(port, "--proto", "udp", "--n", "40", "--warmup", "5",
                                  "--interval-ms", interval_ms, "--timeout-s", "1", "--tag", "u_r1",
                                  "--out", str(out), "--stall-out", str(st)),
                       capture_output=True, text=True, timeout=60)
    stop.set()
    srv.close()
    assert r.returncode == 0, r.stdout + r.stderr
    s = json.loads(out.read_text())["summary"]
    assert s["interval_ms"] == float(interval_ms)
    p = s["period_us"]["p50"]
    if interval_ms == "5":
        assert 5000 <= p < 5000 + 20000, p       # the sleep, plus the round trip and the loop
    else:
        assert 0 < p < 5000, p


@pytest.mark.parametrize("claim", ["mnist", "vlm"])
def test_a_stall_record_says_which_claim_was_in_flight(tmp_path, claim):
    srv, port, stop = _udp_server(lambda n, d: [] if n == 20 else [d])
    r, out, st = _udp_probe(port, tmp_path, "--claim", claim)
    stop.set()
    srv.close()
    assert r.returncode == 3, r.stdout + r.stderr
    assert json.loads(st.read_text())["stall"]["claim"] == claim


def test_udp_probe_records_a_missing_reply_as_a_stall(tmp_path):
    """The first run's loss policy: no reply within --timeout-s is a stall, and the
    record says it was UDP, where a loss and a stall cannot be told apart."""
    srv, port, stop = _udp_server(lambda n, d: [] if n == 20 else [d])
    r, out, st = _udp_probe(port, tmp_path)
    stop.set()
    srv.close()
    assert r.returncode == 3, r.stdout + r.stderr
    rec = json.loads(st.read_text())["stall"]
    assert rec["proto"] == "udp" and rec["kind"] == "timeout" and rec["at_sample"] == 19
    assert not out.exists()


@pytest.mark.parametrize("name,behaviour,why", [
    ("wrong seq", lambda n, d: [bytes([d[0] ^ 0xFF]) + d[1:]] if n == 20 else [d], "seq MISMATCH"),
    ("short", lambda n, d: [d[:63]] if n == 20 else [d], "framing lost (got 63 of 64"),
    ("long", lambda n, d: [d + b"x"] if n == 20 else [d], "framing lost (got 65 of 64"),
    ("duplicate", lambda n, d: [d, d] if n == 20 else [d], "seq MISMATCH"),
])
def test_udp_probe_treats_a_wrong_reply_as_broken(tmp_path, name, behaviour, why):
    """A reply that is not exactly the frame sent -- wrong sequence, wrong size, a
    duplicate read as the next frame's -- is a broken stream: exit 5, no record."""
    srv, port, stop = _udp_server(behaviour)
    r, out, st = _udp_probe(port, tmp_path)
    stop.set()
    srv.close()
    assert r.returncode == 5, (name, r.stdout, r.stderr)
    assert why in r.stdout, r.stdout
    assert not out.exists() and not st.exists()


def test_udp_recovery_waits_for_a_framed_reply(tmp_path):
    import socket
    import threading
    import time as _t
    tmp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tmp.bind(("127.0.0.1", 0))
    port = tmp.getsockname()[1]
    tmp.close()

    def late():
        _t.sleep(1.0)
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", port))
        srv.settimeout(10)
        data, peer = srv.recvfrom(4096)
        srv.sendto(data, peer)
        srv.close()
    threading.Thread(target=late, daemon=True).start()
    out = tmp_path / "rec.json"
    r = subprocess.run(_probe_cmd(port, "--proto", "udp", "--tag", "u_r1", "--await-recovery", "20",
                                  "--out", str(out)), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    rec = json.loads(out.read_text())
    assert rec["recovered"] is True and 0.5 <= rec["after_s"] < 10


def _proto_dir(tmp_path, arms, proto_of):
    def m(a, r, s):
        s["proto"] = proto_of(a)
    return _sched_dir(tmp_path, arms, m)


def _proto_gate(tmp_path, d, arms, udp_arms):
    return _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; UDP_ARMS="%s"; '
                'm_require_complete "%s" %s; echo PASSED' % (udp_arms, _posix(d), " ".join(arms)))


def test_gate_accepts_udp_arms_that_say_udp(tmp_path):
    arms = ["A-loopback", "A-udp"]
    d = _proto_dir(tmp_path, arms, lambda a: "udp" if a.endswith("-udp") else "tcp")
    r = _proto_gate(tmp_path, d, arms, "A-udp")
    assert "PASSED" in r.stdout, r.stderr


@pytest.mark.parametrize("vu_says,passed", [("vsomeipu", True), ("udp", False)])
def test_gate_takes_a_transport_per_arm_from_arm_protos(tmp_path, vu_says, passed):
    """2026-09-27 (the SOME/IP arm): ARM_PROTOS names the transport of an arm that has
    no *_ARMS list of its own, and an arm it does not name must still say tcp."""
    arms = ["T", "ST", "VU"]
    says = {"T": "tcp", "ST": "someip", "VU": vu_says}
    d = _proto_dir(tmp_path, arms, lambda a: says[a])
    r = _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; ARM_PROTOS="ST=someip VU=vsomeipu"; '
             'm_require_complete "%s" %s; echo PASSED' % (_posix(d), " ".join(arms)))
    if passed:
        assert "PASSED" in r.stdout, r.stderr
    else:
        assert "PASSED" not in r.stdout and "VU_r1: proto='udp', expected 'vsomeipu'" in r.stderr, r.stderr


@pytest.mark.parametrize("proto_of,udp_arms,why", [
    (lambda a: "tcp", "A-udp", "A-udp_r1: proto='tcp', expected 'udp'"),
    (lambda a: "udp", "A-udp", "A-loopback_r1: proto='udp', expected 'tcp'"),
    (lambda a: None, "", "A-loopback_r1: proto=None, expected 'tcp'"),
])
def test_gate_refuses_a_file_run_over_the_wrong_transport(tmp_path, proto_of, udp_arms, why):
    """FOUND BY DESIGN: a UDP arm silently run over TCP would pair two copies of one
    path and report a difference of zero as a finding."""
    arms = ["A-loopback", "A-udp"]
    d = _proto_dir(tmp_path, arms, proto_of)
    r = _proto_gate(tmp_path, d, arms, udp_arms)
    assert "PASSED" not in r.stdout and why in r.stderr, r.stderr


def test_gate_refuses_a_stall_record_from_the_wrong_transport(tmp_path):
    """FOUND BY REVIEW: deleting the stall-record half of the proto check left every
    test passing."""
    arms = ["D-guest", "D-udp"]

    def proto(a, r, s):
        s["proto"] = "udp" if a == "D-udp" else "tcp"
    d = _sched_dir(tmp_path, arms, proto)
    rec = _stall_record("D-udp_r2")          # proto 'tcp' in a UDP arm's stall record
    (d / "stall-D-udp_r2.json").write_text(json.dumps(rec))
    (d / "lat-D-udp_r2.json").unlink()
    (d / "recovery-D-udp_r2.json").write_text(json.dumps({"tag": "D-udp_r2", "recovered": True}))
    r = _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; STALL_POLICY=record; '
             'UDP_ARMS="D-udp"; m_require_complete "%s" %s; echo PASSED' % (_posix(d), " ".join(arms)))
    assert "PASSED" not in r.stdout and "D-udp_r2: proto='tcp', expected 'udp'" in r.stderr, r.stderr


@pytest.mark.parametrize("claim,passes", [("vlm", True), ("mnist", False), (None, False)])
def test_gate_checks_the_claim_in_a_stall_record_too(tmp_path, claim, passes):
    """FOUND BY REVIEW (OD13): the claim check ran on result files only, so a vlm arm
    that stalled in every round passed whatever frames it had carried -- the gap
    test_gate_refuses_a_stall_record_from_the_wrong_transport closed for proto."""
    arms = ["mnist", "vlm"]

    def labelled(a, r, s):
        s["claim"] = a
    d = _sched_dir(tmp_path, arms, labelled)
    rec = _stall_record("vlm_r2")
    if claim is not None:
        rec["stall"]["claim"] = claim
    (d / "stall-vlm_r2.json").write_text(json.dumps(rec))
    (d / "lat-vlm_r2.json").unlink()
    (d / "recovery-vlm_r2.json").write_text(json.dumps({"tag": "vlm_r2", "recovered": True}))
    r = _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; STALL_POLICY=record; '
             'VLM_ARMS="vlm"; m_require_complete "%s" %s; echo PASSED' % (_posix(d), " ".join(arms)))
    if passes:
        assert "PASSED" in r.stdout, r.stderr
    else:
        assert "PASSED" not in r.stdout and "vlm_r2: claim='mnist', expected 'vlm'" in r.stderr, r.stderr


def test_m_probe_passes_the_claim_only_when_asked(tmp_path):
    """FOUND BY REVIEW (OD13): every existing harness's probe command must stay what
    it was, and PROBE_CLAIM given as a prefix to one call must not outlive it."""
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'taskset() { shift 2; "$@"; }; m_probe "%s" a_r1 127.0.0.1 1; '
             'PROBE_CLAIM=vlm m_probe "%s" b_r1 127.0.0.1 1; m_probe "%s" c_r1 127.0.0.1 1'
             % (_posix(fake), _posix(out), _posix(out), _posix(out)))
    assert r.returncode == 0, r.stderr
    argv = {t: json.loads((out / ("lat-%s_r1.json" % t)).read_text())["argv"] for t in "abc"}
    assert "--claim" not in argv["a"] and "--claim" not in argv["c"], argv
    assert argv["b"][argv["b"].index("--claim") + 1] == "vlm", argv["b"]


def test_m_probe_passes_the_transport_to_the_probe(tmp_path):
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'taskset() { shift 2; "$@"; }; m_probe "%s" x_r1 127.0.0.1 1 "" udp; '
             'm_probe "%s" y_r1 127.0.0.1 1' % (_posix(fake), _posix(out), _posix(out)))
    assert r.returncode == 0, r.stderr
    ux = json.loads((out / "lat-x_r1.json").read_text())["argv"]
    ty = json.loads((out / "lat-y_r1.json").read_text())["argv"]
    assert ux[ux.index("--proto") + 1] == "udp"
    assert ty[ty.index("--proto") + 1] == "tcp", "the default must stay tcp"


def test_m_pairs_is_the_median_of_within_round_differences(tmp_path):
    d = tmp_path / "run"
    d.mkdir()
    for arm, vals in (("A-loopback", [0.100, 0.200, 0.300]), ("A-udp", [0.300, 0.210, 0.310])):
        for r, v in enumerate(vals, 1):
            (d / ("lat-%s_r%d.json" % (arm, r))).write_text(json.dumps(
                {"summary": {"tag": "%s_r%d" % (arm, r), "p50_ms": v}}))
    r = _run(tmp_path, 'm_pairs "%s" A-udp:A-loopback B-udp:B-bridge' % _posix(d))
    assert r.returncode == 0, r.stderr
    line = [l for l in r.stdout.splitlines() if "A-udp - A-loopback" in l][0]
    assert "+10.0" in line and "3/3" in line, line   # per-round +200, +10, +10: paired median +10
    assert "no round where both completed" in r.stdout


BTIME = 1790000000        # 2026-09-21T13:33:20Z
STARTTIME = 500000        # clock ticks after boot: 500 s at 1000/s, 5000 s at 100/s


def _fake_qemu(tmp_path, kernel, drive, files=(), mtime=BTIME - 3600):
    """A fake /proc for pid 4242: its cmdline, a stat whose fields 20-23 are all
    DISTINCT (so reading the wrong field gives the wrong time), btime, and a cwd."""
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True, exist_ok=True)
    cwd = proc / "4242" / "cwd"
    cwd.mkdir(exist_ok=True)
    for name, data in files:
        f = cwd / name
        f.write_bytes(data)
        os.utime(f, (mtime, mtime))
    argv = ["qemu-system-aarch64", "-machine", "virt", "-kernel", kernel, "-drive", drive, "-snapshot"]
    (proc / "4242" / "cmdline").write_bytes(("\0".join(argv) + "\0").encode())
    # Fields 4..21, then 22 = starttime, then 23. Fields 20 and 21 are small and
    # distinct and 22 is large, so reading the wrong field moves the start by
    # minutes whatever CLK_TCK is (Git Bash reports 1000, Linux 100). A first
    # version put 500 in field 23 and missed a field-21 mutant: at 1000 ticks/s
    # both it and the real field rounded to 0 s.
    fields = [b"0"] * 16 + [b"7", b"8"] + [b"%d" % STARTTIME, b"11"]
    (proc / "4242" / "stat").write_bytes(b"4242 (qemu-system-aar) S " + b" ".join(fields) + b"\n")
    (proc / "stat").write_bytes(b"cpu 1 2 3\nbtime %d\n" % BTIME)
    return proc, cwd


def _identity(tmp_path, proc):
    return _run(tmp_path, 'PROC_ROOT="%s"; QPID=4242; _guest_identity; echo "IFS=$GUEST_IFS"; '
                'echo "SHA=$GUEST_IFS_SHA"; echo "DSHA=$GUEST_DISK_SHA"; echo "START=$QSTART"' % _posix(proc))


def test_stamp_identifies_the_guest_by_hash(tmp_path):
    """ADDED 2026-09-22: the image and disk the running QEMU actually booted, read
    from its own command line -- relative paths resolved against QEMU's cwd, not
    this script's -- hashed; and when that process started, to the second."""
    import datetime
    import hashlib
    proc, cwd = _fake_qemu(tmp_path, "ifs-udp.bin", "file=disk-qemu,if=none,id=drv0,format=raw",
                           files=(("ifs-udp.bin", b"image"), ("disk-qemu", b"disk")))
    r = _identity(tmp_path, proc)
    assert r.returncode == 0, r.stderr
    assert "SHA=%s" % hashlib.sha256(b"image").hexdigest() in r.stdout
    assert "DSHA=%s" % hashlib.sha256(b"disk").hexdigest() in r.stdout
    tck = int(subprocess.run([BASH, "-c", "getconf CLK_TCK"], capture_output=True, text=True).stdout)
    want = datetime.datetime.fromtimestamp(BTIME + STARTTIME // tck, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert "START=%s" % want in r.stdout, (want, r.stdout)


@pytest.mark.parametrize("case,why", [
    ("unreadable", "cannot read the guest image"),
    ("changed", "changed after QEMU started"),
])
def test_guest_identity_refuses_an_image_it_cannot_vouch_for(tmp_path, case, why):
    """FOUND BY REVIEW: the hash is taken at stamp time, so a missing file, or one
    rebuilt over the same path after boot, would name the wrong image."""
    files = (("disk-qemu", b"disk"),) if case == "unreadable" else (("ifs-udp.bin", b"image"), ("disk-qemu", b"disk"))
    # well after QEMU's start at either clock rate (start = BTIME + 500 s or + 5000 s)
    mtime = BTIME + 100000 if case == "changed" else BTIME - 3600
    proc, cwd = _fake_qemu(tmp_path, "ifs-udp.bin", "file=disk-qemu,if=none", files=files, mtime=mtime)
    r = _identity(tmp_path, proc)
    assert r.returncode != 0 and why in r.stderr, r.stdout + r.stderr


@pytest.mark.parametrize("rc,why", [(4, "no framed reply in 5 s"), (2, "could not run (probe exit 2)")])
def test_udp_reachability_names_why_it_failed(tmp_path, rc, why):
    """FOUND BY REVIEW: a probe too old to know --proto exits 2 on the argument, and
    was reported as an unreachable guest."""
    fake = tmp_path / "p.py"
    fake.write_bytes(b"import sys\nsys.exit(%d)\n" % rc)
    r = _run(tmp_path, 'PROBE="%s"; m_reachable_udp 127.0.0.1 1 D-udp; echo SHOULD NOT REACH' % _posix(fake))
    assert r.returncode != 0 and why in r.stderr, r.stderr


LADDER = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "run-ladder.sh")


@pytest.mark.parametrize("env,why", [
    ({"UDP": "yes"}, "UDP='yes' must be 0 or 1"),
    ({"UDP": "1", "K": "13"}, "need K to be a multiple of 2"),
    ({"UDP": "1", "PORT_UDP": "71o1"}, "is not a port number"),
    ({"SHM": "yes"}, "SHM='yes' must be 0 or 1"),
    ({"SHM": "1", "K": "13"}, "need K to be a multiple of 2"),
    ({"UDP": "1", "SHM": "1", "K": "8"}, "need K to be a multiple of 6"),
    ({"K": "twelve"}, "K='twelve' is not a round count"),
    ({"KICK": "yes"}, "KICK='yes' must be 0 or 1"),
    ({"DB": "2"}, "DB='2' must be 0 or 1"),
    ({"KVM_STATS": "on"}, "KVM_STATS='on' must be 0 or 1"),
    ({"DB_BURST": "many"}, "DB_BURST='many' is not a count"),
    ({"SLOT_OFF": "100"}, "SLOT_OFF=100 must be a non-zero multiple of 4096"),
    ({"SLOT_OFF": "0"}, "SLOT_OFF=0 must be a non-zero multiple of 4096"),
    ({"SHM": "1", "KICK": "1", "DB": "1", "K": "6"}, "need K to be a multiple of 4"),
    ({"UDP": "1", "SHM": "1", "KICK": "1", "DB": "1", "K": "12"}, "need K to be a multiple of 10"),
    ({"UDP": "1", "UDP_IN_TCP": "1", "K": "2"}, "UDP_IN_TCP=1 needs UDP=0"),
    ({"UDP_IN_TCP": "yes"}, "UDP_IN_TCP='yes' must be 0 or 1"),
    ({"DB_BURST": "0"}, "DB_BURST=0 must be 1000..100000"),
    ({"DB_BURST": "200000"}, "DB_BURST=200000 must be 1000..100000"),
])
def test_ladder_refuses_a_udp_setting_it_cannot_honour(tmp_path, env, why):
    """FOUND BY REVIEW: UDP=true ran TCP-only under a stamp saying enabled; an odd K
    left the transport order unbalanced while the header called it balanced."""
    e = dict(os.environ)
    e.update(env)
    r = subprocess.run([BASH, LADDER], env=e, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and why in r.stderr, r.stdout + r.stderr


# ============================================================ the servers' UDP modes (need gcc)

MONITOR_C = os.path.join(HERE, "..", "ipc-test", "qnx-safety-monitor", "monitor.c")
SERVER_C = os.path.join(HERE, "..", "ipc-test", "qnx-server-net", "server.c")
COMMON = os.path.join(HERE, "..", "ipc-test", "common")
SHM_MAP_POSIX_C = os.path.join(COMMON, "shm_map_posix.c")
IVSHM_CLIENT_C = os.path.join(COMMON, "ivshm_client.c")
IVSHMEM_SERVER_PY = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "ivshmem_server.py")
SHMCHAN_C = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "shmchan.c")


@pytest.fixture(scope="module")
def native_servers(tmp_path_factory):
    gcc = shutil.which("gcc")
    if gcc is None or not hasattr(os, "sched_getaffinity"):
        pytest.skip("needs gcc on Linux: runs in CI's tooling job")
    d = tmp_path_factory.mktemp("servers")
    # OD12 (2026-09-22): the monitor's shm transport maps its region through
    # shm_map(), which the host build takes from shm_map_posix.c.
    # 2026-09-22, notified variant: shm_map_posix.c joins an ivshmem server
    # through ivshm_client.c, so both the monitor and the library link it.
    for srcs, name in (([MONITOR_C, SHM_MAP_POSIX_C, IVSHM_CLIENT_C], "monitor"), ([SERVER_C], "echo")):
        subprocess.run([gcc, "-O2", "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-I", COMMON,
                        "-o", str(d / name)] + srcs, check=True, capture_output=True)
    subprocess.run([gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC", "-I", COMMON,
                    "-o", str(d / "libshmchan.so"), SHMCHAN_C, SHM_MAP_POSIX_C, IVSHM_CLIENT_C],
                   check=True, capture_output=True)
    return d


# sdv Phase 2, WP5 (SDV): the pins below that judge kinds 0 and 1, read the banners or write the
# reply run against BOTH builds of monitor.c -- the default one above, and the vss build (MONITOR_EXT_KINDS=0x10,
# the kind 4 wire specification, section 11), which serves :7100-:7102 in ifs-vss as well as kind 4 on
# :7160/:7161. Each such test takes `monitor_build`, a directory holding `monitor` like native_servers, and runs
# once per build: [default] and [vss]. The vss build is the native_vss fixture's line (tests/test_monitor_vss.py
# VSS_FLAGS: -Wformat=2 -Wundef -Werror -ffp-contract=off), against the generated contract in sdv-out/gen; without
# that contract the [vss] case skips. Kind 4 itself is tests/test_monitor_kind4*.py's, the golden (C1, C2)
# tests/test_monitor_golden.py's. What this does NOT show: anything about the qcc build of either.
MONITOR_BUILDS = ("default", "vss")
VSS_GEN = os.path.join(HERE, "..", "sdv-out", "gen")
VSS_GEN_HEADERS = ("vss_contract.h", "vss_profiles.h")


@pytest.fixture(scope="module")
def vss_servers(native_servers, tmp_path_factory):
    """The vss build of the monitor, as native_vss compiles it; skips without the generated contract."""
    if not all(os.path.isfile(os.path.join(VSS_GEN, h)) for h in VSS_GEN_HEADERS):
        pytest.skip("needs the generated contract in sdv-out/gen (sdv/vss/generate.py)")
    import test_monitor_vss as tmv
    d = tmp_path_factory.mktemp("servers-vss")
    r = subprocess.run([shutil.which("gcc"), *tmv.VSS_FLAGS, "-I", COMMON, "-I", VSS_GEN, "-o", str(d / "monitor"),
                        MONITOR_C, SHM_MAP_POSIX_C, IVSHM_CLIENT_C], capture_output=True, text=True)
    assert r.returncode == 0, "the vss build must compile clean under -Werror:\n" + r.stderr
    return d


@pytest.fixture(scope="module", params=MONITOR_BUILDS)
def monitor_build(request, native_servers):
    """The directory holding `monitor`, once per build: native_servers itself, then the vss build."""
    return native_servers if request.param == "default" else request.getfixturevalue("vss_servers")


def _free_udp_port():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _exchange(port, data, timeout=1.0):
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("127.0.0.1", port))
    s.settimeout(timeout)
    s.send(data)
    try:
        return s.recv(4096)
    except socket.timeout:
        return None
    finally:
        s.close()


@pytest.mark.parametrize("name", ["monitor", "echo"])
def test_native_server_udp_mode(native_servers, name):
    import time as _t
    lp = _probe_mod()
    port = _free_udp_port()
    p = subprocess.Popen([str(native_servers / name), str(port), "udp"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        _t.sleep(0.3)
        frame = lp.build_frame(7)
        # A claim the monitor must REJECT (class 42 is outside 0..9). FOUND BY
        # REVIEW: with only acceptable claims, whose verdict bytes are already 0,
        # a UDP path that never judged passed every assertion.
        bad = bytearray(lp.build_frame(8))
        bad[16] = 42
        bad = bytes(bad)
        got = _exchange(port, frame)
        assert got is not None and len(got) == 64 and got[:8] == frame[:8]
        rej = _exchange(port, bad)
        if name == "monitor":
            assert got[16 + 6] == 0 and got[16 + 7] == 0, "an acceptable claim: verdict 0, reason 0"
            assert rej[16 + 6] == 1 and rej[16 + 7] == 1, "class 42: verdict 1 (reject), reason 1 (class range)"
        else:
            assert got == frame and rej == bad, "the echo must be verbatim, whatever the payload"
        # The sentinel carries the REJECTABLE payload: judging it would change it.
        sentinel = b"\xff" * 8 + bad[8:]
        assert _exchange(port, sentinel) == sentinel, "the sentinel comes back untouched"
        assert _exchange(port, frame[:63], timeout=0.5) is None, "a short datagram gets no reply"
        assert _exchange(port, frame + b"x", timeout=0.5) is None, "a long datagram gets no reply"
        second = subprocess.run([str(native_servers / name), str(port), "udp"],
                                capture_output=True, text=True, timeout=10)
        assert second.returncode == 1 and "bind" in second.stderr, "a second UDP server must fail to bind"
    finally:
        p.terminate()
        out, err = p.communicate(timeout=10)
    if name == "monitor":
        assert "udp done: seen=2 accepted=1 rejected=1 dropped=2" in out.decode(), \
            "the sentinel is not counted, drops are: %r" % out
    else:
        assert "udp stop after 3 frames, 2 dropped" in err.decode(), err


@pytest.mark.parametrize("name", ["monitor", "echo"])
def test_native_server_refuses_an_unknown_transport(native_servers, name):
    r = subprocess.run([str(native_servers / name), str(_free_udp_port()), "udq"],
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and "unknown transport" in r.stderr


# ============================================================ the monitor's rules, pinned (2026-09-23)
#
# ADDED BEFORE the VLM service arm touches monitor.c, so that change can prove the
# legacy path came through it unchanged. Every A6 latency figure rides on that
# path: latency_probe's frame (class 3, conf 95, 124 us, zeros elsewhere) must
# keep getting verdict 0, or rejected_by_monitor > 0 and the completeness gate
# refuses the run. Until now only class 42 (reason 1) was tested, so a change to
# any threshold or to the order of the checks would have passed CI.

_RULES = [
    # label,                        class, conf,     us, verdict, reason
    ("the probe's frame",               3,   95,    124, 0, 0),
    ("class 9, the top label",          9,   95,    124, 0, 0),
    ("class 10",                       10,   95,    124, 1, 1),
    ("conf 100",                        3,  100,    124, 0, 0),
    ("conf 101",                        3,  101,    124, 1, 2),
    ("conf 60, which is CONF_MIN",      3,   60,    124, 0, 0),
    ("conf 59",                         3,   59,    124, 1, 3),
    ("us 100000, which is INFER_US_MAX", 3,  95, 100000, 0, 0),
    ("us 100001",                       3,   95, 100001, 1, 4),
    ("us 0: there is no lower bound",   3,   95,      0, 0, 0),
    # The order: the first failing check names the reason.
    ("class before conf range",        10,  101,    124, 1, 1),
    ("conf range before us",            3,  101, 100001, 1, 2),
    ("us before conf-low",              3,   59, 100001, 1, 4),
]


@pytest.fixture(scope="module")
def udp_monitor(monitor_build):
    # sdv Phase 2, WP5: once per build, so every test that judges through it runs against both.
    import time as _t
    port = _free_udp_port()
    p = subprocess.Popen([str(monitor_build / "monitor"), str(port), "udp"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _t.sleep(0.3)
    yield port, p
    p.terminate()
    p.communicate(timeout=10)


def _claim(seq, cls, conf, us):
    f = bytearray(_probe_mod().build_frame(seq))
    f[16 + 0] = cls
    f[16 + 1] = conf
    f[16 + 2:16 + 6] = us.to_bytes(4, "little")
    return bytes(f)


@pytest.mark.parametrize("label,cls,conf,us,verdict,reason", _RULES, ids=[r[0] for r in _RULES])
def test_monitor_rules_are_pinned_at_every_boundary(udp_monitor, label, cls, conf, us, verdict, reason):
    port, _ = udp_monitor
    frame = _claim(100 + _RULES.index((label, cls, conf, us, verdict, reason)), cls, conf, us)
    got = _exchange(port, frame)
    assert got is not None and len(got) == 64 and got[:8] == frame[:8], label
    assert (got[16 + 6], got[16 + 7]) == (verdict, reason), \
        "%s: verdict %d reason %d, want %d/%d" % (label, got[16 + 6], got[16 + 7], verdict, reason)


def test_monitor_echoes_every_byte_it_does_not_judge(udp_monitor):
    # A legacy claim with payload[24] == 0 -- the byte the VLM arm will use as a
    # claim kind, 0 meaning exactly this path -- and a pattern everywhere the
    # monitor does not write. Only payload[6] and [7] may change. measurement-
    # design section 3.3 will deliberately write [8..23] one day; when it does,
    # this test must change with it, visibly.
    port, _ = udp_monitor
    f = bytearray(_claim(200, 3, 95, 124))
    for i in range(8, 48):
        f[16 + i] = (0xA0 + i) & 0xFF
    f[16 + 24] = 0
    f = bytes(f)
    got = _exchange(port, f)
    assert got is not None and got[16 + 6] == 0 and got[16 + 7] == 0
    want = bytearray(f)
    want[16 + 6] = 0
    want[16 + 7] = 0
    assert got == bytes(want), "only the verdict and reason bytes may differ"


def test_monitor_banners_the_harnesses_grep_are_pinned(monitor_build, tmp_path):
    # run-ladder.sh:298 greps ':<port>/udp' in the UDP monitor's log, and :305
    # greps 'serving shm on file <file>,' in the host shm monitor's. A reworded
    # banner fails those runs at preflight, on the board, not here.
    import time as _t
    port = _free_udp_port()
    p = subprocess.Popen([str(monitor_build / "monitor"), str(port), "udp"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _t.sleep(0.3)
    p.terminate()
    out, _ = p.communicate(timeout=10)
    assert (":%d/udp" % port) in out.decode(), out
    f = _shm_file(tmp_path)
    s = _shm_serve(monitor_build, f)
    _t.sleep(0.3)
    s.terminate()
    out, err = s.communicate(timeout=10)
    assert ("serving shm on file %s," % f) in out.decode(), (out, err)
    # The shm-kick banner needs an ivshmem server to print; pin the words that
    # run-ladder.sh:311, run-shift-isolation.sh:131 and remote-ladder.sh:120 grep
    # in the source instead.
    src = open(MONITOR_C, encoding="utf-8").read()
    assert "safety monitor serving shm-kick on %s (" in src
    assert "safety monitor serving shm on %s (" in src


# ============================================================ the vlm claim kind (OD13, 2026-09-23)
#
# payload[24] = 1 is a vision-language model's digit claim. The layout, the
# rules and their order are documented in monitor.c's header and check_vlm().
# The defaults below are a synthetic claim shaped like an honest SmolVLM-500M one: prompt time (image
# encode included) plus generation time, a total over the mnist kind's 100 ms
# bound and under the vlm kind's 1 s.

def _vlm_claim(seq, cls=3, conf=95, model=1, prompt_us=250000, gen_us=10000, total=None,
               kind=1, prompt_n=150, gen_n=2, wall_us=300000, mass_ppm=999999):
    f = bytearray(_probe_mod().build_frame(seq))
    p = 16
    f[p + 0] = cls
    f[p + 1] = conf
    f[p + 2:p + 6] = (prompt_us + gen_us if total is None else total).to_bytes(4, "little")
    f[p + 24] = kind
    f[p + 25] = model
    f[p + 26:p + 28] = prompt_n.to_bytes(2, "little")
    f[p + 28:p + 30] = gen_n.to_bytes(2, "little")
    f[p + 30:p + 34] = prompt_us.to_bytes(4, "little")
    f[p + 34:p + 38] = gen_us.to_bytes(4, "little")
    f[p + 38:p + 42] = wall_us.to_bytes(4, "little")
    f[p + 42:p + 46] = mass_ppm.to_bytes(4, "little")
    return bytes(f)


_VLM_RULES = [
    # label,                                          claim fields,                                verdict, reason
    ("an honest SmolVLM-shaped claim",                {},                                              0, 0),
    ("at the bound, 1000000 us",                      {"prompt_us": 990000},                           0, 0),
    ("one over the bound",                            {"prompt_us": 990001},                           1, 4),
    ("class 10",                                      {"cls": 10},                                     1, 1),
    ("conf 101",                                      {"conf": 101},                                   1, 2),
    ("conf 60, which is CONF_MIN",                    {"conf": 60},                                    0, 0),
    ("conf 59",                                       {"conf": 59},                                    1, 3),
    ("model 2 has no measured bound",                 {"model": 2},                                    1, 6),
    ("model 0",                                       {"model": 0},                                    1, 6),
    ("a total that is not the sum of its parts",      {"total": 260001},                               1, 7),
    ("a sum that would wrap in 32 bits",              {"prompt_us": 0xFFFFFFFF, "gen_us": 1, "total": 0}, 1, 7),
    # The order: the first failing check names the reason.
    ("class before model",                            {"cls": 10, "model": 2},                         1, 1),
    ("model before the sum",                          {"model": 2, "total": 1},                        1, 6),
    # Over the bound AND inconsistent: the bound alone would say 4.
    ("the sum before the bound",                      {"prompt_us": 1000000, "gen_us": 0, "total": 2000000}, 1, 7),
    ("the bound before conf-low",                     {"prompt_us": 1000001, "gen_us": 0, "conf": 59}, 1, 4),
]


@pytest.mark.parametrize("label,fields,verdict,reason", _VLM_RULES, ids=[r[0] for r in _VLM_RULES])
def test_vlm_claim_rules(udp_monitor, label, fields, verdict, reason):
    port, _ = udp_monitor
    frame = _vlm_claim(300 + [r[0] for r in _VLM_RULES].index(label), **fields)
    got = _exchange(port, frame)
    assert got is not None and len(got) == 64 and got[:8] == frame[:8], label
    assert (got[16 + 6], got[16 + 7]) == (verdict, reason), \
        "%s: verdict %d reason %d, want %d/%d" % (label, got[16 + 6], got[16 + 7], verdict, reason)
    want = bytearray(frame)
    want[16 + 6], want[16 + 7] = verdict, reason
    assert got == bytes(want), "%s: only the verdict and reason bytes may change" % label


def test_an_honest_vlm_time_is_why_the_kind_exists(udp_monitor):
    # The same honest claim under the mnist kind is rejected on time alone: the
    # 2026-09-18 contract, with its 100 ms bound, was written for a small CNN.
    # That is the whole reason a VLM claim needs a kind of its own.
    port, _ = udp_monitor
    mnist = bytearray(_vlm_claim(400))
    mnist[16 + 24] = 0
    got = _exchange(port, bytes(mnist))
    assert (got[16 + 6], got[16 + 7]) == (1, 4), "kind 0 must still apply the 100 ms bound"
    got = _exchange(port, _vlm_claim(401))
    assert (got[16 + 6], got[16 + 7]) == (0, 0), "the same claim as kind 1 is accepted"


@pytest.mark.parametrize("kind", [2, 7, 255])
def test_an_unknown_claim_kind_is_rejected(udp_monitor, kind):
    # sdv Phase 2: the vss build keeps this parameter too (kind4-spec section 10; kind 3 not added),
    # and udp_monitor runs it against both builds.
    port, _ = udp_monitor
    got = _exchange(port, _vlm_claim(500 + kind, kind=kind))
    assert (got[16 + 6], got[16 + 7]) == (1, 5), "kind %d: reason 5, claim-kind-unknown" % kind


# sdv Phase 2, WP5 (kind4-spec sections 10 and 12, C26): only kind 4's REJECT lines are rate-limited, and only in
# the vss build. A run of identical rejects of kind 0, kind 1 or an unknown kind -- more than twice kind 4's cap of
# 11 lines a bucket -- prints one byte-identical line per frame in both builds, where kind 4's rule 1 would print
# the first alone and its cap at most 11 a second; and no `vss summary:` line counts them.
N_IDENTICAL = 25


def test_identical_rejects_of_kinds_0_1_and_unknown_each_print_their_own_line(monitor_build):
    import time as _t
    blocks = [(_claim(800, 10, 95, 124), 1, "monitor: REJECT seq=800 class=10 conf=95 us=124 reason=class-out-of-range\n"),
              (_vlm_claim(801, model=2), 6,
               "monitor: REJECT seq=801 kind=vlm model=2 class=3 conf=95 us=260000 reason=vlm-model-unbounded\n")]
    blocks += [(_vlm_claim(810 + k, kind=k), 5, "monitor: REJECT seq=%d kind=%d reason=claim-kind-unknown\n" % (810 + k, k))
               for k in (2, 7, 255)]
    port = _free_udp_port()
    p = subprocess.Popen([str(monitor_build / "monitor"), str(port), "udp"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        _t.sleep(0.3)
        for frame, reason, _line in blocks:
            want = bytearray(frame)
            want[16 + 6], want[16 + 7] = 1, reason
            for _ in range(N_IDENTICAL):
                assert _exchange(port, frame) == bytes(want), "every frame is judged: reject, reason %d" % reason
    finally:
        p.terminate()
        out, err = p.communicate(timeout=10)
    lines = out.decode("ascii").splitlines(keepends=True)
    n = N_IDENTICAL * len(blocks)
    assert [ln for ln in lines if ln.startswith("monitor: REJECT ")] == [ln for _f, _r, ln in blocks for _ in range(N_IDENTICAL)], out
    assert not [ln for ln in lines if ln.startswith("monitor: vss summary:")], out
    assert lines[-1] == "monitor: udp done: seen=%d accepted=0 rejected=%d dropped=0\n" % (n, n), (out, err)


def test_vlm_claims_cross_the_shm_transport_unchanged(native_servers, tmp_path):
    # The kind is dispatched inside judge_frame(), so every transport carries it
    # with no change of its own. Check that on the slot, whose copy is a memcpy
    # of exactly FRAME_TOTAL_BYTES: an honest claim ACCEPTs, a claim from a
    # model with no measured bound REJECTs with reason 6, and the kind-specific
    # bytes come back as they went.
    lp = _probe_mod()
    f = _shm_file(tmp_path)
    p = _shm_serve(native_servers, f)
    try:
        chan = lp.ShmChannel(str(native_servers / "libshmchan.so"), str(f))
        assert chan.ready()
        good, bad = _vlm_claim(1), _vlm_claim(2, model=2)
        assert chan.roundtrip(good, 2.0) == lp.ShmChannel.OK
        got = chan.rsp.raw
        assert got[16 + 6] == 0 and got[16 + 7] == 0 and got[16 + 8:] == good[16 + 8:]
        assert chan.roundtrip(bad, 2.0) == lp.ShmChannel.OK
        got = chan.rsp.raw
        assert got[16 + 6] == 1 and got[16 + 7] == 6 and got[16 + 8:] == bad[16 + 8:]
        # And a kind-0 reject, whose console line must still read exactly as
        # the 2026-09-18 record's does.
        legacy = bytearray(lp.build_frame(3))
        legacy[16] = 42
        assert chan.roundtrip(bytes(legacy), 2.0) == lp.ShmChannel.OK
    finally:
        p.terminate()
        out, err = p.communicate(timeout=10)
    out = out.decode()
    assert "shm done: seen=3 accepted=1 rejected=2 jumps=0" in out, (out, err)
    assert "monitor: REJECT seq=2 kind=vlm model=2 class=3 conf=95 us=260000 reason=vlm-model-unbounded\n" in out, out
    assert "monitor: REJECT seq=3 class=42 conf=95 us=124 reason=class-out-of-range\n" in out, out


def test_probe_vlm_frame_is_the_kind1_layout_and_the_mnist_frame_is_unchanged():
    # The DEFAULT (no --claim) is pinned on the wire by test_udp_probe_times_a_clean_arm.
    lp = _probe_mod()
    assert lp.BUILDERS["mnist"] is lp.build_frame, "the mnist claim must stay the pinned frame"
    f = lp.build_vlm_frame(9)
    assert len(f) == 64 and f[:8] == (9).to_bytes(8, "little") and f[8:16] == bytes(8)
    p = f[16:]
    assert p[0] == 3 and p[1] == 100 and int.from_bytes(p[2:6], "little") == 250000 + 10000
    assert p[6] == 0 and p[7] == 0 and p[8:24] == bytes(16)
    assert p[24] == 1 and p[25] == 1
    assert int.from_bytes(p[30:34], "little") + int.from_bytes(p[34:38], "little") == \
        int.from_bytes(p[2:6], "little"), "the total must be the sum of its parts, or the monitor rejects it"


def test_the_monitor_accepts_the_probes_vlm_frame(udp_monitor):
    # A latency run whose frames were rejected cannot pass the gate, so the
    # pre-built frame must be one the real monitor ACCEPTs.
    port, _ = udp_monitor
    got = _exchange(port, _probe_mod().build_vlm_frame(600))
    assert (got[16 + 6], got[16 + 7]) == (0, 0)


def test_a_vlm_claim_probe_run_records_its_claim_and_is_gate_clean(native_servers, tmp_path):
    import time as _t
    port = _free_udp_port()
    m = subprocess.Popen([str(native_servers / "monitor"), str(port), "udp"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        _t.sleep(0.3)
        r, out, st = _udp_probe(port, tmp_path, "--claim", "vlm")
    finally:
        m.terminate()
        mout, _ = m.communicate(timeout=10)
    assert r.returncode == 0, r.stdout + r.stderr
    s = json.loads(out.read_text())["summary"]
    assert s["claim"] == "vlm" and s["n"] == 60 and s["rejected_by_monitor"] == 0 and not st.exists()
    assert "udp done: seen=65 accepted=65 rejected=0" in mout.decode(), mout


def _vlm_client_mod():
    import importlib.util
    import sys
    d = os.path.join(HERE, "..", "orin-native", "edge-llm")
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location("vlm_client", os.path.join(d, "vlm_client.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# An ask() result for digit 3, in the shape vlm_request.ask() returns.
_ASKED = {"answer": 3, "p_answer": 0.999, "digit_mass": 0.999999, "prompt_n": 150,
          "predicted_n": 2, "prompt_ms": 250.0, "predicted_ms": 10.0, "wall_ms": 300.0}


def test_vlm_client_packs_the_frame_monitor_c_documents():
    vc = _vlm_client_mod()
    f = vc.claim_fields(_ASKED)
    assert f["total_us"] == f["prompt_us"] + f["gen_us"] == 250000 + 10000, \
        "the total must be the integer sum of the rounded parts, or the monitor rejects it"
    fr = vc.pack(f, 5)
    assert len(fr) == 64 and fr[:8] == (5).to_bytes(8, "little") and fr[8:16] == bytes(8)
    p = fr[16:]
    assert p[0] == 3 and p[1] == 100 and int.from_bytes(p[2:6], "little") == 260000
    assert p[6] == 0 and p[7] == 0 and p[8:24] == bytes(16), "verdict, reason and section 3.3 left zero"
    assert p[24] == 1 and p[25] == 1
    assert int.from_bytes(p[26:28], "little") == 150 and int.from_bytes(p[28:30], "little") == 2
    assert int.from_bytes(p[30:34], "little") == 250000 and int.from_bytes(p[34:38], "little") == 10000
    assert int.from_bytes(p[38:42], "little") == 300000 and int.from_bytes(p[42:46], "little") == 999999
    assert p[46:48] == bytes(2)
    with pytest.raises(ValueError):
        vc.pack(f, 0xFFFFFFFFFFFFFFFF)


def test_vlm_client_never_sends_a_negative_time():
    # A prompt already over the bound: "slow" would need a negative generation time, which packed to a large
    # number and drew reason 7 where the client had printed reason 4.
    vc = _vlm_client_mod()
    f = vc.claim_fields(dict(_ASKED, prompt_ms=1200.0))
    with pytest.raises(ValueError, match="already slow"):
        vc.corrupt(f, "slow")
    with pytest.raises(ValueError, match="gen_us is negative"):
        vc.pack(dict(f, gen_us=-199999), 5)
    slow = vc.corrupt(vc.claim_fields(dict(_ASKED, prompt_ms=1000.0)), "slow")   # at the bound: still possible
    assert slow["gen_us"] == 1 and slow["total_us"] == vc.VLM_INFER_US_MAX + 1


def test_vlm_client_says_so_and_sends_nothing_when_slow_cannot_be_made(monkeypatch, capsys):
    vc = _vlm_client_mod()
    sent = []
    monkeypatch.setattr(vc.vlm_request, "ask", lambda *a, **k: dict(_ASKED, prompt_ms=1200.0))
    monkeypatch.setattr(vc, "exchange", lambda *a, **k: sent.append(a) or bytes(64))
    assert vc.main(["--host", "127.0.0.1", "--corrupt", "slow"]) == 1
    assert not sent and "nothing sent" in capsys.readouterr().err


def _free_tcp_port():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_vlm_client_claims_meet_the_monitor_over_tcp(native_servers):
    # The client's real packing against the real monitor, over TCP as on the
    # board's :7102: the honest claim ACCEPTs, and every --corrupt mode gets
    # exactly the reason the client says to expect. This is what keeps the
    # demo's labels true.
    import time as _t
    vc = _vlm_client_mod()
    port = _free_tcp_port()
    p = subprocess.Popen([str(native_servers / "monitor"), str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        _t.sleep(0.3)
        honest = vc.claim_fields(_ASKED)
        got = vc.exchange("127.0.0.1", port, vc.pack(honest, 1))
        assert (got[16 + 6], got[16 + 7]) == (0, 0), "the honest claim must ACCEPT"
        for i, (how, (_what, want)) in enumerate(sorted(vc.CORRUPTIONS.items())):
            got = vc.exchange("127.0.0.1", port, vc.pack(vc.corrupt(honest, how), 10 + i))
            assert (got[16 + 6], got[16 + 7]) == (1, want), \
                "--corrupt %s: got reason %d, the client says %d" % (how, got[16 + 7], want)
    finally:
        p.terminate()
        p.communicate(timeout=10)


def test_the_monitor_announces_its_claim_kinds(monitor_build):
    # A serving monitor names its kinds and bounds on a line of its own, so a
    # guest console shows which rules judged a run, and an image can be
    # checked for this build by the string alone. sdv Phase 2 (kind4-spec C3):
    # the vss build prints the same line, still naming kinds 0 and 1 only, and
    # no announcement line of its own carries "claim kinds:".
    import time as _t
    port = _free_udp_port()
    p = subprocess.Popen([str(monitor_build / "monitor"), str(port), "udp"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _t.sleep(0.3)
    p.terminate()
    out, _ = p.communicate(timeout=10)
    line = [x for x in out.decode().splitlines() if "claim kinds:" in x]
    assert line == ["monitor: claim kinds: 0 mnist (us <= 100000), 1 vlm model 1 (us <= 1000000), conf_min=60%"], out


# ============================================================ the liveness deadline (OD14, 2026-09-23)
#
# `monitor PORT svc DEADLINE_MS`: a deadline on the claim stream, and a silent
# connection closed after one deadline. The rules are in monitor.c above
# serve_svc(). These run the real monitor with a 300 ms deadline and time what it
# prints on the host's own monotonic clock -- the same clock the monitor reads.

SVC_D = 0.300          # the deadline these tests run with, seconds
SVC_SLACK = 0.250      # how late a report may be on a loaded CI runner
SENTINEL = 0xFFFFFFFFFFFFFFFF


class _Svc:
    """The service mode, its stdout read as it prints, each line stamped."""

    def __init__(self, native_servers, deadline_ms=int(SVC_D * 1000)):
        import threading
        self.port = _free_tcp_port()
        self.p = subprocess.Popen([str(native_servers / "monitor"), str(self.port), "svc", str(deadline_ms)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.lines = []
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.wait_for("liveness deadline")
        except BaseException:
            self.p.kill()
            self.p.wait()
            raise

    def _read(self):
        for line in self.p.stdout:
            self.lines.append((time.monotonic(), line.rstrip("\n")))

    def wait_for(self, text, timeout=5.0, after=0):
        """The first line from index `after` on that contains `text`, as (t, line)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for t, line in self.lines[after:]:
                if text in line:
                    return t, line
            time.sleep(0.005)
        raise AssertionError("no %r within %.1f s; the monitor printed:\n%s" % (text, timeout, self.text()))

    def count(self, text):
        return sum(1 for _t, line in self.lines if text in line)

    def text(self):
        return "\n".join(line for _t, line in self.lines)

    def stop(self):
        """SIGTERM, which the mode must honour promptly; a monitor that does not
        is killed so no test leaves one behind, and the test is failed."""
        self.p.terminate()
        try:
            self.p.wait(timeout=5)
        except subprocess.TimeoutExpired as e:
            self.p.kill()
            self.p.wait()
            raise AssertionError("the service monitor ignored SIGTERM for 5 s") from e
        return self.p.stderr.read()


@pytest.fixture
def svc(native_servers):
    s = _Svc(native_servers)
    yield s
    s.stop()


def _recv_all(s, n):
    b = b""
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c:
            break
        b += c
    return b


def _poisoned(seq):
    """The pinned mnist claim with its verdict and reason bytes preset to 0xEE:
    check_claim() never reads them, so an ACCEPT reply of 00 00 is one the
    monitor WROTE, not one the request already carried. FOUND BY REVIEW."""
    f = bytearray(_probe_mod().build_frame(seq))
    f[16 + 6] = f[16 + 7] = 0xEE
    return bytes(f)


def _sentinel():
    """A keepalive the monitor must echo untouched: a REJECTable body (class 42)
    with poisoned verdict bytes, so a monitor that judged it would change the
    echo and log a REJECT. FOUND BY REVIEW: build_frame(SENTINEL) was an
    acceptable claim, so judging it wrote 00 00 over 00 00 and hid nothing."""
    f = bytearray(_poisoned(0))
    f[0:8] = b"\xff" * 8
    f[16] = 42
    return bytes(f)


def _svc_claim(port, seq, frame=None):
    """One claim on a connection of its own, as vlm_client.py sends them: the
    reply, and the host time the claim was sent."""
    import socket
    f = frame if frame is not None else _poisoned(seq)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        t = time.monotonic()
        s.sendall(f)
        return _recv_all(s, 64), t


def test_svc_reports_a_silence_once_and_restores_at_the_next_claim(svc):
    for seq in (1, 2, 3):
        got, t_last = _svc_claim(svc.port, seq)
        assert got[16 + 6:16 + 8] == b"\x00\x00", "the pinned mnist frame must ACCEPT"
    t_miss, line = svc.wait_for("LIVENESS MISS")
    assert "since seq=3 (deadline 300 ms, miss 1)" in line, line
    gap = int(re.search(r"no claim for (\d+) ms", line).group(1))
    assert 300 <= gap < 300 + SVC_SLACK * 1000, line
    assert SVC_D - 0.005 <= t_miss - t_last < SVC_D + SVC_SLACK, (t_miss - t_last, line)
    time.sleep(2 * SVC_D)
    assert svc.count("LIVENESS MISS") == 1, "one line per silence, not one per deadline:\n" + svc.text()
    n = len(svc.lines)
    _svc_claim(svc.port, 4)
    _t, line = svc.wait_for("LIVENESS RESTORED", after=n)
    assert line.startswith("monitor: LIVENESS RESTORED: seq=4 after "), line
    assert int(re.search(r"after (\d+) ms", line).group(1)) >= 3 * 300 - 50, "the whole silence: " + line


@pytest.mark.parametrize("gap,misses", [(0.5, 0), (1.6, 4)])
def test_svc_misses_exactly_the_gaps_longer_than_the_deadline(svc, gap, misses):
    for seq in range(1, 6):
        _svc_claim(svc.port, seq)
        if seq < 5:
            time.sleep(gap * SVC_D)
    time.sleep(0.1)
    assert svc.count("LIVENESS MISS") == misses, svc.text()
    assert svc.count("LIVENESS RESTORED") == misses, svc.text()


def test_svc_waits_without_a_deadline_until_the_first_claim(svc):
    # A monitor that no Compute side has claimed to yet reports nothing -- not
    # even after a connect-and-close, which is what the harness's reachability
    # check does.
    import socket
    time.sleep(2 * SVC_D)
    socket.create_connection(("127.0.0.1", svc.port), timeout=5).close()
    time.sleep(2 * SVC_D)
    assert svc.count("LIVENESS") == 0, svc.text()


def test_svc_a_keepalive_is_not_a_sign_of_life(svc):
    import socket
    k = _sentinel()
    with socket.create_connection(("127.0.0.1", svc.port), timeout=5) as s:
        s.sendall(_poisoned(1))
        assert _recv_all(s, 64)[16 + 6:16 + 8] == b"\x00\x00"
        t0 = time.monotonic()
        while time.monotonic() - t0 < 3 * SVC_D:
            s.sendall(k)
            assert _recv_all(s, 64) == k, "a sentinel is echoed byte for byte, never judged"
            time.sleep(SVC_D / 4)
    t_miss, line = svc.wait_for("LIVENESS MISS")
    assert "since seq=1 " in line and t_miss - t0 < SVC_D + SVC_SLACK, (t_miss - t0, line)
    svc.wait_for("client done: seen=1 accepted=1 rejected=0")
    assert svc.count("LIVENESS MISS") == 1 and svc.count("client closed") == 0, svc.text()
    assert svc.count("REJECT") == 0, "a sentinel was judged:\n" + svc.text()


def test_svc_a_client_that_never_reads_cannot_hold_the_slot(svc):
    # FOUND BY REVIEW: with a blocking reply write, a live client that stopped
    # reading its verdicts parked the monitor in write() -- no MISS, the slot
    # held forever, SIGTERM retried away. Now the reply has the deadline too.
    import socket
    import threading
    lp = _probe_mod()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.connect(("127.0.0.1", svc.port))
    flood = b"".join(lp.build_frame(i) for i in range(1, 100001))      # 6.4 MB of claims, no reads

    def pour():
        try:
            s.sendall(flood)
        except OSError:
            pass
    threading.Thread(target=pour, daemon=True).start()
    try:
        svc.wait_for("monitor: client closed: reply not taken for 300 ms", timeout=15)
        _t, done = svc.wait_for("client done: seen=")
        _t, miss = svc.wait_for("LIVENESS MISS")
        # The claim whose reply stalled was registered BEFORE its reply: the
        # silence runs from it, so the one MISS names the last claim judged.
        judged = int(re.search(r"seen=(\d+)", done).group(1))
        assert "since seq=%d " % judged in miss and svc.count("LIVENESS MISS") == 1, svc.text()[-600:]
        n = len(svc.lines)
        got, _ = _svc_claim(svc.port, 200001)          # a restarted Compute side gets the slot
        assert got[16 + 6:16 + 8] == b"\x00\x00"
        svc.wait_for("LIVENESS RESTORED: seq=200001 ", after=n)
    finally:
        s.close()


def test_svc_closes_a_connection_silent_for_a_deadline(svc):
    # One slot, one client at a time: a hung Compute side must not hold it, or a
    # restarted one could never reconnect and RESTORED could never print.
    import socket
    lp = _probe_mod()
    with socket.create_connection(("127.0.0.1", svc.port), timeout=5) as s:
        s.sendall(lp.build_frame(1))
        _recv_all(s, 64)
        t0 = time.monotonic()
        s.settimeout(SVC_D + 2)
        assert s.recv(64) == b"", "the monitor must hang up on a client silent for a deadline"
        t_eof = time.monotonic()
    assert SVC_D - 0.005 <= t_eof - t0 < SVC_D + SVC_SLACK, t_eof - t0
    svc.wait_for("monitor: client closed: no complete frame for 300 ms")
    svc.wait_for("LIVENESS MISS")
    n = len(svc.lines)
    _svc_claim(svc.port, 2)
    svc.wait_for("LIVENESS RESTORED: seq=2 ", after=n)


def test_svc_a_stall_mid_frame_does_not_hold_the_deadline(svc):
    # frameio_read_frame() would block here until the frame completed; the
    # service mode waits in poll() with both limits running.
    import socket
    lp = _probe_mod()
    with socket.create_connection(("127.0.0.1", svc.port), timeout=5) as s:
        s.sendall(lp.build_frame(1))
        _recv_all(s, 64)
        t0 = time.monotonic()
        s.sendall(lp.build_frame(2)[:30])
        t_miss, line = svc.wait_for("LIVENESS MISS")
        assert "since seq=1 " in line and t_miss - t0 < SVC_D + SVC_SLACK, (t_miss - t0, line)
        s.settimeout(2)
        assert s.recv(64) == b"", "the half frame's connection must be closed"
    svc.wait_for("client closed")
    svc.wait_for("client done: seen=1 accepted=1 rejected=0")    # the half frame was never judged


def test_svc_a_hung_client_cannot_lock_out_the_next(svc):
    import socket
    hung = socket.create_connection(("127.0.0.1", svc.port), timeout=5)   # holds the slot, says nothing
    try:
        time.sleep(0.05)
        t0 = time.monotonic()
        got, _ = _svc_claim(svc.port, 1)            # queued behind it: times out at 5 s without the rule
        waited = time.monotonic() - t0
        assert got[16 + 6:16 + 8] == b"\x00\x00"
        assert SVC_D / 2 <= waited < SVC_D + SVC_SLACK, waited
    finally:
        hung.close()


def test_svc_judges_like_the_tcp_mode_and_a_rejected_claim_is_still_life(native_servers, svc):
    # The same judge_frame(): every reply byte and every REJECT line matches the
    # original TCP mode's for the same frames. And a rejected claim still
    # proves the Compute side is alive -- liveness is not correctness.
    frames = [_probe_mod().build_frame(1), _vlm_claim(2), _vlm_claim(3, cls=42),
              _vlm_claim(4, model=2), _vlm_claim(5, kind=9), _vlm_claim(6, total=282001)]
    port = _free_tcp_port()
    p = subprocess.Popen([str(native_servers / "monitor"), str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(0.3)
        for f in frames:
            a, _ = _svc_claim(svc.port, None, f)
            b, _ = _svc_claim(port, None, f)
            assert a == b and len(a) == 64, (a.hex(), b.hex())
            time.sleep(SVC_D / 3)
    finally:
        p.terminate()
        out, _ = p.communicate(timeout=10)
    tcp_rejects = [x for x in out.splitlines() if "REJECT" in x]
    assert len(tcp_rejects) == 4, out
    assert [x for x in svc.text().splitlines() if "REJECT" in x] == tcp_rejects
    assert svc.count("LIVENESS") == 0, "rejected claims 4 of 6, and not one silence:\n" + svc.text()


@pytest.mark.parametrize("args", [["svc"], ["svc", "0"], ["svc", "60001"], ["svc", "-5"], ["svc", " 5"],
                                  ["svc", "2000ms"], ["svc", "abc"], ["svc", ""], ["svc", "2000", "x"],
                                  ["svc", "99999999999999999999999"]])
def test_svc_refuses_a_deadline_it_cannot_honour(native_servers, args):
    r = subprocess.run([str(native_servers / "monitor"), str(_free_tcp_port())] + args,
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and "usage: monitor PORT svc DEADLINE_MS (1..60000)" in r.stderr, r


@pytest.mark.parametrize("ms", [1, 500, 2000, 60000])
def test_svc_banner_and_stop_line_are_pinned(monitor_build, ms):
    # The live harnesses grep the banner on the guest console to confirm the
    # image, and the stop line carries the run's miss count. sdv Phase 2: both
    # builds; 500 is the vss image's :7160 deadline (kind4-spec section 13).
    s = _Svc(monitor_build, ms)
    s.stop()
    s.wait_for("monitor: stopped (liveness misses=0)")
    assert ("monitor: service monitor listening on :%d (frame=64 bytes, conf_min=60%%), liveness deadline %d ms"
            % (s.port, ms)) in s.text().splitlines(), s.text()
    assert "monitor: claim kinds: 0 mnist (us <= 100000)" in s.text()


# ============================================================ kind 4 in the service mode (sdv Phase 2, WP5)
#
# kind4-spec 16.1 C28, on the vss build with :7160's deadline of 500 ms (section 13): a rejected kind 4 claim
# is life (it arms the deadline, and RESTORED follows it), a sentinel is not, and a silence of one deadline gives
# one MISS and closes the connection. serve_svc() is unchanged by kind 4 but for its flush hook; this pins that
# the one judge_frame() it calls gives kind 4 the liveness rules OD14 gave kinds 0 and 1. The frames are
# sdv/frame's (tests/test_sdv_frame.py), judged by its oracle, sdv/frame/rules.py. What this does NOT show: the
# guest build, or any timing beyond the deadline's own (SVC_SLACK, as above).

SVC_K4_D = 0.500


def test_c28_a_rejected_kind_4_claim_is_life_a_sentinel_is_not_and_a_silence_closes(vss_servers):
    import socket
    import test_sdv_frame as tsf
    if tsf.C is None:
        pytest.skip("needs the generated contract (sdv/vss/generate.py)")
    t = tsf.tables()

    def k4(seq, reason):
        f = tsf._mutations()[reason](tsf.honest())
        f = seq.to_bytes(8, "little") + f[8:]
        assert tsf.rules.judge_frame(f, t) == (1, reason)
        return f

    def ask(c, f):
        c.sendall(f)
        got = _recv_all(c, 64)
        assert got == tsf.rules.reply(f, t) and got[16 + 6] == 1, got.hex()

    frames = {1: k4(1, 23), 2: k4(2, 23), 3: k4(3, 24)}
    # A sentinel with a kind 4 body that is a reject: a monitor that judged it would write (1, 23) into the echo.
    sentinel = b"\xff" * 8 + frames[1][8:]
    s = _Svc(vss_servers, int(SVC_K4_D * 1000))
    try:
        with socket.create_connection(("127.0.0.1", s.port), timeout=5) as c:
            ask(c, frames[1])                                   # a rejected claim arms the deadline
            t0 = time.monotonic()
            while time.monotonic() - t0 < 3 * SVC_K4_D:
                c.sendall(sentinel)
                assert _recv_all(c, 64) == sentinel, "a sentinel is echoed byte for byte, never judged"
                time.sleep(SVC_K4_D / 4)
            t_miss, line = s.wait_for("LIVENESS MISS")
            assert "since seq=1 (deadline 500 ms, miss 1)" in line, line
            assert SVC_K4_D - 0.005 <= t_miss - t0 < SVC_K4_D + SVC_SLACK, (t_miss - t0, line)
            n = len(s.lines)
            # The same reason again, so the limiter prints no line for it (rule 1): life all the same.
            ask(c, frames[2])
            _t, line = s.wait_for("LIVENESS RESTORED", after=n)
            assert line.startswith("monitor: LIVENESS RESTORED: seq=2 after "), line
        s.wait_for("monitor: client done: seen=2 accepted=0 rejected=2")
        assert s.count("LIVENESS MISS") == 1 and s.count("client closed") == 0, s.text()
        n = len(s.lines)
        with socket.create_connection(("127.0.0.1", s.port), timeout=5) as c:
            ask(c, frames[3])
            t0 = time.monotonic()
            c.settimeout(SVC_K4_D + 2)
            assert c.recv(64) == b"", "the monitor must hang up on a client silent for a deadline"
            t_eof = time.monotonic()
        assert SVC_K4_D - 0.005 <= t_eof - t0 < SVC_K4_D + SVC_SLACK, t_eof - t0
        s.wait_for("monitor: client closed: no complete frame for 500 ms", after=n)
        _t, line = s.wait_for("LIVENESS MISS", after=n)
        assert "since seq=3 (deadline 500 ms, miss 2)" in line, line
        s.wait_for("monitor: client done: seen=1 accepted=0 rejected=1", after=n)
    finally:
        err = s.stop()
    assert not err, err
    s.wait_for("monitor: stopped (liveness misses=2)")
    assert s.count("LIVENESS MISS") == 2 and s.count("LIVENESS RESTORED") == 1, s.text()
    profile = tsf.nominal()
    assert [ln for ln in s.text().splitlines() if ln.startswith("monitor: REJECT ")] == [
        "monitor: REJECT seq=1 kind=vss profile=%d reason=vss-speed" % profile,
        "monitor: REJECT seq=3 kind=vss profile=%d reason=vss-accel" % profile], s.text()
    # seq=2 was suppressed, at least a second after seq=1, so its bucket's summary closes the first session.
    lines = s.text().splitlines()
    first_done = lines.index("monitor: client done: seen=2 accepted=0 rejected=2")
    assert lines[first_done - 1] == "monitor: vss summary: seen=1 rejected=1 suppressed=1 by reason: 23=1", s.text()


def test_the_liveness_demo_passes_against_the_real_monitor(native_servers, tmp_path):
    # liveness_demo.py end to end, every scenario and check, against the real
    # monitor; its stdout, written to a file, stands in for the guest's serial
    # console. What the board run will expect is what the monitor does, before a
    # board is involved. Run TWICE on one monitor: first on a boot nothing has
    # claimed to, then on one already armed, where the first-claim property is
    # NOT APPLICABLE and must be reported so, never passed. A 500 ms deadline:
    # `under` leaves 0.1 D for a connect and a sleep's overshoot on a CI runner.
    import sys
    port = _free_tcp_port()
    console = tmp_path / "console.log"
    demo = os.path.join(HERE, "..", "orin-native", "edge-llm", "liveness_demo.py")
    runs = []
    with open(console, "wb") as log:
        m = subprocess.Popen([str(native_servers / "monitor"), str(port), "svc", "500"],
                             stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 5
            while b"liveness deadline" not in console.read_bytes() and time.monotonic() < deadline:
                time.sleep(0.02)
            for i in (1, 2):
                runs.append(subprocess.run([sys.executable, demo, "--host", "127.0.0.1", "--port", str(port),
                                            "--console", str(console), "--out", str(tmp_path / ("out%d" % i))],
                                           capture_output=True, text=True, timeout=240))
        finally:
            m.terminate()
            try:
                m.wait(timeout=5)
            except subprocess.TimeoutExpired:
                m.kill()
                m.wait()
    for i, r in enumerate(runs, 1):
        assert r.returncode == 0 and "PASS: 0 check(s) failed" in r.stdout, (i, r.stdout + r.stderr)
        res = json.loads((tmp_path / ("out%d" % i) / "liveness.json").read_text())
        names = [s["scenario"] for s in res["scenarios"]]
        assert names == ["arm", "steady", "under", "over", "rejects", "quiet", "mid-frame", "keepalive", "lockout"]
        assert sum(len(s["misses"]) for s in res["scenarios"]) == 13      # one per scenario, four more in `over`
        arm = res["scenarios"][0]
        na = [c for c in arm["checks"] if c["ok"] is None]
        assert arm["notes"]["boot"] == ("never" if i == 1 else "silence")
        assert [c["what"] for c in na] == ([] if i == 1 else ["no deadline before the first claim of the boot"])
    assert "NOT APPLICABLE no deadline before the first claim" in runs[1].stdout


def _camera_mod():
    import importlib.util
    import sys
    d = os.path.join(HERE, "..", "orin-native", "edge-llm")
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location("camera_client", os.path.join(d, "camera_client.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _camera_run(tmp_path, claims, console_extra=None, drop=()):
    """A camera run's log from (seq, t_send, t_reply, verdict) tuples, and the
    console the deadline-mode monitor would print for it (2 s deadline), minus
    any line whose text contains an item of `drop`."""
    log = tmp_path / "claims.jsonl"
    lines, con = [], []
    prev = None
    for seq, ts, tr, v in claims:
        if prev is not None and ts - prev[2] >= 2.0:
            con.append("monitor: LIVENESS MISS: no claim for 2001 ms since seq=%d (deadline 2000 ms, miss 1)" % prev[0])
            con.append("monitor: LIVENESS RESTORED: seq=%d after %d ms without a claim" % (seq, (ts - prev[2]) * 1000))
        if v == "REJECT":
            con.append("monitor: REJECT seq=%d kind=vlm model=1 class=3 conf=41 us=260000 "
                       "reason=confidence-below-threshold" % seq)
            con.append("monitor: client done: seen=1 accepted=0 rejected=1")
        else:
            con.append("monitor: client done: seen=1 accepted=1 rejected=0")
        lines.append(json.dumps({"event": "claim", "seq": seq, "verdict": v,
                                 "reason": "ok" if v == "ACCEPT" else "confidence-below-threshold",
                                 "t_send": ts, "t_reply": tr}))
        prev = (seq, ts, tr)
    con.append("monitor: LIVENESS MISS: no claim for 2001 ms since seq=%d (deadline 2000 ms, miss 2)" % prev[0])
    con += console_extra or []
    log.write_text("\n".join(lines) + "\n")
    c = tmp_path / "console.log"
    c.write_text("\n".join(x for x in con if not any(d in x for d in drop)) + "\n")
    return str(log), str(c)


# A stream at ~0.35 s a claim, one camera outage of ~5 s after seq 3.
_CAMERA_OK = [(1, 0.0, 0.30), (2, 0.35, 0.65), (3, 0.70, 1.00), (4, 6.00, 6.30), (5, 6.35, 6.65, )]


def _camera_claims(verdicts=None):
    v = verdicts or {}
    return [(s, ts, tr, v.get(s, "ACCEPT")) for s, ts, tr in _CAMERA_OK]


def test_camera_check_passes_an_outage_the_monitor_reported(tmp_path):
    cc = _camera_mod()
    log, con = _camera_run(tmp_path, _camera_claims({2: "REJECT"}))
    # The outage as the client logs it: lost, then absent, then open again.
    events = [{"event": "camera-open", "t": 0}, {"event": "camera-lost", "t": 1.1},
              {"event": "camera-absent", "t": 1.1}, {"event": "camera-open", "t": 5.9}]
    open(log, "a").write("".join(json.dumps(e) + "\n" for e in events))
    rows, bad = cc.check(log, con, 2.0)
    assert bad == [], bad
    assert any("MISS since seq=3, RESTORED at seq=4" in r for r in rows), rows
    assert any("1 camera outage(s), 1 gap(s)" in r for r in rows), rows      # the first version double-counted an outage


@pytest.mark.parametrize("drop,why", [
    ("since seq=3 ", "MISS lines name seqs [5]; the claim stream calls for [3, 5]"),
    ("RESTORED: seq=4 ", "RESTORED lines name seqs []; the claim stream calls for [4]"),
    ("since seq=5 ", "MISS lines name seqs [3]; the claim stream calls for [3, 5]"),
])
def test_camera_check_refuses_a_silence_the_monitor_did_not_report(tmp_path, drop, why):
    cc = _camera_mod()
    _rows, bad = cc.check(*_camera_run(tmp_path, _camera_claims(), drop=(drop,)), 2.0)
    assert why in bad, bad


def test_camera_check_refuses_a_miss_inside_a_steady_stream(tmp_path):
    cc = _camera_mod()
    extra = ["monitor: LIVENESS MISS: no claim for 2001 ms since seq=1 (deadline 2000 ms, miss 9)"]
    _rows, bad = cc.check(*_camera_run(tmp_path, _camera_claims(), console_extra=extra), 2.0)
    assert any(b.startswith("MISS lines name seqs [3, 5, 1]") for b in bad), bad


def test_camera_check_refuses_a_verdict_the_console_does_not_bear_out(tmp_path):
    cc = _camera_mod()
    log, con = _camera_run(tmp_path, _camera_claims({2: "REJECT"}))
    text = open(con).read()
    open(con, "w").write(text.replace("reason=confidence-below-threshold", "reason=class-out-of-range"))
    _rows, bad = cc.check(log, con, 2.0)
    assert any(b.startswith("seq 2: client REJECT/confidence-below-threshold") for b in bad), bad
    log, con = _camera_run(tmp_path, _camera_claims(), drop=("seen=1 accepted=1",))
    _rows, bad = cc.check(log, con, 2.0)
    assert "5 claims sent, 0 'client done' lines on the console" in bad, bad


def test_camera_check_requires_the_opening_restored_only_after_a_reported_silence(tmp_path):
    # FOUND BY THE FIRST BOARD SMOKE: after an earlier run on the same boot, the
    # monitor stands in a reported silence, and the stream's first claim prints
    # RESTORED. The check must require it then, and refuse it on a fresh boot.
    cc = _camera_mod()
    opening = ["monitor: LIVENESS RESTORED: seq=1 after 9000 ms without a claim"]
    log, con = _camera_run(tmp_path, _camera_claims())
    text = open(con).read()
    open(con, "w").write(opening[0] + "\n" + text)
    assert cc.check(log, con, 2.0, opened_in_silence=True)[1] == []
    assert "RESTORED lines name seqs [1, 4]; the claim stream calls for [4]" in cc.check(log, con, 2.0)[1]
    open(con, "w").write(text)
    assert "RESTORED lines name seqs [4]; the claim stream calls for [1, 4]" in \
        cc.check(log, con, 2.0, opened_in_silence=True)[1]


def test_camera_check_does_not_judge_a_gap_at_the_deadline(tmp_path):
    # 2.05 s apart: the monitor may or may not have printed; either is accepted.
    cc = _camera_mod()
    claims = [(1, 0.0, 0.3, "ACCEPT"), (2, 2.35, 2.65, "ACCEPT")]
    for drop in ((), ("since seq=1 ", "RESTORED: seq=2 ")):
        rows, bad = cc.check(*_camera_run(tmp_path, claims, drop=drop), 2.0)
        assert bad == [] and any("not judged" in r for r in rows), (drop, rows, bad)


# ============================================================ guest-side timestamps (OD15, 2026-09-23)
#
# `monitor PORT stamp`: the TCP mode, writing t_in (just after the read) into
# payload[8..15] and t_out (just before the write) into payload[16..23], uint64
# LE ns from CLOCK_MONOTONIC. The one mode that writes a reply byte other than
# payload[6] and [7]; the plain TCP mode shares its loop and must stay exact.

def _tcp_exchange(port, frames):
    import socket
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        out = []
        for f in frames:
            s.sendall(f)
            out.append(_recv_all(s, 64))
        return out


def _tcp_monitor(native_servers, *words):
    port = _free_tcp_port()
    p = subprocess.Popen([str(native_servers / "monitor"), str(port)] + list(words),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            _tcp_exchange(port, [])
            break
        except OSError:
            time.sleep(0.05)
    return port, p


def _patterned(seq):
    """The pinned mnist claim with payload[8..47] filled with a pattern: the
    rules never read [8..23] or, for kind 0, [25..47], so every one of those
    bytes must come back exactly as sent -- unless the stamp mode wrote it."""
    f = bytearray(_probe_mod().build_frame(seq))
    for i in range(16 + 8, 64):
        f[i] = (i * 7 + 1) & 0xFF
    f[16 + 24] = 0                     # keep it kind 0 (mnist)
    f[16 + 6] = f[16 + 7] = 0xEE       # poisoned: an ACCEPT's 00 00 must be written
    return bytes(f)


def test_the_plain_tcp_mode_still_writes_only_the_verdict(monitor_build):
    # sdv Phase 2: both builds (monitor_build).
    port, p = _tcp_monitor(monitor_build)
    try:
        req = _patterned(1)
        got = _tcp_exchange(port, [req])[0]
    finally:
        p.terminate()
        out, _ = p.communicate(timeout=10)
    assert got[16 + 6:16 + 8] == b"\x00\x00", "the verdict must be written"
    diff = [i for i in range(64) if got[i] != req[i]]
    assert diff == [16 + 6, 16 + 7], "only payload[6] and [7] may differ: %s" % diff
    assert "stamping" not in out, out


def test_the_stamp_mode_writes_t_in_and_t_out_and_nothing_else(monitor_build):
    # sdv Phase 2: both builds (monitor_build); the vss image's :7161 is this mode.
    import struct
    port, p = _tcp_monitor(monitor_build, "stamp")
    try:
        reqs = [_patterned(1), _patterned(2)]
        got = _tcp_exchange(port, reqs)
        k = bytearray(_patterned(0))
        k[0:8] = b"\xff" * 8           # a sentinel: echoed untouched, never stamped
        echo = _tcp_exchange(port, [bytes(k)])[0]
    finally:
        p.terminate()
        out, _ = p.communicate(timeout=10)
    stamps = []
    for req, rep in zip(reqs, got):
        diff = [i for i in range(64) if rep[i] != req[i]]
        assert set(diff) <= {16 + 6, 16 + 7} | set(range(16 + 8, 16 + 24)), diff
        assert rep[16 + 6:16 + 8] == b"\x00\x00"
        t_in, t_out = struct.unpack_from("<QQ", rep, 16 + 8)
        assert 0 < t_in <= t_out and t_out - t_in < 1_000_000_000, (t_in, t_out)
        stamps.append((t_in, t_out))
    assert stamps[0][1] <= stamps[1][0], "one monotonic clock: frame 2 is read after frame 1 is answered"
    assert echo == bytes(k), "a sentinel is echoed byte for byte and never stamped"
    assert ("monitor: stamping replies on :%d: t_in payload[8..15], t_out payload[16..23], "
            "CLOCK_MONOTONIC ns" % port) in out, out
    assert ("monitor: safety monitor listening on :%d (frame=64 bytes, conf_min=60%%)" % port) in out, \
        "the plain banner stays word for word: the harnesses grep it"


@pytest.mark.parametrize("words", [["stampx"], ["stamp", "extra"], ["Stamp"]])
def test_the_stamp_word_is_exact(native_servers, words):
    r = subprocess.run([str(native_servers / "monitor"), str(_free_tcp_port())] + words,
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 2 and "unknown transport" in r.stderr, r


def _stamp_probe(port, tmp_path, *extra):
    out = tmp_path / "lat.json"
    r = subprocess.run(_probe_cmd(port, "--n", "60", "--warmup", "5", "--interval-ms", "0",
                                  "--tag", "s_r1", "--out", str(out), *extra),
                       capture_output=True, text=True, timeout=60)
    return r, out


def test_the_probe_splits_the_round_trip_against_the_stamp_mode(native_servers, tmp_path):
    port, p = _tcp_monitor(native_servers, "stamp")
    try:
        r, out = _stamp_probe(port, tmp_path, "--stamps")
    finally:
        p.terminate()
        p.communicate(timeout=10)
    assert r.returncode == 0, r.stdout + r.stderr
    body = json.loads(out.read_text())
    s = body["summary"]
    assert s["stamps"] is True and s["n"] == 60 and s["rejected_by_monitor"] == 0
    assert 0 < s["server_us"]["p50"] < s["server_us"]["max"] + 1e-9 and s["server_us"]["p50"] < 10_000
    assert len(body["server_us_in_order"]) == 60
    # The split adds up, per sample: the monitor's own time plus the rest is the RTT.
    rtt_us = body["samples_in_order"][0] * 1000.0
    assert s["other_us"]["min"] > 0 and body["server_us_in_order"][0] < rtt_us


@pytest.mark.parametrize("words,flags,why", [
    ([], ["--stamps"], "the reply is not stamped"),
    (["stamp"], [], "the reply is stamped, and --stamps was not given"),
])
def test_the_probe_refuses_the_wrong_instance(native_servers, tmp_path, words, flags, why):
    port, p = _tcp_monitor(native_servers, *words)
    try:
        r, out = _stamp_probe(port, tmp_path, *flags)
    finally:
        p.terminate()
        p.communicate(timeout=10)
    assert r.returncode == 5 and why in r.stdout, r.stdout + r.stderr
    assert not out.exists()


def test_a_plain_probe_run_records_that_it_was_not_stamped(native_servers, tmp_path):
    port, p = _tcp_monitor(native_servers)
    try:
        r, out = _stamp_probe(port, tmp_path)
    finally:
        p.terminate()
        p.communicate(timeout=10)
    assert r.returncode == 0, r.stdout + r.stderr
    s = json.loads(out.read_text())["summary"]
    assert s["stamps"] is False and "server_us" not in s


def _stamped(want):
    def m(a, r, b):
        v = want(a)
        if v is not None:
            b["summary"]["stamps"] = v
        return b
    return m


def _complete_stamps(tmp_path, d, stamp_arms, arms=("plain", "stamp")):
    return _run(tmp_path, 'K=12; N=1000; WARMUP=200; CORE_PROBE=4; STAMP_ARMS="%s"; m_require_complete "%s" %s; echo PASSED'
                % (stamp_arms, _posix(d), " ".join(arms)))


def test_stamp_gate_passes_arms_that_say_what_they_were(tmp_path):
    d = _run_dir(tmp_path, arms=("plain", "stamp"), mutate=_stamped(lambda a: a == "stamp"))
    r = _complete_stamps(tmp_path, d, "stamp")
    assert "PASSED" in r.stdout, r.stderr


@pytest.mark.parametrize("arm,labelled,message", [
    ("stamp", False, "stamps=False, expected True"),
    ("stamp", None, "stamps=False, expected True"),       # absent means unstamped
    ("plain", True, "stamps=True, expected False"),
])
def test_stamp_gate_refuses_an_arm_labelled_the_other_way(tmp_path, arm, labelled, message):
    def m(a, r, b):
        v = (a == "stamp") if (a, r) != (arm, 5) else labelled
        if v is not None:
            b["summary"]["stamps"] = v
        return b
    r = _complete_stamps(tmp_path, _run_dir(tmp_path, arms=("plain", "stamp"), mutate=m), "stamp")
    assert "PASSED" not in r.stdout and ("%s_r5: %s" % (arm, message)) in r.stderr, r.stderr


def test_stamp_gate_checks_a_stall_record_too(tmp_path):
    arms = ["plain", "stamp"]

    def labelled(a, r, s):
        s["stamps"] = a == "stamp"
    d = _sched_dir(tmp_path, arms, labelled)
    (d / "stall-stamp_r2.json").write_text(json.dumps(_stall_record("stamp_r2")))   # says nothing: unstamped
    (d / "lat-stamp_r2.json").unlink()
    (d / "recovery-stamp_r2.json").write_text(json.dumps({"tag": "stamp_r2", "recovered": True}))
    r = _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; STALL_POLICY=record; '
             'STAMP_ARMS="stamp"; m_require_complete "%s" %s; echo PASSED' % (_posix(d), " ".join(arms)))
    assert "PASSED" not in r.stdout and "stamp_r2: stamps=False, expected True" in r.stderr, r.stderr


@pytest.mark.parametrize("ims,want", [("2", "2"), ("10", "10"), ("0.2", "1"), ("0.5", "1"), ("1.5", "2"), (".5", "1")])
def test_a_fractional_spacing_rounds_up_for_integer_arithmetic(tmp_path, ims, want):
    # ADDED 2026-09-24 (the offered-rate sweep): the sampler's ceiling is bash
    # arithmetic, and "0.2" there is a syntax error, not a zero.
    r = _run(tmp_path, 'INTERVAL_MS=%s; _ims_ceil; N=1000; WARMUP=200; PROBE_TIMEOUT_S=10; '
                       'echo $(( (N + WARMUP) * $(_ims_ceil) / 1000 + 130 ))' % ims)
    assert r.returncode == 0, r.stderr
    got, ceil = r.stdout.split()
    assert got == want and int(ceil) >= 130, r.stdout


def test_m_probe_passes_stamps_only_when_asked(tmp_path):
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'taskset() { shift 2; "$@"; }; m_probe "%s" a_r1 127.0.0.1 1; '
             'PROBE_STAMPS=1 m_probe "%s" b_r1 127.0.0.1 1; m_probe "%s" c_r1 127.0.0.1 1'
             % (_posix(fake), _posix(out), _posix(out), _posix(out)))
    assert r.returncode == 0, r.stderr
    argv = {t: json.loads((out / ("lat-%s_r1.json" % t)).read_text())["argv"] for t in "abc"}
    assert "--stamps" not in argv["a"] and "--stamps" not in argv["c"], argv
    assert "--stamps" in argv["b"], argv["b"]


def test_m_probe_passes_arrival_and_seed_only_when_asked(tmp_path):
    # 2026-09-24 (the arrival test): as PROBE_STAMPS, set for one call only.
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0.2; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'taskset() { shift 2; "$@"; }; m_probe "%s" a_r1 127.0.0.1 1; '
             'PROBE_ARRIVAL=exp PROBE_SEED=9 m_probe "%s" b_r1 127.0.0.1 1; m_probe "%s" c_r1 127.0.0.1 1'
             % (_posix(fake), _posix(out), _posix(out), _posix(out)))
    assert r.returncode == 0, r.stderr
    argv = {t: json.loads((out / ("lat-%s_r1.json" % t)).read_text())["argv"] for t in "abc"}
    for t in "ac":
        assert "--arrival" not in argv[t] and "--seed" not in argv[t], argv[t]
    b = argv["b"]
    assert b[b.index("--arrival") + 1] == "exp" and b[b.index("--seed") + 1] == "9", b


def test_the_probe_runs_clean_against_the_service_mode(native_servers, tmp_path):
    # The deadline's cost is measured with the latency probe (OD14): it must be
    # gate-clean against this mode, with not one silence inside an arm.
    s = _Svc(native_servers, 2000)
    try:
        out = tmp_path / "lat.json"
        r = subprocess.run(_probe_cmd(s.port, "--n", "60", "--warmup", "5", "--interval-ms", "0",
                                      "--tag", "svc_r1", "--out", str(out)),
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        sm = json.loads(out.read_text())["summary"]
        assert sm["n"] == 60 and sm["bad"] == 0 and sm["rejected_by_monitor"] == 0
        s.wait_for("client done: seen=65 accepted=65 rejected=0")
        assert s.count("LIVENESS") == 0, s.text()
    finally:
        s.stop()


# ============================================================ the shm transport (OD12, 2026-09-22)
#
# shm_chan.h's slot: magic @0, version @4, req_seq @64, request @128, rsp_seq @192,
# reply @256. The tests that run the real monitor and the real libshmchan.so need
# gcc on Linux (CI's tooling job); the rest run anywhere bash does.

SHM_MAGIC = 0x314D4853
_PY = __import__("sys").executable


def _shm_file(tmp_path, name="slot"):
    f = tmp_path / name
    f.write_bytes(b"\0" * (1 << 20))
    return f


def _shm_serve(native_servers, f):
    """The native monitor in shm mode on file f; returns the process once its
    banner is out."""
    import time as _t
    p = subprocess.Popen([str(native_servers / "monitor"), "shm", str(f)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(100):
        if f.read_bytes()[:4] == SHM_MAGIC.to_bytes(4, "little"):
            return p
        _t.sleep(0.02)
    p.kill()
    raise AssertionError("the monitor never published its magic: %r" % (p.communicate(timeout=5),))


def test_native_monitor_shm_mode_judges_through_the_slot(native_servers, tmp_path):
    lp = _probe_mod()
    f = _shm_file(tmp_path)
    # A request left in the slot BEFORE the server starts must not be answered:
    # its client is gone, and answering would give a later client a reply to a
    # frame it never sent. (It is an acceptable claim, so answering it would show
    # up as seen=3 below.)
    raw = bytearray(f.read_bytes())
    raw[64:72] = (5).to_bytes(8, "little")
    raw[128:192] = lp.build_frame(99)
    f.write_bytes(bytes(raw))
    p = _shm_serve(native_servers, f)
    try:
        chan = lp.ShmChannel(str(native_servers / "libshmchan.so"), str(f))
        assert chan.ready() and chan.what.startswith("file ")
        frame = lp.build_frame(7)
        bad = bytearray(lp.build_frame(8))
        bad[16] = 42                                  # class out of range: must be REJECTED
        bad = bytes(bad)
        assert chan.roundtrip(frame, 2.0) == lp.ShmChannel.OK
        got = chan.rsp.raw
        assert got[:8] == frame[:8] and got[16 + 6] == 0 and got[16 + 7] == 0
        assert chan.roundtrip(bad, 2.0) == lp.ShmChannel.OK
        rej = chan.rsp.raw
        assert rej[:8] == bad[:8] and rej[16 + 6] == 1 and rej[16 + 7] == 1, "class 42: reject, reason 1"
        sentinel = b"\xff" * 8 + bad[8:]
        assert chan.roundtrip(sentinel, 2.0) == lp.ShmChannel.OK
        assert chan.rsp.raw == sentinel, "the sentinel comes back untouched"
        slot = f.read_bytes()
        assert int.from_bytes(slot[64:72], "little") == 8, "three requests after the stale 5"
        assert int.from_bytes(slot[192:200], "little") == 8
    finally:
        p.terminate()
        out, err = p.communicate(timeout=10)
    assert "shm done: seen=2 accepted=1 rejected=1 jumps=0" in out.decode(), (out, err)
    assert f.read_bytes()[:4] == b"\0\0\0\0", "a stopped server must withdraw its magic"


def test_shm_probe_times_a_clean_arm(native_servers, tmp_path):
    f = _shm_file(tmp_path)
    p = _shm_serve(native_servers, f)
    out = tmp_path / "lat.json"
    try:
        r = subprocess.run([_PY, PROBE, "--proto", "shm",
                            "--shm", str(f), "--shm-lib", str(native_servers / "libshmchan.so"),
                            "--n", "50", "--warmup", "5", "--interval-ms", "0", "--tag", "s_r1",
                            "--out", str(out)], capture_output=True, text=True, timeout=60)
    finally:
        p.terminate()
        p.communicate(timeout=10)
    assert r.returncode == 0, r.stdout + r.stderr
    summ = json.loads(out.read_text())["summary"]
    assert summ["proto"] == "shm" and summ["n"] == 50 and summ["bad"] == 0
    assert summ["shm_region"].startswith("file %s" % f)


def test_shm_probe_with_no_server_is_a_refused_connect(native_servers, tmp_path):
    f = _shm_file(tmp_path)
    r = subprocess.run([_PY, PROBE, "--proto", "shm",
                        "--shm", str(f), "--shm-lib", str(native_servers / "libshmchan.so"),
                        "--n", "5", "--warmup", "0", "--tag", "s_r1"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "no server is serving" in r.stdout, r.stdout + r.stderr


def test_shm_probe_records_a_silent_server_as_a_stall(native_servers, tmp_path):
    """A slot whose magic says 'serving' but which never answers: the probe must
    time out, write a stall record that says shm, and write no result."""
    f = _shm_file(tmp_path)
    raw = bytearray(f.read_bytes())
    raw[0:4] = SHM_MAGIC.to_bytes(4, "little")
    raw[4:8] = (1).to_bytes(4, "little")
    f.write_bytes(bytes(raw))
    out, st = tmp_path / "lat.json", tmp_path / "stall.json"
    r = subprocess.run([_PY, PROBE, "--proto", "shm",
                        "--shm", str(f), "--shm-lib", str(native_servers / "libshmchan.so"),
                        "--n", "5", "--warmup", "0", "--timeout-s", "0.2", "--tag", "s_r1",
                        "--out", str(out), "--stall-out", str(st)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 3, r.stdout + r.stderr
    rec = json.loads(st.read_text())["stall"]
    assert rec["proto"] == "shm" and rec["kind"] == "timeout" and rec["at_sample"] == 0
    assert not out.exists()


@pytest.mark.parametrize("args,why", [
    (["--proto", "shm", "--shm-lib", "x.so"], "--proto shm needs --shm and --shm-lib"),
    (["--proto", "shm", "--shm", "/dev/shm/x"], "--proto shm needs --shm and --shm-lib"),
    (["--proto", "tcp"], "--host is required for --proto tcp"),
    (["--proto", "udp", "--port", "1"], "--host is required for --proto udp"),
])
def test_probe_refuses_a_destination_its_transport_cannot_use(args, why):
    import sys
    r = subprocess.run([sys.executable, PROBE] + args, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and why in r.stderr, r.stderr


def test_m_probe_hands_an_shm_arm_its_file_and_library(tmp_path):
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'SHMCHAN_LIB=x.so; taskset() { shift 2; "$@"; }; '
             'm_probe "%s" s_r1 shm-slot - "" shm' % (_posix(fake), _posix(out)))
    assert r.returncode == 0, r.stderr
    a = json.loads((out / "lat-s_r1.json").read_text())["argv"]
    assert a[a.index("--proto") + 1] == "shm"
    # Names without a slash: Git Bash rewrites /-paths it hands to a Windows python.
    assert a[a.index("--shm") + 1] == "shm-slot" and a[a.index("--shm-lib") + 1] == "x.so"
    assert "--host" not in a and "--port" not in a


def test_m_probe_refuses_an_shm_arm_without_the_library(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE=/x; '
             'unset SHMCHAN_LIB; m_probe "%s" s_r1 /dev/shm/slot - "" shm; echo SHOULD NOT REACH' % _posix(out))
    assert r.returncode != 0 and "SHMCHAN_LIB unset" in r.stderr, r.stderr


@pytest.mark.parametrize("rc,why", [(0, None), (4, "no framed reply in 5 s"), (2, "could not run (probe exit 2)")])
def test_shm_reachability(tmp_path, rc, why):
    fake = tmp_path / "p.py"
    fake.write_bytes(b"import sys\nsys.exit(%d)\n" % rc)
    r = _run(tmp_path, 'PROBE="%s"; SHMCHAN_LIB=/lib/x.so; m_reachable_shm /dev/shm/slot D-shm; echo REACHED'
             % _posix(fake))
    if why is None:
        assert "REACHED" in r.stdout and "reachable: D-shm (/dev/shm/slot, shm)" in r.stderr + r.stdout
    else:
        assert r.returncode != 0 and why in r.stderr, r.stderr


def _shm_gate(tmp_path, d, arms, shm_arms, udp_arms=""):
    return _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; UDP_ARMS="%s"; SHM_ARMS="%s"; '
                'm_require_complete "%s" %s; echo PASSED' % (udp_arms, shm_arms, _posix(d), " ".join(arms)))


def test_gate_accepts_shm_arms_that_say_shm(tmp_path):
    arms = ["A-loopback", "A-udp", "A-shm"]
    d = _proto_dir(tmp_path, arms, lambda a: a.split("-")[1] if a != "A-loopback" else "tcp")
    r = _shm_gate(tmp_path, d, arms, "A-shm", "A-udp")
    assert "PASSED" in r.stdout, r.stderr


@pytest.mark.parametrize("proto_of,why", [
    (lambda a: "tcp", "A-shm_r1: proto='tcp', expected 'shm'"),
    (lambda a: "shm", "A-loopback_r1: proto='shm', expected 'tcp'"),
])
def test_gate_refuses_an_shm_arm_run_over_another_transport(tmp_path, proto_of, why):
    arms = ["A-loopback", "A-shm"]
    d = _proto_dir(tmp_path, arms, proto_of)
    r = _shm_gate(tmp_path, d, arms, "A-shm")
    assert "PASSED" not in r.stdout and why in r.stderr, r.stderr


def _williams_rows(tmp_path, n, rounds):
    snippet = "; ".join("m_williams_row %d %d" % (r, n) for r in range(1, rounds + 1))
    return [[int(x) for x in line.split()] for line in _run(tmp_path, snippet).stdout.strip().splitlines()]


def test_two_transports_keep_tcp_first_in_odd_rounds(tmp_path):
    """The UDP ladder of 2026-09-22 ran TCP first in odd rounds; ordering the
    transport groups by m_williams_row must not have changed that."""
    assert _williams_rows(tmp_path, 2, 4) == [[0, 1], [1, 0], [0, 1], [1, 0]]


def test_three_transports_balance_position_and_carryover_over_six_rounds(tmp_path):
    rows = _williams_rows(tmp_path, 3, 6)
    assert all(sorted(r) == [0, 1, 2] for r in rows)
    for pos in range(3):
        assert sorted(r[pos] for r in rows) == [0, 0, 1, 1, 2, 2], "position unbalanced: %r" % rows
    adj = {}
    for r in rows:
        for p_, q in zip(r, r[1:]):
            adj[(p_, q)] = adj.get((p_, q), 0) + 1
    assert len(adj) == 6 and len(set(adj.values())) == 1, "carryover unbalanced: %r" % adj


def test_native_build_keeps_qnx_only_calls_out_of_the_shared_source(tmp_path):
    """build-monitor-native.sh refuses a shared source that grew a QNX-only call.
    FOUND BY DESIGN, 2026-09-22: the guest's ivshmem mapping is QNX-only
    (mmap_device_memory), so it lives in shm_map_qnx.c; if it ever moved into
    monitor.c or shm_chan.h the host and guest would stop being one program."""
    src = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "build-monitor-native.sh")
    body = open(src, encoding="utf-8").read()
    for word in ("mmap_device_memory", "pci_device_", "shm_chan.h", "shm_map_posix.c", "ivshm_client.c"):
        assert word in body, "build-monitor-native.sh no longer mentions %s" % word
    for f in ("monitor.c",):
        text = open(os.path.join(HERE, "..", "ipc-test", "qnx-safety-monitor", f), encoding="utf-8").read()
        code = [ln for ln in text.splitlines() if not ln.lstrip().startswith(("*", "/*", "//"))]
        assert not any("mmap_device_memory" in ln for ln in code)


# ============================================================ the notified shm variant (OD12, 2026-09-22)
#
# The ivshmem server's protocol (QEMU 6.2's), the host monitor's shmkick mode, and
# the probe's shmkick/shmdb/kickecho transports, end to end on a host. The server
# tests need Linux (eventfd, SCM_RIGHTS); the end-to-end ones also need gcc.

import socket as _socket  # noqa: E402

LINUX_IPC = hasattr(os, "eventfd") and hasattr(_socket, "recv_fds") and hasattr(os, "sched_getaffinity")
needs_linux_ipc = pytest.mark.skipif(not LINUX_IPC, reason="needs Linux eventfd/SCM_RIGHTS: runs in CI's tooling job")


def _short_dir():
    import tempfile
    return tempfile.mkdtemp(prefix="a6k", dir="/tmp")   # UNIX socket paths are limited to 107 bytes


def _start_ivshmem_server(d, name="srv", extra=()):
    import time as _t
    shm = os.path.join(d, name + ".shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    sock = os.path.join(d, name + ".sock")
    ready = sock + ".ready"
    p = subprocess.Popen([_PY, IVSHMEM_SERVER_PY, "--socket", sock, "--shm", shm, "--ready", ready] + list(extra),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(100):
        if os.path.exists(ready) and os.path.getsize(ready) > 0:
            return p, sock, shm
        _t.sleep(0.05)
    p.kill()
    raise AssertionError("server never became ready: %r" % (p.communicate(timeout=5),))


def _msg(sock, timeout=2.0):
    """One server message: exactly 8 bytes (the fd rides on them), as QEMU reads."""
    import struct as _st
    sock.settimeout(timeout)
    data, fds, _flags, _addr = _socket.recv_fds(sock, 8, 1)
    assert len(data) == 8, data
    return _st.unpack("<q", data)[0], (fds[0] if fds else None)


def _peer(path):
    c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    c.connect(path)
    v, fd = _msg(c)
    assert v == 0 and fd is None, "protocol version 0, no fd"
    pid, fd = _msg(c)
    assert fd is None
    v, shm_fd = _msg(c)
    assert v == -1 and shm_fd is not None, "-1 with the shared memory's fd"
    os.close(shm_fd)
    return c, pid


@needs_linux_ipc
def test_ivshmem_server_speaks_qemus_protocol_and_never_reuses_an_id():
    """FOUND BY DESIGN REVIEW: QEMU 6.2 writes into freed memory when a peer id
    is reused, so ids must only go up; and a newcomer must be announced to the
    existing peers BEFORE it gets its own eventfd."""
    import fcntl
    import select as _sel
    d = _short_dir()
    srv, path, _shm = _start_ivshmem_server(d)
    try:
        c1, id1 = _peer(path)
        own1, efd1 = _msg(c1)
        assert id1 == 1 and own1 == 1 and efd1 is not None, "QEMU, the first peer, is 1 -- never 0"
        assert fcntl.fcntl(efd1, fcntl.F_GETFL) & os.O_NONBLOCK, "eventfds are created non-blocking"
        c2, id2 = _peer(path)
        other, ofd = _msg(c2)
        assert (other, ofd is not None) == (1, True), "the newcomer learns peer 1's eventfd"
        own2, efd2 = _msg(c2)
        assert (id2, own2) == (2, 2) and efd2 is not None
        # by now peer 1 must already hold the newcomer's notice
        assert _sel.select([c1], [], [], 0)[0], "peer 1 was not told about peer 2 before peer 2 got its eventfd"
        new, nfd = _msg(c1)
        assert new == 2 and nfd is not None
        c2.close()
        gone, gfd = _msg(c1)
        assert (gone, gfd) == (2, None), "a departure is the id with no fd"
        c3, id3 = _peer(path)
        assert id3 == 3, "a freed id is never handed out again (got %r)" % id3
        for fd in (efd1, efd2, ofd, nfd):
            os.close(fd)
        c1.close()
        c3.close()
    finally:
        srv.terminate()
        srv.communicate(timeout=10)


@needs_linux_ipc
def test_ivshmem_server_exits_with_its_owner_peer():
    d = _short_dir()
    srv, path, _shm = _start_ivshmem_server(d, extra=("--exit-with-peer", "1"))
    c1, _ = _peer(path)
    _msg(c1)
    c1.close()
    assert srv.wait(timeout=10) == 0
    assert not os.path.exists(path), "the server removes its socket on the way out"


@needs_linux_ipc
@pytest.mark.parametrize("size,why", [(5000, "power of two"), (2048, "power of two")])
def test_ivshmem_server_refuses_memory_qemu_cannot_map(size, why):
    d = _short_dir()
    shm = os.path.join(d, "bad.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * size)
    r = subprocess.run([_PY, IVSHMEM_SERVER_PY, "--socket", os.path.join(d, "s.sock"), "--shm", shm],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and why in r.stdout, r.stdout


@needs_linux_ipc
def test_ivshmem_server_never_takes_over_an_existing_socket():
    d = _short_dir()
    shm = os.path.join(d, "x.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * 4096)
    path = os.path.join(d, "taken.sock")
    open(path, "w").close()
    r = subprocess.run([_PY, IVSHMEM_SERVER_PY, "--socket", path, "--shm", shm],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 2 and "exists" in r.stdout, r.stdout


def _notified_rig(native_servers):
    """A host ivshmem server and the native monitor in shmkick mode on it."""
    import time as _t
    d = _short_dir()
    srv, path, shm = _start_ivshmem_server(d)
    kick = os.path.join(d, "kick.sock")
    mon = subprocess.Popen([str(native_servers / "monitor"), "shmkick", path + "@4096", kick],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(100):
        if os.path.exists(kick):
            break
        _t.sleep(0.05)
    assert os.path.exists(kick), mon.communicate(timeout=5)
    return d, srv, path, shm, kick, mon


def _stop(*procs):
    """SIGTERM each process and collect its output. One that outlives its
    SIGTERM by 5 s is killed -- and the test FAILS, because the harness relies on
    these processes stopping when told."""
    outs, hung = [], []
    for p in procs:
        p.terminate()
        try:
            outs.append(p.communicate(timeout=5))
        except subprocess.TimeoutExpired:
            p.kill()
            outs.append(p.communicate(timeout=5))
            hung.append(p.args)
    assert not hung, "outlived SIGTERM: %r; output %r" % (hung, outs)
    return outs


def _notified_probe(native_servers, proto, shm, kick, ivshm, tmp_path, *extra):
    out = tmp_path / ("lat-%s.json" % proto)
    args = [_PY, PROBE, "--proto", proto, "--kick", kick, "--shm-lib", str(native_servers / "libshmchan.so"),
            "--n", "50", "--warmup", "5", "--interval-ms", "0", "--tag", proto + "_r1", "--out", str(out)]
    if proto != "kickecho":
        args += ["--shm", shm + "@4096"]
    if proto == "shmdb":
        args += ["--ivshm", ivshm]
    return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=120), out


@pytest.mark.parametrize("proto", ["shmkick", "shmdb", "kickecho"])
def test_notified_arm_ends_every_exchange_on_exactly_one_notification(native_servers, tmp_path, proto):
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d, srv, path, shm, kick, mon = _notified_rig(native_servers)
    try:
        r, out = _notified_probe(native_servers, proto, shm, kick, path, tmp_path)
    finally:
        (mout, merr), _ = _stop(mon, srv)
    assert r.returncode == 0, r.stdout + r.stderr
    summ = json.loads(out.read_text())["summary"]
    nt = summ["notify"]
    assert summ["proto"] == proto and summ["n"] == 50
    assert nt["exchanges"] == 55 and nt["notifications"] == 55 and nt["wakeups"] == 55, nt
    assert nt["early_wakeups"] == 0 and nt["stray"] == 0 and nt["eagain"] == 0, nt
    if proto == "shmdb":
        assert summ["ivshm_peer"] >= 2 and summ["handshake_attempts"] >= 1
        assert summ["wait_fd_nonblock"] == [True, True], "the server's eventfds are non-blocking"
    done = mout.decode()
    # Not " stale=0 ": with --interval-ms 0 the monitor's re-check can take
    # request n+1 before reading its kick byte, which it then counts as stale
    # (CI on main, a9df382). A stale kick answered by a notification would show
    # above, as an early wake-up or a stray, and that is the deterministic check.
    assert "shm-kick done:" in done and " jumps=0 " in done and " stray=0 " in done and " ring_misses=0 " in done, done


def _bell_rig(native_servers):
    """2026-09-29: an ivshmem server and the native monitor in shmkick mode with KICK "eventfd",
    joined FIRST so it is peer 1 -- the id --proto shmbell rings, as QEMU's is for a guest."""
    import struct as _st
    import time as _t
    d = _short_dir()
    srv, path, shm = _start_ivshmem_server(d)
    mon = subprocess.Popen([str(native_servers / "monitor"), "shmkick", path + "@4096", "eventfd"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(100):
        with open(shm, "rb") as f:
            f.seek(4096)
            if _st.unpack("<I", f.read(4))[0] == 0x314B4853:     # SHM_CHAN_MAGIC_KICK
                break
        _t.sleep(0.05)
    return srv, path, shm, mon


def _bell_probe(native_servers, shm, ivshm, tmp_path, *extra):
    out = tmp_path / "lat-shmbell.json"
    args = [_PY, PROBE, "--proto", "shmbell", "--shm", shm + "@4096", "--ivshm", ivshm,
            "--shm-lib", str(native_servers / "libshmchan.so"), "--n", "50", "--warmup", "5",
            "--interval-ms", "0", "--tag", "B_r1", "--out", str(out)]
    return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=120), out


def test_bell_arm_wakes_the_far_end_by_its_own_eventfd(native_servers, tmp_path):
    """--proto shmbell: no kick stream at all. The probe writes peer 1's eventfd, the monitor wakes
    on it, judges the slot and rings the probe back -- one doorbell per exchange, as for shmdb."""
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    srv, path, shm, mon = _bell_rig(native_servers)
    try:
        r, out = _bell_probe(native_servers, shm, path, tmp_path)
    finally:
        (mout, merr), _ = _stop(mon, srv)
    assert r.returncode == 0, r.stdout + r.stderr + merr.decode()
    summ = json.loads(out.read_text())["summary"]
    assert summ["proto"] == "shmbell" and summ["n"] == 50 and summ["notify"] == _clean_notify(55), summ
    assert summ["ivshm_peer"] >= 2 and summ["handshake_attempts"] >= 1
    done = mout.decode()
    assert "kick eventfd" in done and "shm-kick done:" in done, done
    assert " rejected=0 " in done and " ring_misses=0 " in done and " notify_fail=0 " in done, done


def test_bell_arm_with_no_peer_1_is_a_refused_connect(native_servers, tmp_path):
    """No monitor joined, so no peer 1: the probe says so and exits 2, as for any server that is not
    there -- never a stall."""
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    srv, path, shm = _start_ivshmem_server(d)
    try:
        r, _out = _bell_probe(native_servers, shm, path, tmp_path)
    finally:
        _stop(srv)
    assert r.returncode == 2 and "peer 1" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("extra,why", [((), "needs --shm, --shm-lib and --ivshm"),
                                       (("--ivshm", "s", "--kick", "k"), "and no --kick")])
def test_bell_arm_refuses_a_wrong_command_line(tmp_path, extra, why):
    r = subprocess.run([_PY, PROBE, "--proto", "shmbell", "--shm", "f@4096", "--shm-lib", "x.so"] + list(extra),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and why in r.stderr, r.stderr


def test_m_probe_hands_a_bell_arm_its_slot_and_server_and_no_kick(tmp_path):
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'SHMCHAN_LIB=x.so; taskset() { shift 2; "$@"; }; '
             'm_probe "%s" B_r1 slot@8192 - "" shmbell ivsock' % (_posix(fake), _posix(out)))
    assert r.returncode == 0, r.stderr
    a = json.loads((out / "lat-B_r1.json").read_text())["argv"]
    assert a[a.index("--proto") + 1] == "shmbell" and a[a.index("--shm") + 1] == "slot@8192"
    assert a[a.index("--ivshm") + 1] == "ivsock" and a[a.index("--shm-lib") + 1] == "x.so"
    assert "--kick" not in a and "--host" not in a and "--port" not in a


def test_m_probe_refuses_shmbell_without_its_server(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE=/x; SHMCHAN_LIB=x.so; '
             'm_probe "%s" B_r1 slot@8192 - "" shmbell; echo SHOULD NOT REACH' % _posix(out))
    assert r.returncode != 0 and "shmbell needs the ivshmem server" in r.stderr, r.stderr


def test_db_burst_delivers_every_doorbell(native_servers, tmp_path):
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d, srv, path, shm, kick, mon = _notified_rig(native_servers)
    try:
        r = subprocess.run([_PY, PROBE, "--proto", "shmdb", "--kick", kick, "--shm", shm + "@4096", "--ivshm", path,
                            "--shm-lib", str(native_servers / "libshmchan.so"), "--db-burst", "1000",
                            "--tag", "burst"], capture_output=True, text=True, timeout=120)
    finally:
        _stop(mon, srv)
    assert r.returncode == 0 and '"got": 1000' in r.stdout, r.stdout + r.stderr


def _fake_notified_server(shm, kick, behaviour, before=None, answer=True, close_on_accept=False):
    """A kick server in Python that answers in the slot and then does
    `behaviour(conn)` -- to make faults the real monitor never makes. `before`
    runs before the answer; answer=False never answers; close_on_accept hangs up
    at once."""
    import mmap
    import struct as _st
    import threading
    fd = os.open(shm, os.O_RDWR)
    mm = mmap.mmap(fd, 1 << 20)
    base = 4096
    mm[base:base + 8] = _st.pack("<II", 0x314B4853, 1)          # "SHK1", version 1
    ls = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    ls.bind(kick)
    ls.listen(1)

    def serve():
        conn, _ = ls.accept()
        if close_on_accept:
            conn.close()
            return
        while True:
            b = conn.recv(64)
            if not b:
                return
            if before is not None:
                before(conn)
            if not answer:
                continue
            seq = _st.unpack("<Q", mm[base + 64:base + 72])[0]
            mm[base + 256:base + 320] = mm[base + 128:base + 192]
            mm[base + 192:base + 200] = _st.pack("<Q", seq)
            behaviour(conn)
    threading.Thread(target=serve, daemon=True).start()
    return ls


def test_a_reply_without_its_notification_is_lost_not_a_stall(native_servers, tmp_path):
    """FOUND BY DESIGN REVIEW: a doorbell QEMU drops, or a kick eaten on the way,
    leaves the reply in the slot with the probe asleep. That is a protocol fault
    (exit 5, "notification lost"), never a stall record."""
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    shm = os.path.join(d, "slot.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    kick = os.path.join(d, "kick.sock")
    _fake_notified_server(shm, kick, lambda conn: None)       # answers, never notifies
    st = tmp_path / "stall.json"
    r, out = _notified_probe(native_servers, "shmkick", shm, kick, "", tmp_path,
                             "--timeout-s", "0.3", "--stall-out", str(st))
    assert r.returncode == 5 and "notification lost" in r.stdout, r.stdout + r.stderr
    assert not st.exists() and not out.exists()


def test_stray_bytes_on_the_kick_stream_are_counted(native_servers, tmp_path):
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    shm = os.path.join(d, "slot.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    kick = os.path.join(d, "kick.sock")
    _fake_notified_server(shm, kick, lambda conn: conn.sendall(b"Kx"))
    r, out = _notified_probe(native_servers, "shmkick", shm, kick, "", tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    nt = json.loads(out.read_text())["summary"]["notify"]
    assert nt["stray"] >= 1 and nt["notifications"] == nt["exchanges"], nt


def test_a_polling_client_and_a_notified_server_never_pair(native_servers, tmp_path):
    """FOUND BY CODE REVIEW: the first version wrote the notified magic where the
    polling client never looks, so it passed whatever the magic check did. Now
    each client meets the OTHER kind's magic at its own offset."""
    import struct as _st
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    shm = os.path.join(d, "slot.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    with open(shm, "r+b") as f:
        f.seek(0)
        f.write(_st.pack("<II", 0x314B4853, 1))       # "SHK1" where a polling client looks
        f.seek(4096)
        f.write(_st.pack("<II", 0x314D4853, 1))       # "SHM1" where a notified client looks
    kick = os.path.join(d, "kick.sock")
    ls = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    ls.bind(kick)
    ls.listen(1)
    lib = str(native_servers / "libshmchan.so")
    r = subprocess.run([_PY, PROBE, "--proto", "shm", "--shm", shm, "--shm-lib", lib,
                        "--n", "5", "--warmup", "0", "--tag", "p"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "no server is serving" in r.stdout, r.stdout
    r = subprocess.run([_PY, PROBE, "--proto", "shmkick", "--shm", shm + "@4096", "--kick", kick, "--shm-lib", lib,
                        "--n", "5", "--warmup", "0", "--tag", "k"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "no notified server is serving" in r.stdout, r.stdout
    ls.close()


@pytest.mark.parametrize("args,why", [
    (["--proto", "shmkick", "--shm-lib", "x.so", "--shm", "f@4096"], "needs --kick"),
    (["--proto", "shmdb", "--shm-lib", "x.so", "--shm", "f@4096", "--kick", "k"], "--proto shmdb needs --ivshm"),
    (["--proto", "kickecho", "--kick", "k"], "needs --kick, --shm-lib"),
    (["--proto", "shmkick", "--kick", "k", "--shm-lib", "x.so", "--shm", "f", "--db-burst", "5"],
     "--db-burst needs --proto shmdb"),
])
def test_probe_refuses_a_notified_arm_it_cannot_run(args, why):
    import sys
    r = subprocess.run([sys.executable, PROBE] + args, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and why in r.stderr, r.stderr


def test_m_probe_hands_notified_arms_their_channels(tmp_path):
    fake = tmp_path / "argv.py"
    fake.write_bytes(b"import sys, json\na = sys.argv\n"
                     b"open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; '
             'SHMCHAN_LIB=x.so; taskset() { shift 2; "$@"; }; '
             'm_probe "%s" k_r1 slot@4096 kicksock "" shmkick; '
             'm_probe "%s" d_r1 slot@4096 kicksock "" shmdb ivsock; '
             'm_probe "%s" e_r1 - kicksock "" kickecho' % (_posix(fake), _posix(out), _posix(out), _posix(out)))
    assert r.returncode == 0, r.stderr
    k = json.loads((out / "lat-k_r1.json").read_text())["argv"]
    db = json.loads((out / "lat-d_r1.json").read_text())["argv"]
    e = json.loads((out / "lat-e_r1.json").read_text())["argv"]
    assert k[k.index("--shm") + 1] == "slot@4096" and k[k.index("--kick") + 1] == "kicksock" and "--ivshm" not in k
    assert db[db.index("--ivshm") + 1] == "ivsock" and db[db.index("--proto") + 1] == "shmdb"
    assert "--shm" not in e and e[e.index("--kick") + 1] == "kicksock"
    for a in (k, db, e):
        assert "--host" not in a and "--port" not in a


def test_m_probe_refuses_shmdb_without_its_server(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE=/x; SHMCHAN_LIB=x.so; '
             'm_probe "%s" d_r1 slot@4096 kicksock "" shmdb; echo SHOULD NOT REACH' % _posix(out))
    assert r.returncode != 0 and "shmdb needs the ivshmem server" in r.stderr, r.stderr


@pytest.mark.parametrize("rc,why", [(0, None), (4, "no notified reply in 5 s"), (2, "could not run (probe exit 2)")])
def test_notified_reachability(tmp_path, rc, why):
    fake = tmp_path / "p.py"
    fake.write_bytes(b"import sys\nsys.exit(%d)\n" % rc)
    r = _run(tmp_path, 'PROBE="%s"; SHMCHAN_LIB=x.so; m_reachable_notified D-db shmdb slot@4096 kicksock ivsock; '
             'echo REACHED' % _posix(fake))
    if why is None:
        assert "REACHED" in r.stdout and "reachable: D-db (shmdb via kicksock)" in r.stderr + r.stdout
    else:
        assert r.returncode != 0 and why in r.stderr, r.stderr


def _notify_dir(tmp_path, arms, notify_of):
    def m(a, r, s):
        s["proto"] = {"A-kick": "shmkick", "D-db": "shmdb", "C-kick": "kickecho"}.get(a, "tcp")
        nt = notify_of(a)
        if nt is not None:
            s["notify"] = nt
    return _sched_dir(tmp_path, arms, m)


def _clean_notify(ex=1200):
    return {"exchanges": ex, "wakeups": ex, "early_wakeups": 0, "notifications": ex, "stray": 0, "eagain": 0}


def _notify_gate(tmp_path, d, arms, kvm=0):
    return _run(tmp_path, 'K=2; N=1000; WARMUP=200; CORE_PROBE=4; FIFO_ARMS=""; KICK_ARMS="A-kick"; DB_ARMS="D-db"; '
                'ECHO_ARMS="C-kick"; KVM_STATS=%d; m_require_complete "%s" %s; echo PASSED'
                % (kvm, _posix(d), " ".join(arms)))


def test_gate_accepts_notified_arms_with_one_notification_per_exchange(tmp_path):
    arms = ["A-loopback", "A-kick", "C-kick", "D-db"]
    d = _notify_dir(tmp_path, arms, lambda a: _clean_notify() if a != "A-loopback" else None)
    r = _notify_gate(tmp_path, d, arms)
    assert "PASSED" in r.stdout, r.stderr


@pytest.mark.parametrize("bad,why", [
    ({"stray": 1}, "notify.stray=1, expected 0"),
    ({"early_wakeups": 2}, "notify.early_wakeups=2, expected 0"),
    ({"eagain": 1}, "notify.eagain=1, expected 0"),
    ({"notifications": 1199}, "notify.notifications=1199, expected one per exchange"),
    ({"wakeups": 1201}, "notify.wakeups=1201, expected one per exchange"),
    ({"exchanges": 1000}, "notify.exchanges=1000, expected 1200"),
])
def test_gate_refuses_a_notified_arm_that_was_not_one_notification_per_exchange(tmp_path, bad, why):
    arms = ["A-kick"]

    def nt(a):
        x = _clean_notify()
        x.update(bad)
        if "exchanges" in bad and "notifications" not in bad:
            x["notifications"] = x["wakeups"] = bad["exchanges"]
        return x
    d = _notify_dir(tmp_path, arms, nt)
    r = _notify_gate(tmp_path, d, arms)
    assert "PASSED" not in r.stdout and why in r.stderr, r.stderr


def test_gate_refuses_a_notified_arm_with_no_accounting(tmp_path):
    arms = ["D-db"]
    d = _notify_dir(tmp_path, arms, lambda a: None)
    r = _notify_gate(tmp_path, d, arms)
    assert "PASSED" not in r.stdout and "D-db_r1: notify.exchanges=None" in r.stderr, r.stderr


def test_gate_wants_a_kvm_snapshot_per_arm_when_asked(tmp_path):
    arms = ["A-loopback"]
    d = _notify_dir(tmp_path, arms, lambda a: None)
    r = _notify_gate(tmp_path, d, arms, kvm=1)
    assert "PASSED" not in r.stdout and "A-loopback_r1: no readable KVM snapshot" in r.stderr, r.stderr
    for rr in (1, 2):
        (d / ("kvm-A-loopback_r%d.json" % rr)).write_text(json.dumps({"before": {}, "after": {}}))
    r = _notify_gate(tmp_path, d, arms, kvm=1)
    assert "PASSED" in r.stdout, r.stderr


def _fake_kvm(tmp_path, dirs=("4242-12",), counters=None):
    kvm = tmp_path / "kvm"
    for dname in dirs:
        (kvm / dname).mkdir(parents=True)
        for k, v in (counters or {"exits": 100, "mmio_exit_kernel": 10, "mmio_exit_user": 3}).items():
            (kvm / dname / k).write_text("%d\n" % v)
    task = tmp_path / "proc" / "4242" / "task" / "4243"
    task.mkdir(parents=True)
    (task / "schedstat").write_text("1000 20 3\n")
    (task / "comm").write_text("CPU 0/KVM\n")
    return kvm


def _kvm_snap(tmp_path, kvm, snippet):
    return _run(tmp_path, 'KVM_QEMU_PID=4242; KVM_DEBUGFS="%s"; PROC_ROOT="%s"; CORE_AUX=0; '
                'sleep() { :; }; taskset() { shift 2; "$@"; }; %s'
                % (_posix(kvm), _posix(tmp_path / "proc"), snippet),
                sudo='[ "$1" = -n ] && shift; exec "$@"')


def test_kvm_snapshot_records_counters_and_qemu_threads(tmp_path):
    kvm = _fake_kvm(tmp_path)
    j = tmp_path / "kvm.json"
    r = _kvm_snap(tmp_path, kvm, 'm_kvm_snap "%s" before && echo 250 > "%s/4242-12/mmio_exit_kernel" && '
                  'm_kvm_snap "%s" after && echo DONE' % (_posix(j), _posix(kvm), _posix(j)))
    assert "DONE" in r.stdout, r.stderr
    doc = json.loads(j.read_text())
    assert doc["before"]["counters"]["mmio_exit_kernel"] == 10 and doc["after"]["counters"]["mmio_exit_kernel"] == 250
    assert doc["before"]["counters"]["halt_wait_ns"] is None, "an absent counter is null, not a guess"
    assert doc["after"]["threads"]["4243"] == {"comm": "CPU 0/KVM", "run_ns": 1000, "wait_ns": 20, "slices": 3}
    assert doc["after"]["t_ns"] >= doc["before"]["t_ns"]


@pytest.mark.parametrize("dirs,why", [((), "expected one"), (("4242-12", "4242-13"), "expected one")])
def test_kvm_snapshot_refuses_an_ambiguous_vm(tmp_path, dirs, why):
    kvm = _fake_kvm(tmp_path, dirs=dirs) if dirs else (tmp_path / "kvm")
    kvm.mkdir(exist_ok=True)
    if not dirs:
        task = tmp_path / "proc" / "4242" / "task"
        task.mkdir(parents=True)
    r = _kvm_snap(tmp_path, kvm, 'm_kvm_snap "%s" before; echo SHOULD NOT REACH' % _posix(tmp_path / "k.json"))
    assert r.returncode != 0 and why in r.stderr, r.stderr



# ------------------------------------------------ notified variant: review follow-ups (2026-09-22)

def _proof_dir(tmp_path, got, dk, du):
    d = tmp_path / "proof"
    d.mkdir()
    (d / "db-burst.json").write_text(json.dumps({"burst": {"got": got}}))
    (d / "db-burst-kvm.json").write_text(json.dumps({
        "before": {"counters": {"mmio_exit_kernel": 100, "mmio_exit_user": 50, "exits": 1000}},
        "after": {"counters": {"mmio_exit_kernel": None if dk is None else 100 + dk,
                               "mmio_exit_user": 50 + du, "exits": 2000}}}))
    return d


@pytest.mark.parametrize("got,dk,du,ok", [
    (10000, 10000, 0, True),
    (10000, 10200, 999, True),
    (9999, 10000, 0, False),          # a doorbell went missing
    (10000, 9999, 0, False),          # fewer in-kernel exits than doorbells
    (10000, 10000, 1000, False),      # a tenth took QEMU's userspace path
    (10000, None, 0, False),          # a counter that could not be read
])
def test_doorbell_proof_refuses_anything_but_the_in_kernel_path(tmp_path, got, dk, du, ok):
    """FOUND BY CODE REVIEW: the proof was an inline heredoc no test could reach."""
    d = _proof_dir(tmp_path, got, dk, du)
    r = _run(tmp_path, 'm_db_proof "%s" 10000 && echo PROVEN' % _posix(d))
    assert ("PROVEN" in r.stdout) == ok, r.stdout + r.stderr
    assert ('"ok": true' in r.stdout) == ok


def test_a_burst_the_monitor_refuses_fails_the_probe(native_servers, tmp_path):
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d, srv, path, shm, kick, mon = _notified_rig(native_servers)
    try:
        r = subprocess.run([_PY, PROBE, "--proto", "shmdb", "--kick", kick, "--shm", shm + "@4096", "--ivshm", path,
                            "--shm-lib", str(native_servers / "libshmchan.so"), "--db-burst", "100001",
                            "--timeout-s", "0.5", "--tag", "burst"], capture_output=True, text=True, timeout=120)
    finally:
        _stop(mon, srv)
    assert r.returncode == 6 and '"got": 0' in r.stdout, r.stdout + r.stderr


def test_one_host_monitor_serves_probe_after_probe(native_servers, tmp_path):
    """Successive probe calls share one host monitor."""
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d, srv, path, shm, kick, mon = _notified_rig(native_servers)
    summaries = []
    try:
        for i, proto in enumerate(("shmdb", "shmkick", "shmdb")):
            sub = tmp_path / ("p%d" % i)
            sub.mkdir()
            r, out = _notified_probe(native_servers, proto, shm, kick, path, sub)
            assert r.returncode == 0, r.stdout + r.stderr
            summaries.append(json.loads(out.read_text())["summary"])
    finally:
        (mout, _merr), _ = _stop(mon, srv)
    assert summaries[2]["ivshm_peer"] == 3 and summaries[2]["notify"] == _clean_notify(55)
    done = mout.decode()
    assert re.search(r"\bclients=3\b", done) and " ring_misses=0 " in done and " notify_fail=0 " in done, done


def _doorbell_far_end(path, shm, kick, drop_first):
    """A far end in Python: a peer of the real server that answers in the slot and
    rings the client's eventfd -- except, with drop_first, the first time, as
    QEMU does for a peer it has not registered yet."""
    import mmap
    import struct as _st
    import threading
    me, _ = _peer(path)
    _msg(me)                                      # its own eventfd
    me.setblocking(False)
    efds = {}
    fd = os.open(shm, os.O_RDWR)
    mm = mmap.mmap(fd, 1 << 20)
    base = 4096
    mm[base:base + 8] = _st.pack("<II", 0x314B4853, 1)
    ls = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    ls.bind(kick)
    ls.listen(1)
    state = {"n": 0}

    def drain_server():
        while True:
            try:
                data, fds, _f, _a = _socket.recv_fds(me, 8, 1)
            except BlockingIOError:
                return
            if len(data) < 8:
                return
            v = _st.unpack("<q", data)[0]
            if fds:
                efds[v] = fds[0]

    def serve():
        conn, _ = ls.accept()
        while True:
            b = conn.recv(64)
            if not b:
                return
            drain_server()
            seq = _st.unpack("<Q", mm[base + 64:base + 72])[0]
            peer = _st.unpack("<I", mm[base + 76:base + 80])[0]
            mm[base + 256:base + 320] = mm[base + 128:base + 192]
            mm[base + 192:base + 200] = _st.pack("<Q", seq)
            state["n"] += 1
            if drop_first and state["n"] == 1:
                continue
            os.eventfd_write(efds[peer], 1)
    threading.Thread(target=serve, daemon=True).start()
    return me, ls


def test_the_doorbell_handshake_retries_a_dropped_doorbell(native_servers, tmp_path):
    """The reason the handshake exists: QEMU drops a doorbell to a peer it has not
    registered yet. The first exchange's doorbell is dropped here; the arm must
    still run, after exactly two handshake attempts, with clean accounting."""
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    srv, path, shm = _start_ivshmem_server(d)
    kick = os.path.join(d, "kick.sock")
    try:
        _doorbell_far_end(path, shm, kick, drop_first=True)
        r, out = _notified_probe(native_servers, "shmdb", shm, kick, path, tmp_path)
    finally:
        _stop(srv)
    assert r.returncode == 0, r.stdout + r.stderr
    summ = json.loads(out.read_text())["summary"]
    assert summ["handshake_attempts"] == 2 and summ["notify"] == _clean_notify(55), summ


def test_an_early_notification_is_counted(native_servers, tmp_path):
    """A far end that notifies BEFORE its reply is visible: the wake-up is early,
    and the exchange completes only on the second notification."""
    import time as _t
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    shm = os.path.join(d, "slot.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    kick = os.path.join(d, "kick.sock")

    def early(conn):
        conn.sendall(b"K")
        _t.sleep(0.05)
    _fake_notified_server(shm, kick, lambda conn: conn.sendall(b"K"), before=early)
    r, out = _notified_probe(native_servers, "shmkick", shm, kick, "", tmp_path, "--n", "3", "--warmup", "0")
    assert r.returncode == 0, r.stdout + r.stderr
    nt = json.loads(out.read_text())["summary"]["notify"]
    assert nt["early_wakeups"] == 3 and nt["notifications"] == 6 and nt["exchanges"] == 3, nt


def test_an_early_notification_and_no_second_is_lost_not_a_long_sample(native_servers, tmp_path):
    """FOUND BY CODE REVIEW: this used to come back OK, as a sample as long as the
    timeout. A reply that sits in the slot with no notification of its own is lost."""
    import time as _t
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    shm = os.path.join(d, "slot.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    kick = os.path.join(d, "kick.sock")

    def early(conn):
        conn.sendall(b"K")
        _t.sleep(0.05)
    _fake_notified_server(shm, kick, lambda conn: None, before=early)
    r, out = _notified_probe(native_servers, "shmkick", shm, kick, "", tmp_path,
                             "--n", "3", "--warmup", "0", "--timeout-s", "0.5")
    assert r.returncode == 5 and "notification lost" in r.stdout, r.stdout + r.stderr
    assert not out.exists()


def test_no_reply_at_all_is_a_stall(native_servers, tmp_path):
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    shm = os.path.join(d, "slot.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * (1 << 20))
    kick = os.path.join(d, "kick.sock")
    _fake_notified_server(shm, kick, lambda conn: None, answer=False)
    st = tmp_path / "stall.json"
    r, out = _notified_probe(native_servers, "shmkick", shm, kick, "", tmp_path,
                             "--timeout-s", "0.3", "--stall-out", str(st))
    assert r.returncode == 3, r.stdout + r.stderr
    rec = json.loads(st.read_text())["stall"]
    assert rec["kind"] == "timeout" and rec["proto"] == "shmkick" and not out.exists()


def test_a_doorbell_arm_whose_kick_stream_closes_is_broken_not_a_stall(native_servers, tmp_path):
    """FOUND BY CODE REVIEW: a shmdb wait watched only its eventfd, so a far end
    that hung up the kick stream was filed as a 10 s stall."""
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d = _short_dir()
    srv, path, shm = _start_ivshmem_server(d)
    kick = os.path.join(d, "kick.sock")
    import struct as _st
    with open(shm, "r+b") as f:
        f.seek(4096)
        f.write(_st.pack("<II", 0x314B4853, 1))
    try:
        _fake_notified_server(shm, kick, lambda conn: None, close_on_accept=True)
        st = tmp_path / "stall.json"
        r, out = _notified_probe(native_servers, "shmdb", shm, kick, path, tmp_path,
                                 "--timeout-s", "3", "--stall-out", str(st))
    finally:
        _stop(srv)
    assert r.returncode == 5, r.stdout + r.stderr
    assert not st.exists() and not out.exists()


def test_a_kick_with_no_request_is_stale_and_answered_by_nothing(native_servers, tmp_path):
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    d, srv, path, shm, kick, mon = _notified_rig(native_servers)
    try:
        c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        c.connect(kick)
        c.sendall(b"K")                     # the slot untouched: nothing to answer
        c.sendall(b"E")
        c.settimeout(2.0)
        assert c.recv(16) == b"E", "a stale kick must not be answered"
        c.close()
        r, out = _notified_probe(native_servers, "shmkick", shm, kick, path, tmp_path)
    finally:
        (mout, _merr), _ = _stop(mon, srv)
    assert r.returncode == 0 and json.loads(out.read_text())["summary"]["notify"] == _clean_notify(55)
    done = mout.decode()
    # At least one: the probe's own kicks can add stale counts (see the notified
    # test above), so the exact number is timing, not behaviour.
    m = re.search(r"\bstale=(\d+) ", done)
    assert m and int(m.group(1)) >= 1 and re.search(r"\bclients=2\b", done), done


def test_a_peer_missing_from_the_table_is_found_and_counted(native_servers, tmp_path):
    """The table-miss fallback: a client that joins the ivshmem server only AFTER
    the monitor accepted its kick connection. The doorbell must still arrive, and
    the miss must be counted, because it put system calls on that reply's path."""
    import select as _sel
    import struct as _st
    if not LINUX_IPC:
        pytest.skip("needs Linux")
    lp = _probe_mod()
    d, srv, path, shm, kick, mon = _notified_rig(native_servers)
    try:
        c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        c.connect(kick)
        c.sendall(b"E")
        c.settimeout(2.0)
        assert c.recv(16) == b"E"          # the monitor is past accept() and its drain
        me, pid = _peer(path)
        own, efd = _msg(me)
        while own != pid:                   # the monitor (peer 1) is announced first
            if efd is not None:
                os.close(efd)
            own, efd = _msg(me)
        with open(shm, "r+b") as f:
            f.seek(4096 + 64)
            seq = _st.unpack("<Q", f.read(8))[0]
            f.seek(4096 + 128)
            f.write(lp.build_frame(1))
            f.seek(4096 + 72)
            f.write(_st.pack("<II", 1, pid))            # reply_via = doorbell, client_peer = pid
            f.seek(4096 + 64)
            f.write(_st.pack("<Q", seq + 1))
        c.sendall(b"K")
        assert _sel.select([efd], [], [], 2.0)[0], "the doorbell never arrived"
        assert _st.unpack("<Q", os.read(efd, 8))[0] == 1
        c.close()
        me.close()
    finally:
        (mout, _merr), _ = _stop(mon, srv)
    done = mout.decode()
    assert " ring_misses=1 " in done and " rings=1 " in done, done


@needs_linux_ipc
def test_ivshmem_server_announces_a_newcomer_before_its_own_eventfd_in_process():
    """FOUND BY CODE REVIEW: the socket-level order test passed with the order
    reversed. In-process, every message is logged in the order it is sent."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ivsrv", IVSHMEM_SERVER_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    log = []
    real = mod.send_msg

    def spy(sock, value, fd=None):
        log.append((sock.fileno(), value, fd is not None))
        return real(sock, value, fd)
    mod.send_msg = spy
    d = _short_dir()
    shm = os.path.join(d, "x.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * 4096)
    sfd = os.open(shm, os.O_RDWR)
    srv = mod.Server(os.path.join(d, "s.sock"), sfd, 1, lambda m: None)
    clients = []
    try:
        for _ in range(2):
            c = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            c.connect(os.path.join(d, "s.sock"))
            clients.append(c)
            srv.accept()
        by_id = {p.id: fileno for fileno, p in srv.peers.items()}
        told_old = log.index((by_id[1], 2, True))
        own_new = log.index((by_id[2], 2, True))
        assert told_old < own_new, "peer 1 must learn about peer 2 before peer 2 gets its own eventfd"
    finally:
        for c in clients:
            c.close()
        srv.close()


@needs_linux_ipc
def test_ivshmem_server_announces_the_departure_of_a_newcomer_that_failed_setup():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ivsrv2", IVSHMEM_SERVER_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    d = _short_dir()
    shm = os.path.join(d, "x.shm")
    with open(shm, "wb") as f:
        f.write(b"\0" * 4096)
    srv = mod.Server(os.path.join(d, "s.sock"), os.open(shm, os.O_RDWR), 1, lambda m: None)
    c1 = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    c1.connect(os.path.join(d, "s.sock"))
    srv.accept()
    for _ in range(4):                         # version, id, shm, own eventfd
        _msg(c1)
    real = mod.send_msg

    def failing(sock, value, fd=None):
        if value == 2 and fd is not None and sock.fileno() not in srv.peers:
            raise OSError("newcomer vanished")   # its own eventfd never goes out
        return real(sock, value, fd)
    mod.send_msg = failing
    c2 = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    c2.connect(os.path.join(d, "s.sock"))
    srv.accept()
    try:
        told, fd = _msg(c1)
        assert (told, fd is not None) == (2, True)
        gone, gfd = _msg(c1)
        assert (gone, gfd) == (2, None), "peer 1 must hear that the failed newcomer is gone"
    finally:
        c1.close()
        c2.close()
        srv.close()


def test_kvm_snapshot_pauses_once_before_and_never_after(tmp_path):
    kvm = _fake_kvm(tmp_path)
    j = tmp_path / "kvm.json"
    r = _run(tmp_path, 'KVM_QEMU_PID=4242; KVM_DEBUGFS="%s"; PROC_ROOT="%s"; CORE_AUX=0; '
             'sleep() { echo "SLEPT $*" >&2; }; taskset() { shift 2; "$@"; }; '
             'm_kvm_snap "%s" before && m_kvm_snap "%s" after && echo DONE'
             % (_posix(kvm), _posix(tmp_path / "proc"), _posix(j), _posix(j)),
             sudo='[ "$1" = -n ] && shift; exec "$@"')
    assert "DONE" in r.stdout, r.stderr
    assert r.stderr.count("SLEPT 0.1") == 1, r.stderr


def test_m_probe_brackets_the_probe_with_kvm_snapshots(tmp_path):
    kvm = _fake_kvm(tmp_path)
    fake = tmp_path / "probe.py"
    fake.write_bytes(("import sys, json\na = sys.argv\n"
                      "open(%r, 'w').write('250\\n')\n"
                      "open(a[a.index('--out') + 1], 'w').write(json.dumps({'argv': a[1:]}))\n"
                      % str(kvm / "4242-12" / "mmio_exit_kernel")).encode())
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, 'N=10; WARMUP=1; INTERVAL_MS=0; CORE_PROBE=0; SAMPLE_WINDOW=0; PROBE="%s"; KVM_STATS=1; '
             'KVM_QEMU_PID=4242; KVM_DEBUGFS="%s"; PROC_ROOT="%s"; CORE_AUX=0; '
             'sleep() { :; }; taskset() { shift 2; "$@"; }; m_probe "%s" x_r1 127.0.0.1 1 && echo DONE'
             % (_posix(fake), _posix(kvm), _posix(tmp_path / "proc"), _posix(out)),
             sudo='[ "$1" = -n ] && shift; exec "$@"')
    assert "DONE" in r.stdout, r.stderr
    doc = json.loads((out / "kvm-x_r1.json").read_text())
    assert doc["before"]["counters"]["mmio_exit_kernel"] == 10
    assert doc["after"]["counters"]["mmio_exit_kernel"] == 250


# --------------------------------------------------------------------------
# redact-aws.sh under every awk on this host


REDACT = os.path.join(HERE, "..", "orin-native", "gpu-concurrency", "redact-aws.sh")


@pytest.mark.parametrize("impl", ["mawk", "gawk", "original-awk"])
def test_the_redactor_selftest_passes_under_each_awk(impl):
    """FOUND 2026-09-22 in a rehearsal on the Orin: the MAC pattern used a {5}
    interval, which Ubuntu 22.04's mawk does not support, so every foreign MAC
    went through unmasked. The selftest asserts both directions; run it under
    each implementation present rather than only the one `awk` resolves to."""
    if BASH is None:
        pytest.skip("needs bash")
    exe = shutil.which(impl)
    if exe is None:
        pytest.skip("%s not installed" % impl)
    env = dict(os.environ, AWK=exe)
    r = subprocess.run([BASH, REDACT, "selftest"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0 and "PASS" in r.stdout, r.stdout + r.stderr


def test_m_pids_of_silences_a_vanished_process_before_it_opens_it():
    """A process can vanish before its cmdline is opened. The read's `2>/dev/null` stood after its `<`, and
    bash applies redirections left to right, so the failed open was reported on
    the caller's stderr first. A process vanishing mid-scan cannot be staged
    deterministically, so this pins the order in the source, and checks that
    bash really behaves that way."""
    src = open(LIB, encoding="utf-8").read()
    body = src[src.index("m_pids_of() {"):]
    body = body[:body.index("\n}\n")]
    reads = [l.strip() for l in body.splitlines() if "cmdline" in l and "read" in l]
    assert reads == ["IFS= read -r -d '' a0 2>/dev/null < \"$d/cmdline\" || true"], reads
    r = subprocess.run([BASH, "-c", "read -r x 2>/dev/null < /nonexistent/cmdline; "
                        "read -r x < /nonexistent/cmdline 2>/dev/null; true"],
                       capture_output=True, text=True, timeout=30)
    assert r.stderr.count("No such file") == 1, r.stderr


# ============================================================ the host system (2026-10-04)
#
# What a record has to say about the host before it can be told from a record of another
# kernel or board: the L4T and OS releases, CONFIG_HZ and where it was read, the Python
# versions, nvpmodel, the Wi-Fi and the bridge's netfilter state -- one nested "system" object
# in the stamp, written by the library, beside every key that was there before. And two things
# the harnesses take from the same readers: a refusal when CONFIG_HZ is not the one a rule is
# fixed at, and the wireless interface's name from the running system.
#
# Every input is faked: /etc, /sys and /proc by ETC_ROOT, SYS_ROOT and PROC_ROOT, the kernel
# config by KCONFIG_GZ and KCONFIG_BOOT, the tools by stubs first on PATH. The fixtures of this
# section are synthetic: written in the layout an L4T R39 host has, and the release's name is
# all they take from one. Every value in them is made up (the revision, the OS release, the
# Python versions, clock rates, temperatures, rails, interface and driver names), none is a
# captured line, and 250 is the HZ the rules are fixed at, not a reading.

STAMP_KEYS = {"utc", "script", "script_sha256", "lib_sha256", "probe_sha256", "python3", "python3_under_sudo",
              "machine", "kernel", "ncpu", "sysfs_cpu", "governor_state", "governor_before", "cur_freq_khz_before",
              "cpuidle", "cstate_policy", "cstate_exposed", "cstate_disabled", "qemu_exe", "qemu_version",
              "qemu_threads", "qemu_affinity", "qemu_pid", "qemu_started", "guest_ifs", "guest_ifs_sha256",
              "guest_disk", "guest_disk_sha256", "udp_arms", "sample_window", "fifo_arms", "stall_policy",
              "probe_timeout_s", "recover_max_s", "n", "k", "warmup", "interval_ms"}
SYSTEM_KEYS = {"l4t_release", "os_release", "config_hz", "config_hz_source", "python3_version",
               "python3_version_under_sudo", "nvpmodel", "wifi", "br_netfilter", "bridge_nf_call_iptables",
               "sys_root", "etc_root", "proc_root"}
WIFI_KEYS = {"interface", "state", "driver", "module"}
L4T_LINE = "# R39 (release), REVISION: 0.0, GCID: 12345678, BOARD: generic, EABI: aarch64, DATE: Thu Jan  1 00:00:00 UTC 2026"
OS_PRETTY = "Example OS 98.04.7 LTS"
SUDO_TAKES_N = '[ "$1" = -n ] && shift; exec "$@"'      # a sudo that takes -n, as the sampler's tests use
STAMP = ('N=1000; K=12; WARMUP=200; INTERVAL_MS=2; SAMPLE_WINDOW=0; FIFO_ARMS=""; OUT="%s"; '
         'm_write_stamp "$OUT/stamp.json" %s; cat "$OUT/stamp.json"')


def _put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


def _kconfig(tmp_path, hz, gz=True, name=None):
    """A made-up kernel config that says CONFIG_HZ=hz, gzipped as /proc/config.gz is or plain as
    /boot/config-<release> is. hz=None: a config with no CONFIG_HZ line."""
    import gzip
    text = "# a made-up kernel config\nCONFIG_HZ_PERIODIC=n\n%sCONFIG_PREEMPT=y\n" % (
        "" if hz is None else "CONFIG_HZ_%s=y\nCONFIG_HZ=%s\n" % (hz, hz))
    p = tmp_path / (name or ("config.gz" if gz else "config-plain"))
    _put(p, gzip.compress(text.encode()) if gz else text)
    return p


def _host(tmp_path, l4t=L4T_LINE + "\n", os_release='NAME="Example"\nPRETTY_NAME="%s"\nID=example\n' % OS_PRETTY,
          hz=250, nets=(("eth0", False, "up"), ("wlan0", True, "up")), br=True):
    """A fake host under tmp_path, and the shell assignments that point the library at it.
    nets: (name, wireless?, operstate) for each entry of /sys/class/net."""
    root = tmp_path / "host"
    etc, sysr, proc = root / "etc", root / "sys", root / "proc"
    for d in (etc, sysr / "class" / "net", sysr / "module", proc):
        d.mkdir(parents=True, exist_ok=True)
    if l4t is not None:
        _put(etc / "nv_tegra_release", l4t)
    if os_release is not None:
        _put(etc / "os-release", os_release)
    for name, wireless, state in nets:
        d = sysr / "class" / "net" / name
        d.mkdir()
        if wireless:
            (d / "phy80211").mkdir()
        if state is not None:
            _put(d / "operstate", state + "\n")
    if br:
        (sysr / "module" / "br_netfilter").mkdir()
        _put(proc / "sys" / "net" / "bridge" / "bridge-nf-call-iptables", "1\n")
    cfg = _kconfig(tmp_path, hz) if hz != "none" else tmp_path / "no-config.gz"
    return ('ETC_ROOT="%s"; SYS_ROOT="%s"; PROC_ROOT="%s"; KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; '
            % (_posix(etc), _posix(sysr), _posix(proc), _posix(cfg), _posix(tmp_path / "no-boot-config")))


def _tool(tmp_path, name, body):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    _put(b / name, "#!/usr/bin/env bash\n" + body + "\n")
    (b / name).chmod(0o755)


def _stamp_of(tmp_path, host, extras='\'"experiment": "t"\'', sudo=SUDO_TAKES_N):
    r = _run(tmp_path, host + STAMP % (_posix(tmp_path), extras), sudo=sudo)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout[r.stdout.index("{"):]), r


# ------------------------------------------------------------ CONFIG_HZ, and the guard

def test_config_hz_is_read_from_the_gzipped_config_and_250_passes(tmp_path):
    cfg = _kconfig(tmp_path, 250)
    r = _run(tmp_path, 'KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_require_hz 250; echo "HZ=$HOST_HZ SRC=$HOST_HZ_SRC"'
             % (_posix(cfg), _posix(tmp_path / "none")))
    assert r.returncode == 0, r.stderr
    assert "HZ=250 SRC=%s" % _posix(cfg) in r.stdout, r.stdout


def test_config_hz_falls_back_to_the_boot_config_as_run_metal_did(tmp_path):
    """/proc/config.gz first, else /boot/config-<release>: the order run-metal.sh has always read."""
    plain = _kconfig(tmp_path, 250, gz=False)
    r = _run(tmp_path, 'KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_config_hz; echo "HZ=$HOST_HZ SRC=$HOST_HZ_SRC"'
             % (_posix(tmp_path / "no.gz"), _posix(plain)))
    assert r.returncode == 0 and "HZ=250 SRC=%s" % _posix(plain) in r.stdout, r.stdout + r.stderr
    both = _kconfig(tmp_path, 1000)
    r = _run(tmp_path, 'KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_config_hz; echo "HZ=$HOST_HZ SRC=$HOST_HZ_SRC"'
             % (_posix(both), _posix(plain)))
    assert "HZ=1000 SRC=%s" % _posix(both) in r.stdout, "the gzipped config wins when both exist: " + r.stdout


@pytest.mark.parametrize("hz", [1000, 100, 300, 25, 2500])
def test_another_hz_refuses_and_names_both_values(tmp_path, hz):
    """Not a scaled bin: the rules are pre-registered in microseconds on HZ 250's grid. 25 and
    2500 are here because a prefix or substring match of "250" would pass them."""
    cfg = _kconfig(tmp_path, hz)
    r = _run(tmp_path, 'KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_require_hz 250; echo SHOULD NOT REACH'
             % (_posix(cfg), _posix(tmp_path / "none")))
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout, r.stdout
    assert "CONFIG_HZ is %d" % hz in r.stderr and "HZ=250" in r.stderr and _posix(cfg) in r.stderr, r.stderr
    assert "not scaled" in r.stderr, r.stderr


def test_no_readable_config_refuses(tmp_path):
    r = _run(tmp_path, 'KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_require_hz 250; echo SHOULD NOT REACH'
             % (_posix(tmp_path / "no.gz"), _posix(tmp_path / "no-boot")))
    assert r.returncode != 0 and "SHOULD NOT REACH" not in r.stdout
    assert "cannot read CONFIG_HZ" in r.stderr and "HZ=250" in r.stderr, r.stderr
    assert _posix(tmp_path / "no.gz") in r.stderr and _posix(tmp_path / "no-boot") in r.stderr, "it says where it looked"


def test_a_config_without_the_line_refuses_and_reads_as_unread(tmp_path):
    cfg = _kconfig(tmp_path, None)
    r = _run(tmp_path, 'KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_config_hz; echo "HZ=[$HOST_HZ] SRC=$HOST_HZ_SRC"; '
             'm_require_hz 250; echo SHOULD NOT REACH' % (_posix(cfg), _posix(tmp_path / "none")))
    assert "HZ=[] SRC=unread" in r.stdout and "SHOULD NOT REACH" not in r.stdout, r.stdout
    assert r.returncode != 0 and "cannot read CONFIG_HZ" in r.stderr


def test_m_config_hz_never_dies_and_can_run_under_errexit_and_pipefail(tmp_path):
    """The stamp calls it on every host, a1.metal and CI included; only m_require_hz refuses."""
    r = subprocess.run([BASH, "-c", 'set -euo pipefail; . "%s"; KCONFIG_GZ="%s"; KCONFIG_BOOT="%s"; m_config_hz; '
                        'echo "HZ=[$HOST_HZ] SRC=$HOST_HZ_SRC"; KCONFIG_GZ="%s"; m_config_hz; echo "HZ=[$HOST_HZ]"'
                        % (_posix(LIB), _posix(tmp_path / "no.gz"), _posix(tmp_path / "no-boot"),
                           _posix(_kconfig(tmp_path, 250)))], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "HZ=[] SRC=unread" in r.stdout and "HZ=[250]" in r.stdout, r.stdout


def test_an_overridden_config_path_is_announced_and_reaches_the_stamp(tmp_path):
    """As SYSFS_CPU: a path a test can redirect must leave a trace in a real run."""
    host = _host(tmp_path, hz=1000)
    j, r = _stamp_of(tmp_path, host)
    assert "WARNING: KCONFIG_GZ overridden to %s" % _posix(tmp_path / "config.gz") in r.stdout, r.stdout
    assert "WARNING: KCONFIG_BOOT overridden to %s" % _posix(tmp_path / "no-boot-config") in r.stdout, r.stdout
    assert j["system"]["config_hz"] == 1000 and j["system"]["config_hz_source"] == _posix(tmp_path / "config.gz")
    r = _run(tmp_path, 'm_config_hz; echo done')
    assert "WARNING: KCONFIG" not in r.stdout, "the defaults are not announced: " + r.stdout


# ------------------------------------------------------------ the stamp's system object

def test_stamp_has_the_system_object_and_every_key_it_had_before(tmp_path):
    j, _r = _stamp_of(tmp_path, _host(tmp_path))
    assert STAMP_KEYS | {"system", "experiment"} <= set(j), sorted((STAMP_KEYS | {"system", "experiment"}) - set(j))
    assert set(j["system"]) == SYSTEM_KEYS, sorted(set(j["system"]) ^ SYSTEM_KEYS)
    assert set(j["system"]["wifi"]) == WIFI_KEYS
    for k in sorted(SYSTEM_KEYS - {"config_hz", "wifi"}):
        assert isinstance(j["system"][k], str) and j["system"][k], k


def test_a_running_qemus_command_line_is_still_in_the_stamp(tmp_path):
    """STAMP_KEYS holds the keys every stamp has. Two more are written on a condition:
    sampler_paths, pinned above with SAMPLE_WINDOW=1, and qemu_cmdline, which needs a live
    QPID. A stand-in process is the "QEMU" here; the new object must not have displaced it."""
    snippet = (_host(tmp_path) + 'sleep 60 >/dev/null 2>&1 & QPID=$!; trap \'kill "$QPID" 2>/dev/null\' EXIT; '
               '[ -r "/proc/$QPID/cmdline" ] || { echo NOPROC; exit 0; }; '
               + STAMP % (_posix(tmp_path), '\'"experiment": "t"\''))
    r = _run(tmp_path, snippet, sudo=SUDO_TAKES_N)
    if "NOPROC" in r.stdout:
        pytest.skip("this host has no /proc/<pid>/cmdline")
    assert r.returncode == 0, r.stdout + r.stderr
    j = json.loads(r.stdout[r.stdout.index("{"):])
    want = STAMP_KEYS | {"system", "qemu_cmdline"}
    assert want <= set(j), "missing from the stamp: %s" % sorted(want - set(j))
    argv = j["qemu_cmdline"].split()
    assert argv[0].endswith("sleep") and argv[1:] == ["60"], j["qemu_cmdline"]
    assert j["qemu_pid"].isdigit()


def test_system_values_are_the_fake_hosts(tmp_path):
    _tool(tmp_path, "nvpmodel", 'echo "NV Power Mode: EXAMPLE"; echo 1')
    j, r = _stamp_of(tmp_path, _host(tmp_path))
    s = j["system"]
    assert s["l4t_release"] == L4T_LINE
    assert s["os_release"] == OS_PRETTY
    assert s["config_hz"] == 250 and isinstance(s["config_hz"], int)
    assert s["config_hz_source"] == _posix(tmp_path / "config.gz")
    assert s["nvpmodel"] == "NV Power Mode: EXAMPLE 1"
    assert s["wifi"]["interface"] == "wlan0" and s["wifi"]["state"] == "up"
    assert s["br_netfilter"] == "loaded" and s["bridge_nf_call_iptables"] == "1"
    assert s["sys_root"] == _posix(tmp_path / "host" / "sys") and s["etc_root"] == _posix(tmp_path / "host" / "etc")
    assert s["proc_root"] == _posix(tmp_path / "host" / "proc")
    for root in ("SYS_ROOT", "ETC_ROOT", "PROC_ROOT"):
        assert "WARNING: %s overridden" % root in r.stdout, "an overridden root is announced: " + r.stdout


def test_system_python_versions_are_what_each_python3_says(tmp_path):
    import sys
    # The library needs a working python3 for its JSON checks, so the fake answers --version
    # itself and hands everything else to the real one. It sits in a directory of its own, put
    # first on PATH inside the run: the stub directory's python3 is rewritten by every _run.
    # Under sudo another python3 answers, as cpu6_prio's probe can meet.
    b2 = tmp_path / "bin2"
    _put(b2 / "python3", '#!/usr/bin/env bash\n[ "${1:-}" = --version ] && { echo "Python 9.8.7"; exit 0; }\n'
         'exec "%s" "$@"\n' % _posix(sys.executable))
    (b2 / "python3").chmod(0o755)
    sudo = '[ "$1" = -n ] && shift\n[ "$*" = "python3 --version" ] && { echo "Python 9.8.6"; exit 0; }\nexec "$@"'
    j, _r = _stamp_of(tmp_path, 'PATH="$(cd "%s" && pwd):$PATH"; ' % _posix(b2) + _host(tmp_path), sudo=sudo)
    s = j["system"]
    assert s["python3_version"] == "9.8.7" and s["python3_version_under_sudo"] == "9.8.6", s


def test_a_denied_sudo_reads_as_unavailable_not_as_an_error(tmp_path):
    j, _r = _stamp_of(tmp_path, _host(tmp_path), sudo='echo "sudo: a password is required" >&2; exit 1')
    s = j["system"]
    assert s["python3_version_under_sudo"] == "unavailable" and s["nvpmodel"] == "unavailable", s
    assert re.match(r"^\d+\.\d+", s["python3_version"]), s["python3_version"]
    assert j["python3_under_sudo"] == "unavailable", "the key that was there before reads as it did"


def test_a_host_with_nothing_to_read_says_absent_unread_and_unavailable(tmp_path):
    """The CI case, and a1.metal for the L4T file: no value is invented, and none is fatal."""
    host = _host(tmp_path, l4t=None, os_release=None, hz="none", nets=(("eth0", False, "up"),), br=False)
    j, r = _stamp_of(tmp_path, host, sudo="exit 1")
    s = j["system"]
    assert s["l4t_release"] == "absent" and s["os_release"] == "unread"
    assert s["config_hz"] is None and s["config_hz_source"] == "unread"
    assert s["nvpmodel"] == "unavailable" and s["python3_version_under_sudo"] == "unavailable"
    assert s["wifi"] == {"interface": "none", "state": "none", "driver": "none", "module": "none"}
    assert s["br_netfilter"] == "absent" and s["bridge_nf_call_iptables"] == "absent"
    assert "stamp written and parsed" in r.stdout


@pytest.mark.parametrize("mode", ["-u", "-uo pipefail", "-euo pipefail"])
@pytest.mark.parametrize("bare", [True, False])
def test_the_system_object_reads_the_same_under_errexit_and_pipefail(tmp_path, mode, bare):
    """run-llm-interference.sh runs the library with pipefail and the launcher sources it with
    errexit as well. A read that fails must be a recorded word in every regime, never the end
    of the run and never a different word."""
    if bare:
        host = _host(tmp_path, l4t=None, os_release=None, hz="none", nets=(), br=False)
        sudo = "exit 1"
    else:
        host = _host(tmp_path)
        sudo = '[ "$1" = -n ] && shift; [ "$1" = nvpmodel ] && { echo "NV Power Mode: EXAMPLE"; echo 1; exit 3; }; exec "$@"'
    b = _stub_sudo(tmp_path, sudo)
    env = dict(os.environ, SYSFS_CPU=_posix(_sysfs(tmp_path, [])), PATH=_posix(b) + os.pathsep + os.environ.get("PATH", ""))
    script = 'set %s\n. "%s"\n%s m_config_hz >/dev/null; _system_json; echo; echo REACHED' % (mode, _posix(LIB), host)
    r = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and r.stdout.rstrip().endswith("REACHED"), r.stdout + r.stderr
    s = json.loads(r.stdout[r.stdout.index("{"):r.stdout.rindex("}") + 1])
    assert set(s) == SYSTEM_KEYS
    if bare:
        assert (s["l4t_release"], s["os_release"], s["config_hz"], s["config_hz_source"]) == ("absent", "unread", None, "unread")
        assert (s["nvpmodel"], s["python3_version_under_sudo"]) == ("unavailable", "unavailable")
        assert s["wifi"]["interface"] == "none" and s["bridge_nf_call_iptables"] == "absent"
    else:
        assert s["config_hz"] == 250 and s["wifi"]["interface"] == "wlan0" and s["l4t_release"] == L4T_LINE
        assert s["nvpmodel"] == "unavailable", "a query that exits non-zero is not a reading, whatever it printed"


@pytest.mark.parametrize("line", [
    b'# R39 (release), REVISION: 0.0, "quoted" and \'single\'',
    b"# R39 (release), a back\\slash and a trailing one \\",
    b"# R39 (release), caf\xc3\xa9 \xff\xfe non-ASCII and a \x1b[31mcolour\x1b[0m and a tab\there",
    b'# R39 "\\" \\" \\\\"',
    b"",
])
def test_a_release_line_with_awkward_bytes_still_gives_valid_json(tmp_path, line):
    host = _host(tmp_path, l4t=line + b"\nsecond line\n", os_release=b'PRETTY_NAME="An \\"OS\\" caf\xc3\xa9 \\\\"\n')
    j, _r = _stamp_of(tmp_path, host)
    got = j["system"]["l4t_release"]
    want = "".join(chr(c) for c in line if 0x20 <= c < 0x7f)
    assert got == (want or "absent"), (got, want)
    assert "second line" not in got, "line 1 only"
    assert all(0x20 <= ord(c) < 0x7f for c in j["system"]["os_release"]), j["system"]["os_release"]


def test_the_flat_nvpmodel_extra_stays_beside_the_system_object(tmp_path):
    """55 harnesses pass "nvpmodel" as an extra; it is not moved. The three that pass none get
    it through the system object, and a nested key cannot collide with an extra."""
    _tool(tmp_path, "nvpmodel", 'echo "NV Power Mode: EXAMPLE"; echo 1')
    extras = '\'"experiment": "t"\' \'"nvpmodel": "from the harness"\' \'"wifi_state": "up"\' \'"wifi": {"driver": "x"}\''
    j, _r = _stamp_of(tmp_path, _host(tmp_path), extras=extras)
    assert j["nvpmodel"] == "from the harness" and j["system"]["nvpmodel"] == "NV Power Mode: EXAMPLE 1"
    assert j["wifi"] == {"driver": "x"} and j["system"]["wifi"]["interface"] == "wlan0"
    raw = (tmp_path / "stamp.json").read_text()
    assert raw.index('"system"') < raw.index('"experiment"'), "written before the extras"


def test_stamp_after_keeps_the_system_object(tmp_path):
    snippet = (_host(tmp_path) + 'N=1; K=1; WARMUP=0; INTERVAL_MS=0; OUT="%s"; m_write_stamp "$OUT/stamp.json" '
               '\'"experiment": "t"\'; m_stamp_after "$OUT/stamp.json"; cat "$OUT/stamp.json"' % _posix(tmp_path))
    r = _run(tmp_path, snippet, sudo=SUDO_TAKES_N)
    assert r.returncode == 0, r.stderr
    j = json.loads(r.stdout[r.stdout.index("{"):])
    assert set(j["system"]) == SYSTEM_KEYS and "governor_after" in j


def test_json_safe_keeps_printable_ascii_and_escapes_quote_and_backslash(tmp_path):
    r = _run(tmp_path, r'''printf '[%s]\n' "$(_json_safe 'a"b\c')" "$(_json_safe $'x\ty\nz\x01')" "$(_json_safe "")"''')
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines()[-3:] == [r'[a\"b\\c]', "[xyz]", "[]"], r.stdout


# ------------------------------------------------------------ the wireless interface

@pytest.mark.parametrize("nets,state,name", [
    ((), "none", None),
    ((("eth0", False, "up"), ("lo", False, "unknown")), "none", None),
    ((("eth0", False, "up"), ("wlan0", True, "up")), "up", "wlan0"),
    ((("wlan0", True, "down"),), "down", "wlan0"),
    ((("wlx00example", True, "dormant"), ("br0", False, "up")), "dormant", "wlx00example"),
    ((("wlan0", True, None),), "unread", "wlan0"),
    ((("wlan0", True, "up"), ("wlan1", True, "down"), ("eth0", False, "up")), "wlan0=up;wlan1=down", None),
])
def test_wifi_state_and_name_come_from_the_interfaces_that_have_a_phy(tmp_path, nets, state, name):
    """none for no wireless interface, the operstate word for one, name=state;... for more. An
    interface without a phy80211 directory is not wireless, whatever it is called."""
    host = _host(tmp_path, nets=nets)
    r = _run(tmp_path, host + 'echo "STATE=[$(m_wifi_state)]"; if n="$(m_wifi_if)"; then echo "IF=[$n] rc=0"; '
             'else echo "IF=[$n] rc=$?"; fi')
    assert r.returncode == 0, r.stderr
    assert "STATE=[%s]" % state in r.stdout, r.stdout
    assert ("IF=[%s] rc=0" % name if name else "IF=[] rc=1") in r.stdout, r.stdout


def test_a_wireless_looking_name_without_a_phy_is_not_counted(tmp_path):
    host = _host(tmp_path, nets=(("wlan0", False, "up"), ("wlP9p9s9", False, "up"), ("eth0", False, "up")))
    r = _run(tmp_path, host + 'echo "STATE=[$(m_wifi_state)]"; m_wifi_if || echo "NO-IF"')
    assert "STATE=[none]" in r.stdout and "NO-IF" in r.stdout, r.stdout


def test_no_wireless_interface_is_none_and_never_an_old_name(tmp_path):
    """The helper has no fallback: with nothing wireless it says so. The 17 stamp lines it
    replaced read one board's interface name and printed none for any other host by accident
    of the name, which is how a renamed interface would have read as no Wi-Fi."""
    host = _host(tmp_path, nets=())
    r = _run(tmp_path, host + 'echo "STATE=[$(m_wifi_state)] IF=[$(m_wifi_if)]"')
    assert "STATE=[none] IF=[]" in r.stdout, r.stdout
    j, _r = _stamp_of(tmp_path, host)
    assert j["system"]["wifi"] == {"interface": "none", "state": "none", "driver": "none", "module": "none"}


def test_several_wireless_interfaces_are_named_in_the_stamp_not_guessed(tmp_path):
    host = _host(tmp_path, nets=(("wlan0", True, "up"), ("wlan1", True, "down")))
    j, _r = _stamp_of(tmp_path, host)
    assert j["system"]["wifi"] == {"interface": "several", "state": "wlan0=up;wlan1=down",
                                   "driver": "several", "module": "several"}


def test_the_wifi_driver_and_module_are_where_the_device_links_point(tmp_path):
    """The driver's name (the interrupt's, on the board) and the module's can differ, so both
    are read: device/driver and device/driver/module, each a symlink in sysfs."""
    host = _host(tmp_path, nets=(("wlan0", True, "up"),))
    sysr = tmp_path / "host" / "sys"
    drv = sysr / "bus" / "pci" / "drivers" / "examplewifi"
    mod = sysr / "module" / "examplemod"
    for d in (drv, mod, sysr / "class" / "net" / "wlan0" / "device"):
        d.mkdir(parents=True)
    try:
        os.symlink(str(drv), str(sysr / "class" / "net" / "wlan0" / "device" / "driver"), target_is_directory=True)
        os.symlink(str(mod), str(drv / "module"), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot make symlinks")
    j, _r = _stamp_of(tmp_path, host)
    assert j["system"]["wifi"] == {"interface": "wlan0", "state": "up", "driver": "examplewifi", "module": "examplemod"}


def test_a_wireless_interface_without_a_driver_link_reads_as_unread(tmp_path):
    j, _r = _stamp_of(tmp_path, _host(tmp_path, nets=(("wlan0", True, "up"),)))
    assert j["system"]["wifi"] == {"interface": "wlan0", "state": "up", "driver": "unread", "module": "unread"}


# ------------------------------------------------------------ tegrastats in the R39 layout
#
# SYNTHETIC lines, written from the layout L4T R39's tegrastats prints, with made-up values:
# no SWAP field, NVDEC0 and NVJPG0 where R36 had NVDEC and NVJPG, two values per temperature
# and three per rail. As the user (no EMC_FREQ, no GR3D clock) and as root.
# The JetPack 6-shaped inputs above are synthetic too.
TEGRA_LINE_R39 = ("01-01-2026 00:00:00 RAM 1000/7000MB (lfb 5x4MB) "
                  "CPU [1%@700,2%@700,3%@700,4%@700,0%@700,0%@700] GR3D_FREQ {pct}% "
                  "cpu@40C/41.5C soc2@40C/41C soc0@40.5C/41C gpu@40C/40.5C tj@41C/41.5C soc1@40C/41C "
                  "VDD_IN 4000mW/4000mW/4100mW VDD_CPU_GPU_CV 500mW/500mW/510mW VDD_SOC 1300mW/1300mW/1310mW")
TEGRA_LINE_R39_ROOT = ("01-01-2026 00:00:00 RAM 1000/7000MB (lfb 5x4MB) "
                       "CPU [1%@700,2%@700,3%@700,4%@700,0%@700,0%@700] EMC_FREQ 0%@2000 GR3D_FREQ {pct}%@[300] "
                       "NVDEC0 off NVJPG0 off NVJPG1 off VIC off OFA off APE 200 "
                       "cpu@40C/41.5C soc2@40C/41C soc0@40.5C/41C gpu@40C/40.5C tj@41C/41.5C soc1@40C/41C "
                       "VDD_IN 4000mW/4000mW/4100mW VDD_CPU_GPU_CV 500mW/500mW/510mW VDD_SOC 1300mW/1300mW/1310mW")


@pytest.mark.parametrize("line", [TEGRA_LINE_R39, TEGRA_LINE_R39_ROOT], ids=["user", "root"])
@pytest.mark.parametrize("pct", [0, 3, 33, 99, 100])
def test_gpu_busy_reads_the_r39_layout(tmp_path, line, pct):
    _tool(tmp_path, "tegrastats", "echo '%s'" % line.format(pct=pct))
    r = _run(tmp_path, "m_gpu_busy_pct")
    assert r.stdout.strip() == str(pct), "read %r from a %d%% line" % (r.stdout, pct)


def test_the_thermal_line_reads_the_r39_layout(tmp_path):
    _tool(tmp_path, "tegrastats", "echo '%s'" % TEGRA_LINE_R39.format(pct=7))
    r = _run(tmp_path, "m_thermal r1")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "r1 CPU [1%@700,2%@700,3%@700,4%@700,0%@700,0%@700] GR3D_FREQ 7% cpu@40C gpu@40C", r.stdout


def test_the_sampler_counts_r39_root_lines_and_not_user_lines(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    # A made-up clock line: the check wants digits in each field, whatever they are.
    clk = b"1000000000.000001 emc_bpmp_hz=2000000000 emc_ccf_hz=200000000 gpu_hz=300000000\n"
    for tag, line, ok in (("a_r1", TEGRA_LINE_R39_ROOT, True), ("b_r1", TEGRA_LINE_R39, False)):
        (out / ("clk-%s.log" % tag)).write_bytes(clk)
        (out / ("tegra-%s.log" % tag)).write_bytes((line.format(pct=0) + "\n").encode())
        r = _run(tmp_path, 'OUT="%s"; m_sampler_require %s; echo PASSED' % (_posix(out), tag))
        assert ("PASSED" in r.stdout) is ok, (tag, r.stderr)
