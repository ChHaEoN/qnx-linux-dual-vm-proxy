"""How old the cluster's values are when the Orin's wall clock is set: feed.py, cl-feed (sdv/cpp/clfeed) and the backup sender
in C++ and in Python (sdv/cpp/clbackup, clbackup.py).

A sample's stamp is on the wall clock, and time synchronisation sets that clock while the car drives. If a provider stops and
the clock is then set back, now less the stamp is small again long after the sample was taken. So the feeders take that
difference once, when they first see a stamp, and count on with the monotonic clock; the backup sender takes the longest a
CAN frame can have waited when the clock was set back while it waited.

What is tested, and how:

- One provider that writes, stops and never comes back, beside a wall clock that is set at a random moment, back or on, by up
  to hours: on a stepped clock here, whose true time is the monotonic one. No datagram carries a fast value older than the
  bound and one tick, and none carries an age more than a tick below the true one.
- That a clock set while the provider goes on costs nothing after the next sample, and that a stamp ahead at first sight is
  refused until the provider writes again.
- The C++ feed against feed.py's bytes and counts on the same runs, and the C++ backup core against clbackup.py: a driver
  compiled here from feed.cpp and clbackup_core.cpp. Needs g++ on Linux and skips without it.

What this does NOT show: a clock set back before the feeder's first sight of a stamp by less than the sample's age (it is then
taken as younger by that much), the databroker, the Orin's real time synchronisation, any timing.
"""
import random
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLUSTER = REPO / "sdv" / "cluster"
CPP = REPO / "sdv" / "cpp"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clbackup as cb  # noqa: E402
import clfeed as cf  # noqa: E402
import feed as fd  # noqa: E402

sys.dont_write_bytecode = _saved

MS = 1_000_000
WALL0 = 1_800_000_000_000 * MS            # the wall clock at true time 0
UP = 5_000_000 * MS                       # the monotonic clock then
TICK, FAST_MAX, SLOW_MAX, BACKUP_MAX = 100, 500, 5000, 250
FAST = ("v", "a_x", "steer", "gear", "ctl_v", "a_y")
SLOW = ("odo_m", "trip_m", "range_m", "temp")
VALUES = dict(v=13.5, a_x=0.5, steer=-2.0, gear=3, hazard=True, ctl_v=12.0, a_y=0.25, odo_m=123_000, trip_m=4_500, range_m=300_000,
              temp=-3.5)
KIND = dict(zip(fd.READ2, fd.KINDS2))


class World:
    """True time in ms, and what the clocks and the databroker hold then."""

    def __init__(self, stop, steps=()):
        self.t, self.stop, self.steps = 0, stop, sorted(steps)      # steps: (true ms, by how many ms the wall clock is set)
        self.written = None

    def wall(self, at=None):
        t = self.t if at is None else at
        return WALL0 + (t + sum(by for when, by in self.steps if when <= t)) * MS

    def read(self):
        """The points of a provider that writes every 20 ms, at 7 ms past them, until it stops."""
        last = min(self.t, self.stop) - 7
        self.written = last - last % 20 + 7 if last >= 0 else None
        if self.written is None:
            return [fd.Point(None, None, None)] * len(fd.READ2)
        return [fd.Point(KIND[n], VALUES[n], self.wall(self.written)) for n in fd.READ2]


def present(f):
    return {n for n in FAST + SLOW if f.value(n) is not None}


def run_feeder(world, until, tick=TICK, feed="v2"):
    """feed.py's Feeder over the world: per tick (true ms, the true age of the values, the datagram, what the feeder read)."""
    out, sent, seen = [], [], []

    class Reader:
        def read(self):
            seen.append(world.read())
            return seen[-1]

    feeder = fd.Feeder(Reader(), sent.append, realtime_ns=world.wall, monotonic_ns=lambda: UP + world.t * MS, feed=feed, log=lambda _s: None)
    for t in range(0, until, tick):
        world.t = t
        feeder.tick()
        out.append((t, None if world.written is None else t - world.written, sent[-1], seen[-1], world.wall(), UP + t * MS))
    return out, feeder.n


