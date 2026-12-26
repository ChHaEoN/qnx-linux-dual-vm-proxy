# The cluster feed over S-CORE inside a board

Eclipse S-CORE's `mw::com`, with its LoLa shared-memory binding, carries the cluster feed inside each board. Between the
boards the feed stays the UDP datagram of [sdv/cluster](../cluster/README.md), unchanged.

```
 ORIN                                               PI 4 (the QNX hypervisor host)
 feeder --LoLa--> cl-gw out ====UDP 7190====> cl-gw in --LoLa--> cluster
```

This directory holds the library, the gateway, the Orin's start line and the tests of both hops on x86 Linux; the Orin's
feeder is [sdv/cpp/clfeed](../cpp/clfeed). The cluster's own reader is `qnx-cluster --source score`; by default, and as the
fallback, the cluster reads the UDP feed itself.

Each side has one sender and one reader, so this is an extra hop. It takes the network socket out of the feeder and of the
display process; it makes nothing faster and nothing safer.

| file | what it is |
|---|---|
| `cl_score.h` | the library's C interface: offer, send, take, the counters |
| `cl_score.cpp` | the library over `mw::com`; the only file of the feed's own that includes S-CORE |
| `cl_late.h` | the late rule and the gap rule, in plain C |
| `cl_ends.h` | the feed's two ends from the file the host writes, in plain C: for `cl-gw`, the cluster and its scene program |
| `cl_gw.cpp` | `cl-gw`, the gateway: `in` takes UDP and publishes, `out` takes and sends UDP |
| `pi4.json` | the Pi's instance, `sdv/cluster/pi4` (instance 2) |
| `orin.json` | the Orin's instance, `sdv/cluster/orin` (instance 1) |
| `cl_load.h` | the reader's loader, for a plain C program that links nothing of S-CORE |
| `cl_load.c` | the loader over `dlopen` |
| `score_probe.c` | the tests' sender and reader, which load `libcl_score.so` with `dlopen`; never deployed |
| `BUILD.overlay` | the Bazel `BUILD` file of the package |
| `build_score.py` | the build inside a clone of S-CORE's communication |
| `requirements-ci.lock` | pytest and what it needs, by hash, for the hosted build (`.github/workflows/score-build.yml`) |
| `score-start.sh` | the Orin's start line: `cl-gw out` and `cl-feed` under `cl-super`, or under the launch manager |
| `lc_super.cpp` | `lc-super`, which joins the two programs to S-CORE's launch manager |
| `lc_feed.json` | the launch manager's configuration: the order, the bounds, what happens at the end |
| `lc_logging.json` | the launch manager's log goes to the console |
| `LC.BUILD.overlay` | the Bazel `BUILD` file of `lc-super` and the configuration |
| `build_lifecycle.py` | the build inside a clone of S-CORE's lifecycle |

## The rules

- **The bytes pass unchanged.** The gateway judges, repeats and renumbers nothing. The cluster's decoder, drop rules and
  stale rule are today's files.
- **The late rule.** A reader drops and counts a sample stamped more than `CL_LATE_NS` before its clock. A stamp after its clock
  is age 0. A stamp is `CLOCK_MONOTONIC` and never leaves its board.
- **The gap rule.** When more than `CL_GAP_NS` passed since `cl-gw in`'s last turn, it was paused, and what waits in its socket
  has no known age: it publishes none of it. It drops until the socket is empty, or as many datagrams as the receive buffer can have
  held, so that a sender that never pauses does not keep it from publishing.
- **The peer.** `cl-gw in --peer ADDR` publishes that sender's datagrams only; it counts and drops the others, and is then not bound
  to the any address. If the Orin's address changes, that means NO DATA, and only the count `foreign` in the gateway's end line says why. Without it every sender's datagram is published. A forged source address passes it.
  `--ends FILE` gives `--bind` and `--peer` in one, from the file the Pi's host writes at its start (two lines, `HOST_ADDR=` and
  `PEER_ADDR=`). The Pi's gateway starts with it ([pi4/score/gw.args](../cluster/pi4/score/gw.args)), so its start line holds no
  address. A file that does not give both is a refused argument: nothing is published, and the cluster shows NO DATA.
- **One provider of an instance.** LoLa refuses a second one.
- **Anything dead or missing** means that nothing arrives, and the cluster shows NO DATA. Any start order works, and each
  process can be started again alone.
- **A configuration S-CORE cannot use** ends `cl-gw` with exit 1 and one line. S-CORE raises SIGABRT on most of them, so
  another program that calls `cl_score_init` ends there unless it catches the signal.
