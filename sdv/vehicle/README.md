# sdv/vehicle: the vehicle's programs on the Orin, by one command

`up` starts the programs that run on the Orin, in order. `status` says per part and per board whether it is live, off or
failed, and why. `down` stops what `up` started. The programs are the ones of the other folders, each started by its own
start line and unchanged.

**What this does NOT demonstrate:** it has run on a PC only, with loopback addresses and a stand-in for the Pi 5's adb. The
Orin's own start lines (the adb server, the bridge to a board, the agent's unit, S-CORE's feeder, the scene) are held by
tests with stand-ins. It shows no board, no screen and no timing. A part that runs on and does nothing (halted, or its loop stands) is shown as failed and is not started again; `watch` itself has nobody that starts it again.

## Run it

```
python3 sdv/vehicle/vehicle.py up --board-free       # everything the config describes, but the connector
python3 sdv/vehicle/vehicle.py status
python3 sdv/vehicle/vehicle.py down
python3 sdv/vehicle/vehicle.py enable                # at each boot, off by default: see "At boot"
python3 sdv/vehicle/vehicle.py disable
```

| option of `up` | what it does |
|---|---|
| `--board-free` | your word that nothing measures on the Orin. Role `orin` needs it, and it lifts no refusal |
| `--config F` | the config file (default `~/.config/sdv-vehicle.json`) |
| `--without PART` | leaves a part out: `car-state`, `feed`, `backup`, `scene`, `display`, `cockpit` or `drive`; may be repeated |
| `--connector` | starts the connector to the cloud too. Nothing else starts it |
| `--wait S` | how long to wait for every part to show output (default 90) |

`up` ends with 0 when every part is live, 1 when it refused or undid itself, 3 when every part runs but one shows nothing
yet, or when a board does not answer: it names that board. `status` ends with 1 when something has failed or nothing is up. While an `up` is at work it shows the parts that this `up` has not
started yet as off, and says so. The age of the databroker's values is the age of the witness's file: when the witness does not run, the
`stack` row is failed, and `car-state`, `feed`, `bridge` and `drive` say that the age is not known.

It is run by the login that may use Docker, never as root. Nothing starts at boot unless `enable` was run. The boards
may be switched on in any order. Only `bridge` cannot start without its board, the Pi 5: it is left out and started when the Pi 5 answers. The
senders to the Pi 4, the agent and the push start without their board and go on by themselves when it comes.

## The parts, in the order they start

| part | what is started | live means |
|---|---|---|
| `stack` | `sdv/stack/stack.py up` on `vcan0`, every container but the hazard app | its containers run and the databroker answers |
| `connector` | the stack's `--connector`; with an `agent` it reads the agent's report, for the cockpit's settings | it sent to the twin within three minutes. The line adds what an hour's cap of its limiter holds back |
| `keeper` | [`sdv-stack-keeper`](../cpp/keeper/README.md): it starts the databroker, the lamp's stand-in, the CAN provider and the witness again when they end or stand still, ten tries for each outage, with growing waits | it runs, and has given nothing up. Once the tries of a container are spent the row says so, until that one was started again |
| `scene` | `sdv-scene-send` with a recording, in step with `drive` (below) | a socket towards the Pi 4, and its loop turns |
| `drive-state` | `sdv-drive-state`, live behind Autoware or from the drive's recording, in step with `drive` | it tells the databroker whether the automation has the car. A needed part: without it nothing takes the car for parked, and no update runs |
| `drive` | the recording's CAN log on `vcan0`, over and over, by [play.py](play.py): one that was held sends nothing late, and goes on where the drive is by now; it ends with a loss of `vcan0` and is started again (below) | frames appear, and their values reach the databroker |
| `car-state` | `sdv/cpp/carstate/car-state-start.sh` | connected to the databroker, and values are fresh |
| `feed` | `sdv/cluster/feeder-start.sh`, or a deploy set's `score-start.sh` | a socket towards the Pi 4, its loop turns, and values are fresh |
| `backup` | `sdv-cluster-backup` | a socket towards the Pi 4, its loop turns, and CAN frames come in |
| `display` | `sdv-display-egress`, with the driving mode, and the Pi 5's heartbeat when the agent runs | its page gives a fresh record |
| `adb-server` | `sdv-cockpit-orin server start` | it runs from the pinned image, with its socket |
| `bridge` | `sdv/aaos/vhal_orin.py` | its tap runs, it has not lost the Pi 5, and values are fresh |
| `agent` | `sdv-cockpit-orin agent start`, its downlink off, or on with `cockpit.wishes` | the Pi 5 answered it within a minute |
| `push` | `sdv-cockpit-push` | the cockpit app took its last send |
| `watch` | `vehicle.py` itself, with the rules of [vehicle_watch.py](vehicle_watch.py): it starts every part above again that ends, but the stack's containers, which are the keeper's | it runs. The line adds what it has started again, and how often |

