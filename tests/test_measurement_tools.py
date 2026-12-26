"""Tests for the measurement tooling itself.

Two things are pinned here:

  * latency_probe.percentile -- the arithmetic every figure from that
    probe was computed with. It was lifted out of main() so it could be tested;
    if someone "improves" it, new runs stop being comparable with recorded ones
    and these tests say so.

  * scripts/twin/delta.awk -- the single shared delta formula. The claims gate
    calls it, diff-results.sh calls it. A test proves the awk and the Python
    helper agree, which is what makes "extract, don't fork" safe.
"""
import importlib.util
import json
import os
import shutil
import subprocess

import pytest

import claims_lib as C


# --------------------------------------------------------------------------
# latency_probe
# --------------------------------------------------------------------------


def test_percentile_nearest_rank(latency_probe):
    values = [float(i) for i in range(1, 11)]  # 1..10, already sorted
    assert latency_probe.percentile(values, 0) == 1.0
    assert latency_probe.percentile(values, 100) == 10.0
    # Nearest rank: round(0.5 * 9) = 4 -> values[4] = 5.0
    assert latency_probe.percentile(values, 50) == 5.0


def test_percentile_matches_the_original_nested_closure(latency_probe):
    """Byte-for-byte the arithmetic that was inside main() before extraction."""
    def original(rtts, p):
        k = int(round((p / 100.0) * (len(rtts) - 1)))
        return rtts[k]

    values = sorted([0.9, 0.1, 0.5, 0.33, 0.7, 0.2, 0.8, 0.4, 0.6, 1.0])
    for p in (0, 1, 25, 50, 90, 99, 99.9, 100):
        assert latency_probe.percentile(values, p) == original(values, p)


def test_percentile_single_sample(latency_probe):
    assert latency_probe.percentile([4.2], 50) == 4.2
    assert latency_probe.percentile([4.2], 99.9) == 4.2


def test_build_frame_is_the_wire_format(latency_probe):
    """64-byte frame: 16-byte header + 48-byte payload, little-endian."""
    frame = latency_probe.build_frame(7)
    assert len(frame) == 64
    import struct
    seq, tstamp = struct.unpack("<QQ", frame[:16])
    assert seq == 7
    assert tstamp == 0
    payload = frame[16:]
    assert payload[latency_probe.P_CLASS] == 3
    assert payload[latency_probe.P_CONF] == 95
    assert struct.unpack("<I", payload[latency_probe.P_INFER_US:latency_probe.P_INFER_US + 4])[0] == 124


def test_build_frame_never_emits_the_sentinel(latency_probe):
    """UINT64_MAX is the monitor's keepalive and carries no claim."""
    import struct
    for seq in (0, 1, 12345):
        seq_out = struct.unpack("<Q", latency_probe.build_frame(seq)[:8])[0]
        assert seq_out != 0xFFFFFFFFFFFFFFFF


# --------------------------------------------------------------------------
# the shared delta formula
# --------------------------------------------------------------------------

AWK = shutil.which("awk")


def _run_delta(repo_root, cloud, hw):
    out = subprocess.check_output(
        [
            AWK,
            "-v", "cp50=%d" % cloud, "-v", "hp50=%d" % hw,
            "-v", "cp99=%d" % cloud, "-v", "hp99=%d" % hw,
            "-v", "cmax=%d" % cloud, "-v", "hmax=%d" % hw,
            "-v", "MODE=csv",
            "-f", os.path.join(repo_root, "scripts", "twin", "delta.awk"),
        ],
        stdin=subprocess.DEVNULL,
    ).decode("utf-8")
    return float(out.strip().splitlines()[0].split(",")[4])


@pytest.mark.skipif(AWK is None, reason="awk not available on this host")
def test_delta_awk_agrees_with_claims_lib(repo_root):
    """The awk and the Python must not drift apart; CI relies on both."""
    for cloud, hw in [(100, 125), (2000000, 2200000), (500, 400), (7, 7)]:
        assert _run_delta(repo_root, cloud, hw) == pytest.approx(C.pct_delta(cloud, hw), abs=1e-6)


@pytest.mark.skipif(AWK is None, reason="awk not available on this host")
def test_delta_awk_default_mode_is_the_human_report(repo_root):
    """Default output must stay the format diff-results.sh has always printed."""
    out = subprocess.check_output(
        [
            AWK,
            "-v", "cp50=2000000", "-v", "hp50=2200000",
            "-v", "cp99=2300000", "-v", "hp99=2600000",
            "-v", "cmax=2300000", "-v", "hmax=2600000",
            "-f", os.path.join(repo_root, "scripts", "twin", "delta.awk"),
        ],
        stdin=subprocess.DEVNULL,
    ).decode("utf-8")
    lines = out.strip().splitlines()
    assert len(lines) == 3
    assert lines[0].strip().startswith("P50")
    assert "cloud=2000000" in lines[0]
    assert "hw=2200000" in lines[0]
    assert "+10.0" in lines[0]


# --------------------------------------------------------------------------
# diff-results.sh: a damaged row is refused, never read as 0
# --------------------------------------------------------------------------

