"""ports.py -- whether a TCP port of 127.0.0.1 can be listened on (sdv/vehicle, sdv/showall).

The databroker sets no SO_REUSEADDR, so where it has the host's network (sdv/stack/README.md, --standing), for a minute after its end its
closed connections keep its port from the next one. Then nobody listens and yet nobody can: free() waits that time out and says so,
instead of calling it another program's port.
"""
from __future__ import annotations

import errno
import socket
import time
from typing import Callable

CLOSING_S = 62.0        # design: Linux keeps a closed connection for 60 s (TCP_TIMEWAIT_LEN); two seconds for its timer


def refused(port: int) -> int:
    """0 where a program can listen on `port`, else the error's number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError as exc:
            return exc.errno or errno.EADDRINUSE
    return 0


def somebody_listens(port: int) -> bool:
    """False only when a connection is refused: any other answer, or none, may be a listener's."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        try:
            s.connect(("127.0.0.1", port))
        except ConnectionRefusedError:
            return False
        except OSError:
            return True
    return True


def free(port: int, say: Callable[[str], None], wait: float = CLOSING_S) -> bool:
    """Whether `port` can be listened on, now or once the connections of its last listener are gone."""
    end, said = time.monotonic() + wait, False
    while (why := refused(port)) != 0:
        if why != errno.EADDRINUSE or somebody_listens(port) or time.monotonic() >= end:
            return False
        if not said:
            say("TCP port %d is still held by connections that have ended: waiting up to %.0f s for it" % (port, wait))
            said = True
        time.sleep(0.5)
    return True
