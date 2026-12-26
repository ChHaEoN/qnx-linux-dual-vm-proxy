"""How old a value may be on the cluster, from its last write to the picture: feed.py, then the cluster's C, on one clock.

The limits are design values: 1 s for a takeover request, 2 s for speed and gear. The waits of each path add up to less.
Here the programs' own code runs along that path, on simulated time: the
provider's last write, or sdv_drive_state.cpp from the automation's last heartbeat on; feed.py's `pack2` at each tick with
a read of up to its deadline; then cl_step.c and cl_mode.c, drawn at each frame. The clocks are shifted against each other,
so the worst case is among the runs. Each sum is held from both sides: nothing is drawn after it, and one of the runs comes
within a frame of it.

What this does NOT show: any time taken on a board, on the network or before the databroker; a program that is not scheduled;
the C++ feeder, which tests/test_sdv_cluster_age.py and test_sdv_cluster_feeder.py hold to feed.py.
"""
import itertools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLUSTER = REPO / "sdv" / "cluster"
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import clmode as cm  # noqa: E402
import feed as fd  # noqa: E402

MS = 1_000_000
WALL = 1_800_000_000 * 1000 * MS
T0 = 10_000                                              # when what a run is about happens [ms]
FRAME = 40
HEARTBEAT, WRITER_TICK = 300, 100                        # the drive-state writer's
SPEED_LIMIT, REQUEST_LIMIT = 2000, 1000

DRIVER = r"""
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "cl_mode.h"
int main(void)
{
	static char hex[400];
	cl_step step;
	cl_mode mode;
	uint64_t now, gap = 0;

	while (scanf("%" SCNu64 " %399s", &now, hex) == 2) {
		if (strcmp(hex, "new") == 0) {
			cl_step_init(&step);
			cl_mode_init(&mode);
			gap = 0;
			continue;
		}
		cl_tick(&step, now);
		if (strcmp(hex, "frame") != 0) {
			unsigned char b[200];
			size_t n = strlen(hex) / 2, i;
			uint64_t since = cl_step_since_accepted(&step);
			for (i = 0; i < n; i++) {
				unsigned v;
				sscanf(hex + 2 * i, "%2x", &v);
				b[i] = (unsigned char)v;
			}
			if (cl_feed_step_live(&step, now, 1, b, n) == CL_FEED_OK && since != CL_STEP_NEVER && since > gap)
				gap = since;
			continue;
		}
		cl_mode_in in;
		memset(&in, 0, sizeof in);
		in.primary = step.state;
		in.since_accepted_ms = cl_step_since_accepted(&step);
		in.since_rejected_ms = cl_step_since_rejected(&step);
		in.longest_gap_ms = gap;
		gap = 0;
		mode = cl_mode_step(mode, &in, now);
		printf("%d %d %d %d\n", mode.source, mode.drive, mode.speed_src, mode.gear_src);
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    if shutil.which("gcc") is None:
        if os.environ.get("SDV_REQUIRE_GEN") == "1":
            pytest.fail("no gcc")
        pytest.skip("no gcc")
    d = tmp_path_factory.mktemp("limits")
    (d / "d.c").write_text(DRIVER, encoding="ascii")
    r = subprocess.run(["gcc", "-std=c99", "-O1", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off", "-I", str(CLUSTER),
                        "-o", str(d / "d"), str(d / "d.c"),
                        *[str(CLUSTER / n) for n in ("cl_step.c", "cl_feed.c", "cl_mode.c")], "-lm"], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    return d / "d"


def pictures(driver, runs):
    """For each run, (its datagrams as (ms, bytes), its first frame, its end): [(ms, source, drive, speed's, gear's source)]."""
    lines, at = [], []
    for grams, first, end in runs:
        frames = list(range(first, end, FRAME))
        events = sorted([(t, 0, g.hex()) for t, g in grams] + [(t, 1, "frame") for t in frames])     # a datagram before its frame
        lines += ["0 new"] + ["%d %s" % (t, what) for t, _k, what in events]
        at.append(frames)
    p = subprocess.run([str(driver)], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=300, check=True)
    out = iter(p.stdout.splitlines())
    return [[(t, *map(int, next(out).split())) for t in frames] for frames in at]


def fed(phase, read, end, stamp, state=None, away=lambda t: False, start=0):
    """feed.py's datagrams: a tick at each `phase` + 100 ms, sent when its read of `read` ms has ended and none while `away`.
    stamp(t): when the speed and the gear of the databroker at t were written; state(t): (stamp, engagement, level) or None;
    either value None when its writer took it back."""
    out = []
    for seq, tick in enumerate(range(start + phase, end, fd.TICK_MS), 1):
        if away(tick):
            continue
        now = tick + read
        at = WALL + stamp(tick) * MS
        points = [fd.Point("float", 10.0, at)] * 3 + [fd.Point("int32", 1, at), fd.Point("bool", False, at)] + [fd.Point(None, None, None)] * 6
        s = state(tick) if state else None
        points += [fd.Point(None if v is None else "uint32", v, WALL + s[0] * MS) for v in s[1:]] if s else [fd.Point(None, None, None)] * 2
        out.append((now, fd.pack2(points, seq, WALL + now * MS, now * MS)))
    return out


def live(period=20, until=10 ** 9):
    """Written each `period` ms, the last time at `until`."""
    return lambda t: min(t - t % period, until)


SHIFTS = [(p, r, f) for p in (*range(0, 100, 10), 1, 51, 99) for r in (0, fd.READ_DEADLINE_MS) for f in (0, 1, 13, 39)]


def held_from_both_sides(last, total):
    assert max(last) <= total and max(last) > total - FRAME, (max(last), total)


def test_an_old_speed_and_gear_are_off_the_display_within_two_seconds(driver):
    """The provider ends: the age bound, the stale bound, a frame. What is left of 2 s is the way before the databroker's."""
    runs = [(fed(p, r, T0 + 3000, live(until=T0)), f, T0 + 3000) for p, r, f in SHIFTS]
    last = []
    for rows in pictures(driver, runs):
        drawn = [t for t, _s, _d, speed, gear in rows if speed or gear]
        assert all(speed == gear for _t, _s, _d, speed, gear in rows)
        last.append(max(drawn) + FRAME - T0)                       # a frame stands until the next one
    held_from_both_sides(last, cf.FEED_AGE_MAX_MS + cm.STALE_MS + FRAME)
    assert max(last) <= SPEED_LIMIT


