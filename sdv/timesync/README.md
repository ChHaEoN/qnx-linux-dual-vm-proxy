# sdv/timesync -- one time for the three boards

The Orin keeps the time, and the two boards on the switch follow it. Only the gate steps a clock, and only once at boot;
after that every clock is slewed. Configuration only: no daemon, no NTP code and no library of ours.

| file | what it is |
|---|---|
| `orin/chrony.conf.in` | the Orin's chrony: the Wi-Fi's pool, `rtcsync`, `maxslewrate 200`, the server socket bound to the switch address only, `cmdport 0`. No `makestep`, `allow` or `local`. |
| `orin/chronyd.default` | `DAEMON_OPTS` of `/etc/default/chrony` (`-F 1`; no `-s`, `-q` or `-Q`, which would set the clock at a chronyd start). |
| `guest/chrony.conf.in` | the Pi 4 Linux guest's chrony: the source from `sourcedir /data/chrony/sources`, `maxchange 1000 1 3`, `port 0`, `cmdport 0`. |
| `guest/sdv-time-gate.sh`, `guest/sdv-time-gate.service` | the gate. `--server A1 A2` on the Orin, `--follower` in the guest. Waits for a source (90 s, 60 s), steps once, then serves the two clients (Orin only). Ends with a state word in `/run/sdv-time/state`: `network` or `own` (Orin), `orin` or `none` (guest). It always exits 0, so the units after it start. |
| `qnx/ntp.conf.in` | the Pi 4 QNX host's `ntp.conf`, for the SDP's own `ntpd -g -x -c /tmp/ntp.conf`. |
| `install-orin.sh` | `install`, `remove`, `--check`: chrony from a folder of `.deb` files and a sha256 list, offline; refuses a missing or changed file, an unmet dependency or no fitting `systemd-timesyncd` before it changes anything, replaces no installed library, and refuses while the stack, an app or the updater runs. |
| `aaos-time.sh` | sets the Pi 5's clock once, through `sdv/aaos/orin-adb`, from the Orin's. Words: `near`, `far`, `unreachable`. |
| `time-check.sh` | read only; one word per board, no numbers. chrony on the Orin is read as root or through `sudo -n`; `unreadable` when neither works. |

## Order on a day
Switch, Orin (its gate ends within 90 s), Pi 4, Pi 5, `aaos-time.sh`, the AAOS bridge, the stack, the guest, the applications.
The cluster does not wait for time.

## The templates
`@ORIN_ADDR@`, `@HOST_ADDR@` and `@SWITCH_ADDR@` are filled in by whoever builds the QNX image or runs `install-orin.sh`;
no address is in any file here. The guest's conf has none: its one source is the file `/data/chrony/sources/orin.sources`
(`server <address> iburst minpoll 4 maxpoll 6`), written with the guest's other values on `/data`; without it chronyd has no
source and the gate ends in `none`. The guest's gate is installed by the guest image (`/etc/default/sdv-time-gate` holds
`SDV_TIME_GATE_ARGS=--follower`). The Orin's switch address may be added by hand after boot: nothing needs a restart.
The gate's `--again` steps the guest's clock: never run it while the databroker or the updater works.

## Going back
`install-orin.sh remove --debs DIR --sums FILE [--timesyncd FILE]` puts `systemd-timesyncd` back in chrony's place from the same folder (the file that fits the installed systemd) and takes the gate off.
On the Pi 4's QNX host, delete the one background line that starts `ntpd`; it does nothing without the Orin.

## What it does not show
No accuracy, offset or holdover figure; no PTP; not that the time is right without the Wi-Fi (state `own` means common, not right);
no protection against another device on the switch taking the Orin's address (NTP here is not signed); not that the applications
survive a step. The Pi 5 is set, not synchronised. An OTA day needs the Orin's state to be `network`.
Tests: `tests/test_sdv_timesync.py` (stand-ins, no QEMU).
