"""Instrument cluster mode logic: cl_mode, the source and drive states (sdv/cluster).

What is tested, and how:

- The transition table. Each row (S1 to S13, D1 to D11, H1, H2, R1, Q1, Q2, E1 to E5) has scenarios in clmode.py, whose
  names begin with the row's id; WANT below holds what the table asks for at the steps that matter, written by hand, with
  the step just before each time bound beside the step on it. They are held on the reference (clmode.Mode) and on the C.
- The vectors. tests/fixtures/cluster/mode-vectors.txt holds every scenario's inputs and whole output, step by step. It
  fails when stale, and the C gives every output line of it.
- The properties, over seeded random sequences of inputs made as the feed step makes them (late, lost and refused
  datagrams, slots that come and go, steps from one millisecond to seconds apart), on the C, which agrees with the
  reference on each: no value drawn in BOOT or NO DATA; a value's source fresh at that very step; a primary silent for
  CL_STALE_MS anywhere since the last step is not PRIMARY; one late step, over a long silence or over a feed that never
  stopped, gives the source many small ones give; a takeover request, the hazard and the speed are out in the step that has
  them, whatever the animation does; one card at a time, by its precedence, and always one under NO DATA. A failure prints
  the sequence.
- The policy's bit, on the same sequences: the C agrees with the reference; the alert is the red request's alone; every
  other output is what it is without the bit.
- The real feed step in front of it: QCF2 and QCF1 datagrams through cl_step.c into cl_mode_step.
- The file itself: C99, integers only, no clock, socket, file or static state, and built with no warning, at -O0, at -O2
  and under the sanitizers where gcc links them.

Nothing here is a result: every value is simulated and every number a design value of sdv/cluster.

What this does NOT show: that a display shows any of it (the view and the renderer are not here), a backup source or the
link's state on a board, any timing, and any safety property: the cluster judges nothing.

The C half needs gcc on Linux (WSL Ubuntu-24.04 or CI's tooling job); without it those tests skip, and under
SDV_REQUIRE_GEN=1 they fail instead. The sanitizer build alone skips where gcc does not link and run it.
"""
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
VECTORS = HERE / "fixtures" / "cluster" / "mode-vectors.txt"
REQUIRE_ENV = "SDV_REQUIRE_GEN"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clfeed as cf  # noqa: E402
import clmode as cm  # noqa: E402

sys.dont_write_bytecode = _saved

ROWS = (["S%d" % i for i in range(1, 14)] + ["D%d" % i for i in range(1, 12)] + ["H1", "H2", "R1", "Q1", "Q2"]
        + ["E%d" % i for i in range(1, 6)])
BOOT, NO_DATA, PRIMARY, BACKUP = range(4)
MANUAL, AUTO, TO1, TO2 = range(4)
NONE, FROM_P, FROM_B = range(3)
E01, E02, E04 = 1, 2, 3                         # the cards
C01, C02, C03, C05 = 1, 2, 4, 8                 # the chips
M_V, M_AX, M_STEER, M_GEAR, M_HAZARD, M_CTL, M_AY, M_ODO, M_TRIP, M_RANGE, M_TEMP = (1 << i for i in range(11))
M_AP = 1 << 11
STALE = 500