def test_a_silent_feed_is_off_the_display_within_two_seconds(driver):
    runs = [(fed(p, r, T0 + 3000, live(), away=lambda t: t > T0), f, T0 + 3000) for p, r, f in SHIFTS]
    last = [max(t for t, _s, _d, speed, _g in rows if speed) + FRAME - T0 for rows in pictures(driver, runs)]
    held_from_both_sides(last, fd.READ_DEADLINE_MS + cm.STALE_MS + FRAME)


def raised(at, phase):
    """The drive-state writer, which writes at each `phase` + 100 ms: engaged, and from `at` on an ending with level 2."""
    def state(t):
        w = t - (t - phase) % WRITER_TICK
        return (w, 2, 2) if w >= at else (w, 1, 0)
    return state


def test_a_request_is_on_the_display_within_one_second(driver):
    runs = [(fed(p, r, T0 + 2000, live(), raised(T0, w)), f, T0 + 2000) for (p, r, f), w in itertools.product(SHIFTS, (0, 1, 50, 99))]
    first = [min(t for t, _s, drive, _v, _g in rows if drive == cm.TO2) - T0 for rows in pictures(driver, runs)]
    held_from_both_sides(first, WRITER_TICK + fd.TICK_MS + fd.READ_DEADLINE_MS + FRAME)
    assert max(first) <= REQUEST_LIMIT


