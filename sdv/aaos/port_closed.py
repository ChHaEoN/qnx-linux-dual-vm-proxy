"""port_closed.py -- the board day's last check on the Orin: the Pi 5's adb network port is closed (sdv/aaos).

Standard library only; run on the Orin's L4T after the runbook has closed the port, while the Pi 5 is still up and on the
switch:

    python3 sdv/aaos/port_closed.py --serial-file F

F is the file of the host user's only that holds the HOST:PORT line (vhal_sink.read_serial_file). The route to the
address is checked as vhal_orin.py checks it (vhal_orin.route_device), so the answer is the Pi 5's own switch's and not
another network's. Then one TCP connection is tried; nothing is sent on it and adb is not run.

Exit status: 0 only when the connection was refused, the one reading of a closed port; 1 when it was taken (the port is
open), when nothing answered (the Pi 5 is off, or drops the packet: not known) or on a refusal; 2 on a usage error. The
line printed is the day record's; it names no address.

What it does not show: that adbd is stopped, that the port stays closed over a reboot, or that no other port is open.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from typing import Any, Callable, IO, Optional, Sequence

sys.dont_write_bytecode = True     # no __pycache__ beside the modules it imports
import vhal_form as vf  # noqa: E402
import vhal_launch as vl  # noqa: E402
import vhal_orin as vo  # noqa: E402
import vhal_sink as vs  # noqa: E402


def main(argv: Optional[Sequence[str]] = None, run: Optional[vl.Runner] = None, sys_net: Any = "/sys/class/net",
         which: Callable[[str], Optional[str]] = shutil.which, probe: Callable[[str], Optional[bool]] = vo.port_open,
         out: Optional[IO[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="port_closed.py", description="The Pi 5's adb network port is closed (sdv/aaos).")
    ap.add_argument("--serial-file", metavar="F", required=True, help="a file of this user's only holding HOST:PORT, one line")
    args = ap.parse_args(argv)
    out = out if out is not None else sys.stdout

    def end(word: str, why: str) -> int:
        print("port_closed: %s: %s" % (word, why), file=out, flush=True)
        return 0 if word == "PASS" else 1
    try:
        serial = vs.read_serial_file(args.serial_file)
        ip = which("ip")
        if ip is None:
            return end("NOT", "ip not found on PATH: the route to the Pi 5 cannot be checked")
        vo.route_device(run or vl._run, ip, serial.rsplit(":", 1)[0], sys_net)
    except (vf.FormRefused, vo.LaunchRefused) as exc:
        return end("NOT", str(exc))
    except (OSError, subprocess.SubprocessError) as exc:
        return end("NOT", "a check failed (%s)" % exc.__class__.__name__)
    is_open = probe(serial)
    if is_open is None:
        return end("NOT", "nothing answered: whether the Pi 5's adb port is closed is not known")
    if is_open:
        return end("NOT", "the Pi 5's adb port still takes a connection")
    return end("PASS", "the Pi 5's adb port is closed: the connection was refused")


if __name__ == "__main__":
    sys.exit(main())