def test_a_clock_set_back_after_the_provider_stopped_makes_no_old_value_new():
    """The case: 50 km/h, the provider stops, the clock is set back ten seconds, and ten seconds later the stamp is
    young again by the wall clock."""
    for back in (400, 1_000, 10_000, 3_600_000):
        got, n = run_feeder(World(5000, [(5300, -back)]), 5300 + min(back, 12_000) + 7000)
        late = [(t, age) for t, age, d, *_ in got if age is not None and present(cf.decode2(d)) & set(FAST) and age > FAST_MAX]
        assert not late, (back, late[:3])
        slow = [(t, age) for t, age, d, *_ in got if age is not None and present(cf.decode2(d)) & set(SLOW) and age > SLOW_MAX]
        assert not slow, (back, slow[:3])
        assert [t for t, _a, d, *_ in got if present(cf.decode2(d)) & set(FAST)][-1] == 5400, "and none is given up early"


def test_feed_v1_ages_its_values_in_the_same_way():
    got, _n = run_feeder(World(5000, [(5300, -10_000)]), 20_000, feed="v1")
    assert [t for t, _a, d, *_ in got if cf.decode(d).v is not None][-1] == 5400


def worlds(seed, n):
    rng = random.Random(seed)
    for _ in range(n):
        stop = rng.randrange(300, 3000)
        sizes = (-7_200_000, -10_000, -5_000, -1_000, -600, -400, -90, 90, 700, 10_000)
        yield World(stop, [(rng.randrange(1, stop + 1500), rng.choice(sizes)) for _k in range(rng.randrange(4))]), stop + 12_000


def test_no_value_is_sent_past_its_bound_or_with_an_age_a_tick_below_the_true_one_however_the_clock_is_set():
    for world, until in worlds(7190, 150):
        for t, age, d, *_ in run_feeder(world, until)[0]:
            f = cf.decode2(d)
            slots = present(f)
            if slots & set(FAST):
                assert age <= FAST_MAX + TICK and f.age_ms >= age - TICK, (world.stop, world.steps, t, age, f.age_ms)
            if slots & set(SLOW):
                assert age <= SLOW_MAX + TICK, (world.stop, world.steps, t, age)


def test_a_clock_set_while_the_provider_goes_on_costs_no_value_after_the_next_sample():
    for by in (-3_600_000, -10_000, -50, 50, 10_000, 3_600_000):
        got, n = run_feeder(World(10 ** 9, [(2050, by)]), 4000)
        assert all(present(cf.decode2(d)) == set(FAST + SLOW) for t, _a, d, *_ in got if t >= 100), by
        assert max(cf.decode2(d).age_ms for t, _a, d, *_ in got if t >= 100) <= 20 and n["age_negative"] == 0


def test_a_stamp_ahead_at_first_sight_is_refused_until_the_provider_writes_again():
    world = World(95, [(99, -200)])                       # written at 87, the clock set back at 99, seen at 100
    got, n = run_feeder(world, 6000)
    assert not any(present(cf.decode2(d)) for t, _a, d, *_ in got if t >= 100) and n["age_negative"] > 50
    world = World(10 ** 9, [(99, -200)])
    got, _n = run_feeder(world, 500)
    assert [bool(present(cf.decode2(d))) for _t, _a, d, *_ in got] == [False, False, True, True, True]


def test_a_failed_read_between_two_reads_does_not_start_an_age_again():
    points, sent, now = [[fd.Point(KIND[n], VALUES[n], WALL0) for n in fd.READ2]], [], [0]

    class Reader:
        def read(self):
            if now[0] == 200:
                raise fd.ReadFailed("UNAVAILABLE")
            return points[0]

    f = fd.Feeder(Reader(), sent.append, realtime_ns=lambda: WALL0 + (now[0] if now[0] < 200 else 0) * MS,
                  monotonic_ns=lambda: UP + now[0] * MS, feed="v2", log=lambda _s: None)
    for now[0] in range(0, 800, 100):
        f.tick()
    assert [bool(present(cf.decode2(d)) & set(FAST)) for d in sent] == [True, True, True, True, True, False, False]