# Each scenario's hand-written demands: the step's time, and what the table asks of the output there.
WANT = {
    "S1-bulb-check": {
        0: dict(source=BOOT, speed_src=NONE, gear_src=NONE, card=0, chips=0, hazard=0, missing=0, qm=0),
        1200: dict(source=BOOT, speed_src=NONE, gear_src=NONE, card=0, chips=0, hazard=0, missing=0, qm=0)},
    "S1-any-clock": {900000: dict(source=BOOT), 901499: dict(source=BOOT), 901500: dict(source=NO_DATA)},
    "S2-boot-ends-in-no-data": {1499: dict(source=BOOT, card=0), 1500: dict(source=NO_DATA, speed_src=NONE, card=E01)},
    "S2-never-straight-to-a-value": {9000: dict(source=NO_DATA), 9400: dict(source=NO_DATA), 9999: dict(source=NO_DATA),
                                     10000: dict(source=PRIMARY)},
    "S3-fresh-in-boot-counts-for-nothing": {1499: dict(source=BOOT), 2499: dict(source=NO_DATA, speed_src=NONE),
                                            2500: dict(source=PRIMARY, speed_src=FROM_P)},
    "S3-a-datagram-of-boot-begins-no-hold": {2490: dict(source=NO_DATA), 2500: dict(source=PRIMARY)},
    "S4-primary-after-the-hold": {
        2999: dict(source=NO_DATA, speed_src=NONE, card=E01),
        3000: dict(source=PRIMARY, speed_src=FROM_P, gear_src=FROM_P, drive=MANUAL, card=0, chips=0)},
    "S4-the-hold-begins-at-the-datagram": {2989: dict(source=NO_DATA), 2990: dict(source=PRIMARY)},
    "S3-a-late-step-ends-boot-at-its-time": {1200: dict(source=BOOT), 1550: dict(source=NO_DATA), 2519: dict(source=NO_DATA),
                                             2520: dict(source=PRIMARY)},
    "S4-the-hold-goes-on-in-a-late-step": {2000: dict(source=NO_DATA), 2999: dict(source=NO_DATA, card=E01),
                                           3000: dict(source=PRIMARY, speed_src=FROM_P)},
    "S4-a-break-begins-the-hold-again": {3000: dict(source=NO_DATA), 3599: dict(source=NO_DATA), 3600: dict(source=PRIMARY)},
    "S5-backup-after-the-hold": {
        2999: dict(source=NO_DATA, speed_src=NONE),
        3000: dict(source=BACKUP, speed_src=FROM_B, gear_src=FROM_B, card=0, chips=C01, missing=0)},
    "S5-a-fresh-primary-holds-the-backup-off": {2600: dict(source=NO_DATA), 3399: dict(source=NO_DATA),
                                                3400: dict(source=PRIMARY)},
    "S5-a-backup-with-no-speed-is-none": {4000: dict(source=NO_DATA, gear_src=NONE)},
    "S6-primary-wins-on-entry": {2499: dict(source=NO_DATA), 2500: dict(source=PRIMARY, speed_src=FROM_P)},
    "S7-primary-lost-backup-there": {
        2999: dict(source=PRIMARY, drive=AUTO, speed_src=FROM_P),
        3000: dict(source=BACKUP, drive=MANUAL, anim_q=0, speed_src=FROM_B, gear_src=FROM_B, chips=C01)},
    "S7-the-hold-met-between-two-steps": {2001: dict(source=NO_DATA), 2501: dict(source=BACKUP, speed_src=FROM_B)},
    "S7-the-hold-not-met-between-two-steps": {2000: dict(source=NO_DATA), 2500: dict(source=NO_DATA)},
    "S7-the-hold-met-by-datagrams-between-two-steps": {2400: dict(source=NO_DATA), 3100: dict(source=BACKUP, speed_src=FROM_B)},
    "S7-the-hold-not-met-by-datagrams-between-two-steps": {2400: dict(source=NO_DATA), 3100: dict(source=NO_DATA)},
    "S8-primary-lost-no-backup": {
        2999: dict(source=PRIMARY, drive=AUTO),
        3000: dict(source=NO_DATA, drive=MANUAL, anim_q=0, speed_src=NONE, gear_src=NONE, card=E01, chips=0)},
    "S8-a-long-step-over-a-silence": {3100: dict(source=NO_DATA, speed_src=NONE, card=E01), 4099: dict(source=NO_DATA),
                                      4100: dict(source=PRIMARY)},
    "S8-the-shortest-silence": {2999: dict(source=PRIMARY), 3499: dict(source=NO_DATA)},
    "S8-a-silence-between-two-fresh-steps": {2900: dict(source=PRIMARY), 3050: dict(source=NO_DATA)},
    "S8-a-late-step-over-an-unbroken-feed": {3540: dict(source=PRIMARY, card=0, chips=0, speed_src=FROM_P),
                                             4140: dict(source=PRIMARY, card=0, chips=0, speed_src=FROM_P)},
    "S9-return-needs-the-hold": {4000: dict(source=BACKUP, speed_src=FROM_B), 4999: dict(source=BACKUP),
                                 5000: dict(source=PRIMARY, speed_src=FROM_P, chips=0)},
    "S9-one-good-frame-does-not-return": {4000: dict(source=BACKUP), 5000: dict(source=BACKUP)},
    "S10-both-lost": {3400: dict(source=BACKUP), 3500: dict(source=NO_DATA, speed_src=NONE, gear_src=NONE, card=E01)},
    "S11-backup-lost-in-the-primary-s-hold": {4400: dict(source=NO_DATA, speed_src=NONE), 4999: dict(source=NO_DATA),
                                              5000: dict(source=PRIMARY)},
    "S12-a-restart-keeps-nothing": {2500: dict(source=PRIMARY, hazard=1), 2540: dict(source=BOOT, speed_src=NONE, hazard=0),
                                    4039: dict(source=BOOT), 4040: dict(source=NO_DATA)},
    "D1-engaged": {2500: dict(drive=AUTO, anim_q=0), 3000: dict(drive=AUTO, anim_q=500), 3500: dict(drive=AUTO, anim_q=1000),
                   3900: dict(drive=AUTO, anim_q=1000)},
    "D1-the-feed-v1-stays-manual": {2500: dict(drive=MANUAL, chips=0), 4000: dict(drive=MANUAL, anim_q=0, chips=0, missing=0)},
    "D2-level-1": {3500: dict(drive=TO1, anim_q=1000, countdown=1), 3900: dict(drive=TO1, anim_q=600),
                   4500: dict(drive=TO1, anim_q=0)},
    "D2-ending": {3500: dict(drive=TO1, anim_q=1000)},
    "D2-ending-with-a-time-of-level-0": {3500: dict(drive=TO1, countdown=0), 3540: dict(drive=TO1, countdown=1)},
    "D3-level-2-from-auto": {3500: dict(drive=TO2, anim_q=0, countdown=1)},
    "D3-level-2-from-takeover-1": {3700: dict(drive=TO1, anim_q=800), 3740: dict(drive=TO2, anim_q=0)},
    "D4-takeover-1-stays": {4500: dict(drive=TO1, anim_q=0, countdown=1), 4900: dict(drive=TO1, anim_q=0, countdown=1),
                            5000: dict(drive=TO1, countdown=0)},
    "D4-a-time-that-came-with-no-level": {3500: dict(drive=TO1, countdown=1), 3540: dict(drive=TO1, countdown=0, missing=0)},
    "D5-back-to-engaged": {3700: dict(drive=TO1, anim_q=800), 3740: dict(drive=AUTO, anim_q=760), 3840: dict(drive=AUTO, anim_q=860)},
    "D6-manual-from-takeover-1": {3700: dict(drive=TO1, anim_q=800), 3740: dict(drive=MANUAL, anim_q=0, countdown=0)},
    "D6-manual-from-takeover-2": {3500: dict(drive=TO2), 3540: dict(drive=MANUAL, anim_q=0, missing=0)},
    "D6-takeover-2-stands-until-manual": {
        3500: dict(drive=TO2, countdown=1), 3540: dict(drive=TO2, countdown=0), 3580: dict(drive=TO2, countdown=0),
        3600: dict(drive=TO2, countdown=1), 3620: dict(drive=MANUAL, countdown=0)},
    "D7-manual-from-auto": {3500: dict(drive=MANUAL, anim_q=1000), 3900: dict(drive=MANUAL, anim_q=600), 4500: dict(anim_q=0)},
    "S13-a-level-1-request-ends-the-hold-from-no-data": {
        1900: dict(source=NO_DATA), 2000: dict(source=PRIMARY, drive=TO1, speed_src=NONE, gear_src=NONE, missing=M_V | M_GEAR),
        2999: dict(source=PRIMARY, drive=TO1, speed_src=NONE, gear_src=NONE), 3000: dict(speed_src=FROM_P, gear_src=FROM_P, missing=0)},
    "S13-a-level-2-request-ends-the-hold-from-no-data": {
        1900: dict(source=NO_DATA), 2000: dict(source=PRIMARY, drive=TO2, speed_src=NONE, gear_src=NONE, missing=M_V | M_GEAR),
        2999: dict(source=PRIMARY, drive=TO2, speed_src=NONE, gear_src=NONE), 3000: dict(speed_src=FROM_P, gear_src=FROM_P, missing=0)},
    "S13-an-ending-ends-the-hold-from-no-data": {
        1900: dict(source=NO_DATA), 2000: dict(source=PRIMARY, drive=TO1, speed_src=NONE, gear_src=NONE, missing=M_V | M_GEAR),
        2999: dict(source=PRIMARY, drive=TO1, speed_src=NONE, gear_src=NONE), 3000: dict(speed_src=FROM_P, gear_src=FROM_P, missing=0)},
    "S13-a-level-1-request-ends-the-hold-from-the-backup": {
        3600: dict(source=BACKUP, drive=MANUAL), 4000: dict(source=PRIMARY, drive=TO1, speed_src=FROM_B, gear_src=FROM_B, missing=0),
        4999: dict(drive=TO1, speed_src=FROM_B), 5000: dict(drive=TO1, speed_src=FROM_P, gear_src=FROM_P)},
    "S13-a-level-2-request-ends-the-hold-from-the-backup": {
        3600: dict(source=BACKUP, drive=MANUAL), 4000: dict(source=PRIMARY, drive=TO2, speed_src=FROM_B, gear_src=FROM_B, missing=0),
        4999: dict(drive=TO2, speed_src=FROM_B), 5000: dict(drive=TO2, speed_src=FROM_P, gear_src=FROM_P)},
    "S13-an-ending-ends-the-hold-from-the-backup": {
        3600: dict(source=BACKUP, drive=MANUAL), 4000: dict(source=PRIMARY, drive=TO1, speed_src=FROM_B, gear_src=FROM_B, missing=0),
        4999: dict(drive=TO1, speed_src=FROM_B), 5000: dict(drive=TO1, speed_src=FROM_P, gear_src=FROM_P)},
    "S13-two-old-datagrams-with-a-request-bring-no-speed": {
        2000: dict(source=PRIMARY, drive=TO2, speed_src=NONE, gear_src=NONE), 2100: dict(drive=TO2, speed_src=NONE, gear_src=NONE),
        2599: dict(drive=TO2, speed_src=NONE, gear_src=NONE), 2600: dict(source=NO_DATA, drive=MANUAL, speed_src=NONE)},
    "S13-a-request-beside-a-backup-that-has-not-held": {
        2400: dict(source=PRIMARY, drive=TO2, speed_src=NONE), 2999: dict(speed_src=NONE), 3000: dict(speed_src=FROM_B, gear_src=FROM_B),
        3399: dict(speed_src=FROM_B, chips=0), 3400: dict(speed_src=FROM_P, chips=0), 3900: dict(speed_src=FROM_B, chips=C05)},
    "S13-a-request-that-comes-in-the-hold": {2300: dict(source=NO_DATA, drive=MANUAL), 2340: dict(source=PRIMARY, drive=TO1)},
    "S13-no-request-no-short-way": {2400: dict(source=NO_DATA), 2480: dict(source=NO_DATA), 2560: dict(source=NO_DATA),
                                    2999: dict(source=NO_DATA), 3000: dict(source=PRIMARY, drive=AUTO)},
    "S13-a-request-waits-for-the-bulb-check": {1499: dict(source=BOOT, drive=MANUAL), 1500: dict(source=PRIMARY, drive=TO2)},
    "S13-a-lost-feed-s-request-opens-nothing": {2999: dict(source=PRIMARY, drive=TO2), 3000: dict(source=NO_DATA, drive=MANUAL),
                                                3040: dict(source=NO_DATA, drive=MANUAL)},
    "D8-engaged-is-the-last-datagram-s": {3540: dict(drive=AUTO, missing=0), 3600: dict(drive=MANUAL, anim_q=0, missing=M_AP, chips=C03),
                                          3640: dict(drive=MANUAL, missing=M_AP), 3680: dict(drive=AUTO, missing=0)},
    "D8-takeover-2-stands-when-the-engagement-is-not-sent": {3540: dict(drive=TO2), 3580: dict(drive=TO2, missing=0), 4039: dict(drive=TO2),
                                                             4040: dict(drive=MANUAL, missing=M_AP)},
    "D8-engagement-stale": {3100: dict(drive=AUTO, chips=0),
                            3300: dict(drive=MANUAL, anim_q=0, chips=C03, missing=M_AP, source=PRIMARY),
                            3600: dict(drive=MANUAL, chips=C03, missing=M_AP),
                            4000: dict(drive=MANUAL, chips=C03, missing=M_AP), 4040: dict(drive=MANUAL, chips=0, missing=0)},
    "D8-from-takeover-1": {3700: dict(drive=TO1), 4199: dict(drive=TO1), 4200: dict(drive=MANUAL, anim_q=0, missing=M_AP)},
    "D8-from-takeover-2": {4199: dict(drive=TO2), 4200: dict(drive=MANUAL, anim_q=0, missing=M_AP)},
    "D8-engaged-with-no-level": {3540: dict(drive=MANUAL, anim_q=0, missing=M_AP), 3580: dict(drive=AUTO, anim_q=0, missing=0)},
    "D8-engaged-with-no-level-from-the-start": {2500: dict(drive=MANUAL, missing=M_AP, chips=C03)},
    "D8-a-stale-level-is-never-guessed": {2500: dict(drive=AUTO), 2900: dict(drive=MANUAL, missing=M_AP),
                                          3500: dict(drive=MANUAL, missing=M_AP), 3700: dict(drive=MANUAL, missing=M_AP)},
    "D9-takeover-2-leaves-with-the-source": {2999: dict(drive=TO2), 3000: dict(source=BACKUP, drive=MANUAL, anim_q=0, countdown=0,
                                                                                card=0, missing=0)},
    "D10-takeover-1-at-once": {2500: dict(drive=TO1, anim_q=0), 2900: dict(drive=TO1, anim_q=0)},
    "D10-takeover-2-at-once": {2500: dict(drive=TO2, anim_q=0)},
    "D10-takeover-1-while-the-layout-returns": {3540: dict(drive=MANUAL, anim_q=960), 3580: dict(drive=TO1, anim_q=0)},
    "D10-ending-from-manual": {2500: dict(drive=TO1, anim_q=0)},
    "D11-the-edges-flash-at-a-request": {
        3500: dict(drive=TO2, dark=0), 3749: dict(dark=0), 3750: dict(drive=TO2, dark=1), 3999: dict(dark=1), 4000: dict(dark=0),
        4249: dict(dark=0), 4250: dict(dark=1), 6249: dict(dark=0), 6250: dict(dark=1), 6499: dict(dark=1), 6500: dict(dark=0),
        6750: dict(drive=TO2, dark=0)},
    "D11-a-new-request-while-the-last-one-stands": {6700: dict(drive=TO2, dark=0), 7200: dict(drive=TO2, dark=0),
                                                    7300: dict(drive=TO2, dark=0), 7550: dict(drive=TO2, dark=1)},
    "D11-steady-without-the-value": {3750: dict(drive=TO2, dark=0), 4250: dict(drive=TO2, dark=0)},
    "H1-hazard-on": {2500: dict(hazard=0), 2540: dict(hazard=1)},
    "H1-hazard-under-backup": {3000: dict(source=BACKUP, hazard=0), 4000: dict(source=BACKUP, hazard=1)},
    "H2-hazard-zero": {2540: dict(hazard=1), 2580: dict(hazard=0, missing=0)},
    "H2-hazard-absent": {2540: dict(hazard=1), 2580: dict(hazard=0, missing=M_HAZARD, chips=C03)},
    "H2-hazard-under-no-data": {2499: dict(source=NO_DATA, hazard=0), 2500: dict(source=PRIMARY, hazard=1),
                                3000: dict(source=NO_DATA, hazard=0)},
    "R1-reverse": {3500: dict(reverse=0, anim_q=1000), 3540: dict(reverse=1, anim_q=0, drive=AUTO),
                   3580: dict(reverse=1, anim_q=0), 3620: dict(reverse=0, anim_q=40), 3660: dict(reverse=0, anim_q=80)},
    "R1-a-stale-gear-is-no-reverse": {2540: dict(reverse=1), 3039: dict(reverse=1),
                                      3040: dict(reverse=0, gear_src=NONE, missing=M_GEAR)},
    "R1-the-backup-s-gear": {3000: dict(source=BACKUP, reverse=1), 3040: dict(source=BACKUP, reverse=0, gear_src=NONE, missing=0)},
    "R1-the-drawn-gear-under-e05": {3039: dict(reverse=0), 3040: dict(reverse=1, gear_src=FROM_B, chips=C05)},
    "Q1-qm-lost": {2500: dict(qm=1), 2540: dict(qm=0, source=PRIMARY, speed_src=FROM_P, card=0, chips=0)},
    "Q2-qm-back-after-the-hold": {2499: dict(qm=0), 2500: dict(qm=1), 2540: dict(qm=0), 3599: dict(qm=0), 3600: dict(qm=1)},
    "E1-rejected-with-none-accepted": {3000: dict(source=NO_DATA, card=E01), 3040: dict(card=E01), 3041: dict(card=E02),
                                       3400: dict(card=E02), 3840: dict(card=E02), 3900: dict(card=E01)},
    "E1-an-accepted-one-begins-it-again": {3300: dict(source=NO_DATA, card=E01), 3340: dict(card=E01), 3341: dict(card=E02)},
    "E1-an-accepted-one-in-the-first-refusal-s-ms": {3040: dict(source=NO_DATA, card=E01), 3041: dict(card=E01), 3100: dict(card=E01),
                                                     3101: dict(card=E02)},
    "E1-rejects-apart-are-no-run": {2700: dict(card=E01), 3200: dict(card=E01), 3700: dict(card=E01)},
    "E1-a-chip-under-the-backup": {3040: dict(source=BACKUP, card=0, chips=C01), 3041: dict(source=BACKUP, card=0, chips=C02)},
    "E2-link-down-on-top": {2540: dict(source=PRIMARY, card=E04), 3041: dict(source=NO_DATA, card=E04),
                            3080: dict(card=E02)},
    "E2-link-down-under-the-backup": {3000: dict(source=BACKUP, card=E04, chips=0, speed_src=FROM_B)},
    "E3-each-field-by-name": {2500: dict(missing=0, chips=0), 2999: dict(missing=0),
                              3000: dict(source=PRIMARY, missing=M_V | M_AX | M_STEER | M_GEAR, chips=C03, card=0,
                                         speed_src=NONE, gear_src=NONE)},
    "E3-a-field-once-there": {2500: dict(missing=0),
                              3000: dict(missing=M_CTL | M_AY | M_ODO | M_TRIP | M_RANGE | M_TEMP, chips=C03)},
    "E3-a-field-of-the-stay-before": {2500: dict(missing=0), 3000: dict(source=NO_DATA, missing=0),
                                      4100: dict(source=PRIMARY, missing=0, chips=0)},
    "E4-the-speeds-disagree": {3039: dict(chips=0, speed_src=FROM_P, gear_src=FROM_P),
                               3040: dict(chips=C05, speed_src=FROM_B, gear_src=FROM_B, source=PRIMARY, card=0)},
    "E4-within-the-tolerance": {4000: dict(chips=0, speed_src=FROM_P)},
    "E4-one-above-the-tolerance": {2999: dict(chips=0), 3000: dict(chips=C05, speed_src=FROM_B)},
    "E4-below-by-one-more": {2999: dict(chips=0), 3000: dict(chips=C05, speed_src=FROM_B)},
    "E4-the-gears-disagree": {2999: dict(chips=0), 3000: dict(chips=C05, gear_src=FROM_B)},
    "E4-a-short-disagreement": {2900: dict(chips=0), 3040: dict(chips=0), 3400: dict(chips=0), 3500: dict(chips=0)},
    "E4-no-backup-no-disagreement": {3000: dict(chips=C05), 3040: dict(chips=0, speed_src=FROM_P)},
    "E5-agreement-for-the-hold": {3000: dict(chips=C05), 4039: dict(chips=C05, speed_src=FROM_B),
                                  4040: dict(chips=0, speed_src=FROM_P, gear_src=FROM_P)},
    "E5-a-missing-primary-speed-is-no-agreement": {4800: dict(chips=C05, speed_src=FROM_B, missing=0)},
    "E5-a-missing-primary-gear-is-no-agreement": {4800: dict(chips=C05, gear_src=FROM_B, missing=0)},
}


