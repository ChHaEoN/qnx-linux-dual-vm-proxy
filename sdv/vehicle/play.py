"""play.py IFACE LOG -- a CAN log on a SocketCAN interface in its own time, as python-can's player does it, but nothing late: a frame whose
time is over by more than LATE_S is left out. can.player sends everything it missed at once when it was held, and the databroker stamps
each of those old values as new. Here a held source is silent and then goes on where the drive is by now.

It runs with the stack's python (python-can). One pass; it ends with 1 when the interface is gone."""
from __future__ import annotations

import sys
import time
from typing import Any, Callable, Iterable

LATE_S = 0.1          # design: the time a value may take from the bus to the databroker


def play(messages: Iterable[Any], send: Callable[[Any], None], clock: Callable[[], float] = time.monotonic,
         sleep: Callable[[float], None] = time.sleep) -> None:
    begun, first = clock(), None
    for m in messages:
        first = m.timestamp if first is None else first
        ahead = m.timestamp - first - (clock() - begun)
        if ahead > 0:
            sleep(ahead)
            ahead = m.timestamp - first - (clock() - begun)          # a hold falls into a sleep more often than not
        if ahead >= -LATE_S:
            send(m)


def main(iface: str, log: str) -> int:
    import can
    try:
        with can.Bus(interface="socketcan", channel=iface) as bus, can.LogReader(log) as messages:
            play(messages, bus.send)
    except (can.CanError, OSError) as exc:
        print("play.py: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]) if len(sys.argv) == 3 else "usage: play.py IFACE LOG")