GOOD_ROW = "1,1000,64,2000000,2300000,2300000,100,a test's note"


def _diff(repo_root, tmp_path, cloud, hw):
    for name, row in (("cloud.csv", cloud), ("hw.csv", hw)):
        (tmp_path / name).write_bytes((GOOD_ROW + "\n" + row + "\n").encode("ascii"))
    return subprocess.run(["bash", os.path.join(repo_root, "scripts", "twin", "diff-results.sh").replace(os.sep, "/"), "cloud.csv", "hw.csv"],
                          cwd=str(tmp_path), capture_output=True, text=True, encoding="utf-8")


@pytest.mark.skipif(AWK is None or shutil.which("bash") is None, reason="bash and awk not available on this host")
@pytest.mark.parametrize("side", ["cloud", "hw"])
@pytest.mark.parametrize("row, said", [
    ("1,1000,64,,", "has 5 fields"),
    ("1,1000,64,n/a,2300000,2300000,100,note", "field p50_ns"),
    ("1,1000,64,2000000,,2300000,100,note", "field p99_ns"),
    ("1,1000,64,2000000,2300000,-5,100,note", "field max_ns"),
])
def test_diff_results_refuses_a_damaged_row_by_file_and_field(repo_root, tmp_path, side, row, said):
    rows = {"cloud": GOOD_ROW, "hw": GOOD_ROW, side: row}
    ran = _diff(repo_root, tmp_path, rows["cloud"], rows["hw"])
    assert ran.returncode == 1 and said in ran.stderr and side + ".csv" in ran.stderr and "delta=" not in ran.stdout


@pytest.mark.skipif(AWK is None or shutil.which("bash") is None, reason="bash and awk not available on this host")
def test_diff_results_still_compares_two_good_rows(repo_root, tmp_path):
    ran = _diff(repo_root, tmp_path, GOOD_ROW, "1,1000,64,2200000,2300000.5,2300000,100,note, with a comma")
    assert ran.returncode == 0 and ran.stdout.count("delta=") == 3 and "+10.0" in ran.stdout


# --------------------------------------------------------------------------
# time-kvm-boot.py: the summary and the device set, with no QEMU
# --------------------------------------------------------------------------


@pytest.fixture()
def boot_timer(repo_root, monkeypatch):
    path = os.path.join(repo_root, "scripts", "twin", "time-kvm-boot.py")
    spec = importlib.util.spec_from_file_location("time_kvm_boot_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_read_cpu_state", lambda: [])
    return module


@pytest.mark.parametrize("values, median", [([4.0, 1.0, 3.0, 2.0], 2.5), ([5.0, 1.0, 4.0, 2.0, 3.0], 3.0), ([4.0, None, 1.0, 3.0, 2.0], 2.5)])
def test_the_boot_timers_median_is_the_median_for_an_even_count_too(boot_timer, monkeypatch, tmp_path, values, median):
    left = list(values)

    def one_run(*_a):
        v = left.pop(0)
        return {"ok": v is not None, "ms_to_startup_complete": v, "ms_to_first_byte": v, "marks_ms": {}, "serial_bytes": 0, "serial_tail": ""}
    monkeypatch.setattr(boot_timer, "one_run", one_run)
    (tmp_path / "x.ifs").write_bytes(b"a test's placeholder")
    monkeypatch.setattr("sys.argv", ["t", "--ifs", str(tmp_path / "x.ifs"), "--warmup", "0", "--runs", str(len(values)),
                                     "--json", str(tmp_path / "o.json"), "--qemu", "no-such-qemu"])
    boot_timer.main()
    assert json.loads((tmp_path / "o.json").read_text())["summary"]["median_ms"] == median


def test_the_boot_timer_refuses_full_devices_without_a_disk(boot_timer, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(boot_timer, "one_run", lambda *a: pytest.fail("a boot was started"))
    (tmp_path / "x.ifs").write_bytes(b"a test's placeholder")
    monkeypatch.setattr("sys.argv", ["t", "--ifs", str(tmp_path / "x.ifs"), "--full-devices"])
    with pytest.raises(SystemExit) as e:
        boot_timer.main()
    assert e.value.code == 2 and "--full-devices needs --disk" in capsys.readouterr().err


# --------------------------------------------------------------------------
# the repo's own selftests, wrapped
# --------------------------------------------------------------------------


def test_kpf_decode_selftest_passes(repo_root):
    """kpf-decode.py ships 86 synthetic selftest cases; run them in CI.

    They return an exit code rather than raising, so the assertion is on rc.
    """
    tool = os.path.join(repo_root, "orin-native", "s1", "kpf-decode.py")
    proc = subprocess.run(
        [os.sys.executable, tool, "--selftest"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
    )
    output = proc.stdout.decode("utf-8", "replace")
    assert proc.returncode == 0, output[-2000:]
    assert "failed=0" in output


def test_mkcpio_selftest_passes(repo_root):
    tool = os.path.join(repo_root, "orin-native", "s1", "mkcpio.py")
    proc = subprocess.run(
        [os.sys.executable, tool, "--selftest"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stdout.decode("utf-8", "replace")[-2000:]
