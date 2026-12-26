# sdv/timesync -- one time for the three boards

The Orin keeps the time, and the two boards on the switch follow it. Only the gate's script steps a clock, and only at boot;
after that every clock is slewed. Configuration only: no daemon, no NTP code and no library of ours.

| file | what it is |
|---|---|
| `orin/chrony.conf.in` | the Orin's chrony: the Wi-Fi's pool, `minsources 2` (no single server sets the clock), `rtcsync`, `maxslewrate 200`, the server socket bound to the switch address only, `cmdport 0`. No `makestep`, `allow` or `local`. |
| `orin/chronyd.default` | `DAEMON_OPTS` of `/etc/default/chrony` (`-F 1`; no `-s`, `-q` or `-Q`, which would set the clock at a chronyd start). |
| `orin/sdv-clock-floor.service` | before chronyd, once a boot: a clock behind the date of chronyd's drift file is set to it, so a cold Orin with no clock battery and no Wi-Fi starts from that date, not from the system image's (limits: below). |
| `guest/chrony.conf.in` | the Pi 4 Linux guest's chrony: the source from `sourcedir /data/chrony/sources`, `maxchange 1000 1 3`, `port 0`, `cmdport 0`. |
| `guest/sdv-time-gate.sh`, `guest/sdv-time-gate.service` | the gate. `--server A1 A2` on the Orin, `--follower` in the guest. Waits for a source (90 s, 300 s), steps once, then serves the two clients (Orin only). Ends with a state word (the table below). It exits 0 on every path but a wrong command line, so the units after it start. chronyd pulls it in, so a stop and a start of chrony serve again, with no second step. |
| `orin/sdv-time-late.service` | on the Orin and in the guest, after a gate that ended `own` or `none`: looks every 60 s, steps nothing, ends once the word is `network` or `orin`. For a run that must not be disturbed: `systemctl stop sdv-time-late`. |
| `qnx/ntp.conf.in` | the Pi 4 QNX host's `ntp.conf`, for the SDP's own `ntpd -g -x -c /tmp/ntp.conf`. |
| `install-orin.sh` | `install`, `remove`, `--check`: chrony from a folder of `.deb` files and a sha256 list, offline; refuses a missing or changed file, an unmet dependency or no fitting `systemd-timesyncd` before it changes anything, replaces no installed library, and refuses while the stack, an app or the updater runs. |
| `aaos-time.sh` | sets the Pi 5's clock once, through `sdv/aaos/orin-adb`, from the Orin's. Words: `near`, `far`, `unreachable`. |
| `time-check.sh` | read only; one word per board, no numbers. chrony on the Orin is read as root or through `sudo -n`; `unreadable` when neither works. |

## The state words
`/run/sdv-time/state` holds one word. No file: the gate has not ended in this boot. A reader that needs the right time takes
`network` (Orin) or `orin` (guest) and treats every other word, a new one too, as not checked.

| word | written by | meaning | what can follow in the same boot |
|---|---|---|---|
| `network` | the Orin's gate or late look | chronyd followed a source that two servers agree on. The gate stepped the clock to it; or, later, the clock was within 0.5 s of it with no step. | nothing: it stays when the network goes |
| `own` | the same | no such source yet, or the gate's step was refused. The Orin serves its own clock: common to the boards, not checked. | `network`, `own-step` |
| `own-step` | the late look | as `own`, but two servers agree by now and the clock is 0.5 s or more away from them. Only a step would put it right at once, and programs run: it is not made. chronyd slews, which closes a small difference. Otherwise boot again with the network there. | `network`, `own` (the source is gone) |
| `orin` | the guest's gate or late look | the Orin answered and the gate stepped the clock once; or, later, the clock was within 0.5 s of the Orin's with no step. It says nothing about the Orin's own word. | nothing |
| `none` | the guest's gate or late look | the Orin did not answer in time, or it answers by now and the clock is 0.5 s or more away. | `orin`: by the late look, or by hand with `--again` |

## The limits of the clock floor
- After a power cut the drift file's date is its last write, not the end of the run, so the clock can start earlier than the
  records of the last boot.
- The updater allows for such records in its list of container starts (`starts`) only, in no other record.
- The floor never moves the clock back.
- A drift file's date that is ahead of the real time stays in force until a boot whose gate ends in `network`.

## Order on a day
The boards may be switched on together: the guest waits longer than the Orin's gate can take, and the databroker and the
updater wait with it. An Orin that comes later still leaves the guest's word `none`. The late look turns it into `orin` only
when the clocks agree by then. A guest whose clock is far off needs a boot, or `--again` with the updater stopped.
Switch, Orin (its gate ends within 90 s), Pi 4, Pi 5, `aaos-time.sh`, the stack, the AAOS bridge, the guest, the applications.
The cluster does not wait for time.

## The templates
`@ORIN_ADDR@`, `@HOST_ADDR@` and `@SWITCH_ADDR@` are filled in by whoever builds the QNX image or runs `install-orin.sh`;
no address is in any file here. The guest's conf has none: its one source is the file `/data/chrony/sources/orin.sources`
(`server <address> iburst minpoll 4 maxpoll 6`), written with the guest's other values on `/data`; without it chronyd has no
source and the gate ends in `none`. The guest's gate and `orin/sdv-time-late.service` are installed by the guest image, so a change to them reaches the Pi 4 only with a newly built image (`/etc/default/sdv-time-gate` holds
`SDV_TIME_GATE_ARGS=--follower`). The Orin's switch address may come after chronyd's start (`sdv/orinboot` sets it at boot): nothing needs a restart.
The gate's `--again` steps the guest's clock: never run it while the databroker or the updater works.

## Going back
`install-orin.sh remove --debs DIR --sums FILE [--timesyncd FILE]` puts `systemd-timesyncd` back in chrony's place from the same folder (the file that fits the installed systemd) and takes the gate off.
On the Pi 4's QNX host, delete the one background line that starts `ntpd`; it does nothing without the Orin.

## What it does not show
No accuracy, offset or holdover figure; no PTP; not that the time is right without the Wi-Fi (state `own` means common, not right: after a cold start it is late by at
least the time the board was off); no protection against two wrong servers that agree;
no protection against another device on the switch taking the Orin's address (NTP here is not signed); not that the applications
survive a step. The Pi 5 is set, not synchronised. An OTA day needs the Orin's state to be `network`; that word is what was seen once, not a watch.
Tests: `tests/test_sdv_timesync.py` (stand-ins, no QEMU).