@pytest.mark.parametrize("silence, prove", [(600, 0), (1500, fd.TICK_MS)], ids=["the-same-feeder", "a-feeder-started-again"])
def test_a_request_after_a_silence_does_not_wait_for_the_hold(driver, silence, prove):
    """The feed comes back with a request in it; a feeder that started again has its first datagram held back. Without a
    request the values wait for CL_MODE_HOLD_MS, as they did."""
    back = T0 + silence
    waits = {}
    for asks in (True, False):
        state = raised(back - 1 if asks else 10 ** 9, 0)
        runs = [((fed(p, r, T0, live(), state) + fed(p, r, back + 2000, live(), state, start=back)) if prove
                 else fed(p, r, back + 2000, live(), state, away=lambda t: T0 < t < back), f, back + 2000) for p, r, f in SHIFTS]
        rows = pictures(driver, runs)
        assert all(any(s == cm.NO_DATA for t, s, *_ in run if T0 < t < back) for run in rows)
        waits[asks] = [min(t for t, s, *_ in run if t >= back and s == cm.PRIMARY) - back for run in rows]
        if asks:
            assert all(drive == cm.TO2 for run in rows for t, s, drive, *_ in run if t >= back and s == cm.PRIMARY)
            assert all(min(t for t, *_, speed, gear in run if t >= back and (speed or gear)) - back >= cm.HOLD_MS for run in rows), \
                "the speed and the gear wait all the same"
    held_from_both_sides(waits[True], fd.TICK_MS + fd.READ_DEADLINE_MS + prove + FRAME)
    assert min(waits[False]) >= cm.HOLD_MS


WRITER = r"""
// sdv_drive_state.cpp as it is, on a clock and a databroker of this test: a line per write, "ms path value", '-' for no value.
#define main drive_state_main
#define SDVCPP_SOURCES ""
#include "sdv_drive_state.cpp"
#undef main
static std::int64_t g_now = 0;
static int g_refused = 0;                                // that many takings back fail
static void wrote(const std::string& path, const std::string& value) {
    std::fprintf(stderr, "%lld %s %s\n", static_cast<long long>(g_now / 1000000), path.c_str(), value.c_str());
}
namespace sdv {
namespace clock {
void init() {}
std::int64_t mono_ns() { return g_now; }
void sleep_ns(std::int64_t ns) { g_now += ns; }
}  // namespace clock
namespace kuksa {
struct Client::Impl {};
Client::Client(const std::string&) {}
Client::~Client() = default;
bool target_ok(const std::string&) { return true; }
std::string token_problem(const std::string&) { return ""; }
Status Client::publish_value(const std::string& path, const Value& v, const std::int64_t*, double) {
    wrote(path, std::to_string(v.u));
    return Status{};
}
}  // namespace kuksa
namespace drive {
kuksa::Status clear_value(const std::string&, const std::string& path, double) {
    if (g_refused-- > 0) return kuksa::Status{14, "UNAVAILABLE"};
    wrote(path, "-");
    return kuksa::Status{};
}
}  // namespace drive
}  // namespace sdv
int main(int argc, char** argv) {
    g_refused = argc > 2 ? std::atoi(argv[2]) : 0;
    return drive_state_main(4, std::vector<char*>{argv[0], const_cast<char*>("replay"), const_cast<char*>("--recording"), argv[1]}.data());
}
"""


