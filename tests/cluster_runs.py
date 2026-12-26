"""Where each datagram of a stream stands: its seq and its sender's clock, for the seeded corpora of the cluster's
receivers (sdv/cluster/cl_step.h, the order rule).

With a seq and a clock drawn at random nearly every datagram is another host's and dropped, and a corpus of them tries
little else. `Runs` gives a stream as the network brings it: one sender's run that goes on, and between its datagrams a
lost one, a repeat, a late one, one of an earlier run or of another host, a seq far off, and a sender or a host that
starts again. The tests' own models say what a receiver makes of each.
"""
import random
from typing import Tuple

MS = 1_000_000
UP_MS = 3_600_000               # the sending host's clock at the receiver's 0
U64_MAX = (1 << 64) - 1
KINDS = ("next",) * 16 + ("lost", "repeat", "late", "again", "older", "other", "host-again", "far", "skewed")


class Runs:
    """One stream. `place(now_ms)` is the (seq, mono_ns) of the datagram that comes at now_ms."""

    def __init__(self, rng: random.Random, up_ms: int = UP_MS) -> None:
        self.rng, self.up, self.now = rng, up_ms, 0
        self.seq, self.mono = rng.randrange(1, 50), 0            # the run's last

    def place(self, now_ms: int) -> Tuple[int, int]:
        rng, kind = self.rng, self.rng.choice(KINDS)
        self.now = max(self.now, now_ms)                         # a sender's clock does not go back
        if kind == "repeat" and self.mono:
            return self.seq, self.mono
        if kind == "late" and self.mono:
            return max(1, self.seq - rng.randrange(1, 4)), max(0, self.mono - rng.randrange(1, 400 * MS))
        if kind == "host-again":
            self.up = rng.randrange(0, 900) - self.now
        clock = (self.up + self.now) * MS + rng.randrange(MS)
        if kind == "older":
            return self.seq + rng.choice((2, 3, 4, 5, 60, 5000)), clock
        if kind == "other":
            return max(1, self.seq + rng.randrange(-60, 60)), max(0, clock + rng.choice((-1, 1)) * rng.randrange(1, 7_200_000) * MS)
        if kind == "far":
            return rng.choice((1 << 32, 1 << 63, U64_MAX)), rng.choice((clock, 0, U64_MAX))
        if kind == "skewed":                                     # about the bound on how far on another clock may be
            clock += rng.choice((999, 1000, 1001, 1100, 1101, 1499, 1500, 1501)) * MS
            return self.seq + 1, clock
        self.seq = 1 if kind in ("again", "host-again") else self.seq + (rng.randrange(2, 12) if kind == "lost" else 1)
        self.mono = clock
        return self.seq, clock