def scenario(name):
    return dict(cm.scenarios())[name]


def out_at(steps, outs, t):
    hits = [o for s, o in zip(steps, outs) if s is not None and s[0] == t]
    assert len(hits) == 1, "%d steps at %d" % (len(hits), t)
    return hits[0]


def check_want(name, steps, outs):
    for t, want in WANT[name].items():
        got = out_at(steps, outs, t)
        for field, value in want.items():
            assert getattr(got, field) == value, "%s at %d: %s is %d, want %d (%s)" % (
                name, t, field, getattr(got, field), value, cm.out_line(got))


# ============================================================ the reference and the vectors

def test_the_design_values():
    assert (cm.BULB_MS, cm.HOLD_MS, cm.STALE_MS, cm.E05_MS, cm.ANIM_MS, cm.ANIM_ONE) == (1500, 1000, 500, 500, 1000, 1000)
    assert (cm.E05_TOL_KMH10, cm.E05_TOL_PCT) == (50, 5)
    assert (cm.ALERT_MS, cm.ALERT_HALF_MS) == (3000, 250) and cm.ALERT_MS % (2 * cm.ALERT_HALF_MS) == 0


def test_every_row_of_the_table_has_a_scenario_and_every_scenario_a_hand_written_demand():
    names = [n for n, _s in cm.scenarios()]
    assert len(set(names)) == len(names)
    assert {n.split("-")[0] for n in names} == set(ROWS)
    assert set(names) == set(WANT)