**A part that ends** is started again at once, and then after waits that double, ten tries in all: the keeper's own budget (`vehicle_watch.py`: TRIES,
WAIT_MAX_S). A part that has held for a minute since has its tries anew. An end that costs no try, with vcan0 or with the Pi 5, doubles the wait too,
so a connection that comes and goes makes no flood of starts. After the tenth it stays down until the next `up`, and its row in `status`
says so. The connector waits longer between two starts, since it refuses one that follows the last too soon. That holds from one `up` to the
next as well: an `up` that comes too soon, or whose connector does not start, brings everything else up and says so, and `watch` starts
the connector when it may. The rules:

- **Never two copies.** Whatever is left of the ended part is ended first, its own children too. When something of it does not end, no new one is started.
- **Only what this `up` started.** An adb server or an agent that somebody else has started since is left alone. The updater, its boot unit and the
  app's container are never touched, so no update is cut off.
- **Not while `up` or `down` works.** A part that ends during an `up` is a failed start, as before. `down` ends `watch` before any other part.
- **No old value passes as new.** Each part is started by its own start line, and reads the databroker anew. The age of a value is the
  databroker's time stamp, which a new start of its reader does not change.
- **The keeper** is started again too, but not after it gave the databroker up, nor when the stack's containers were removed. To keep a container of the
  stack stopped, end `watch` first and then `keeper` (`run/log/PART.pid` in the state directory has their numbers).
- **A Docker or systemd that does not answer** says nothing about the connector, the adb server or the agent: they are left as they are.

**A part that runs and does not work** is not started again: `watch` says it in its log, and `sdv-fault-watch` makes a record of it
([sdv/cpp/faultlog](../cpp/faultlog/README.md)). It asks for each part, again and again, what `status` asks. Three failed looks in a row are a loss, and a
minute of good ones ends it (design values, `vehicle_watch.py`: HANG_LOOK_S, HANG_LOOKS, HANG_HELD_S). What fails only because the databroker, vcan0,
the frames or the Pi 5 is gone is left out, and that cause is said once.

**A board that is not there.** `up` starts everything but `bridge` without the Pi 5, and everything without the Pi 4. It does not wait for them, names
them and ends with 3. When the Pi 5 opens its adb port, `watch` starts the bridge, and touches no other part. As the port opens before the Pi 5's boot is
complete, the bridge's tries are not spent in the first three minutes after that. Once they are spent, a Pi 5 that goes and comes again gives them anew.
A Pi 5 whose port answers while `adb` refuses it (offline, not authorised) counts as away in the same way: the bridge waits, spends no try, and is
started when `adb` takes the Pi 5 again.

**When `vcan0` goes**, for however short a time, the player ends. `watch` starts it again when `vcan0` is up, which costs none of its tries, and `scene`
and a recorded `drive-state` begin with it, as after every end of the drive: the three tell of one moment of the log.

**Run `down` before a deployment.** A part that ends is started again from the files that lie there then, so new files under a vehicle that runs would put
new programs beside old ones.