@pytest.fixture(scope="module")
def writer(tmp_path_factory):
    """writes(beats, end, refused=0, more=()): what sdv-drive-state writes for an engaged drive with heartbeats at `beats`, as a
    state(t) for fed(): what a reader finds at t, (stamp, engagement or None, level)."""
    if not sys.platform.startswith("linux") or shutil.which("g++") is None:
        if os.environ.get("SDV_REQUIRE_GEN") == "1":
            pytest.fail("needs Linux and g++")
        pytest.skip("needs Linux and g++")
    d, cpp = tmp_path_factory.mktemp("writer"), REPO / "sdv" / "cpp"
    (d / "w.cpp").write_text(WRITER, encoding="ascii")
    r = subprocess.run(["g++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", "-I", str(cpp / "drivestate"), "-I", str(cpp / "lib" / "include"),
                        "-o", str(d / "w"), str(d / "w.cpp"), str(cpp / "drivestate" / "drive_core.cpp"),
                        *[str(cpp / "lib" / n) for n in ("json.cpp", "text.cpp", "fs.cpp")]], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr

    def writes(beats, end, refused=0, more=()):
        lines = [(0, '"mode","mode":2,"control":true,"transition":false'), (0, '"mrm","state":1'), (end, '"end"'), *more]
        lines += [(b, '"heartbeat"') for b in beats]
        rec = d / "rec.jsonl"
        rec.write_text("".join('{"t":%d,"type":%s}\n' % x for x in sorted(lines, key=lambda x: x[0])), encoding="ascii")
        p = subprocess.run([str(d / "w"), str(rec), str(refused)], capture_output=True, text=True, timeout=300)
        assert p.returncode == 0, p.stderr
        found, held = [], {}
        for ln in p.stderr.splitlines():
            ms, path, value = ln.split()
            held[path.rsplit(".", 1)[1]] = None if value == "-" else int(value)
            found.append((int(ms), held.get("Engagement"), held.get("TakeoverLevel")))

        def state(t):
            was = [f for f in found if f[0] <= t]
            return was[-1] if was else None
        return state
    return writes


@pytest.mark.parametrize("refused", [0, 1])
def test_an_engagement_whose_automation_ended_is_off_the_display_within_one_second(driver, writer, refused):
    """The heartbeat's bound, the writer's tick that takes the state back, the feeder's tick and read, a frame: no age bound and no
    stale bound on top. The last heartbeat comes at each place in the writer's tick. A taking back that fails costs a tick more."""
    total = HEARTBEAT + WRITER_TICK + fd.TICK_MS + fd.READ_DEADLINE_MS + FRAME
    last = []
    for w in (0, 1, 50, 99):
        ended = T0 + w
        state = writer(range(w, ended + 1, 100), T0 + 3000, refused)
        runs = [(fed(p, r, T0 + 3000, live(), state), f, T0 + 3000) for p, r, f in SHIFTS]
        for rows in pictures(driver, runs):
            auto = [t for t, _s, drive, *_ in rows if drive == cm.AUTO]
            assert min(auto) < T0 and {drive for t, _s, drive, *_ in rows if t > max(auto)} == {cm.MANUAL}, "no request is made up"
            last.append(max(auto) + FRAME - ended)
    held_from_both_sides(last, total + refused * WRITER_TICK)
    assert max(last) <= REQUEST_LIMIT


@pytest.mark.parametrize("refused", [0, 1, 99])
def test_an_engagement_whose_datagrams_are_lost_with_its_automation_stays_for_the_stale_bound(driver, writer, refused):
    """The feed goes silent after the last datagram that holds the state: the cluster's stale bound takes the place of the feeder's
    tick. That fits by itself, not when a taking back fails too; with none taken the feeder's age bound is in it (99)."""
    if refused < 99:
        total = HEARTBEAT + (1 + refused) * WRITER_TICK + fd.READ_DEADLINE_MS + cm.STALE_MS + FRAME
    else:
        total = HEARTBEAT + fd.DRIVE_AGE_MAX_MS + cm.STALE_MS + FRAME
    assert (total <= REQUEST_LIMIT) == (refused == 0)
    last = []
    for w in (0, 1, 50, 99):
        ended = T0 + w
        state = writer(range(w, ended + 1, 100), T0 + 3000, refused)
        runs = []
        for p, r, f in SHIFTS:
            grams = fed(p, r, T0 + 3000, live(), state)
            held = [t for t, g in grams if cf.decode2(g).value("engage") == 1]
            runs.append(([(t, g) for t, g in grams if t <= max(held)], f, T0 + 3000))
        last += [max(t for t, _s, drive, *_ in rows if drive == cm.AUTO) + FRAME - ended for rows in pictures(driver, runs)]
    held_from_both_sides(last, total)


@pytest.mark.parametrize("asks", [True, False])
def test_old_datagrams_with_a_request_bring_no_old_speed(driver, asks):
    """Two of long ago, a tick apart, after NO DATA: the request is shown for the stale bound, the speed and the gear are not."""
    for old in (1500, 5000, 60000):
        late = [(T0 + old + k * fd.TICK_MS, g) for k, (_t, g) in enumerate(fed(0, 0, T0, live(), raised(0 if asks else 10 ** 9, 0))[-2:])]
        rows, = pictures(driver, [(late, 0, T0 + old + 2000)])
        assert not any(speed or gear for *_, speed, gear in rows)
        shown = [t for t, _s, drive, *_ in rows if drive == cm.TO2]
        assert bool(shown) == asks and (not asks or max(shown) - min(shown) <= cm.STALE_MS)


@pytest.mark.parametrize("silence, kept", [(HEARTBEAT, True), (HEARTBEAT + WRITER_TICK, False)])
def test_a_heartbeat_that_is_late_within_its_bound_takes_nothing_off(driver, writer, silence, kept):
    """The other side of the heartbeat's bound, at the writer's worst tick."""
    state = writer([*range(0, T0 + 1, 100), *range(T0 + silence, T0 + 3000, 100)], T0 + 3000)
    rows, = pictures(driver, [(fed(0, 0, T0 + 3000, live(), state), 0, T0 + 3000)])
    assert all(drive == cm.AUTO for t, _s, drive, *_ in rows if t > T0 - 1000) == kept


def test_only_an_engagement_that_was_written_is_taken_back_and_once(writer):
    """A manual state is left to age, a request stands, and an unknown state of the automation takes back as a silence does."""
    beats = range(0, T0 + 1, 100)
    unknown = writer(range(0, T0 + 3000, 100), T0 + 3000, more=[(T0, '"mrm","state":0')])
    assert unknown(T0 - 1) == (T0 - 100, 1, 0) and unknown(T0 + 2999) == (T0, None, 0), "at the tick itself, and never again"
    manual = writer(beats, T0 + 3000, more=[(T0 - 1000, '"control","report":4')])
    assert manual(T0 + 2999) == (T0 + HEARTBEAT, 0, 0)
    asked = writer(beats, T0 + 3000, more=[(T0 - 1000, '"mrm","state":2')])
    assert asked(T0 + 2999)[1:] == (2, 2)


@pytest.mark.parametrize("late, shown", [(200, True), (300, True), (301, False)])
def test_an_engagement_that_is_written_late_stays_up_to_the_feeders_bound(late, shown):
    """The other side of that bound: two writes that are late, 200 ms, take nothing off the display."""
    points = [fd.Point(None, None, None)] * 11 + [fd.Point("uint32", v, WALL - late * MS) for v in (1, 0)]
    got = cf.decode2(fd.pack2(points, 1, WALL, MS))
    assert [got.value(n) is not None for n in fd.DRIVE_SLOTS] == [shown, shown]


@pytest.mark.parametrize("silent, no_data", [(499, False), (500, True)])
def test_no_data_comes_when_two_datagrams_are_a_stale_bound_apart(driver, silent, no_data):
    """The sender's stalls and the network's together, however many: only the time between two accepted datagrams counts."""
    grams = [(T0 + silent, g) if t == T0 + 400 else (t, g) for t, g in fed(0, 0, T0 + 3000, live(5)) if not T0 < t < T0 + 400
             and not T0 + 400 < t < T0 + 600]                       # the fourth after T0 waited on the way, the others were lost
    rows, = pictures(driver, [(grams, 0, T0 + 3000)])
    lost = [t for t, s, *_ in rows if t > T0 and s != cm.PRIMARY]
    assert bool(lost) == no_data
    if no_data:                                                     # and the values wait for the hold once more
        assert max(lost) >= T0 + silent + cm.HOLD_MS - FRAME


@pytest.mark.parametrize("stall, no_data", [(199, False), (300, True)])
def test_two_stalls_between_two_datagrams_add_up(driver, stall, no_data):
    """One of the sender and one on the way, back to back: the normal gap of a tick and the two stalls."""
    def away(t):
        return T0 < t < T0 + stall                                  # the sender's: its ticks are missed
    grams = [(t if t <= T0 or t >= T0 + 2 * stall + fd.TICK_MS else T0 + 2 * stall + fd.TICK_MS, g)      # the way's: held, then all at once
             for t, g in fed(0, 0, T0 + 3000, live(5), away=away)]
    rows, = pictures(driver, [(grams, 0, T0 + 3000)])
    assert any(s != cm.PRIMARY for t, s, *_ in rows if t > T0) == no_data


def test_the_design_values_are_the_sources():
    app = (CLUSTER / "cl_app.h").read_text(encoding="utf-8")
    assert re.findall(r"^#define CL_APP_PERIOD_MS (\d+)", app, re.M) == [str(FRAME)]