# ============================================================ the backup sender, in Python

def bus(seed, n):
    """Seeded runs of the backup sender's loop on a CAN bus: the reader is held now and then, and the wall clock is set back
    once, while frames wait or not. Each is the steps for a sender and, per send, the true age of its speed."""
    rng = random.Random(seed)
    for _ in range(n):
        back_at, back = rng.randrange(100, 3000), rng.choice((0, 5, 90, 300, 2_000, 3_600_000))
        frames = [t for t in range(3, 2000, 10) if rng.random() < 0.9]

        def wall(t, at=back_at, by=back):
            return WALL0 + (t - (by if t >= at else 0)) * MS

        steps, truth, t, last, tick = [("empty", wall(0), UP)], [], 0, None, 0
        while t < 3200:
            t += rng.choice((1, 5, 10, 10, 20, 60, 180) if rng.random() < 0.97 else (400, 900))
            while frames and frames[0] <= t:
                last = frames.pop(0)
                steps.append(("frame", cb.SPEED_ID, struct.pack("<hhhh", last % 3000, 1, 2, 3), wall(last), wall(t), UP + t * MS))
            steps.append(("empty", wall(t), UP + t * MS))
            if t >= tick:
                steps.append(("send", UP + t * MS))
                truth.append(None if last is None else (t - last, last % 3000 * 10))
                tick = t + TICK
        yield back_at, back, steps, truth


def play_backup(steps):
    tx, out = None, []
    for e in steps:
        if e[0] == "empty":
            if tx is None:
                tx = cb.Sender(e[1], e[2])
            else:
                tx.empty(e[1], e[2])
        elif e[0] == "frame":
            tx.frame(*e[1:])
        else:
            out.append(tx.datagram(e[1]))
    return out


def test_the_backup_senders_age_is_never_below_the_true_one_when_the_clock_is_set_back():
    shown = 0
    for back_at, back, steps, truth in bus(7193, 300):
        for d, want in zip(play_backup(steps), truth):
            got = cb.decode(d)
            if want is None or not got.flags & cb.F_SPEED:
                continue
            shown += 1
            assert got.v_mms == want[1] and want[0] <= got.age_ms <= BACKUP_MAX, (back_at, back, want, got.age_ms)
            if not back:
                assert got.age_ms == want[0], "with the clock left alone the age is the kernel's stamp's"
    assert shown > 1000