**The street and the needle.** `scene` and `drive` play two recordings of one drive, the street's and the CAN log
(`sdv/sim/onedrive.py` makes both). `up` lays 40 plays of each in one file, both with the CAN log's length as the time from one
play to the next, and the scene's sender starts at the first frame on `vcan0`: `up` starts the player only once the scene's wrapper
says that it watches, and refuses when it does not come to that; it is told that frame's time, so the
time it takes to read the file puts nothing out of step. After the 40th play both start again together;
the cluster then has no street for about a second, since it takes a sender that starts again only when the old one has been
silent for a second (QM-FEED.md, rule 18). A scene recording that names another drive than the CAN log's (its `drive` line holds the
log's SHA-256) is refused, and so is one that is longer than the log; one made before that line is taken by its length alone, and `up`
says so. One whose 40 plays are more than the sender reads is refused too. With `--without drive` the scene plays by itself, in step with nothing.

**When one of them ends.** A `scene` or a recorded `drive-state` that is started again goes on in the play that is under way: the wrapper that
saw the play begin writes down when that was. The scene's sender takes that time and sends on from there; the state's recording
is cut there, and begins with what a live state would be told at that moment. When the time is not known, it waits for the next start of the
player, and `status` says so. A `drive` that ends takes the two with it: what they tell belongs to a drive that is over. All three
begin a first play together.

The senders to the Pi 4 write down no send, so their output's age cannot be read. `status` looks at whether the program that
holds the socket still runs and waits by turns; one whose loop turns but whose sends are lost still reads live. A part halted
by SIGSTOP is failed, and so is a feeder whose reads fail.

A board is live when it answers: the Pi 4 and its guest to a ping, the Pi 5 through the agent. The clock's word is
`sdv/timesync/time-check.sh`'s. What the Pi 4 shows is not seen from the Orin, and `status` says so. The hazard app is the
updater's (`sdv/ota`), an example that is not in the vehicle's default set (UN R48, its README): it is neither started nor stopped here, and the row `app` only says whether its container runs.
An application with a place of its own ([sdv/ota](../ota/README.md)) has a row of its own, `app NAME`, once its boot unit is installed; both units are held to
the tokens of `vss_auth`, and `down` waits for both.

The rows `consent` and `recorder` say which of three states holds: given, withdrawn or never asked. Without a consent the row
`connector` stays live and says that it runs for the update only: that is no fault of the link.

## Consent, for each purpose

**Until somebody says yes, nothing is sent but what the software update needs, and the drive is not recorded.** So before a
demonstration or a day with the twin, once per computer:

```
python3 sdv/vehicle/vehicle.py consent give all          # the one step; it holds until it is taken back
python3 sdv/vehicle/vehicle.py consent show
python3 sdv/vehicle/vehicle.py consent withdraw all      # or single purposes: consent withdraw drive recorder
```

| purpose | what it covers |
|---|---|
| `drive` | speed, lights and the apps' state, sent to the twin |
| `cockpit` | the cockpit's settings (units and set temperatures), whether the cockpit answers, and what became of a setting the cloud asked for, sent to the twin |
| `remote` | wishes from the cloud to the car: a cockpit setting, a scenario. It needs `cockpit` |
| `recorder` | the drive's values kept in the run's directory on this computer until `down`. Nothing of it is sent |
| `update` | the connection and what a software update needs. It rests on no consent, and it cannot be switched off here |

This table is what the user says yes to. When a row comes to say more, its number in `owner.py` (`TEXT`) goes up. A yes to the
older row then counts as not asked: the next `up`, and each `consent` command, takes it out of the record and says so. The yes
to `cockpit` from before it named the link and the answers is such a one, so give it again.

Each purpose is `given`, `withdrawn` or `never asked`; the last is a state of its own and lets nothing through
(`DEFAULT_GIVEN` in `sdv/connector/consent.py`). The twin gets the word of each, so its page says why no drive data is there. A
change needs no restart: after a withdrawal the open batch is thrown away, the twin's view of the drive is cleared, the recorder
stops and what this run had recorded is deleted, in a stack that stays up for days too, the older of the log's two files
included. When Docker does not answer, the files are deleted all the same; a recorder that may still run cannot be stopped, so
the command ends with an error that says so and names itself as the one to give again. `status` says it as long as files are
left, and the next `up` deletes them. Giving `recorder` in a vehicle that is up lets the witness keep values from then on; the recorder itself starts with
the next `up`. If the twin does not take the clearing, it is sent again a few times; if it still shows the values then, the
twin's page says so and `twinctl erase-car` removes them. The record is
`~/.local/state/sdv-vehicle/consent/consent.json`; one that cannot be read permits the update's data only. An older
connector image, which would not read the record, is refused at `up --connector`.