@pytest.mark.parametrize("name", sorted(WANT))
def test_the_reference_keeps_the_table(name):
    steps = scenario(name)
    check_want(name, steps, cm.run(steps))


def test_the_vectors_are_current():
    data = VECTORS.read_bytes()
    assert b"\r" not in data
    assert data == cm.vectors_text().encode("ascii"), (
        "rewrite: python3 -B sdv/cluster/clmode.py vectors tests/fixtures/cluster/mode-vectors.txt")


def test_the_command_line_writes_and_checks_the_vectors(tmp_path, capsys):
    out = tmp_path / "v.txt"
    assert cm.main(["vectors", str(out)]) == 0 and out.read_bytes() == VECTORS.read_bytes()
    assert cm.main(["check", str(out)]) == 0
    out.write_bytes(out.read_bytes() + b"x\n")
    assert cm.main(["check", str(out)]) == 1
    assert cm.main([]) == 2 and cm.main(["check"]) == 2
    capsys.readouterr()


def read_vectors():
    lines = VECTORS.read_text(encoding="ascii").split("\n")
    assert lines[0] == "clmode-vectors 1" and lines[1] == "in\t" + cm.IN_FIELDS and lines[2] == "out\t" + cm.OUT_FIELDS
    assert lines[-1] == ""
    vecs, name = {}, None
    for ln in lines[3:-1]:
        if ln.startswith("scenario\t"):
            name = ln.split("\t")[1]
            vecs[name] = ([], [])
        else:
            a, b = ln.split("\t")
            vecs[name][0].append(a)
            vecs[name][1].append(b)
    return vecs


def test_the_vector_file_names_every_row():
    assert {n.split("-")[0] for n in read_vectors()} == set(ROWS)


# ============================================================ the C

