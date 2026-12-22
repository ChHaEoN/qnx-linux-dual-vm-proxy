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
| `cl_score.cpp` | the library over `mw::com`; the only file that includes S-CORE |
| `cl_late.h` | the late rule and the gap rule, in plain C |
| `cl_gw.cpp` | `cl-gw`, the gateway: `in` takes UDP and publishes, `out` takes and sends UDP |
| `pi4.json` | the Pi's instance, `sdv/cluster/pi4` (instance 2) |
| `orin.json` | the Orin's instance, `sdv/cluster/orin` (instance 1) |
| `cl_load.h` | the reader's loader, for a plain C program that links nothing of S-CORE |
| `cl_load.c` | the loader over `dlopen` |
| `score_probe.c` | the tests' sender and reader, which load `libcl_score.so` with `dlopen`; never deployed |
| `BUILD.overlay` | the Bazel `BUILD` file of the package |
| `build_score.py` | the build inside a clone of S-CORE's communication |
| `score-start.sh` | the Orin's start line: `cl-gw out` and `cl-feed` under `cl-super` |

## The rules

- **The bytes pass unchanged.** The gateway judges, repeats and renumbers nothing. The cluster's decoder, drop rules and
  stale rule are today's files.
- **The late rule.** A reader drops and counts a sample stamped more than `CL_LATE_NS` before its clock. A stamp after its clock
  is age 0. A stamp is `CLOCK_MONOTONIC` and never leaves its board.
- **The gap rule.** When more than `CL_GAP_NS` passed since `cl-gw in`'s last turn, it was paused, and what waits in its socket
  has no known age: it empties the socket and publishes none of it.
- **One provider of an instance.** LoLa refuses a second one.
- **Anything dead or missing** means that nothing arrives, and the cluster shows NO DATA. Any start order works, and each
  process can be started again alone.
- **A configuration S-CORE cannot use** ends `cl-gw` with exit 1 and one line. S-CORE raises SIGABRT on most of them, so
  another program that calls `cl_score_init` ends there unless it catches the signal.

Two things remain. Each hop may add up to `CL_LATE_NS` to a value's age, which the datagram's age field does not show. And a
process paused between its last clock read and its send can still send that one old datagram when it runs again.

A reader takes the newest 3 samples at most at each look; older ones are skipped, uncounted. LoLa knows an application by
its user, so two processes of one user that read the same instance each need a configuration with an `applicationID` of
its own: without one the second reader is not refused, and S-CORE ends one of them (abort), when it closes or while it
still takes samples. `pi4.json` and `orin.json` name none, since each instance has one reader today.

LoLa's files are open to every user of the host: `/dev/shm/lola-ctl-*` has mode 0666, and `/tmp/mw_com_lola` and the
directories in it 0777, whatever the umask; `/dev/shm/lola-data-*` follows the umask. So any local user can write the control
file or plant an offer. On QNX, `lola-ctl-*` and `lola-data-*` are in `/dev/shmem`, and everything else is under
`/tmp_discovery` only. `pi4.json` and `orin.json` name no `allowedConsumer`, no `allowedProvider` and no strict permissions,
because each board runs the feed under one user.

## The build

```
python3 -B sdv/score/build_score.py check
python3 -B sdv/score/build_score.py build --clone ~/score-sdv/communication
python3 -B sdv/score/build_score.py build --clone ~/score-sdv/communication --arch arm64
```

The clone is [communication](https://github.com/eclipse-score/communication) v0.7.0, commit `e4fba937`, the version
S-CORE 1.0 pins. The build is upstream's own: its Bazel, its lock file, its toolchains. Our sources are copied in for the
build and removed after it; settings of the user or the host (a `.bazelrc`, a `user.bazelrc`) are left out or refused. The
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
100 ms it reads the eleven signals from the databroker, packs the same 96 bytes by the same slot and age rules, and publishes
them through `libcl_score.so`. It opens no UDP socket; `feed.py` keeps the feed v1 and the play files. A failed read sends
nothing, so one signal that the databroker's catalogue lacks stops the whole feed.

```
FEED_BIND=<the Orin's address> FEED_TO=<the Pi's address> SDV_CONTAINER_CPUSET=<N[,N...]> sh score-start.sh
```

`score-start.sh` becomes `cl-super` ([sdv/cluster](../cluster/README.md)), which runs `cl-gw out` and `cl-feed` and starts either one
again when it ends. `cl-gw` is the only program of the three with a UDP socket: it is bound to `FEED_BIND` and sends to port 7190 of
`FEED_TO`, as `feed.py` does, so the receiver may be the cluster's own socket or `cl-gw in`.

**One feeder at a time.** `score-start.sh` and `feeder-start.sh` take the same lock, `$HOME/.sdv-feeder.lock`, and the second is
refused, whichever it is. SIGTERM to `cl-super` ends all three and frees the lock. A `cl-super` killed with SIGKILL frees it too
but leaves its children running: check that no `cl-feed` and no `cl-gw` is left before the next start. `feed.py` started by hand
takes no lock.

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

## Licences

S-CORE is Apache-2.0 with a NOTICE. Both Linux binaries also hold libacl, which is LGPL-2.1-or-later: baselibs links
Ubuntu's static library. The arm64 ones hold GCC's libstdc++ and libgcc as well. The QNX build has no libacl: QNX's C
library has the calls. No source, generated code or binary of any of them, and no file of QNX, is in this repository.
Their rows are in [licences.md](../licences.md). Whoever hands a Linux binary on also owes its receiver the means to relink it
with a changed libacl (LGPL-2.1, section 6): the sources here and `build_score.py` are what rebuilds it.

## What this does not show

Nothing here is certified and no safety property is gained: S-CORE 1.0 is not released for production, and everything runs
at level QM. There is no isolation result and no timing claim. The feed has run over S-CORE on the Orin and on the Pi 4's QNX host,
functionally. Every vehicle value is simulated.
