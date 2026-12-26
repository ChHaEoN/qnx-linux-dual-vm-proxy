// fz_feed.cpp -- the cluster's two live feeds by their layouts, not by raw bytes: whole datagrams of QCF1, QCF2 and QCB1 with
// at most one rule broken, through the receivers, the mode and the show, against a small model of each receiver.
//
// The input is steps: a u8 of what comes (one of the three, or nothing), a u16 of milliseconds and the datagram's choices.
// A good datagram is accepted unless its seq or its sender's clock does not go on (cl_order, the plain rule); one broken rule gives that rule's drop and moves nothing else; a
// value stands for 500 ms and is its datagram's; PRIMARY is shown when the primary has held for its time or asks for a takeover,
// and only then; when it asks before that time its speed and gear are not drawn, and the backup's are once that has held; no value is shown under BOOT and NO DATA; the autopilot is shown only on a fresh engagement with level 0.
extern "C" {
#include "cl_backup.h"
#include "cl_feed.h"
#include "cl_mode.h"
#include "cl_show.h"
#include "cl_step.h"
}
#include <cmath>

#include "fz.hpp"

namespace {

using Datagram = std::string;

template <typename T>
void put(Datagram& d, std::size_t at, T v) { std::memcpy(&d[at], &v, sizeof v); }      // the hosts it runs on are little-endian

// What a receiver may still say of a datagram's seq and mono_ns.
struct Order {
    bool have = false;
    std::uint64_t last_ms = 0, seq = 0, mono = 0, accepted = 0, restarts = 0;
    bool since(std::uint64_t now, std::uint64_t ms) const { return now - last_ms >= ms; }
    // True when it is taken.
    bool take(std::uint64_t now, std::uint64_t s, std::uint64_t m) {
        const bool old = have && (s <= seq || m < mono);
        if (have && !since(now, CL_RESTART_MS)) {
            if (m < mono || (m - mono) / 1000000 > now - last_ms + CL_RESTART_MS) return false;     // another host's, or an earlier run's
            if (old ? m == mono || !since(now, CL_TAKEOVER_MS) : s - seq > (m - mono) / 1000000 / CL_SEND_MS + 2) return false;
        }
        restarts += old;
        ++accepted;
        have = true;
        last_ms = now;
        seq = s;
        mono = m;
        return true;
    }
};

std::uint64_t next_seq(Bytes& in, const Order& o) {
    const unsigned how = in.num<std::uint8_t>();
    const std::uint64_t s = how < 200 ? o.seq + 1 + how % 4 : how < 240 ? o.seq - how % 4 : in.num<std::uint64_t>();
    return s == 0 ? 1 : s;
}

// The sender's clock: mostly on by what passed here, give or take 32 ms; else any.
std::uint64_t next_mono(Bytes& in, const Order& o, std::uint64_t now) {
    const std::uint32_t n = in.num<std::uint32_t>();
    if (n % 8 == 0) return n * std::uint64_t{1000000};
    const std::uint64_t on = now - o.last_ms + n / 8 % 64;
    return o.mono + (on > 32 ? on - 32 : 0) * 1000000;
}

float finite(Bytes& in) {
    const unsigned how = in.num<std::uint8_t>();
    if (how < 224) return static_cast<float>(in.num<std::int16_t>()) / (how & 1 ? 100.0f : 1000.0f);
    const float f = in.num<float>();
    return std::isfinite(f) ? f : -0.0f;
}

// One fast slot of the primary's: its last value in display units, and when it came.
struct Slot {
    bool here = false, ever = false;                     // in the last accepted datagram; at any time
    std::uint64_t at = 0;
    double want = 0;
    bool fresh(std::uint64_t now) const { return ever && now - at < CL_STALE_MS; }
};

double held(double v, double lo, double hi) { return v < lo ? lo : v > hi ? hi : v; }

// A slot that did not come keeps the value it had.
template <std::size_t N>
void keep(const Slot (&was)[N], Slot (&is)[N], std::uint64_t now) {
    for (std::size_t i = 0; i < N; ++i) {
        if (is[i].here) {
            is[i].ever = true;
            is[i].at = now;
        } else {
            is[i].want = was[i].want;
        }
    }
}

struct Primary {
    Order order;
    Slot slot[CL_SLOT_COUNT], x[CL_XSLOT_COUNT];
    std::uint64_t drops[CL_STEP_DROPS] = {}, drops2[CL_DROP2_COUNT] = {};
    bool live(std::uint64_t now) const { return order.have && !order.since(now, CL_STALE_MS); }
};

void near(std::int32_t shown, double want) { FZ_CHECK(std::fabs(shown - want) <= 1.0); }

// The step's state at now, slot by slot.
void check(const cl_step& s, const Primary& p, std::uint64_t now) {
    const cl_state& st = s.state;
    FZ_CHECK(s.accepted == p.order.accepted && s.restarts == p.order.restarts);
    FZ_CHECK(std::memcmp(s.drops, p.drops, sizeof p.drops) == 0 && std::memcmp(s.drops2, p.drops2, sizeof p.drops2) == 0);
    const bool live = p.live(now);
    FZ_CHECK(st.mode == (live ? CL_MODE_LIVE : CL_MODE_NO_DATA));
    const std::int32_t v[CL_SLOT_COUNT] = {st.speed_kmh10, st.ax_cms2, st.steer_d10, st.gear, st.hazard, st.ctl_kmh10};
    const std::int32_t x[CL_XSLOT_COUNT] = {st.ay_cms2, st.odo_km, st.trip_hm, st.range_km, st.temp_c, st.engage, st.takeover, st.takeover_s};
    for (int i = 0; i < CL_SLOT_COUNT; ++i) {
        const Slot& w = p.slot[i];
        const bool fresh = live && (i == CL_SLOT_HAZARD ? w.here : w.fresh(now));
        FZ_CHECK(st.present[i] == (live && w.here) && st.fresh[i] == fresh);
        near(v[i], fresh ? w.want : 0);
        FZ_CHECK(fresh || v[i] == 0);
    }
    for (int i = 0; i < CL_XSLOT_COUNT; ++i) {
        const Slot& w = p.x[i];
        const bool fresh = live && w.fresh(now);
        FZ_CHECK(st.xpresent[i] == (live && w.here) && st.xfresh[i] == fresh);
        near(x[i], fresh ? w.want : 0);
        FZ_CHECK(fresh || x[i] == 0);
    }
    FZ_CHECK(st.needle_kmh10 >= 0 && st.needle_kmh10 <= CL_SPEED_KMH10_MAX && (st.fresh[CL_SLOT_V] || st.needle_kmh10 == 0));
}

// A whole primary datagram of either version, then one rule broken or none. The rule goes to *drop, 0 for none.
Datagram primary(Bytes& in, bool v2, const Order& o, Slot (&slot)[CL_SLOT_COUNT], Slot (&x)[CL_XSLOT_COUNT], std::uint64_t now, std::uint64_t* seq, std::uint64_t* mono, int* drop) {
    Datagram d(v2 ? CL_FEED2_BYTES : CL_FEED_BYTES, '\0');
    d.replace(0, 4, v2 ? CL_FEED2_MAGIC : CL_FEED_MAGIC);
    d[4] = v2 ? 2 : 1;
    unsigned flags = in.num<std::uint16_t>() & (v2 ? 0x3FFFu : 0x3Fu);
    if (!(flags & CL_F2_TAKEOVER)) flags &= ~static_cast<unsigned>(CL_F2_TAKEOVER_LEFT);
    if (v2) put<std::uint16_t>(d, 6, static_cast<std::uint16_t>(flags));
    else d[5] = static_cast<char>(flags);
    const unsigned fast = flags & (v2 ? CL_F2_FAST : CL_F_PERIODIC);
    const unsigned how = in.num<std::uint8_t>();
    const std::uint16_t age = fast == 0 ? 0 : how < 200 ? how : in.num<std::uint16_t>();
    put(d, v2 ? 60 : 6, age);
    put(d, 8, *seq = next_seq(in, o));
    put(d, 16, *mono = next_mono(in, o, now));
    const bool old = age > CL_FEED_AGE_MAX_MS;
    // the places of the f32 slots, by slot: v, a_x, steer, ctl_v; and the byte slots
    const std::size_t at[CL_SLOT_COUNT] = {24, 28, 32, v2 ? 64u : 40u, v2 ? 65u : 41u, 36};
    const double unit[CL_SLOT_COUNT] = {36, 100, 10, 0, 0, 36};
    const double top[CL_SLOT_COUNT] = {CL_SPEED_KMH10_MAX, CL_AX_CMS2_ABS_MAX, CL_STEER_D10_ABS_MAX, 0, 0, CL_CTL_KMH10_MAX};
    for (int i = 0; i < CL_SLOT_COUNT; ++i) {
        const bool here = flags >> i & 1u;
        slot[i].here = here && (i == CL_SLOT_HAZARD || !old);
        if (!here) continue;
        if (i == CL_SLOT_GEAR) {
            const std::int8_t g = in.num<std::int8_t>();
            put(d, at[i], g);
            slot[i].want = g;
        } else if (i == CL_SLOT_HAZARD) {
            slot[i].want = d[at[i]] = static_cast<char>(in.num<std::uint8_t>() & 1);
        } else {
            const float f = finite(in);
            put(d, at[i], f);
            const double u = f * unit[i];
            slot[i].want = held(unit[i] == 36 ? std::fabs(u) : u, -top[i], top[i]);
        }
    }
    if (v2) {
        const bool h[CL_XSLOT_COUNT] = {(flags & CL_F2_AY) != 0, (flags & CL_F2_ODO) != 0, (flags & CL_F2_TRIP) != 0, (flags & CL_F2_RANGE) != 0,
                                        (flags & CL_F2_TEMP) != 0, (flags & CL_F2_ENGAGE) != 0, (flags & CL_F2_TAKEOVER) != 0,
                                        (flags & CL_F2_TAKEOVER_LEFT) != 0};
        for (int i = 0; i < CL_XSLOT_COUNT; ++i) x[i].here = h[i] && !(old && (CL_F2_FAST >> (CL_SLOT_COUNT + i) & 1));
        if (h[0]) {
            const float f = finite(in);
            put(d, 40, f);
            x[0].want = held(f * 100.0, -CL_AY_CMS2_ABS_MAX, CL_AY_CMS2_ABS_MAX);
        }
        const std::size_t to[3] = {48, 52, 56};
        const double part[3] = {1000, 100, 1000}, most[3] = {CL_ODO_KM_MAX, CL_TRIP_HM_MAX, CL_RANGE_KM_MAX};
        for (int i = 0; i < 3; ++i)
            if (h[1 + i]) {
                const std::uint32_t u = in.num<std::uint32_t>();
                put(d, to[i], u);
                x[1 + i].want = held(std::floor(u / part[i]), 0, most[i]);
            }
        if (h[4]) {
            const float f = finite(in);
            put(d, 44, f);
            x[4].want = held(f, -CL_TEMP_C_ABS_MAX, CL_TEMP_C_ABS_MAX);
        }
        if (h[5]) x[5].want = d[66] = static_cast<char>(in.num<std::uint8_t>() % 3);
        if (h[6]) x[6].want = d[67] = static_cast<char>(in.num<std::uint8_t>() % 3);
        if (h[7]) {
            const std::uint16_t ms = in.num<std::uint16_t>();
            put(d, 62, ms);
            x[7].want = held(ms / 1000, 0, CL_TAKEOVER_S_MAX);
        }
    } else {
        for (Slot& s : x) s.here = false;
    }

    // One rule broken; a rule this datagram's flags leave no room for stays whole.
    const int rule = in.num<std::uint8_t>() % 40;
    const unsigned with = in.num<std::uint8_t>();
    const char bad = static_cast<char>(with == 0 ? 1 : with);
    const std::uint32_t inf = with & 1 ? 0x7F800000u : 0xFFC00001u;
    *drop = rule;
    switch (rule) {
    case CL_DROP_LENGTH: d.resize(with % 160 == d.size() || (v2 && with % 160 == CL_FEED_BYTES) ? d.size() - 1 : with % 160, '\0'); break;
    case CL_DROP_MAGIC: d[with % 4] = static_cast<char>(d[with % 4] ^ bad); break;
    case CL_DROP_VERSION: d[4] = static_cast<char>(d[4] ^ bad); break;
    case CL_DROP_FLAGS: d[v2 ? 7 : 5] = static_cast<char>(d[v2 ? 7 : 5] | (with & 1 ? 0x40 : 0x80)); break;
    case CL_DROP_RESERVED: d[v2 ? (with % 29 == 0 ? 5 : 67 + with % 29) : 42 + with % 6] = bad; break;
    case CL_DROP_ABSENT: {
        const int i = static_cast<int>(with) % CL_SLOT_COUNT;
        if (flags >> i & 1u) *drop = 0;
        else d[at[i] + (with / 8) % (i == CL_SLOT_GEAR || i == CL_SLOT_HAZARD ? 1 : 4)] = bad;
        break;
    }
    case CL_DROP_AGE:
        if (fast != 0) *drop = 0;
        else d[(v2 ? 60 : 6) + with % 2] = bad;
        break;
    case CL_DROP_NONFINITE: {
        const int i = with & 2 ? CL_SLOT_V : with & 4 ? CL_SLOT_STEER : CL_SLOT_CTL_V;
        if (flags >> i & 1u) put(d, at[i], inf);
        else *drop = 0;
        break;
    }
    case CL_DROP_HAZARD:
        if (flags & CL_F_HAZARD) d[at[CL_SLOT_HAZARD]] = static_cast<char>(with < 2 ? 2 : with);
        else *drop = 0;
        break;
    case CL_DROP_SEQ_ZERO: put(d, 8, std::uint64_t{0}); break;
    case CL_DROP2_ENGAGE:
    case CL_DROP2_TAKEOVER:
        if (flags & (rule == CL_DROP2_ENGAGE ? CL_F2_ENGAGE : CL_F2_TAKEOVER)) d[rule == CL_DROP2_ENGAGE ? 66 : 67] = static_cast<char>(with < 3 ? 3 : with);
        else *drop = 0;
        break;
    case CL_DROP2_LEFT:
        if (!v2 || (flags & CL_F2_TAKEOVER)) *drop = 0;
        else d[7] = static_cast<char>(d[7] | CL_F2_TAKEOVER_LEFT >> 8);
        break;
    default: *drop = 0;
    }
    return d;
}

struct Backup {
    Order order;
    std::uint64_t drops[CL_BACKUP_DROPS] = {};
    bool speed = false, gear = false;
    std::uint16_t age = 0;
    std::int32_t v = 0;
    std::int8_t g = 0;
};

void check(const cl_backup_rx& rx, const Backup& b, std::uint64_t now) {
    const bool live = b.order.have && now - b.order.last_ms + b.age < CL_STALE_MS;
    FZ_CHECK(rx.accepted == b.order.accepted && rx.restarts == b.order.restarts && std::memcmp(rx.drops, b.drops, sizeof b.drops) == 0);
    FZ_CHECK(rx.speed_fresh == (live && b.speed) && rx.gear_fresh == (live && b.gear));
    near(rx.speed_kmh10, rx.speed_fresh ? held(std::fabs(b.v * 0.036), 0, CL_SPEED_KMH10_MAX) : 0);
    FZ_CHECK((rx.speed_fresh || rx.speed_kmh10 == 0) && rx.gear == (rx.gear_fresh ? b.g : 0));
}

Datagram backup(Bytes& in, Backup& b, std::uint64_t now, std::uint64_t* seq, std::uint64_t* mono, int* drop) {
    Datagram d(CL_BACKUP_BYTES, '\0');
    const unsigned flags = in.num<std::uint8_t>();
    d.replace(0, 4, CL_BACKUP_MAGIC);
    d[4] = 1;
    d[5] = static_cast<char>(flags & 3);
    b.speed = flags & 1;
    b.gear = flags & 2;
    b.age = flags & 3 ? flags & 128 ? in.num<std::uint16_t>() : in.num<std::uint8_t>() : 0;
    b.v = b.speed ? flags & 64 ? in.num<std::int32_t>() : in.num<std::int16_t>() : 0;
    b.g = b.gear ? in.num<std::int8_t>() : 0;
    put(d, 6, b.age);
    put(d, 8, *seq = next_seq(in, b.order));
    put(d, 16, *mono = next_mono(in, b.order, now));
    put(d, 24, b.v);
    put(d, 28, b.g);
    const unsigned with = in.num<std::uint8_t>();
    const char bad = static_cast<char>(with == 0 ? 1 : with);
    *drop = in.num<std::uint8_t>() % 24;
    switch (*drop) {
    case CL_BACKUP_DROP_LENGTH: d.resize(with % 64 == CL_BACKUP_BYTES ? 0 : with % 64, '\0'); break;
    case CL_BACKUP_DROP_MAGIC: d[with % 4] = static_cast<char>(d[with % 4] ^ bad); break;
    case CL_BACKUP_DROP_VERSION: d[4] = static_cast<char>(d[4] ^ bad); break;
    case CL_BACKUP_DROP_FLAGS: d[5] = static_cast<char>(d[5] | 4 << with % 6); break;
    case CL_BACKUP_DROP_RESERVED: d[29 + with % 3] = bad; break;
    case CL_BACKUP_DROP_ABSENT:
        if (!b.speed) d[24 + with % 4] = bad;
        else if (!b.gear) d[28] = bad;
        else *drop = 0;
        break;
    case CL_BACKUP_DROP_AGE:
        if (flags & 3) *drop = 0;
        else d[6 + with % 2] = bad;
        break;
    case CL_BACKUP_DROP_SEQ_ZERO: put(d, 8, std::uint64_t{0}); break;
    default: *drop = 0;
    }
    return d;
}

// The primary's run without a gap of CL_STALE_MS, and the first frame that saw it: PRIMARY comes a hold after them. The
// backup's run is the frames' alone: from `stood` on, each found it fresh, none was before the end of the bulb check and none came
// CL_STALE_MS or more after the one before it, `last`.
struct Run {
    std::uint64_t since = 0, seen = 0, boot = 0, stood = 0, last = 0;
    bool stands = false, framed = false, begun = false, primary = false;     // primary: the frame before drew it
};

void check(const cl_view& v, const cl_show& show, const cl_step& step, const Primary& p, Run& r, std::uint64_t now) {
    const cl_state& st = step.state;
    const bool primary = v.source == CL_V_SRC_PRIMARY, backup = v.source == CL_V_SRC_BACKUP;
    if (!r.begun) {
        r.begun = true;
        r.boot = now + CL_MODE_BULB_MS;
        r.last = now;
    }
    FZ_CHECK((v.source == CL_V_SRC_BOOT) == (now < r.boot));
    const bool request = st.xfresh[CL_XSLOT_ENGAGE] && st.xfresh[CL_XSLOT_TAKEOVER] &&
                         (st.engage == CL_ENGAGE_ENDING || (st.engage == CL_ENGAGE_ENGAGED && st.takeover >= 1));
    if (primary) FZ_CHECK(p.live(now) && now >= r.since);
    if (primary && !r.primary && !request) FZ_CHECK(now - std::max(r.since, r.boot) >= CL_MODE_HOLD_MS);
    r.primary = primary;
    if (p.live(now) && now >= r.boot && !r.framed) {
        r.framed = true;
        r.seen = now;
    }
    if (p.live(now) && r.framed && now - r.seen >= CL_MODE_HOLD_MS) FZ_CHECK(primary);
    if (!show.backup.speed_fresh || now < r.boot || now - r.last >= CL_STALE_MS) r.stands = false;
    else if (!r.stands) r.stands = true, r.stood = now;
    r.last = now;
    // A request brought PRIMARY before its hold: `waits` when that is sure, `held` when the hold is surely met.
    const bool waits = primary && now - std::max(r.since, r.boot) < CL_MODE_HOLD_MS, held = r.framed && now - r.seen >= CL_MODE_HOLD_MS;
    const bool stands_in = primary && !held && r.stands && now - r.stood >= CL_MODE_HOLD_MS;
    if (waits) FZ_CHECK(!(v.valid & CL_VF_SPEED) || v.speed_backup);
    if (waits) FZ_CHECK(!(v.valid & CL_VF_GEAR) || v.gear_backup);
    if (waits && stands_in) FZ_CHECK((v.valid & CL_VF_SPEED) && (!show.backup.gear_fresh || (v.valid & CL_VF_GEAR)));
    if (!primary && !backup) FZ_CHECK((v.valid & ~CL_VF_CLOCK) == 0 && v.hazard == 0 && v.drive == CL_V_DRIVE_MANUAL);
    if (backup) FZ_CHECK(show.backup.speed_fresh && (v.valid & (CL_VF_SET | CL_VF_AX | CL_VF_AY | CL_VF_STEER | CL_VF_ODO | CL_VF_TRIP | CL_VF_RANGE | CL_VF_TEMP)) == 0);
    if (v.valid & CL_VF_SPEED) {
        if (v.speed_backup) FZ_CHECK(show.backup.speed_fresh && v.speed_kmh10 == show.backup.speed_kmh10 && (backup || v.chip == CL_V_CHIP_E05 || stands_in));
        else FZ_CHECK(primary && st.fresh[CL_SLOT_V] && v.speed_kmh10 == st.speed_kmh10);
    }
    if (v.valid & CL_VF_GEAR) FZ_CHECK(v.gear_backup ? show.backup.gear_fresh && v.gear == show.backup.gear && (backup || v.chip == CL_V_CHIP_E05 || stands_in) : primary && st.fresh[CL_SLOT_GEAR] && v.gear == st.gear);
    if (v.valid & CL_VF_STEER) FZ_CHECK(primary && st.fresh[CL_SLOT_STEER] && v.steer_d10 == st.steer_d10);
    if (v.drive == CL_V_DRIVE_AUTO)
        FZ_CHECK(primary && st.xpresent[CL_XSLOT_ENGAGE] && st.engage == CL_ENGAGE_ENGAGED && st.xfresh[CL_XSLOT_TAKEOVER] && st.takeover == 0);
    if (primary && st.xfresh[CL_XSLOT_ENGAGE] && st.engage != CL_ENGAGE_MANUAL && st.xpresent[CL_XSLOT_TAKEOVER] && st.takeover == 2)
        FZ_CHECK(v.drive == CL_V_DRIVE_TO2);
    if (v.valid & CL_VF_TAKEOVER)
        FZ_CHECK((v.drive == CL_V_DRIVE_TO1 || v.drive == CL_V_DRIVE_TO2) && st.xfresh[CL_XSLOT_TAKEOVER_LEFT] && v.takeover_s == st.takeover_s);
    if (v.hazard) FZ_CHECK(st.present[CL_SLOT_HAZARD] && st.hazard == 1);
    if ((primary || backup) && p.live(now) && st.present[CL_SLOT_HAZARD] && st.hazard == 1) FZ_CHECK(v.hazard == 1);
    FZ_CHECK(show.mode.anim_q <= CL_MODE_ANIM_ONE);
}

}  // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    Bytes in(data, size);
    cl_step step;
    cl_show show;
    cl_view view;
    Primary p;
    Backup b;
    Run run;
    std::uint64_t now = 1000, gap = 0;
    cl_step_init(&step);
    cl_show_init(&show, nullptr, 0);
    while (in.left() != 0) {
        const unsigned kind = in.num<std::uint8_t>();
        const unsigned dt = in.num<std::uint16_t>();
        now += kind & 128 ? dt : dt % 256;
        cl_tick(&step, now);
        cl_backup_rx_tick(&show.backup, now);
        if (kind % 4 < 2) {
            Primary next = p;
            std::uint64_t seq = 0, mono = 0;
            int drop = 0;
            const Datagram d = primary(in, kind % 4 == 1, p.order, next.slot, next.x, now, &seq, &mono, &drop);
            const std::uint64_t since = cl_step_since_accepted(&step);
            const int r = cl_feed_step(&step, now, reinterpret_cast<const unsigned char*>(d.data()), d.size());
            const bool v1_way = kind % 4 == 0 || drop == CL_DROP_LENGTH || drop == CL_DROP_MAGIC;
            if (drop != 0 && v1_way) {
                const int said = kind % 4 == 1 ? CL_DROP_LENGTH : drop;          // a QCF2 of a wrong length or magic is no v1 either
                FZ_CHECK(r == said);
                ++p.drops[said];
            } else if (drop != 0) {
                FZ_CHECK(r == CL_STEP_DROP2);
                ++p.drops2[drop];
            } else {
                const bool gone = !p.live(now);
                if (!next.order.take(now, seq, mono)) {
                    FZ_CHECK(r == CL_DROP_ORDER);
                    ++p.drops[CL_DROP_ORDER];
                } else {
                    FZ_CHECK(r == CL_FEED_OK);
                    keep(p.slot, next.slot, now);
                    keep(p.x, next.x, now);
                    p = next;
                    if (gone) run.since = now, run.framed = false;
                    if (since > gap) gap = since;
                }
            }
        } else if (kind % 4 == 2) {
            Backup next = b;
            std::uint64_t seq = 0, mono = 0;
            int drop = 0;
            const Datagram d = backup(in, next, now, &seq, &mono, &drop);
            const int r = cl_backup_rx_step(&show.backup, now, reinterpret_cast<const unsigned char*>(d.data()), d.size());
            if (drop == 0 && !next.order.take(now, seq, mono)) drop = CL_BACKUP_DROP_ORDER;
            FZ_CHECK(r == drop);
            if (drop != 0) ++b.drops[drop];
            else b = next;
        }
        check(step, p, now);
        check(show.backup, b, now);
        if (kind & 64) {
            cl_show_step(&show, &step, gap, static_cast<int>(dt % 1441) - 1, now, &view);
            gap = 0;
            check(view, show, step, p, run, now);
        }
    }
    return 0;
}