CFLAGS = ("-std=c99", "-Wall", "-Wextra", "-ffp-contract=off")       # the design's
STRICT = ("-Werror", "-Wpedantic")
SAN = ("-O1", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")

# `steps`: one step's inputs per line (cm.IN_FIELDS) or `restart`; prints cm.OUT_FIELDS. Each step is made twice from the
# same mode, and a second result that differs ends the run: the function keeps nothing of its own. `feed`: `NOW HEX` or
# `NOW -` per line, the datagram through cl_feed_step (or none, through cl_tick), then one step on what cl_step holds and
# the gap kept as cl_mode.h asks; `NOW +HEX` takes the datagram and makes no step.
DRIVER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "cl_mode.h"
#include "cl_state.h"
#include "cl_step.h"

static void bits(const char *s, uint8_t *to, int n)
{
	int i;

	for (i = 0; i < n; i++)
		to[i] = (uint8_t)(s[i] - '0');
}

static void text(char *to, size_t n, const cl_mode *m)
{
	snprintf(to, n, "%d %d %d %d %d %d %d %d %d %d %d %d %d", m->source, m->drive, m->anim_q, m->hazard, m->reverse, m->qm,
			m->card, m->chips, m->missing, m->speed_src, m->gear_src, m->countdown, m->dark);
}

static int step(cl_mode *m, const cl_mode_in *in, uint64_t now)
{
	cl_mode a = cl_mode_step(*m, in, now), b = cl_mode_step(*m, in, now);
	char ta[200], tb[200];

	text(ta, sizeof ta, &a);
	text(tb, sizeof tb, &b);
	if (strcmp(ta, tb) != 0)
		return 3;
	puts(ta);
	*m = a;
	return 0;
}

static int cmd_steps(void)
{
	char line[400], p[16], f[16], xp[16], xf[16];
	cl_mode m;

	cl_mode_init(&m);
	while (fgets(line, sizeof line, stdin)) {
		cl_mode_in in;
		uint64_t now;
		int64_t acc, rej, gap;
		int mode, speed, gear, hazard, engage, takeover, bsf, bspeed, bgf, bgear, qm, link, policy;

		if (strncmp(line, "restart", 7) == 0) {
			cl_mode_init(&m);
			puts("restart");
			continue;
		}
		if (sscanf(line, "%" SCNu64 " %d %" SCNd64 " %" SCNd64 " %" SCNd64 " %15s %15s %d %d %d %15s %15s %d %d %d %d %d %d %d %d %d",
				&now, &mode, &acc, &rej, &gap, p, f, &speed, &gear, &hazard, xp, xf, &engage, &takeover, &bsf, &bspeed,
				&bgf, &bgear, &qm, &link, &policy) != 21)
			return 2;
		memset(&in, 0, sizeof in);
		in.primary.mode = (uint8_t)mode;
		in.since_accepted_ms = acc < 0 ? CL_STEP_NEVER : (uint64_t)acc;
		in.since_rejected_ms = rej < 0 ? CL_STEP_NEVER : (uint64_t)rej;
		in.longest_gap_ms = (uint64_t)gap;
		bits(p, in.primary.present, CL_SLOT_COUNT);
		bits(f, in.primary.fresh, CL_SLOT_COUNT);
		bits(xp, in.primary.xpresent, CL_XSLOT_COUNT);
		bits(xf, in.primary.xfresh, CL_XSLOT_COUNT);
		in.primary.speed_kmh10 = speed;
		in.primary.gear = (int8_t)gear;
		in.primary.hazard = (uint8_t)hazard;
		in.primary.engage = (uint8_t)engage;
		in.primary.takeover = (uint8_t)takeover;
		in.backup.speed_fresh = (uint8_t)bsf;
		in.backup.speed_kmh10 = bspeed;
		in.backup.gear_fresh = (uint8_t)bgf;
		in.backup.gear = (int8_t)bgear;
		in.qm_fresh = (uint8_t)qm;
		in.link = (uint8_t)link;
		in.policy = (uint8_t)policy;
		if (step(&m, &in, now) != 0)
			return 3;
	}
	return 0;
}

static int cmd_feed(void)
{
	char hex[300];
	unsigned char buf[150];
	uint64_t now, gap = 0;
	cl_step s;
	cl_mode m;

	cl_step_init(&s);
	cl_mode_init(&m);
	while (scanf("%" SCNu64 " %299s", &now, hex) == 2) {
		cl_mode_in in;
		const char *h = hex + (hex[0] == '+');
		size_t n = strlen(h) / 2, i;
		uint64_t since;

		cl_tick(&s, now);
		if (hex[0] != '-') {
			for (i = 0; i < n; i++) {
				unsigned int b;

				if (sscanf(h + 2 * i, "%2x", &b) != 1)
					return 2;
				buf[i] = (unsigned char)b;
			}
			since = cl_step_since_accepted(&s);
			if (cl_feed_step(&s, now, buf, n) == CL_FEED_OK && since != CL_STEP_NEVER && since > gap)
				gap = since;
		}
		if (hex[0] == '+') {
			puts("-");
			continue;
		}
		memset(&in, 0, sizeof in);
		in.primary = s.state;
		in.since_accepted_ms = cl_step_since_accepted(&s);
		in.since_rejected_ms = cl_step_since_rejected(&s);
		in.longest_gap_ms = gap;
		gap = 0;
		if (step(&m, &in, now) != 0)
			return 3;
	}
	return 0;
}

static int cmd_consts(void)
{
#define P(x) printf("%s %d\n", #x, (int)(x))
	P(CL_MODE_BULB_MS); P(CL_MODE_HOLD_MS); P(CL_MODE_E05_MS); P(CL_MODE_ANIM_MS); P(CL_MODE_ANIM_ONE);
	P(CL_MODE_E05_TOL_KMH10); P(CL_MODE_E05_TOL_PCT); P(CL_MODE_ALERT_MS); P(CL_MODE_ALERT_HALF_MS);
	P(CL_MODE_ALERT_AFRESH);
	P(CL_MODE_SRC_BOOT); P(CL_MODE_SRC_NO_DATA); P(CL_MODE_SRC_PRIMARY); P(CL_MODE_SRC_BACKUP);
	P(CL_MODE_DRIVE_MANUAL); P(CL_MODE_DRIVE_AUTO); P(CL_MODE_DRIVE_TO1); P(CL_MODE_DRIVE_TO2);
	P(CL_MODE_CARD_NONE); P(CL_MODE_CARD_E01); P(CL_MODE_CARD_E02); P(CL_MODE_CARD_E04);
	P(CL_MODE_CHIP_E01); P(CL_MODE_CHIP_E02); P(CL_MODE_CHIP_E03); P(CL_MODE_CHIP_E05);
	P(CL_MODE_FROM_NONE); P(CL_MODE_FROM_PRIMARY); P(CL_MODE_FROM_BACKUP);
	P(CL_MODE_LINK_NOT_EXPOSED); P(CL_MODE_LINK_UP); P(CL_MODE_LINK_DOWN); P(CL_MODE_MISS_AUTOPILOT);
	printf("stale %d\ngear %d\nay %d\n", (int)CL_STALE_MS, (int)CL_MODE_MISS_SLOT(CL_SLOT_GEAR),
		(int)CL_MODE_MISS_XSLOT(CL_XSLOT_AY));
	return 0;
}

int main(int argc, char **argv)
{
	if (argc == 2 && strcmp(argv[1], "steps") == 0)
		return cmd_steps();
	if (argc == 2 && strcmp(argv[1], "feed") == 0)
		return cmd_feed();
	if (argc == 2 && strcmp(argv[1], "consts") == 0)
		return cmd_consts();
	return 2;
}
"""


def _missing(what):
    """An input is not there: skip, or fail under SDV_REQUIRE_GEN=1 (read strictly: 1, or off)."""
    value = os.environ.get(REQUIRE_ENV)
    if value == "1":
        pytest.fail("%s=1 and an input of the cluster mode tests is missing: %s" % (REQUIRE_ENV, what), pytrace=False)
    if value not in (None, "", "0"):
        pytest.fail("%s is %r: it is 1, or unset (a mistyped switch must not read as off)" % (REQUIRE_ENV, value),
                    pytrace=False)
    pytest.skip(what)


def _gcc():
    gcc = shutil.which("gcc")
    if gcc is None or not sys.platform.startswith("linux"):
        _missing("needs gcc on Linux: runs in WSL and in CI's tooling job")
    return gcc


def _compile(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=300)


def _sanitizers_run(gcc, d):
    """Whether gcc here links a program under SAN and it runs clean: the runtimes are not on every machine."""
    src, exe = d / "san-probe.c", d / "san-probe"
    src.write_text("int main(void)\n{\n\treturn 0;\n}\n", encoding="ascii")
    if _compile([gcc, *CFLAGS, *SAN, "-o", str(exe), str(src)]).returncode != 0:
        return False
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and not r.stderr


@pytest.fixture(scope="module", params=["-O0", "-O2", "san"])
def driver(request, tmp_path_factory):
    gcc = _gcc()
    d = tmp_path_factory.mktemp("clmode" + request.param)
    opts = [request.param]
    if request.param == "san":
        if not _sanitizers_run(gcc, d):
            pytest.skip("gcc here does not link and run -fsanitize=address,undefined")
        opts = list(SAN)
    (d / "driver.c").write_text(DRIVER_C, encoding="ascii")
    out = d / "driver"
    r = _compile([gcc, *CFLAGS, *STRICT, *opts, "-I", str(CLUSTER), "-o", str(out), str(d / "driver.c")]
                 + [str(CLUSTER / n) for n in ("cl_mode.c", "cl_step.c", "cl_feed.c")] + ["-lm"])
    assert r.returncode == 0 and not r.stderr, r.stderr
    return str(out)


def run_driver(driver, cmd, lines):
    r = subprocess.run([driver, cmd], input="".join(ln + "\n" for ln in lines), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and not r.stderr, (r.returncode, r.stderr)
    out = r.stdout.split("\n")
    assert out[-1] == "" and len(out) == len(lines) + 1, r.stdout[-500:]
    return out[:-1]


def c_outs(driver, steps):
    return [None if ln == "restart" else cm.parse_out(ln) for ln in run_driver(driver, "steps", [cm.in_line(s) for s in steps])]


def test_the_c_constants_are_the_reference_s(driver):
    r = subprocess.run([driver, "consts"], capture_output=True, text=True, timeout=60)
    got = {k: int(v) for k, v in (ln.split() for ln in r.stdout.splitlines())}
    for name in ("BULB_MS", "HOLD_MS", "E05_MS", "ANIM_MS", "ANIM_ONE", "E05_TOL_KMH10", "E05_TOL_PCT", "ALERT_MS",
                 "ALERT_HALF_MS", "ALERT_AFRESH"):
        assert got["CL_MODE_" + name] == getattr(cm, name), name
    want = dict(SRC_BOOT=BOOT, SRC_NO_DATA=NO_DATA, SRC_PRIMARY=PRIMARY, SRC_BACKUP=BACKUP, DRIVE_MANUAL=MANUAL, DRIVE_AUTO=AUTO,
                DRIVE_TO1=TO1, DRIVE_TO2=TO2, CARD_NONE=0, CARD_E01=E01, CARD_E02=E02, CARD_E04=E04, CHIP_E01=C01, CHIP_E02=C02,
                CHIP_E03=C03, CHIP_E05=C05, FROM_NONE=NONE, FROM_PRIMARY=FROM_P, FROM_BACKUP=FROM_B, LINK_NOT_EXPOSED=0,
                LINK_UP=1, LINK_DOWN=2, MISS_AUTOPILOT=M_AP)
    for name, value in want.items():
        assert got["CL_MODE_" + name] == value, name
    assert (got["stale"], got["gear"], got["ay"]) == (cm.STALE_MS, M_GEAR, M_AY)


@pytest.mark.parametrize("name", sorted(WANT))
def test_the_c_keeps_the_table(driver, name):
    steps = scenario(name)
    check_want(name, steps, c_outs(driver, steps))


def test_the_c_gives_every_vector_s_output(driver):
    for name, (ins, outs) in read_vectors().items():
        got = run_driver(driver, "steps", ins)
        for i, (a, b) in enumerate(zip(got, outs)):
            assert a == b, (name, i, ins[i])


# ============================================================ the properties

class Walk(cm.Script):
    """A random sequence, with what the properties need to know of it: at each step, whether the primary was silent for
    STALE at any time since the step before (seen from every datagram, the ones between two steps too)."""

    def __init__(self, rnd, policy=0):
        super().__init__(feed=0, policy=policy)
        self.rnd = rnd
        self.now = rnd.choice((0, 5000, 123456789))
        self.silent = []

    def go(self, dt, datagrams, **kw):
        """One step, dt later, with datagrams accepted at those times after the last step (the last one at most now)."""
        last, quiet = self.rx, self.rx is None
        self.set(**kw)
        for at in [self.now + d for d in datagrams]:
            quiet = quiet or last is None or at - last >= STALE
            self.accept(at)
            last = at
        self.now += dt
        quiet = quiet or last is None or self.now - last >= STALE
        self.at(self.now)
        self.silent.append(quiet)

    def random_fields(self):
        r, kw = self.rnd, {}
        for name, values in (("speed", (0, 500, 560, 1000, 1104, None)), ("gear", (3, 4, 0, -1, None)), ("hazard", (0, 1, None)),
                             ("ax", (1, None)), ("steer", (1, None)), ("ctl", (800, None)), ("ay", (5, None)), ("odo", (7, None)),
                             ("trip", (3, None)), ("range", (4, None)), ("temp", (5, None)),
                             ("engage", (0, 1, 1, 1, 2, None)), ("level", (0, 0, 1, 2, None)), ("left", (9, None)),
                             ("b_speed", (500, 552, 1000, None)), ("b_gear", (3, -1, None)), ("qm", (0, 1)), ("link", (0, 1, 2)),
                             ("bad", (0, 0, 1))):
            if r.random() < 0.06:
                kw[name] = r.choice(values)
        return kw


def random_walk(seed, n=260, policy=0):
    rnd = random.Random(seed)
    w = Walk(rnd, policy)
    phase = "good"
    for _ in range(n):
        if rnd.random() < 0.05:
            phase = rnd.choice(("good", "good", "good", "off", "patchy"))
        dt = rnd.choice((1, 20, 40, 100, 400, 499, 500, 501) if rnd.random() < 0.15 else (40, 100, 200))
        if rnd.random() < 0.01:
            dt = rnd.choice((2000, 7000))
        if phase == "good":
            grams = sorted({dt - rnd.randrange(min(dt, 60))} | set(range(50, dt, 100)))
        elif phase == "patchy" and rnd.random() < 0.3:
            grams = [rnd.randrange(dt) + 1]
        else:
            grams = []
        w.go(dt, grams, **w.random_fields())
    return w


SEEDS = range(40)


def show(steps, upto):
    return "\n".join(cm.in_line(s) for s in steps[:upto + 1])


def test_the_random_walks_reach_every_state_and_kind():
    """The properties below say nothing about a state no sequence reaches."""
    seen = set()
    for seed in SEEDS:
        for o in cm.run(random_walk(seed).steps):
            seen |= {("source", o.source), ("drive", o.drive), ("card", o.card), ("speed", o.speed_src), ("gear", o.gear_src),
                     ("reverse", o.reverse), ("hazard", o.hazard), ("qm", o.qm), ("countdown", o.countdown),
                     ("moving", 0 < o.anim_q < 1000), ("to-moving", o.drive == TO1 and o.anim_q > 0)}
            seen |= {("chip", b) for b in (1, 2, 4, 8) if o.chips & b}
    want = {("source", i) for i in range(4)} | {("drive", i) for i in range(4)} | {("card", i) for i in range(4)}
    want |= {("speed", i) for i in range(3)} | {("gear", i) for i in range(3)} | {("chip", b) for b in (1, 2, 4, 8)}
    want |= {(k, 1) for k in ("reverse", "hazard", "qm", "countdown")} | {("moving", True), ("to-moving", True)}
    assert want <= seen, want - seen


POLICIES = (0, cm.ALERT_AFRESH)


@pytest.mark.parametrize("policy", POLICIES)
def test_the_c_and_the_reference_agree_on_random_sequences(driver, policy):
    for seed in SEEDS:
        steps = random_walk(seed, policy=policy).steps
        want = [cm.out_line(o) for o in cm.run(steps)]
        got = run_driver(driver, "steps", [cm.in_line(s) for s in steps])
        for i, (a, b) in enumerate(zip(got, want)):
            assert a == b, "seed %d step %d: C %s, reference %s\n%s" % (seed, i, a, b, show(steps, i))


def test_no_value_is_drawn_without_a_source_and_no_stale_one_as_live(driver):
    for seed in SEEDS:
        steps = random_walk(seed).steps
        for i, ((_t, x), o) in enumerate(zip(steps, c_outs(driver, steps))):
            where = "seed %d step %d: %s\n%s" % (seed, i, cm.out_line(o), show(steps, i))
            live = x.mode == 1 and 0 <= x.acc < STALE
            if o.source in (BOOT, NO_DATA):
                assert (o.speed_src, o.gear_src, o.hazard, o.reverse, o.countdown, o.drive, o.anim_q, o.missing) == (0,) * 8, where
            if o.source == BACKUP:
                assert FROM_P not in (o.speed_src, o.gear_src) and o.drive == MANUAL and o.countdown == 0, where
            if o.speed_src == FROM_P:
                assert live and x.fresh[0] == "1", where
            if o.gear_src == FROM_P:
                assert live and x.fresh[3] == "1", where
            assert o.speed_src != FROM_B or x.b_speed_fresh == 1, where
            assert o.gear_src != FROM_B or x.b_gear_fresh == 1, where
            if o.source == PRIMARY and o.speed_src == NONE:
                assert o.missing & M_V and o.chips & C03, where
            if o.countdown:
                assert live and x.xfresh[7] == "1" and x.xpresent[6:] == "11", where
                assert (o.drive, x.takeover) in ((TO1, 1), (TO2, 2)), "another level's time: " + where
            if o.drive != MANUAL:
                assert live and x.xfresh[5] == "1" and x.xfresh[6] == "1" and x.engage != 0, where


def test_the_policy_adds_the_alert_and_changes_nothing_else(driver):
    flashes = 0
    for seed in SEEDS:
        plain = c_outs(driver, random_walk(seed).steps)
        for i, (a, b) in enumerate(zip(plain, c_outs(driver, random_walk(seed, policy=cm.ALERT_AFRESH).steps))):
            where = "seed %d step %d: %s / %s" % (seed, i, cm.out_line(a), cm.out_line(b))
            assert a.dark == 0 and b._replace(dark=0) == a and (not b.dark or b.drive == TO2), where
            flashes += b.dark
    assert flashes > 100, flashes


def request(x):
    """The driver is asked to take over: level 1 or 2 with an engaged state, or an ending one; the two fresh and sent together."""
    known = x.xfresh[5] == "1" and x.xfresh[6] == "1" and (x.xpresent[5] == "0" or x.xpresent[6] == "1")
    return known and (x.engage == 2 or (x.engage == 1 and x.takeover >= 1))


def test_a_primary_silent_for_stale_ms_is_primary_at_the_next_step_only_by_a_new_request(driver):
    """And never when it was PRIMARY before: the loss is a step of its own."""
    hits = asked = 0
    for seed in SEEDS:
        w = random_walk(seed)
        outs = c_outs(driver, w.steps)
        for i, (quiet, o) in enumerate(zip(w.silent, outs)):
            new = i > 0 and outs[i - 1].source != PRIMARY and w.steps[i][1].mode == 1 and request(w.steps[i][1])
            assert not (quiet and o.source == PRIMARY) or new, "seed %d step %d\n%s" % (seed, i, show(w.steps, i))
            hits += quiet and i > 0 and outs[i - 1].source == PRIMARY
            asked += quiet and new
    assert hits > 20 and asked > 5, (hits, asked)


def test_a_request_waits_for_no_hold_and_engaged_is_the_last_datagram_s(driver):
    """In every step but one that lost PRIMARY; the request of a feed that is not live is none."""
    early = 0
    for seed in SEEDS:
        steps = random_walk(seed).steps
        outs = c_outs(driver, steps)
        for i, ((_t, x), o) in enumerate(zip(steps, outs)):
            where = "seed %d step %d: %s\n%s" % (seed, i, cm.out_line(o), show(steps, i))
            before = outs[i - 1].source if i else BOOT
            if x.mode == 1 and request(x) and o.source != BOOT and before != PRIMARY:
                assert o.source == PRIMARY and o.drive in (TO1, TO2), where
                early += before != BOOT
            assert o.drive != AUTO or x.xpresent[5] == "1", where
    assert early > 20, early


def test_one_long_step_over_a_silence_gives_what_many_small_ones_give(driver):
    """The inputs stand still and the primary is silent; only the steps differ. From BOOT the long step stops at NO DATA
    (S2), so the sequences compared begin after it."""
    rnd = random.Random(77)
    froms = set()
    for seed in SEEDS:
        for cut in rnd.sample(range(20, 250), 3):
            one, many = random_walk(seed, cut), random_walk(seed, cut)
            before = cm.run(one.steps)[-1]
            if before.source == BOOT:
                continue
            froms.add(before.source)
            total = rnd.choice((499, 500, 501, 900, 3000))
            one.go(total, [], bad=0)
            left = total
            while left:
                dt = min(left, rnd.choice((1, 7, 40, 100)))
                many.go(dt, [], bad=0)
                left -= dt
            a, b = c_outs(driver, one.steps)[-1], c_outs(driver, many.steps)[-1]
            where = "seed %d cut %d total %d: %s / %s" % (seed, cut, total, cm.out_line(a), cm.out_line(b))
            assert a.source == b.source, where
            if a.source != PRIMARY:
                assert a == b, where
    assert froms == {NO_DATA, PRIMARY, BACKUP}


def test_one_late_step_over_an_unbroken_feed_gives_what_many_small_ones_give(driver):
    """The datagrams are the same ones, each less than STALE after the one before, from a primary that is fresh at the cut; in
    some the feed stops at the end. Only the steps differ."""
    rnd = random.Random(78)
    froms, ends = set(), set()
    for seed in SEEDS:
        for cut in rnd.sample(range(20, 250), 6):
            one, many = random_walk(seed, cut), random_walk(seed, cut)
            now, last, before = one.now, one.rx, cm.run(one.steps)[-1]
            if before.source == BOOT or last is None or now - last > 400:
                continue
            total, quiet = rnd.choice((500, 900, 1500, 3000)), rnd.choice((0, 0, 499, 500, 900))
            grams = []
            while True:
                last = max(now + 1, last + rnd.choice((20, 100, 400, 499)))
                if last > now + total:
                    break
                grams.append(last - now)
            total = grams[-1] + quiet
            one.go(total, grams, bad=0)
            t = 0
            while t < total:
                dt = min(total - t, rnd.choice((1, 7, 40, 100)))
                many.go(dt, [g - t for g in grams if t < g <= t + dt], bad=0)
                t += dt
            a, b = c_outs(driver, one.steps)[-1], c_outs(driver, many.steps)[-1]
            where = "seed %d cut %d grams %s quiet %d: %s / %s" % (seed, cut, grams, quiet, cm.out_line(a), cm.out_line(b))
            assert a.source == b.source, where
            if a.source != PRIMARY:
                assert a == b, where
            elif total >= STALE:
                froms.add(before.source)
            ends.add(a.source)
    assert froms == {NO_DATA, PRIMARY, BACKUP} and ends == {NO_DATA, PRIMARY, BACKUP}, (froms, ends)


@pytest.mark.parametrize("gap,source", [(0, NO_DATA), (1, PRIMARY), (STALE - 1, PRIMARY), (STALE, NO_DATA)])
def test_a_gap_the_caller_does_not_tell_is_a_loss(driver, gap, source):
    """STALE between the last datagram known at one step and at the next: only a gap that is told, and short, is no loss."""
    s = cm.Script()
    s.up()
    s.accept(2750)
    s.at(3000)
    now, x = s.steps[-1]
    assert (x.acc, x.gap) == (0, 250)
    s.steps[-1] = (now, x._replace(gap=gap))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [o.source for o in outs[-2:]] == [PRIMARY, source]


def test_no_animation_delays_a_safety_element(driver):
    """In the step that has it: the takeover state with the layout already manual at level 2, the hazard, the speed. The speed
    waits when a request brought PRIMARY, for the hold at most."""
    for seed in SEEDS:
        steps = random_walk(seed).steps
        outs = c_outs(driver, steps)
        waits = 0
        for i, ((t, x), o) in enumerate(zip(steps, outs)):
            where = "seed %d step %d: %s\n%s" % (seed, i, cm.out_line(o), show(steps, i))
            if o.source == PRIMARY and outs[i - 1].source != PRIMARY:
                waits = t + cm.HOLD_MS if o.drive in (TO1, TO2) else 0
            if o.source == PRIMARY:
                known = x.xfresh[5] == "1" and x.xfresh[6] == "1" and (x.xpresent[5] == "0" or x.xpresent[6] == "1")
                if known and x.engage in (1, 2) and x.takeover == 2:
                    assert o.drive == TO2 and o.anim_q == 0, where
                if known and x.engage in (1, 2) and x.takeover == 1:
                    assert o.drive in (TO1, TO2), where
                assert o.hazard == int(x.present[4] == "1" and x.hazard == 1), where
                assert t < waits or (o.speed_src != NONE) == (x.fresh[0] == "1" or bool(o.chips & C05)), where
            if i and o.anim_q > outs[i - 1].anim_q:
                assert outs[i - 1].drive == AUTO, where


def test_one_card_at_a_time_by_its_precedence(driver):
    for seed in SEEDS:
        steps = random_walk(seed).steps
        for i, ((_t, x), o) in enumerate(zip(steps, c_outs(driver, steps))):
            where = "seed %d step %d: %s\n%s" % (seed, i, cm.out_line(o), show(steps, i))
            if o.source == BOOT:
                assert o.card == 0 and o.chips == 0, where
            elif x.link == 2:
                assert o.card == E04 and not o.chips & (C01 | C02), where
            elif o.source == NO_DATA:
                assert o.card in (E01, E02) and o.chips == 0, where
            else:
                assert o.card == 0, where
                assert bin(o.chips & (C01 | C02)).count("1") == (1 if o.source == BACKUP else 0), where
            assert bool(o.chips & C03) == bool(o.missing), where


@pytest.mark.parametrize("wrong", [dict(mode=0), dict(acc=STALE), dict(acc=-1)])
def test_a_state_and_a_datagram_s_age_that_disagree_are_no_primary(driver, wrong):
    """A caller that did not bring the feed step to the step's time: either sign of a silent primary is enough."""
    s = cm.Script()
    s.up()
    s.at(2540)
    now, x = s.steps[-1]
    s.steps[-1] = (now, x._replace(**wrong))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert outs[-2].source == PRIMARY and (outs[-1].source, outs[-1].speed_src) == (NO_DATA, NONE)


@pytest.mark.parametrize("wrong", [dict(mode=0), dict(acc=STALE), dict(acc=-1)])
def test_a_hazard_of_a_primary_that_is_not_fresh_is_not_lit_under_the_backup(driver, wrong):
    """The same caller with a backup there, so that values are shown: the hazard the state still holds is not one of them."""
    s = cm.Script(hazard=1, b_speed=520, b_gear=3)
    s.up()
    s.at(2540)
    now, x = s.steps[-1]
    assert (x.present[4], x.hazard) == ("1", 1)
    s.steps[-1] = (now, x._replace(**wrong))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [(o.source, o.hazard) for o in outs[-2:]] == [(PRIMARY, 1), (BACKUP, 0)]


def test_an_engagement_the_feed_does_not_have_is_unknown(driver):
    """The feed step lets none through; were one to come, it is no AUTO and no takeover request."""
    s = cm.Script()
    s.auto()
    s.at(3500)
    now, x = s.steps[-1]
    s.steps[-1] = (now, x._replace(engage=3))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert outs[-2].drive == AUTO and (outs[-1].drive, outs[-1].missing, outs[-1].anim_q) == (MANUAL, M_AP, 0)


def test_a_clock_that_steps_back_is_taken_at_the_latest_time_seen(driver):
    """The hold is not shortened and nothing underflows: the step at 2100 counts as one at 2300."""
    s = cm.Script(engage=1, level=0)
    for t in (0, 400, 800, 1200, 1500, 1900, 2300, 2100, 2499, 2500):
        s.at(t)
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [o.source for o in outs[-3:]] == [NO_DATA, NO_DATA, PRIMARY]
    s = cm.Script(feed=0)
    for t in (0, 1500, 2000):
        s.at(t)
    s.at(2300, b_speed=520, qm=1)
    s.at(2100)
    s.at(3299)
    s.at(3300)
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [(o.source, o.qm) for o in outs[-4:]] == [(NO_DATA, 0), (NO_DATA, 0), (NO_DATA, 0), (BACKUP, 1)]


def test_an_age_a_little_longer_than_the_clock_s_step_is_no_loss(driver):
    """Two roundings of one time may differ: the same datagram then seems a little older than it was."""
    s = cm.Script()
    s.up()
    s.at(2540, feed=0)
    now, x = s.steps[-1]
    s.steps[-1] = (now, x._replace(acc=x.acc + 1))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [o.source for o in outs[-2:]] == [PRIMARY, PRIMARY]


def test_a_hazard_that_is_not_present_is_not_lit_whatever_its_value(driver):
    s = cm.Script()
    s.up(hazard=1)
    s.at(2540)
    now, x = s.steps[-1]
    s.steps[-1] = (now, x._replace(present=x.present[:4] + "0" + x.present[5:]))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [(o.hazard, o.missing) for o in outs[-2:]] == [(1, 0), (0, M_HAZARD)]


def test_a_hazard_value_that_is_not_1_is_not_lit(driver):
    s = cm.Script(hazard=2)
    s.up()
    outs = cm.run(s.steps)
    assert outs[-1].source == PRIMARY and outs[-1].hazard == 0
    assert c_outs(driver, s.steps) == outs


def test_a_time_left_that_is_not_fresh_is_not_counted_whatever_it_says(driver):
    """Behind cl_step a time left that is there is fresh; an injected input is where the rule shows."""
    s = cm.Script()
    s.auto()
    s.go(3500, 3540, level=1, left=9)
    now, x = s.steps[-1]
    assert x.xpresent[-1] == "1" and x.xfresh[-1] == "1"
    s.steps[-1] = (now, x._replace(xfresh=x.xfresh[:-1] + "0"))
    outs = c_outs(driver, s.steps)
    assert outs == cm.run(s.steps)
    assert [o.countdown for o in outs[-2:]] == [1, 0]


# ============================================================ the feed step in front

def test_datagrams_through_the_feed_step_drive_the_states(driver):
    seq = [0]

    def v2(**kw):
        seq[0] += 1
        return cf.encode2(seq[0], 0, v=10.0, a_x=0.0, steer=0.0, gear=3, hazard=0, **kw).hex()

    def v1():
        seq[0] += 1
        return cf.encode(seq[0], 0, v=10.0, a_x=0.0, steer=0.0, gear=3, hazard=1).hex()

    lines, marks = [], {}

    def send(t0, t1, make, name):
        for t in range(t0, t1 + 1, 100):
            lines.append("%d %s" % (t, make() if make else "-"))
        marks[name] = len(lines) - 1

    send(0, 2400, v2, "hold")
    send(2500, 2500, lambda: v2(engage=1, takeover=0), "auto")
    send(2600, 3000, lambda: v2(engage=1, takeover=1, takeover_left_ms=8000), "to1")
    send(3100, 3100, lambda: v2(engage=1, takeover=2, takeover_left_ms=4000), "to2")
    send(3200, 3200, lambda: v2(engage=0, takeover=0), "manual")
    send(3300, 3300, lambda: v2(engage=1), "no-level")
    send(3400, 3700, None, "still")
    send(3800, 3800, None, "gone")
    send(3900, 4400, lambda: "00" * 96, "refused")
    send(4500, 4500, lambda: "00" * 96, "refused-long")
    send(4600, 5600, v1, "v1")
    outs = [cm.parse_out(ln) for ln in run_driver(driver, "feed", lines)]
    got = {k: outs[i] for k, i in marks.items()}
    assert got["hold"].source == NO_DATA and (got["auto"].source, got["auto"].drive) == (PRIMARY, AUTO)
    assert got["to1"].drive == TO1 and got["to1"].countdown == 1
    assert (got["to2"].drive, got["to2"].anim_q) == (TO2, 0) and got["manual"].drive == MANUAL and got["manual"].missing == 0
    assert got["no-level"].missing == M_AP and got["still"].source == PRIMARY
    assert (got["gone"].source, got["gone"].card) == (NO_DATA, E01)
    assert got["refused"].card == E01 and got["refused-long"].card == E02
    assert (got["v1"].source, got["v1"].drive, got["v1"].hazard, got["v1"].missing) == (PRIMARY, MANUAL, 1, 0)


def test_a_late_step_over_a_feed_that_never_stops_stays_primary_and_one_over_a_silence_does_not(driver):
    """Through the real feed step, the gap kept as cl_mode.h says: a datagram per 100 ms, and no step for 600 ms."""
    def lines(dark):
        out = []
        for i, t in enumerate(range(0, 3701, 100)):
            data = cf.encode2(i + 1, 0, v=10.0, a_x=0.0, steer=0.0, gear=3, hazard=0).hex()
            out.append("%d %s" % (t, ("-" if t in dark else data) if not 3000 < t < 3600 else "-" if t in dark else "+" + data))
        return out

    got = run_driver(driver, "feed", lines(()))
    assert got[31:36] == ["-"] * 5
    for i in (25, 30, 36, 37):
        o = cm.parse_out(got[i])
        assert (o.source, o.card, o.speed_src) == (PRIMARY, 0, FROM_P), (i, got[i])
    got = run_driver(driver, "feed", lines(range(3100, 3500, 100)))
    assert cm.parse_out(got[30]).source == PRIMARY and (cm.parse_out(got[36]).source, cm.parse_out(got[36]).card) == (NO_DATA, E01)


# ============================================================ the files

def _code(name):
    text = (CLUSTER / name).read_text(encoding="ascii")
    return re.sub(r"/\*.*?\*/", " ", text, flags=re.S)


def test_the_c_is_pure_and_integer_only():
    for name in ("cl_mode.h", "cl_mode.c"):
        code = _code(name)
        incs = set(re.findall(r'^\s*#\s*include\s+(\S+)', code, re.M))
        assert incs <= {"<stdint.h>", "<string.h>", '"cl_mode.h"', '"cl_state.h"', '"cl_step.h"'}, (name, incs)
        assert not re.search(r"\b(float|double|clock_gettime|time|read|write|open|socket|printf|fprintf|malloc)\b", code), name
        assert not re.search(r"^\s*static\s(?!const\b)[^(]*;", code, re.M), "no static state"


def test_no_name_of_cl_mode_h_is_one_of_cl_state_h_s():
    """cl_state.h has CL_MODE_LIVE and CL_MODE_NO_DATA already, so the states here are CL_MODE_SRC_* and CL_MODE_DRIVE_*."""
    names = set(re.findall(r"^#define\s+(\w+)", (CLUSTER / "cl_mode.h").read_text(encoding="ascii"), re.M)) - {"CL_MODE_H"}
    assert names and all(n.startswith("CL_MODE_") for n in names)
    state = set(re.findall(r"^#define\s+(\w+)", (CLUSTER / "cl_state.h").read_text(encoding="ascii"), re.M))
    assert not names & state


def test_cl_mode_h_compiles_alone(tmp_path):
    gcc = _gcc()
    src = tmp_path / "alone.c"
    src.write_text('#include "cl_mode.h"\n\nint cl_mode_alone(void)\n{\n\treturn CL_MODE_HOLD_MS;\n}\n', encoding="ascii")
    r = _compile([gcc, *CFLAGS, *STRICT, "-I", str(CLUSTER), "-c", "-o", str(tmp_path / "alone.o"), str(src)])
    assert r.returncode == 0 and r.stderr == "", r.stderr


def test_the_files_are_ascii_with_lf_only():
    for p in [CLUSTER / n for n in ("cl_mode.h", "cl_mode.c", "clmode.py")] + [VECTORS, Path(__file__)]:
        data = p.read_bytes()
        assert b"\r" not in data, p.name
        text = data.decode("ascii")
        if p.suffix in (".c", ".h"):
            assert not [ln for ln in text.split("\n") if len(ln.expandtabs(8)) > 120], p.name
