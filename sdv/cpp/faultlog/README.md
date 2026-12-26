# sdv/cpp/faultlog: each board's record of its own faults

A fault that nobody saw at the time can be looked up afterwards: which part of the platform failed on which board, when, how often, and
in which start of the board. The record is on the board itself, needs no network, outlives a restart, and has one form for every board.

| program | what it does |
|---|---|
| `sdv-fault-log` | writes one record, shows the record, follows a program's output, takes another board's record |
| `sdv-fault-watch` | on a board that runs the stack: sees the faults and writes them |

    sdv-fault-log show --dir ~/.local/state/sdv-faults

prints one line per record: the time in UTC, the board, the part, the cause, `fault` or `security`, how often, the time since the start
of the board, and for an earlier start the word that names it. A record made before the clock was set has its time reckoned from a later
one of the same start (`about ...`), or says `time not known`.

## The form

Two files, `faults.jsonl` and the older `faults.1.jsonl`, of 128 KiB at most each. When the younger is full it takes the place of the
older one. The oldest half is lost then, and nothing else. One line is one record:

    {"v":1,"seq":7,"t":1800000000000,"up":62000,"boot":"0a0b0c0d","board":"orin","part":"connector","code":"ended","kind":"fault","n":1,"crc":"........"}

[FIL-21](../../../docs/interfaces/09-files.md#fil-21) has the members. A part, a cause and a board are words of small letters, digits and
`-`: no address, no name of a person, no position and no text of a message fits into a record, and none is written.

**A loss of power.** A line is written in one piece and then synced to the storage. A line that was cut off is closed by the next writer,
and the reader passes over what its checksum does not hold, and says how many. The records before it stay.

**A flood.** The first of a cause is written at once. The same cause of the same part again within ten minutes is counted in the file
`held`, and the next record after that carries the count. `sdv-fault-log show` shows what is held, with the time of the last.

The directory is made by whoever sets the board up. A program that finds none records nothing, says so once and goes on.

## What is seen

| cause | kind | from |
|---|---|---|
| `ended` | fault | a container of the stack that ended and that nobody had stopped; the watch over the vehicle's parts; the cluster's supervisor; an installed application that is missing; the cockpit app's own error |
| `stays-down` | fault | the same watch, the supervisor, or `sdv-stack-keeper`, when the tries are spent |
| `not-renewed` | fault | `sdv-stack-keeper` could not renew the databroker's tokens (part `tokens`). When they have ended, `token-refused` follows |
| `silent` | fault | the cockpit: the Orin's live record stopped coming; part `can`: the frames that came on vcan0 stopped, in a vehicle without a drive of its own |
| `stands-still` | fault | `sdv-stack-keeper`: the databroker runs and does not answer |
| `not-working` | fault | the watch over the vehicle's parts: a part runs, but fails in `status` for a reason of its own, three looks long |
| `away` | fault | part `can`: vcan0 is missing or down (`sdv-stack-keeper`); part `bridge`: the Pi 5 does not answer, or adb does not reach it; part `sdv-stack-connector`: it does not reach the twin |
| `back` | fault | the end of a loss, whatever it was: the part runs again, or a container of the stack has held for a minute, the databroker answers, vcan0 is up, or the updater says that the application (`ota-app`) runs |
| `rolled-back` | fault | `ota-lite`: an update was taken back |
| `release-refused` | security | `ota-lite`: a release statement was read and refused. One that is not there is not refused, nor one that waits for the car or that the car could not check (no room, no key) |
| `release-unchecked` | fault | `ota-lite`: a release statement was refused because the car could not check it: no room, no `openssl`, no key. It stays in the car |
| `token-refused` | security | the databroker had a call without a token; or a client of the platform says that its own was refused |
| `sender-refused` | security | the vehicle view's guest, `sdv-hold` and the cluster: a datagram that came from another address than the one agreed on; the cluster's scene: a second sender beside the one it follows |

[lines.cpp](lines.cpp) has the lines by which they are known.

**One loss, one record, and one for its end.** What fails because another part does makes no record: with no databroker, no vcan0, no frames or no
Pi 5 only that cause is written. A part that ended with vcan0 or with the Pi 5 is no `ended`. A `back` is written only after a loss of the same
part. Losses that follow each other within ten minutes are counted, so three ends of the databroker read as one record and two held, and so do their
three returns.

With tokens on, `sdv-stack-keeper` ends some containers of the stack at each renewal and starts them again. It kills them, so none of that is a
record. An open stream of any other client ends with its token, and the databroker gives no error with it: no `token-refused` comes of
that either. Without that keeper (a stack by hand) such a container ends by itself with its token, which is an `ended` record.

## On the Orin

    mkdir -p ~/.config/systemd/user
    sed "s#@BIN@#$HOME/bin#" sdv-fault-watch.service.in > ~/.config/systemd/user/sdv-fault-watch.service
    systemctl --user daemon-reload && systemctl --user enable --now sdv-fault-watch

`$HOME/bin` stands for the directory of the platform's programs. The unit runs beside the vehicle, so it sees the vehicle's own end as well.
It is stopped for a measurement like the other programs.

With `--notice` it also writes `security.json` into the spool directory: the last record of each security cause, its time to the minute and its
count, and nothing else. The twin connector takes it from there ([sdv/connector](../../connector/README.md)). A repeated cause is a new
record after ten minutes at the earliest, so it cannot flood the twin. A record more than a minute ahead of this board's clock is passed over,
and one made before the clock was set has its time from a later record of the same start; until there is one, it is not told.

## On the Pi 4

`sdv-fault-log follow` stands behind the program whose output it reads, passes everything on unchanged, and writes the record. On the QNX
host, for the cluster's supervisor:

    cl-super ... 2>&1 | sdv-fault-log follow --dir DIR --board pi4-host --part cluster >> LOG

It is POSIX and C++17 without a library of this tree, and builds with the SDP's `q++`:

    q++ -Vgcc_ntoaarch64le -std=c++17 -O2 -D_QNX_SOURCE -o OUT/sdv-fault-log sdv_fault_log.cpp record.cpp lines.cpp

In the Linux guest `sdv-fault-watch` runs without `--run`: `--status` gives it the guest's updater, `--logs` the directory of its logs.

## On the Pi 5

The cockpit app writes the same form into its own files
([FaultRecord.kt](../../aaos/cockpit-app/app/src/main/kotlin/sdv/cockpit/FaultRecord.kt)): its own end by an error, and the Orin falling silent.

## One place to look

`sdv-fault-log take --dir DIR --board pi4-guest` reads what `sdv-fault-log show --raw`, or the cockpit's two files, hold on another board and
keeps the new records in `other-pi4-guest.jsonl`. `show` lists all boards together. A line of another board than the one named is refused.
How the text comes from board to board is not part of this package.

## Tests

`tests/test_sdv_faultlog.py`; the cockpit's part in `FaultRecordTest.kt`.

## What this does not show

- A call with a token that is false or has ended: the databroker of this version refuses it and writes nothing about it. Only a client of the
  platform that says so itself is seen.
- That a board's storage keeps what it was told to sync.
- A fault of the Android system, of the QNX host's own drivers, or of a program that ends the whole board: only a gap between two starts is left.
- How often a cause came in the ten minutes after its last record, when the board starts again before they are over: that count is lost. Until
  they are over the notice gives the count of the last record.
- More than 64 causes in one program within ten minutes: a new fault is then not written. A security event always is.
- The order of another board's records when an older set is taken after a newer one: `show` lists them as they came.
- The oldest half of the record, when the disk is full at the moment the younger file takes its place.
- When exactly a part stopped working or worked again: `not-working`, and a Pi 5 that went while the bridge ran, come about half a minute late,
  and their `back` a minute late (`sdv/vehicle/vehicle_watch.py`: HANG_LOOK_S, HANG_LOOKS, HANG_HELD_S).
- The end of a loss that `down` cut short, and the end of a security event.
- Who refused a token: any line with `UNAUTHENTICATED` in the output that is read counts.
- Whether an end was a fault: a container that does its work and ends by itself reads `ended`.
- What comes after the end of `sdv-fault-log follow`: the program that writes to it gets SIGPIPE, so whoever joins them has to allow for it.
- Who altered a record: the checksum finds damage, not a person with rights on the board.