- **Two configurations that differ.** S-CORE does not compare the two ends of a service: another `eventId` ends the reader's process, and
  too few slots leave it with nothing. So `cl_score_init` refuses a file in which `serviceId`, `eventId`, `numberOfSampleSlots` or
  `maxSubscribers` is not the library's own (7190, 1, 8 and 2). A line on stderr names the number, its value and the one that is asked
  for. A file edited by hand is refused at every start too, also where S-CORE alone would have run on it, and so is a file with a
  second service of other numbers: its program ends with exit 1. Every sample carries a layout number, and one of another build is
  counted as bad; the first is a line on stderr with both numbers. An end built before this rule checks neither.
- **A refused subscription** is a failed take, once a look: `cl-gw out` and the cluster count it under `errors`, say it once, and run on.
- **An address that comes late.** While the host does not have `--bind`'s address, `cl-gw in` waits for it and tries twice a second;
  a stop ends it at once. `cl-gw out` runs on and tries at a datagram, at most twice a second. Either is one line. Any other error of the
  socket ends the start.

**How old a value can be when it is shown as live.** The datagram's age field holds the age at the feeder and nothing after it. What the
path may add, unseen by the reader:

| part | at most |
|---|---|
| the Orin: `cl-feed` to `cl-gw out`, through shared memory | `CL_LATE_NS` |
| the network between the boards | not bounded and not seen: the boards' clocks are not compared |
| the Pi: the socket of `cl-gw in`, whose stamp is the time of the receipt | `CL_GAP_NS`, for a datagram that has no other before it in the socket |
| the Pi: `cl-gw in` to the reader, through shared memory | `CL_LATE_NS` |

So the Pi's hop may add `CL_GAP_NS + CL_LATE_NS`, and neither counter moves. Behind a queue the socket's part is that much for each datagram in
front. And a process paused between its last clock read and its send can still send that one old datagram when it runs again, however long it stood.

A reader takes the newest 3 samples at most at each look; older ones are skipped, uncounted. LoLa knows an application by
its user, so two processes of one user that read the same instance each need a configuration with an `applicationID` of
its own: without one the second reader is not refused, and S-CORE ends one of them (abort), when it closes or while it
still takes samples. `pi4.json` and `orin.json` name none, since each instance has one reader today.

LoLa's files are open to every user of the host: `/dev/shm/lola-ctl-*` has mode 0666, and `/tmp/mw_com_lola` and the
directories in it 0777, whatever the umask; `/dev/shm/lola-data-*` follows the umask. So any local user can write the control
file or plant an offer. On QNX, `lola-ctl-*` and `lola-data-*` are in `/dev/shmem`, and everything else is under
`/tmp_discovery` only. `pi4.json` and `orin.json` name no `allowedConsumer`, no `allowedProvider` and no strict permissions,
because each board runs the feed under one user.

## Files that are left behind

**A guard file.** Each open of LoLa's shared memory makes the file `lola-*_lock` in `/tmp` (QNX: `/dev/shmem`) and removes it at once. A
process that is killed in between leaves it. Every later open would then wait 500 ms and end its process with SIGABRT. So the library
opens nothing while such a name of this service stands, and removes the file when all of this holds:

- it is a regular file of the process's own user, with the name of a file of service 7190; a link or another kind of file is not
  followed and not removed;
- it stood unchanged for 1 s;
- on Linux, no process has it open. The kernel says so: it grants a write lease only then. The owner of a guard keeps it open, so a
  process that is stopped or slow inside its open keeps its guard, however long it stands.

A reader does this at its looks, without a wait. A provider waits at its start while a guard file stands, 1.5 s at most. One that may not be
removed is an error for the reader at each look, and the end of the provider's start. One that another process removes first is gone,
and no error.

*What remains on Linux:* the owner closes the file and then removes it. One stopped between the two for over 1 s loses a guard that it needs no
more. When it runs again it removes the name, which may by then be another process's guard. That matters only if a third process opens
the same memory while the second one makes it. With one provider and one reader there is no third.

*On QNX* there is no such lease, so 1 s without a change is all that is asked. An owner that is stopped inside its open for over 1 s then
loses its guard. Two openers do each other no harm. A reader opens only what is offered, and a provider offers when its memory is made; a
reader that all the same meets memory half made may end, and its supervisor starts it again. Without the removal every start of
a reader ends in that time. This part follows from the sources; it has not run on QNX.

