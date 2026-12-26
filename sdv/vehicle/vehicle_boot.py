"""vehicle_boot.py -- the user unit that runs `vehicle.py up` once at a boot (sdv/vehicle): its text, `enable` and `disable`.

A USER unit, not a system one: `up` is the login's own command and never runs as root, so its unit needs no root either, and
nothing is written outside the login's home. The login's service manager starts at boot only when the login lingers
(loginctl enable-linger); `enable` turns that on when it is off, writes down that it did, and `disable` turns it off again.

A user unit cannot be ordered after system units. So `up --boot` waits itself, in this order, for Docker, the Orin's address on
the switch, and the clock (vehicle.py, wait_ready), and the unit has no After=.

ONE ATTEMPT PER BOOT. Type=oneshot, no Restart=, no timer. `up --boot` writes down the boot it tried in and refuses a second try
in it. ExecStop= is `down`, for a shutdown; it does not run after a start that failed, which `up` has undone itself.

AT A SHUTDOWN the unit's own TimeoutStopSec= does not decide. The login's manager is itself stopped by user@.service, and ends
with that unit's limit: two minutes in systemd's own file, a few seconds where the distribution has a drop-in for it (Ubuntu 24.04's
user@.service.d/timeout.conf; `systemctl show user@$(id -u) -p TimeoutStopUSec` tells). To raise it takes root, so it is not
done here. A `down` that is cut off there leaves what a power cut leaves, and the next `up` clears it; the connector's last
flush may be lost. For an orderly end run `down` before the shutdown. TimeoutStopSec= is for `systemctl --user stop`: it is
longer than `down`'s own bounds.

Does not demonstrate: that it starts on a board. It has never run on one.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

UNIT = "sdv-vehicle.service"
VOLATILE = ("/run", "/tmp", "/dev/shm", "/var/tmp")          # emptied by a reboot
WORD = re.compile(r"[A-Za-z0-9_./:=,@+-]+")                   # what systemd neither splits nor expands
UNIT_TEXT = """\
# sdv-vehicle.service -- the vehicle's programs, once at boot (sdv/vehicle, `vehicle.py enable`)
# No After=: a user unit cannot name system units, and `up --boot` waits for Docker, the network and the clock.
# No Restart=: one attempt per boot. `vehicle.py status` says how it ended.
[Unit]
Description=sdv/vehicle: the vehicle's programs on this host

[Service]
Type=oneshot
RemainAfterExit=yes
SuccessExitStatus=3
TimeoutStartSec=3600
# for `systemctl --user stop`; at a shutdown user@.service gives the login less (vehicle_boot.py)
TimeoutStopSec=2700
ExecStart=%s
ExecStop=%s