**What the cockpit app shows.** Its line "Cloud link" says whether this computer has a connection to the cloud's port, and nothing
about a consent. With `--connector` and no consent the connection stands, for the update, so the line reads "Connected" although
no drive data goes. Without `--connector` it reads "Not connected", which is so. Neither is a fault. A line in the car that says
"no consent", and a page there that asks for it, are still to come.

## A new owner

```
python3 sdv/vehicle/vehicle.py hand-over                                  # says what it would do
python3 sdv/vehicle/vehicle.py hand-over --yes --board-free --cockpit     # does it
```

It refuses while a vehicle is up or something measures. It deletes the consent record, so that nobody was asked, deletes the
cockpit's reports, the wishes and the agent's own files, takes a waiting scenario out of the updater's request, deletes the
last run's logs and sets the trip to 0. With `--cockpit` it clears our own app's data on the Pi 5, which must be on: the app
then asks for its permissions again, and an assistant's model file must be copied in again. The odometer, the update's state
and its logs stay. The command names what it does not reach; the cloud's copy goes by `sdv/cloud/twinctl.py erase-car`.

## What it stops, and what it refuses

- `up` writes a random word down before it starts anything. The processes carry it in their environment and the stack's
  containers in their run label. The adb server, the bridge's tap and the agent's unit are written down by their own IDs.
  `down` stops these and nothing else, so another run's stack or an adb server that was there before stays.
- `up` refuses beside another run: its stack, bridge, agent unit, feeder, a service on the same port, or a sender on `vcan0`.
  Right after a `down` the databroker's port is held for up to a minute by its own closed connections, where it had the host's network: `up` says so and waits that time out.