**Files of another user.** The offer is refused when an earlier run was another user's: LoLa's marker files stay after a clean end too. `cl-gw`
and `cl-feed` say so. The files are `/tmp/mw_com_lola/partial_restart/*` (QNX: under `/tmp_discovery`), `/dev/shm/lola-*` and `/tmp/lola-*_lock` (QNX: both
in `/dev/shmem`). Stop the feed, then remove them as their owner or as root, or restart the host.

**No room.** On Linux the provider asks before it maps anything whether four pages (16 KiB) are free in `/dev/shm` or in use by this service,
and ends with exit 1 and a line if not. Without that the first write ends it with SIGBUS. Memory that fills up between the question and the write still does.

## The build

```
python3 -B sdv/score/build_score.py check
python3 -B sdv/score/build_score.py build --clone ~/score-sdv/communication
python3 -B sdv/score/build_score.py build --clone ~/score-sdv/communication --arch arm64
```

The clone is [communication](https://github.com/eclipse-score/communication) v0.7.0, commit `e4fba937`, the version
S-CORE 1.0 pins. The build is upstream's own: its Bazel, its lock file, its toolchains. Our sources are copied in for the
build and removed after it; `DO_NOT_TRACK=1` goes to Bazel, since a module among upstream's reports each fetch to its maker without
it; settings of the user or the host (a `.bazelrc`, a `user.bazelrc`) are left out or refused. The
results go to `~/.cache/sdvscore/<arch>/<sources digest>/` and never into the tree, with S-CORE's LICENSE and NOTICE, its
baselibs' `baselibs.NOTICE` and, for Linux, libacl's copyright file as `libacl.copyright` and the text of its licence as
`libacl.LGPL-2.1`, which travel with every deployed binary. `amd64` is the default; `arm64` is Linux on the Orin; `qnx` is below.

The lock file of v0.7.0 takes S-CORE's baselibs 0.2.21; the S-CORE 1.0 integration pairs the same communication with
baselibs 0.3.0. This build takes the lock file's, so it is not the 1.0 integration's exact pair.

## On QNX

```
python3 -B sdv/score/build_score.py build --clone ~/score-sdv/communication --arch qnx --sdp DIR
```

`DIR` is a copy of a QNX SDP 8.0 with the `BUILD.bazel` that S-CORE's toolchain rule puts beside the SDP it would
download; it takes that download's place. It is needed with `--arch qnx` and refused without it. The digest does not cover
the SDP, so this build runs each time. Build with the SDP the board's image is made from.

LoLa needs these things of the host before the first program of S-CORE starts:

- `fsevmgr`, the server behind `inotify`, with `libfsnotify.so`;
- at `/tmp_discovery`, a file system that takes directories, writable by the feed's user. `/dev/shmem` takes none. A
  `devb-ram` disk with the Power-Safe file system does, mounted with `sync=optional`;
- for a user other than root, the ability `pathspace` (PROCMGR_AID_PATHSPACE), since each LoLa process puts a name under
  `/mw_com/message_passing`. Without it S-CORE ends the process (abort) when it starts.

A plain C program reads the feed through `cl_load.c`, which opens `libcl_score.so` only when it is asked to. It blocks
SIGTERM, SIGINT and SIGUSR1 while S-CORE starts its threads, so these signals stay with the program's own thread.

On an emulated QNX 8.0 (QEMU, an image made with the board's SDP) S-CORE's own example pair ran as root. Both hops of
this directory ran as root and as a user with that ability, with each process killed and started again. These runs are
made by hand.

## The tests

`tests/test_sdv_score.py`. The pin, the configurations, the builder and `cl_late.h` are tested without S-CORE, in hosted
CI too. The tests of both hops need the binaries of the sources as they are, and run as an ordinary user in a user
namespace with a `/dev/shm` and `/tmp` of its own. Hosted CI runs them in the
[score-build](../../.github/workflows/score-build.yml) workflow, which builds the x86 Linux binaries with Bazel and sets
`SDV_SCORE_REQUIRED=1`, so a missing binary is a failure. It starts on a change of this directory, of `sdv/cluster` or of
those tests, once a week, and by hand. The tooling workflow has no binaries and skips them. The Arm and QNX builds are not
made in CI.
`tests/test_sdv_score_qnx.py` holds the builder's QNX arguments and `cl_load.c`, both on Linux.

When a provider ends while a reader still maps its memory, LoLa leaves the files in `/dev/shm` and makes them anew at the
next offer with no reader left. That is its restart design, not a leak.

## The Orin's feeder

```
databroker (loopback) -> cl-feed -> S-CORE -> cl-gw out -> UDP 7190 -> the Pi
```

`cl-feed` ([sdv/cpp/clfeed](../cpp/clfeed)) is the broker mode of [feed.py](../cluster/feed.py) with the feed v2, in C++. Each
100 ms it reads the eleven signals from the databroker (thirteen with `--drive-state`), packs the same 96 bytes by the same slot and age rules, and publishes
them through `libcl_score.so`. It opens no UDP socket; `feed.py` keeps the feed v1 and the play files. A failed read sends
nothing, so one signal that the databroker's catalogue lacks stops the whole feed. `SCORE_DRIVE_STATE=1` gives it `--drive-state`:
only for a databroker that has `sdv/vss/drive-state.json` beside the generated catalogue ([sdv-drive-state](../cpp/drivestate/README.md)).

```
FEED_BIND=<the Orin's address> FEED_TO=<the Pi's address> SDV_CONTAINER_CPUSET=<N[,N...]> sh score-start.sh
```

`score-start.sh` becomes `cl-super` ([sdv/cluster](../cluster/README.md)), which runs `cl-gw out` and `cl-feed` and starts either one
again when it ends. `cl-gw` is the only program of the three with a UDP socket: it is bound to `FEED_BIND` and sends to port 7190 of
`FEED_TO`, as `feed.py` does, so the receiver may be the cluster's own socket or `cl-gw in`.

**A second receiver.** `FEED_TO2=<an address>`, off by default, sends the same feed to that address too: the Pi's Linux guest, whose
[vehicle view](../apps/vehicle-view/README.md) listens on the same port. `cl-gw out` takes `--to` up to four times. Each receiver has a
socket of its own and its own counts, and no send waits, so one that is absent or refuses holds back no other. The first one's bytes do
not change. A deploy set made before this option ignores the variable.

**One feeder at a time.** `score-start.sh` and `feeder-start.sh` take the same lock, `$HOME/.sdv-feeder.lock`, and the second is
refused, whichever it is. SIGTERM to `cl-super` ends all three and frees the lock. A `cl-super` killed with SIGKILL frees it too, and the
kernel kills `cl-feed` and `cl-gw` with it: nothing sends without a supervisor, and nothing starts the feed again but a new start.
`feed.py` started by hand takes no lock.

**Back to the Python feeder:** stop `cl-super`, then run the usual start line with the feed v2. This waits for the lock and starts it:

```
flock "$HOME/.sdv-feeder.lock" true && sh feeder-start.sh --feed v2
```

**The deploy set** is one directory, and the programs look for each other there:

| file | from |
|---|---|
| `cl-feed` | `sdv/cpp/build_image.py build --arch arm64 --targets cl-feed --extract`; its sha256 is in [images.json](../stack/images.json) |
| `cl-gw`, `libcl_score.so`, `LICENSE`, `NOTICE`, `libacl.copyright`, `libacl.LGPL-2.1` | `build_score.py`'s arm64 results, with their `SHA256SUMS`. libacl is linked statically into the first two, so its copyright file and licence text lie beside them |
| `cl-super` | `make -C sdv/cluster cl-super SUPER_CC=aarch64-linux-gnu-gcc OUT=DIR` |
| `orin.json`, `score-start.sh` | this directory |

`cl-feed` needs glibc only; `cl-gw` and `libcl_score.so` also need the host's `libstdc++.so.6`, `libgcc_s.so.1` and `libatomic.so.1`.

[tests/test_sdv_score_orin.py](../../tests/test_sdv_score_orin.py) holds `cl-feed` to `feed.py` byte for byte on one set of points and
clocks, and runs the chain above with `cl-super` on x86 Linux. It does not show any of this on the Orin, the stack's own
databroker, or equality on every input.

## The feed under S-CORE's launch manager

```
FEED_SUPER=lifecycle FEED_BIND=... FEED_TO=... SDV_CONTAINER_CPUSET=... sh score-start.sh
```

`FEED_SUPER` chooses the supervisor. Unset, or `cl-super`, is `cl-super` as above; any other value but `lifecycle` is refused. The
two programs, their arguments, the lock and the cpuset are the same either way. To go back, stop it and start without the
variable.

| | `cl-super` | the launch manager with `lc-super` |
|---|---|---|
| start order | both at once | `cl-feed` once `cl-gw` has printed that it is ready |
| stop order | both at once | `cl-feed` first, then `cl-gw` |
| a program that ends | started again, with a pause and a budget | the same pause and budget |
| a program that hangs | not noticed | killed and started again |
| a program that never gets ready | not noticed | ended, tried again, then given up with a line and exit 1 |
| when one is given up | the other runs on | both are stopped |
| the supervisor killed with SIGKILL | its children run on | nothing runs on |

The launch manager is upstream's, unedited: lifecycle v0.12.1, commit `f7b11caa`, the version S-CORE 1.0 pins. It knows nothing of
the two programs, and they nothing of it. `lc-super` stands between them: it starts a program, reports it as running at its ready
line, and reports it as alive as long as its main thread goes to sleep and wakes. So "alive" means that the loop turns, not that data
flows: with no databroker `cl-feed` is alive and sends nothing. The launch manager has no limit on restarts over time; `lc-super`
holds `cl-super`'s.

A program that ends before its ready line has three starts, not the budget's. Then the feed is given up and nothing comes after: it
stays down until someone starts it. So a fault that lasts only for the first seconds ends the feed here, and not under `cl-super`.

Each reason is one line that begins with `lc-super: `. After a stop the exit code is 0; when the feed was given up it is 1, and
nothing starts it again.

The commands, with both addresses, lie in a directory `/tmp/sdv-lc-*` that only its user can read. `lc-super` removes it at its end.
If `lc-super up` itself is killed with SIGKILL it stays, until the next start under the launch manager removes it.

When the reader of the log stalls and the pipe is full, lines are lost and the feed runs on: a program that ends is started again, and a
stop works as ever.

The launch manager sets the user and the groups of what it starts, so it needs root or a user namespace with ranges of its own.
`score-start.sh` makes that namespace, in which the feed still runs as the user who started it. The host needs `newuidmap` (the package
`uidmap`) and a line for the user in `/etc/subuid` and `/etc/subgid`, and AppArmor must let an ordinary user's namespace set groups, which
Ubuntu 24.04 by default does not (`kernel.apparmor_restrict_unprivileged_userns`). Otherwise the start is refused, before anything runs.

```
python3 -B sdv/score/build_lifecycle.py check
python3 -B sdv/score/build_lifecycle.py build --clone ~/score-sdv/lifecycle
python3 -B sdv/score/build_lifecycle.py build --clone ~/score-sdv/lifecycle --arch arm64
```

The clone is [lifecycle](https://github.com/eclipse-score/lifecycle) at that commit. Bazel is told to fail when the lock file does not hold
all that the build needs (`--lockfile_mode=error`), as communication's own settings do. The results go to
`~/.cache/sdvscore/lifecycle-<arch>/<sources digest>/`. All of them but `SHA256SUMS`, which is `build_score.py`'s name too, go into the
deploy set beside the files above. The build runs on x86 Linux for both. Lifecycle's lock file takes baselibs 0.2.22 and communication
0.6.0, linked into its own two programs; `cl-gw` and `libcl_score.so` keep theirs. There is no QNX build of it here.

[tests/test_sdv_score_lifecycle.py](../../tests/test_sdv_score_lifecycle.py) tests each row of the table with the real launch manager on
x86 Linux, on programs that crash or hang when told to, and then the whole chain. It needs the binaries of the sources as they are, and
`SDV_LIFECYCLE_REQUIRED=1` makes a missing one a failure. Hosted CI does not build them and skips those tests. It does not show any
of this on the Orin.

## Licences

S-CORE is Apache-2.0 with a NOTICE. Both Linux binaries also hold libacl, which is LGPL-2.1-or-later: baselibs links
Ubuntu's static library. The arm64 ones hold GCC's libstdc++ and libgcc as well. The QNX build has no libacl: QNX's C
library has the calls. No source, generated code or binary of any of them, and no file of QNX, is in this repository.
The launch manager and `lc-super` hold the same projects, in
lifecycle's versions, and their licence files begin with `lc_`. Their rows are in [licences.md](../licences.md). Whoever hands a Linux binary on also owes its receiver the means to relink it
with a changed libacl (LGPL-2.1, section 6): the sources here and `build_score.py` are what rebuilds it.

## What this does not show

Nothing here is certified and no safety property is gained: S-CORE 1.0 is not released for production, and everything runs
at level QM. There is no isolation result and no timing claim. The feed has run over S-CORE on the Orin and on the Pi 4's QNX host,
functionally. Every vehicle value is simulated.