[Install]
WantedBy=default.target
"""

Quiet = Callable[[Sequence[Any]], Tuple[int, str]]


class BootError(Exception):
    """enable or disable cannot go on."""


def lost_at_boot(path: str) -> bool:
    """A reboot empties the place of path, or of what it links to."""
    p = Path(path)
    return any(str(q) == v or str(q).startswith(v + "/") for q in (p.parent.resolve() / p.name, p.resolve()) for v in VOLATILE)


def unit_text(python: str, program: str, config: str, without: Sequence[str], connector: bool) -> str:
    start = [python, "-B", program, "up", "--boot", "--board-free", "--config", config]
    start += [w for p in without for w in ("--without", p)] + (["--connector"] if connector else [])
    for w in start:
        if not WORD.fullmatch(w):
            raise BootError("refused: a path of the start line holds a character that systemd would split or expand")
    for what, path in (("python", python), ("this tree", program), ("the config file", config)):
        if not path.startswith("/") or lost_at_boot(path):
            raise BootError("refused: %s lies where a reboot empties it" % what)
    return UNIT_TEXT % (" ".join(start), " ".join([python, "-B", program, "down"]))


class Boot:
    """The unit of one login. `quiet` runs a command and gives (exit status, stdout)."""

    def __init__(self, units: Path, state: Path, login: str, quiet: Quiet) -> None:
        self.file, self.note, self.last = units / UNIT, state / "enabled.json", state / "boot.json"
        self.login, self.quiet = login, quiet

    def user(self, *words: str) -> Tuple[int, str]:
        return self.quiet(["systemctl", "--user", *words])

    def lingers(self) -> bool:
        return self.quiet(["loginctl", "show-user", self.login, "-p", "Linger", "--value"])[1].strip() == "yes"

    def linger(self, word: str) -> bool:
        """enable-linger or disable-linger, as the login; by sudo -n only when the login may not."""
        for argv in (["loginctl", "--no-ask-password", word, self.login], ["sudo", "-n", "loginctl", word, self.login]):
            self.quiet(argv)
            if self.lingers() == (word == "enable-linger"):
                return True
        return False

    def word(self) -> str:
        """systemd's word for the unit now; "" when the login's manager gives none."""
        return self.user("is-active", UNIT)[1].strip()

    def active(self) -> bool:
        return self.word() in ("active", "activating", "deactivating", "reloading")

    def plan(self, text: str) -> str:
        """What enable writes and changes, for a person to read."""
        out = ["write %s:" % self.file, "", *("    " + ln for ln in text.splitlines()), "",
               "run systemctl --user daemon-reload; systemctl --user enable %s" % UNIT]
        if not self.lingers():
            out.append("run loginctl enable-linger %s, so that this login's services start at boot (by sudo -n when it may not)" % self.login)
        return "\n".join(out)

    def enable(self, text: str, boot_id: str) -> None:
        """All of it or nothing. The vehicle is not started now."""
        if self.file.is_symlink() or self.file.exists() and UNIT_TEXT.partition("\n")[0] not in self.file.read_text(errors="replace"):
            raise BootError("refused: a unit of this name is there that is not this program's")
        made = bool(self.read(self.note).get("linger"))
        self.write(self.note, json.dumps({"boot": boot_id, "linger": made or not self.lingers()}))          # before anything it speaks of
        self.write(self.file, text)
        if self.user("daemon-reload")[0] != 0 or self.user("enable", UNIT)[0] != 0:
            why = "systemctl --user does not take the unit"
        elif not self.lingers() and not self.linger("enable-linger"):
            why = "the login may not linger, so nothing of it would start at boot"
        else:
            return
        left = self.remove()
        raise BootError("%s: %s" % (why, "left behind: " + ", ".join(left) if left else "nothing is left of it"))

    def disable(self) -> None:
        left = self.remove()
        if left:
            raise BootError("left behind: %s; run `disable` again" % ", ".join(left))

    def remove(self) -> List[str]:
        """Take the unit away; what is left of it. A vehicle that is up is the caller's to refuse before."""
        left = []
        if self.file.exists():
            self.user("stop", UNIT)
            self.user("disable", UNIT)
        wants = self.file.parent / "default.target.wants" / UNIT
        for f in (wants, self.file):
            f.unlink(missing_ok=True)
        self.user("daemon-reload")
        self.user("reset-failed", UNIT)
        if self.word() not in ("inactive", "failed", "unknown"):
            left.append("the unit, which is not known to have ended")
        if self.read(self.note).get("linger") and self.lingers() and not self.linger("disable-linger"):
            left.append("the login's lingering")
        if not left:
            self.note.unlink(missing_ok=True)
            self.last.unlink(missing_ok=True)
        return left

    @staticmethod
    def read(path: Path) -> Dict[str, Any]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return doc if isinstance(doc, dict) else {}

    @staticmethod
    def write(path: Path, text: str) -> None:
        """In one step and to the disk: a power cut leaves the old file or the new one."""
        path.parent.mkdir(parents=True, exist_ok=True)
        new = path.with_name("." + path.name + ".new")
        with open(new, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(new, path)
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