- `up` refuses beside a measuring run, before anything starts and once more before the stack. Everywhere that is a QEMU guest,
  a step-3 run, an exit test or a record run (the bridge's own rule, `sdv/aaos/vhal_launch.py`), and a marker: the file
  `~/.local/state/sdv-vehicle/measuring`, the updater's `/run/sdv-local/measurement` or `platform-quiesce.sh`'s,
  below `~/.local/state` and below the `XDG_STATE_HOME` that the start command itself has. A login that runs the script with that
  variable must give it to the start command too, for the unit at boot in `~/.config/environment.d`: else the marker is not seen.
  On the Orin it is also a
  program named like this repo's measuring ones (`run-*.sh`, `latency_probe.py`, `ipcbench_client.py`, `cyclictest`, `chrt`)
  or any program with a real-time thread, which is named. Kernel threads are passed over, and so are two that always run:
  `rtkit-daemon`'s watching thread (the service gives audio programs their priority) and the sound threads `pw-data-loop` of
  `pipewire`, `pipewire-pulse` and `wireplumber`. The program's and the thread's name must both fit, and a program's main
  thread never passes. The config's `standing` adds pairs; add one only when it runs with nothing measuring.
- **What that cannot see:** a run at normal priority under another name, one driven from another computer that is between two
  steps, a load on the GPU alone, and a run that begins after `up`. That is what `--board-free` asks you about.
- A `vcan0` that is not there is made with an interface index of the run's own, and `down` deletes only that one.
- It stays up for days, so the stack runs with `--standing` (`sdv/stack/README.md`): the witness's log keeps the newest values
  in two files of a fixed size, and the recorder ends after the start. `down` deletes both with the run.
- A failed or interrupted start is undone. If `up` itself is killed, `down` finds the parts by the word.
- `down` leaves an empty lock file and the last run's logs in `~/.local/state/sdv-vehicle/last-log`, for this login only.
  `sdv-cockpit-orin`'s own directories under `/run/sdv-local/cockpit` stay until the next boot, and so does
  the scenario lock that the stack makes, `/run/lock/sdv-scenario.lock`.

## At boot

**It has never run on the board.** The tests run it over stand-ins of systemd, with made-up boots, and no unit was installed.

`enable` takes `--config`, `--without` and `--connector` as `up` does. It prints the unit and what else it changes, and writes
only with `--yes`. This is the one output that shows paths. It starts nothing now.

- **A user unit**, `~/.config/systemd/user/sdv-vehicle.service`. `up` is the login's command and never runs as root, so its
  unit needs no root either. For a start with nobody logged in the login must linger: `enable` turns that on (by `sudo -n` when
  the login may not), and `disable` turns it off again only when `enable` had turned it on.
- **The order.** A user unit cannot name system units, so `up --boot` waits itself: for `docker.service` (it never starts
  Docker), the Orin's address on the switch and the end of the time gate, but for no other board. All waits
  together are bounded. Every word of the gate lets the start through, since the boards share the Orin's
  clock in any case. With `network` nothing is held back. With `own` or `own-step` the clock is not checked, and the updater
  refuses every signed statement; the `Orin` row of `status` says so. A bridge that fails
  its first start at a boot does not undo the start: `watch` tries it again, since the Pi 5's port opens before its boot is complete.
- **The refusals are those of `up` by hand**, looked at before the wait and after it. `enable` gives `--board-free` for every
  boot to come. So whoever measures over a reboot must first `touch ~/.local/state/sdv-vehicle/measuring`, and remove it
  afterwards: the marker under `/run` does not live through a reboot.
- **One attempt per boot.** The unit has no `Restart=`, and a second `up --boot` in the same boot is refused. The row `at boot`
  of `status` says how the attempt ended, with the reason. After a refusal, run `up` by hand.
- **A power cut**, also in the middle of a start, leaves the run's file. The next `up` sees that it is another boot's, takes
  down what is left of it, and then starts.
- **The updater's boot unit** (`ota-reconcile.service`) waits for the databroker and the drive's first speed, then starts the app and judges its health. It
  holds the app's container only, and `up` holds none of it. If the databroker went away meanwhile, a good app could be rolled
  back. So a failed start and `down` first wait, bounded, until that unit has ended. They do not
  wait while no speed has come in this run: the unit has touched nothing then, and ends `deferred` by itself.
  The drive starts right after the stack for that reason: an app without inputs fails its check. Only the scene and the drive's state come before it,
  since they may wait for the drive to begin.
  That unit's wait is bounded, and `up` may take longer to bring the databroker up. `--without drive` gives it no speed either. Then no app runs, and the row `app` of
  `status` is failed and names the way back: `sudo systemctl start ota-reconcile.service` once `stack` and `drive` are live. If that
  unit's own last day is over, it refuses, and `ota_lite.py unit start` writes a new one (`sdv/ota/README.md`). With the
  databroker's tokens on, both need `--vss-auth` and the directory of `vss_auth`, the first when it is installed.
- **At a shutdown** the unit runs `down`, but the login's services get only what `user@.service` allows: two minutes in
  systemd's own file, a few seconds with Ubuntu 24.04's drop-in. A `down` cut off there is cleared by the next
  `up`, as after a power cut, and the connector's last flush may be lost. Run `down` first for an orderly end.
- **`disable`** refuses while the unit's vehicle is up. After it no unit, link or note is left.

## The config file

JSON, mode 0600, outside the repo; [vehicle.example.json](vehicle.example.json) has the form, with addresses that are
refused until they are replaced. A wrong key is named, its value never. No line printed, but `enable`'s, holds an address or a path of it. A
part's own words are cleaned of addresses, paths, this login and the hosts of `/etc/hosts`; another bare host name cannot be told
from a word, and a path with a space may leave its last word.

| key | what |
|---|---|
| `format`, `role`, `cpus`, `bin` | 1; `orin` or `pc`; the stack's CPU list; the directory of the C++ programs, on the Orin, the deploy tree's `bin` |
| `standing` | optional: a list of further real-time threads that always run, each `PROGRAM/THREAD` by their names in `/proc`, a main thread's too |
| `vss_auth` | optional: the databroker's token deployment, see below |
| `vss_auth_required` | optional: `true` refuses `up` and `enable` without `vss_auth`; `false` when left out (`VSS_AUTH_REQUIRED` in `vehicle.py`) |
| `addresses` | `orin`, `pi4`; optional `pi4_guest`, which then gets the cluster's feed too, for its vehicle view (the backup and the scene go to the Pi 4 alone: nothing in the guest reads them), and `laptops`, which may read the Display over the switch |
| `stack` | `venv` (`sdv/sim`'s), `recording`, `images` (`loaded` on the Orin); optional `cache`, `after_start`, `app_signals` (each app whose own signals the databroker loads: every app the updater may install, and the overspeed app when `cockpit` is there, since the push reads its values) |
| `feed` | `kind` `python` with `venv`, or `score` with `score_dir` and optional `supervisor`: `cl-super`, or `lifecycle` for S-CORE's launch manager (`sdv/score/README.md`), `cl-super` when left out; a `FEED_SUPER` in the environment that names another is refused; optional `drive_state` |
| `drive_state` | one of `recording`, `sdv-drive-state`'s lines of this drive (`sdv/sim/onedrive.py` makes them as `drive.jsonl`), and `node`, the start line whose output is `sdv_drive_node`'s lines |
| `car_state` | `state_dir`, made once by `sdv-car-state init`; optional `simulate` |
| `scene` | `map_file`, `pack`, `recording`, `utc_offset_min` |
| `cockpit` | `serial_file` (the Pi 5's adb address, mode 0600), `state_dir`; optional `status_file` (the updater's) and with it `answer_dir` (the updater's spool directory: the cockpit then shows its `update.json` and the user's answer goes there); optional `wishes`: `true` lets a wish of the cloud change a setting, only while the car stands and with the bridge running (`sdv/aaos`), `false` when left out; `adb` for role `pc` |
| `connector` | `device_dir`; optional `spool_dir` with `status_dir`: without them, or in a run without `--connector`, the cockpit reads NO DATA for the cloud; `up` and `status` say it when the connector runs. The image is `sdv/stack/images.json`'s pin |

A section left out is a part left out; `addresses`, `stack`, `feed` and `drive_state` are needed.

## The databroker's tokens

Without `vss_auth` the databroker answers anyone on this host, as before. With it the databroker checks a token on every call
([sdv/vssauth](../vssauth/README.md)). Make the deployment once, in a directory that a reboot keeps, for as long as a run may
last, a week at most:

```
python3 sdv/vssauth/vss_auth.py make <dir> --feed vcan --hours 168
```

- **Every start renews the tokens first**, for as long as they were last given (`make` or `renew`). So they may end while the
  vehicle is off. A renewal that fails stops the start.
- **While the vehicle runs the [keeper](../cpp/keeper/README.md) renews them** at half of their life, and lets a second CAN provider take
  the first one's place, as that program reads its token once. The `stack` row of `status` says when the last tokens end. A renewal that
  fails makes the `keeper` row failed; it is tried again. Should the tokens end all the same, the `stack` row is failed until new ones
  are there. A renewal by hand is taken up too.
- `up` and `enable` refuse a directory that holds no deployment for the `vcan` feed, a host without `openssl`, and an installed
  `ota-reconcile.service` that does not name the same directory. Without `vss_auth` they refuse a unit that names one: nothing
  would renew its tokens.
- The databroker shows the deployment's certificate, and what `status` and the keeper ask is asked over TLS: another program on its
  port does not count as the databroker. A deployment from before there was a certificate is refused; make it again.
- Every part gets the directory in `SDV_VSS_AUTH`; the Display and the push, which have no start script, get their own token's file.

## On a PC

Role `pc` runs the same parts without the adb server. The bridge and the agent are started by `vhal_launch.py` and
`cockpit_agent.py`, with `cockpit.adb` in adb's place: a script that runs `sdv/showall/standin_adb.py`.

Tests: `tests/test_sdv_vehicle.py`, over stand-ins of every program and of docker.