def backlog(seed, n):
    """Seeded runs of a source at the car's pace that is held once and then sends what it missed, five frames a millisecond, while the
    wall clock is set back or on near that burst and the reader is held now and then. Per send: the time on the bus of the
    value read last, and how many frames of the burst were read."""
    rng = random.Random(seed)
    for _ in range(n):
        a, long = rng.randrange(200, 600), rng.randrange(400, 3000)
        z = a + long
        missed = [t for t in range(0, z, 20) if t > a]
        frames = [(t, t) for t in range(0, a + 1, 20)] + [(z + k // 5, t) for k, t in enumerate(missed)]
        frames += [(t, t) for t in range(-(-z // 20) * 20 + 40, z + 2000, 20)]
        set_at, back = z + rng.randrange(-40, 60), rng.choice((0, 5, 300, 3_600_000, -5, -300, -3_600_000))

        def wall(t, at=set_at, by=back):
            return WALL0 + (t - (by if t >= at else 0)) * MS

        steps, truth, t, last, tick, burst = [("empty", wall(0), UP)], [], 0, None, 0, 0
        while t < z + 1900:
            t += rng.choice((1, 1, 2, 5, 10, 20) if rng.random() < 0.97 else (60, 150))
            while frames and frames[0][0] <= t:
                came, last = frames.pop(0)
                burst += came >= z > last
                steps.append(("frame", cb.SPEED_ID, struct.pack("<hhhh", last, 1, 2, 3), wall(came), wall(t), UP + t * MS))
            steps.append(("empty", wall(t), UP + t * MS))
            if t >= tick:
                steps.append(("send", UP + t * MS))
                truth.append((t - z, None if last is None else t - last, burst))
                tick = t + TICK
        yield (a, z, set_at, back), steps, truth


def test_the_backup_sender_shows_nothing_of_what_a_held_source_missed_however_the_clock_is_set():
    withheld = 0
    for run, steps, truth in backlog(3271, 300):
        for d, (since, old, burst) in zip(play_backup(steps), truth):
            shown = bool(cb.decode(d).flags & cb.F_SPEED)
            withheld += since >= 0 and not shown
            assert not shown or old is None or old <= BACKUP_MAX or burst <= 12, (run, since, old, burst)
            assert shown or since < 1000 or old > BACKUP_MAX, (run, since, "it comes back")
    assert withheld > 300


# ============================================================ the C++ of both

DRIVER_CPP = r"""
#include <cinttypes>
#include <cstdio>
#include <cstring>
#include "clbackup_core.hpp"
#include "feed.hpp"
using namespace sdv;
template <typename D> void hex(const D& d) { for (unsigned char c : d) std::printf("%02x", c); }
int main() {
    char op[8];
    clfeed::Ages ages;
    clfeed::Counts n;
    clfeed::Points pts{};
    clbackup::Core core(0, 0);
    std::size_t at = 0;
    while (std::scanf("%7s", op) == 1) {
        long long a = 0, b = 0, c = 0, d = 0;
        unsigned id = 0, bits = 0;
        if (!std::strcmp(op, "new")) {
            ages = clfeed::Ages();
            n = clfeed::Counts();
        } else if (!std::strcmp(op, "point")) {                     // KIND FLOATBITS INT STAMP
            if (std::scanf("%lld %x %lld %lld", &a, &bits, &b, &c) != 4) return 2;
            clfeed::Point& p = pts[at++];
            p.kind = static_cast<clfeed::Kind>(a);
            std::memcpy(&p.f, &bits, 4);
            p.i = b;
            p.has_stamp = a != 0;
            p.stamp_ns = c;
        } else if (!std::strcmp(op, "pack")) {                      // SEQ WALL MONO
            if (std::scanf("%lld %lld %lld", &a, &b, &c) != 3) return 2;
            hex(clfeed::pack(pts, at, static_cast<std::uint64_t>(a), b, static_cast<std::uint64_t>(c), ages, n));
            std::printf(" %llu %llu %llu\n", n.valueless, n.over_age, n.age_negative);
            at = 0;
        } else if (!std::strcmp(op, "open") || !std::strcmp(op, "empty")) {      // WALL MONO
            if (std::scanf("%lld %lld", &a, &b) != 2) return 2;
            if (op[0] == 'o') core = clbackup::Core(a, b);
            else core.empty(a, b);
        } else if (!std::strcmp(op, "frame")) {                     // ID RAW STAMP WALL MONO
            if (std::scanf("%x %lld %lld %lld %lld", &id, &a, &b, &c, &d) != 5) return 2;
            clbackup::Frame f;
            f.id = id;
            f.len = 8;
            f.data[0] = static_cast<unsigned char>(a);
            f.data[1] = static_cast<unsigned char>(a >> 8);
            f.stamp_wall_ns = b;
            core.frame(f, c, d);
        } else if (!std::strcmp(op, "send")) {
            if (std::scanf("%lld", &a) != 1) return 2;
            hex(core.datagram(a));
            std::printf("\n");
        } else {
            return 2;
        }
    }
    return 0;
}
"""


@pytest.fixture(scope="module")
def driver(tmp_path_factory):
    if not sys.platform.startswith("linux") or not shutil.which("g++"):
        pytest.skip("needs g++ on Linux")
    d = tmp_path_factory.mktemp("age")
    (d / "driver.cpp").write_text(DRIVER_CPP, encoding="ascii")
    r = subprocess.run(["g++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", "-fsanitize=undefined", "-fno-sanitize-recover=all",
                        "-I", str(CPP / "clfeed"), "-I", str(CPP / "clbackup"), "-o", str(d / "driver"), str(d / "driver.cpp"),
                        str(CPP / "clfeed" / "feed.cpp"), str(CPP / "clbackup" / "clbackup_core.cpp")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr
    return str(d / "driver")


def ask(driver, lines):
    r = subprocess.run([driver], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    return r.stdout.splitlines()


CPP_KIND = {None: 0, "float": 1, "int32": 2, "uint32": 3, "bool": 4}


def test_cl_feed_sends_feed_py_s_bytes_and_counts_however_the_clock_is_set(driver):
    lines, want = [], []
    for world, until in worlds(9602, 60):
        lines.append("new")
        got, n = run_feeder(world, until)
        for k, (_t, _age, d, points, wall, mono) in enumerate(got, 1):
            for p in points:
                bits = struct.unpack("<I", struct.pack("<f", p.value))[0] if p.kind == "float" else 0
                lines.append("point %d %x %d %d" % (CPP_KIND[p.kind], bits, 0 if p.kind in (None, "float") else int(p.value), p.stamp_ns or 0))
            lines.append("pack %d %d %d" % (k, wall, mono))
            want.append(d.hex())
        want[-1] += " %d %d %d" % (n["valueless"], n["over_age"], n["age_negative"])
    got = ask(driver, lines)
    assert len(got) == len(want)
    for g, w in zip(got, want):
        assert g == w if " " in w else g.split()[0] == w


def test_both_feeders_bound_the_drive_state_by_itself(driver):
    """300 ms for the engagement and the level, 500 ms for a speed beside them; a level alone past it is sent as level 2."""
    assert fd.DRIVE_AGE_MAX_MS == 300
    for e_age, l_age, want in ((300, 300, (1, 0)), (301, 301, (None, None)), (499, 0, (None, 0)), (0, 301, (1, 2))):
        points = [fd.Point("float", 13.5, WALL0 - 500 * MS)] + [fd.Point(None, None, None)] * 10
        points += [fd.Point("uint32", v, WALL0 - a * MS) for v, a in ((1, e_age), (0, l_age))]
        d = fd.pack2(points, 1, WALL0, UP)
        got = cf.decode2(d)
        assert (got.value("engage"), got.value("takeover"), got.value("v")) == (*want, 13.5), (e_age, l_age)
        bits = struct.unpack("<I", struct.pack("<f", 13.5))[0]
        lines = ["new"] + ["point %d %x %d %d" % (CPP_KIND[p.kind], bits, p.value if p.kind == "uint32" else 0, p.stamp_ns or 0) for p in points]
        lines += ["pack 1 %d %d" % (WALL0, UP)]
        assert ask(driver, lines)[0].split()[0] == d.hex(), (e_age, l_age)


def test_the_cpp_backup_sender_gives_clbackup_s_bytes_when_the_clock_is_set_back(driver):
    lines, want = [], []
    for steps in [run[2] for run in bus(3270, 100)] + [run[1] for run in backlog(3272, 100)]:
        for k, e in enumerate(steps):
            if e[0] == "empty":
                lines.append("%s %d %d" % ("empty" if k else "open", e[1], e[2]))
            elif e[0] == "frame":
                lines.append("frame %x %d %d %d %d" % (e[1], struct.unpack_from("<h", e[2])[0], *e[3:]))
            else:
                lines.append("send %d" % e[1])
        want += [d.hex() for d in play_backup(steps)]
    assert ask(driver, lines) == want
