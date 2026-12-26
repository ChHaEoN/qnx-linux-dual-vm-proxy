# Architecture

The reference pattern, current three-board setup, earlier architectures and their IPC paths.

No measured result is given here (NC QDL v7 clause 4.6(i); see the
[results policy](../README.md#limits-and-results-policy)). Nothing here is certified
or constitutes a safety case; QNX SDP 8.0 is not QNX OS for Safety.

- The **three boards** — the Orin, a Raspberry Pi 4 and a Raspberry Pi 5 on one
  switch, with the cloud twin — are in [Three boards](#three-boards), with the
  system picture [architecture.png](architecture.png). The earlier A6
  arrangement's layered picture is [a6-layers.png](a6-layers.png).
- The **verdicts** — what this validates against DRIVE OS and what it cannot —
  are in [drive-os-comparison.md](drive-os-comparison.md). That document holds the comparison table.
- The **twin methodology** is in [digital-twin-design.md](digital-twin-design.md).
- The **architecture table**, with dates and sources for every version, is in
  [the plan](orin-native-port-plan.md#architecture-versions).
- [findings.md](findings.md) is append-only and dated, and wins if anything
  here disagrees with it.

---

## What is being proxied

The pattern is a mixed-criticality one: a QNX safety partition beside a Linux
compute partition on one SoC, under a Type-1 hypervisor that keeps them apart:

```
 the pattern proxied (Tegra-class silicon)  --  none of this is in this project
 ├── Type-1 hypervisor                      <- certified partition isolation
 │   ├── Safety partition   QNX OS for Safety (QOS)    <- ASIL-D path
 │   │                      FuSa monitors, Cortex-R52 FSI bridge
 │   └── Compute partition  Linux                      <- the AV stack
 │                          CUDA, NVDLA, PVA, MIPI camera, vGPU
 └── Inter-VM IPC           hypervisor-mediated shared memory + mailbox interrupts
```

NVIDIA DRIVE OS supplies the platform pieces this picture names on DRIVE AGX
hardware: its Type-1 hypervisor, the safety island, and the GPU, display and
storage servers that guests share. Its public documentation runs one guest OS
on that hypervisor, QNX or Linux, not both
([6.0.4](https://developer.nvidia.com/docs/drive/drive-os/archives/6.0.4/linux/sdk/common/topics/archi/PlatformSoftwareStacks1.html),
[7.0.3](https://developer.nvidia.com/docs/drive/drive-os/7.0.3/public/drive-os-linux-sdk/core-concepts/FoundationServicesStack1.html)),
and NVIDIA's forum names dual QNX as its multi-guest configuration. A QNX guest
beside a Linux guest is the pattern this project proxies, not a documented
DRIVE OS configuration; DRIVE OS is the reference for the pieces
[drive-os-comparison.md](drive-os-comparison.md) compares one by one.

Three reference features are absent here: a **certified** Type-1
partitioner enforcing mixed-criticality isolation, **FSI lockstep and camera
ingest** in the hardware, and an IPC path that is **shared memory between VMs,
with a notification mechanism, not a network**. (A6's `ivshmem` slot was
host↔guest, and either polled or notified — the host reached the guest over a
virtio console, or by the `ivshmem` doorbell as an MSI-X interrupt through the
GIC ITS, which a startup variant rebuilt in this repo (`startup-qemu-virt-its`,
not a QNX-supported configuration) set up; the guest answered over the console
or through the doorbell.)

---

## Three boards

The current direction spreads the study over three boards and the cloud twin.
The Orin runs the ADAS side, the Raspberry Pi 4 runs the QNX Hypervisor, whose
host draws the instrument cluster beside one Linux guest, and the Raspberry Pi 5
runs Android Automotive. The three boards are separate machines on one Ethernet
switch with no uplink.

![The three boards on one switch, with the cloud twin](architecture.png)

```
 cloud twin (AWS IoT, minimal)
     ┆ fed from the Orin's Linux side only, when it is run
 ┌───┴───────────────────┐  ┌──────────────────────┐  ┌──────────────────────┐
 │ Jetson Orin Nano      │  │ Raspberry Pi 4       │  │ Raspberry Pi 5       │
 │ L4T on the metal, GPU │  │ QNX Hypervisor host: │  │ AAOS, native         │
 │ SDV stack, updater,   │  │ instrument cluster   │  │ cockpit app          │
 │ Display, cloud link,  │  │ one Debian guest:    │  │ reference VHAL       │
 │ the boards' time      │  │ containers, updater  │  │ GPU via Mesa's V3D   │
 └───────────┬───────────┘  └───────────┬──────────┘  └───────────┬──────────┘
             └──────────────────────────┴─────────────────────────┘
                           Ethernet switch, no uplink

 over the switch:  Orin ──► Pi 4  the cluster's feed, its backup and the street
                   Orin ◄─► Pi 5  adb: vehicle values, app status, settings
                   Orin ◄── laptop  the Display's page, read only
                   Orin ◄── Pi 4  time requests
```

**Jetson Orin Nano.** L4T runs natively with GPU access and hosts the ADAS side:
the SDV stack and the programs that feed the other boards. The drive they show is a
recording played onto a virtual CAN bus. Autoware's planning simulator and a
vision-language model can run on the board too, but neither feeds the other boards.
QNX no longer runs on the Orin; [A6](#a6--the-earlier-arrangement-qnx-as-a-kvm-guest-on-the-orin)
describes the earlier arrangement.

**Raspberry Pi 4.** The QNX Hypervisor 8.0 host boots on the Pi 4 from an image
the project builds on the PC from QNX's public
[Pi 4 sample](https://gitlab.com/qnx/hypervisor/getting-started), with the
project's changes; the host is hardened with its own credentials, no remote
target agent and a static address. The QNX host itself draws the instrument
cluster ([`sdv/cluster/`](../sdv/cluster/)) with the project's own renderer. A
supervisor starts the cluster again when it dies or freezes; the cluster turns to a
backup source when its main feed stops, and shows NO DATA when nothing arrives.

Beside it runs one Debian 12 guest. The project builds its Linux kernel and
configures its virtual GICv2 interrupt controller, and the guest reaches the
switch over virtio-net through the host. It runs containers, and its updater
([`sdv/ota/`](../sdv/ota/)) has applied a new version of an app and rolled back a
broken one. These updates are not signed. None of the sample's files, the image's
build files or the images are in this repo. Validation is functional only, with
no timing (see
[A4 and A5](#a4-and-a5--the-hypervisor-on-silicon-and-why-it-is-not-the-direction));
this QNX Hypervisor is uncertified, and no GPU use is claimed on the Pi 4. No QNX
guest and no safety monitor is part of this setup.

**Raspberry Pi 5.** Android Automotive (AAOS 17, raspberry-vanilla's car
target), built from source on the build PC, boots natively on the Pi 5 to the
car launcher, with the GPU through Mesa's V3D driver. The boot needs a small
device-side workaround of the project's, which is not part of this repo. The
AAOS bridge in [`sdv/aaos/`](../sdv/aaos/) runs on the Orin and writes vehicle
values into the board's reference VHAL through its debug command, by adb over
the boards' switch; every board value is read from the VHAL itself, and the
bridge does not start with one unset. The project's cockpit app on the Pi 5 has shown the
speed and the gear from it. AAOS has no partition boundary with QNX, and no real
head unit, vehicle network or Google services are involved.

**Together on the switch.** The three boards have run together, started from
power off. The Orin's SDV stack has driven both other boards over the switch:
the cluster on the Pi 4 and the VHAL on the Pi 5. The cluster's feed between the
boards is a one-way UDP datagram. The cluster reads it directly, or it passes
through Eclipse S-CORE's communication library inside the Orin and inside the
QNX host ([`sdv/score/`](../sdv/score/)); both forms have run. The boards take
their time from the Orin ([`sdv/timesync/`](../sdv/timesync/)): the QNX host and
the Linux guest follow its clock, and the Pi 5's is set from it. The cloud twin
is fed from the Orin's side only, when it is run.

### What runs where

| Board | Part | What it does |
|---|---|---|
| Orin | KUKSA databroker, CAN provider, mock provider ([`sdv/stack/`](../sdv/stack/)) | The provider turns CAN frames into VSS signals. The mock provider answers for the hazard lights. |
| Orin | `sdv-car-state` ([`sdv/cpp/carstate/`](../sdv/cpp/carstate/)) | Computes values the bus does not carry, such as the odometer and the trip, and writes them to the databroker. Range and temperature are simulated. |
| Orin | `sdv-drive-state` ([`sdv/cpp/drivestate/`](../sdv/cpp/drivestate/)) | Writes the driving mode and the takeover request, from Autoware's node or from a recording. |
| Orin or PC | `sdv-stack-keeper` ([`sdv/cpp/keeper/`](../sdv/cpp/keeper/)) | Starts the databroker again when it ends or hangs, with waits and an end to the tries, and replaces the CAN provider. |
| Orin or PC, on a bench | `sdv-hold` ([`sdv/cpp/hold/`](../sdv/cpp/hold/)) | A stand-in for the vehicle's drive interlock: says whether a simulated car is parked and held, to the updater on its host and to the Pi 4's Linux guest. |
| Orin | cluster feeder ([`sdv/cluster/`](../sdv/cluster/)), or its S-CORE form ([`sdv/score/`](../sdv/score/)) | Reads the databroker and sends the main feed. One of the two runs at a time. |
| Orin | `sdv-cluster-backup`, `sdv-scene-send` | The first reads speed and gear off the CAN bus, past the databroker. The second sends the street to the street renderer. |
| Orin | Display service ([`sdv/display/`](../sdv/display/)) | A read-only web page for a laptop on the switch. |
| Orin | AAOS bridge, cockpit agent ([`sdv/aaos/`](../sdv/aaos/)), `sdv-cockpit-push` ([`sdv/cpp/cockpitpush/`](../sdv/cpp/cockpitpush/)) | Vehicle values, settings and app status for the Pi 5. |
| Orin | one app container and `ota-lite`, its updater ([`sdv/ota/`](../sdv/ota/)) | The hazard app or the overspeed app, one at a time. |
| Orin | twin connector ([`sdv/connector/`](../sdv/connector/)) | The only container that talks to the cloud. |
| Orin | chrony and a time gate ([`sdv/timesync/`](../sdv/timesync/)) | The boards' time server. |
| Pi 4, QNX host | cluster, its supervisor, and the street renderer | The supervisor starts a dead or silent program again, up to a limit. |
| Pi 4, Linux guest | `vehicle-view`, a databroker of the guest's own, the updater | The databroker holds only this app's own state. |
| Pi 5 | reference VHAL, cockpit app, the launcher and verifier of its updates | The app reads the car's values from Android's car service. |

### Who sends what to whom

| From | To | Protocol and port | What |
|---|---|---|---|
| programs on the Orin | databroker | gRPC, TCP 55555 on loopback | VSS values, read and written |
| cluster feeder | cluster | UDP 7190, one way | speed, gear, hazard lights, driving mode and the other cluster values |
| `sdv-cluster-backup` | cluster | UDP 7193, one way | speed and gear |
| `sdv-scene-send` | street renderer | UDP 7194, one way | the street, for the picture only |
| `cl-sign` on the QNX host | Display service | UDP 7196, one way | that the board runs and whether its cluster posts pictures; off unless both sides are started with it |
| AAOS bridge | VHAL on the Pi 5 | adb over the switch | vehicle values, by the VHAL's debug command |
| AAOS bridge | cockpit app | adb over the switch | which of its values are current |
| `sdv-cockpit-push` | cockpit app | adb over the switch | speed warning, state of the cloud link, the last update |
| cockpit agent | Android's settings on the Pi 5 | adb over the switch | reads them; writes one only when the downlink is on |
| laptop | Display service | HTTP, TCP 8080 | reads the page and its values |
| QNX host, Linux guest | chrony on the Orin | NTP, UDP 123 | time |
| connector | AWS IoT | MQTT over mutual TLS, TCP 8883 | telemetry, twin state, requests |
| `sdv-ota-pi5` | update slots on the Pi 5 | adb over the switch | a payload and its signed statement |
| `ota-lite` | image registry | HTTPS | the requested image and its signed statement |
| build PC | updater in the Linux guest | SSH | an app image and its manifest |

The feeder can have a second destination, off by default: with the guest's address in
its start line, `vehicle-view` in the Linux guest gets the same feed.

### Start order, and a missing neighbour

The switch comes first, then the Orin, the Pi 4 and the Pi 5. The Pi 5's clock is
set next. The stack, the AAOS bridge, the guest and the applications follow. The
Orin's address on the switch and its time server start at boot. The rest of its
programs do so only when that is switched on; it is off by default. One command,
[`sdv/vehicle/`](../sdv/vehicle/), starts them in order, says per part and per board what
is live, and stops them again. A start that fails is
undone. It starts the connector only when asked, leaves the app container to
`ota-lite`, and does not restart a part that ends. One of its parts, [`sdv-stack-keeper`](../sdv/cpp/keeper/),
starts the databroker, the CAN provider and the lamp's stand-in again.

| Missing | What the rest does |
|---|---|
| CAN frames | The values go stale. The cluster and the Display clear them. The VHAL keeps the last ones; the cockpit app shows NO DATA for them. |
| databroker | The feeder sends nothing, so the cluster turns to the backup source. The Display answers that it has no data. The bridge reconnects. `sdv-stack-keeper` starts the databroker again and replaces the CAN provider, whose waiting frames would come out as new values. |
| cluster feeder | The cluster shows the backup's speed and gear and says so. |
| both cluster sources | The cluster shows NO DATA. |
| the street | The cluster draws its own plain road. |
| cluster program | The supervisor starts it again. |
| Pi 4 | The Orin's senders go on, since nothing comes back to them. The start command's `status` asks the board by a ping. |
| Pi 5 | The bridge tries again and writes every value anew when the board is back. |
| AAOS bridge | The Pi 5 takes the speed and the gear out of the VHAL by itself, for every app; the steering angle and the hazard light stay. The cockpit app shows the speed, the gear and the hazard as NO DATA. |
| `sdv-cockpit-push` | The cockpit app shows the speed warning and the cloud link as NO DATA once they are old. |
| cloud | The vehicle goes on. The connector reconnects; telemetry of the time without a link is dropped, not kept. |
| time source | The Orin serves its own clock and marks it as unchecked. A signed update is then refused. |

### Updates

**On the Orin.** The build PC signs a release statement that names one image by its
digest. The image and the statement go to a registry. The request travels
through the twin to the connector, which leaves it in a file for `ota-lite`.
`ota-lite` checks the signature, the expiry against a checked clock, and that the
release is not an older one. An image that the updater's own manifest lists needs no
statement. It switches only when it has been armed for the day, the car stands and no
scenario runs. It pulls the image, proves its digest, starts it and
waits for its heartbeats. When they do not come it goes back to the image before.
The result returns to the twin the same way. A journal covers a power cut. The
[drill](../sdv/drill/) can take the overspeed app along this path, a broken version
that goes back included.

**On the Pi 5.** A release statement can name one payload as a companion, with a gate of its own. After its own
switch `ota-lite` hands the statement to `sdv-ota-pi5`, which pushes the payload over
adb into one of two slots. A verifier on the board checks the signature again, refuses
a statement older than the highest one it accepted, and judges the expiry by the
Orin's checked time, since its own clock may be wrong. The Orin keeps the same record:
when the board's is missing, after a factory reset for example, the push is refused
until one by hand says that the board was reset. A payload that is not confirmed gives
way to the one before. The payload's files are copied to the Orin by hand.

**In the Linux guest.** The build PC pushes the app over SSH, with the rollback
described above. No operating system image on any board is updated this way.

### Time

The Orin asks time servers over its own uplink. A gate sets the clock once at boot,
before the programs start, and writes down how far it can be trusted. After that the
clock is only slewed. The QNX host and the Linux guest follow the Orin. The Pi 5's
clock is set once per start by [`aaos-time.sh`](../sdv/timesync/aaos-time.sh) and
then runs free. The cluster does not wait for time. NTP is not authenticated here.

### The cloud link

The connector subscribes to a fixed list of signals and sends no other signal. Beside
them it reports its settings, the results of updates and, when that is switched on, the
cockpit's settings. Batches
of samples go to storage, and the latest values become the twin's state. The other
way come an image request, a sample rate, a narrower signal list and cockpit
settings. The settings are off by default. When they are on, a change made in the car
wins, an old wish expires, and none is applied while a scenario or the bridge runs.
On one PC, with stand-ins for the boards and the cloud, [`sdv/showall/`](../sdv/showall/)
shows the vehicle and lets the twin change a cockpit setting. A breaker in the account
can cut the link; only the account's owner restores it. The design is
in [`sdv/cloud/`](../sdv/cloud/).

### What is not there

- A run on the boards of every part named above. The Display service, `sdv-drive-state`,
  `sdv-scene-send`, `sdv-cockpit-push` and the overspeed app have run on the Orin, each
  started by hand: the street renderer on the Pi 4 has drawn the street from the Orin, and
  a copy of the cockpit app on the Pi 5 has shown the speed warning. The one start
  command, `sdv-stack-keeper`, `sdv-hold` and `cl-sign` have run on a PC only. No update
  of the Pi 5's payload has run on the board.
- Any timing, rate or time accuracy; any isolation between the boards, or between
  the QNX host and its guest; any safety property. The vehicle values are simulated.
- Authentication on the switch: the cluster checks a datagram's form and order and
  follows one sender at a time. The loader on the QNX host also limits it to the Orin's
  address; without a good one the image's cluster takes no feed at all. An
  address can be forged. The Display has no login. The databroker takes any program on the
  Orin without a login, unless its token check ([`sdv/vssauth/`](../sdv/vssauth/)) is
  switched on; it is off by default. The threats are in the
  [security model](security-model.md).
- A live Autoware behind the boards: the node that turns its topics into signals is
  built for the Orin too, but has run on a PC only.
- An installed alarm in the cloud for a vehicle that is offline: it is in the code only.
- The overspeed app's warning on the cluster, the Display or the twin. It is on the
  cockpit app only.
- Protection of the Pi 5's updates from somebody with root over adb: they can write its
  slots and its record directly. The Orin sees a record that was removed or lowered,
  at the next push and not before.

### How it relates to the pattern

On the Pi 4, QNX and Linux share one
SoC under a Type-1 hypervisor, as in the pattern, but the QNX side is the
hypervisor's own host, which draws the cluster, not a safety partition in a guest
beside the Linux guest. The ADAS side that the pattern puts in the Linux partition
runs on a separate board, so the Orin-to-Pi-4 path crosses a switch between
machines, not a partition boundary. An ADAS board beside a board running AAOS echoes the
cockpit SoC beside an ADAS SoC of [future-multi-soc.md](future-multi-soc.md)
only in shape: a Pi 4 is not a cockpit SoC, AAOS does not run under the
hypervisor, and an ordinary switch gives no partition, isolation or timing
property.

---

## A6 — the earlier arrangement: QNX as a KVM guest on the Orin

A6 ran on the Orin until the QNX partition moved to the Pi 4 on 2026-12-04.

Linux ran natively and owned the GPU. QNX was a KVM guest beside it. The
boundary was real hardware EL2/EL1, but **the supervisor was Linux**: there was
no Type-1 layer, because QHV needs EL2 and ARM KVM does not nest on A78AE.

![Layered view of A6](a6-layers.png)

```
 Jetson Orin Nano — Tegra234, 6 × Cortex-A78AE, Ampere iGPU
 ┌─────────────────────────────────────────────────────────┐
 │  L4T / JetPack 7 — owns the machine                     │
 │                                                         │
 │    CUDA / llama-server ─────► Ampere iGPU               │
 │                                QNX never touches it     │
 │                                                         │
 │    latency probe                                        │
 │         │ 64-byte frame, TCP :7100                      │
 │         ▼                                               │
 │    br0 ── tap-qnx   192.168.100.1                       │
 │         │ virtio-net                                    │
 │         ▼                                               │
 │    ┌─────────────────────────────────────────────────┐  │
 │    │  QEMU + KVM — 2 of 6 vCPU, 1 GB                 │  │
 │    │                                                 │  │
 │    │   ┌──────────────────────────────────────────┐  │  │
 │    │   │  QNX SDP 8.0 guest — EL1, on A78AE       │  │  │
 │    │   │  procnto · io-sock · qnx-safety-monitor  │  │  │
 │    │   │  192.168.100.10                          │  │  │
 │    │   └──────────────────────────────────────────┘  │  │
 │    └─────────────────────────────────────────────────┘  │
 └─────────────────────────────────────────────────────────┘
```

**The guest was started with a `startup-qemu-virt` rebuilt in this repo** from
the board source in `orin-native/startup/qemu-virt/`, its startup library
compiled `-fno-auto-inc-dec` so that the compiler emits no writeback
(auto-increment) stores to MMIO: KVM cannot emulate a trapped store whose
syndrome reports ISV=0. That rebuild is **not a QNX-supported configuration**, and no timing claim
attaches to the guest's boot.

**Measured on 2026-09-21**, when the board still ran JetPack 6, with the
attribution ladder, which splits the round trip above into rung A (the probe
and a host-side server over loopback TCP), `br0`, and **the crossing** — tap,
virtio-net, the guest's `io-sock`, its scheduler and the monitor. The run is
record `20260921T-ladder`; its figures are not given
(NC QDL v7 4.6(i)). Method and sample sizes:
[measurement-design.md](measurement-design.md).

---

## A4 and A5 — the hypervisor on silicon, and why it is not the direction

A4 places the QNX Hypervisor **natively at EL2 on the board's own cores, with
no QEMU**, entered by `kexec` from L4T or by an EFI loader of ours from the
firmware's UEFI Shell. Its milestones put the byte-identical cloud-leg QNX guest
under it (M3), then a stock Linux kernel (S1-F), then both at once (B5).

```
 QNX Hypervisor host — procnto at EL2, VHE (E2H + TGE), no QEMU anywhere
 ┌──────────────────────────────────────────────────────────┐
 │    ┌────────────────────────┐   ┌─────────────────────┐  │
 │    │  QNX guest (EL1)       │   │  Linux guest (EL1)  │  │
 │    │  the cloud-leg image,  │   │  stock L4T kernel,  │  │
 │    │  byte-identical        │   │  no GPU             │  │
 │    └────────────┬───────────┘   └─────────────────────┘  │
 │                 │ qvm virtio-console vdev                │
 │                 ▼ a real EL2/EL1 partition boundary      │
 └──────────────────────────────────────────────────────────┘
```

No A4/A5 figure is given. This approach was superseded because
**no OS under it can use the GPU** on Tegra234: the iGPU has
no SMMU stream ID, and its clock, reset and power go through BPMP, for which
QNX has no client driver. That is about the Orin: the QNX Hypervisor of the current
direction runs on the Pi 4 ([Three boards](#three-boards)).

Consequence, decided 2026-09-20: the TCG legs that were QHV's only other route
are withdrawn, so **no hardware-timed hypervisor number exists in this project
and none ever will.**

---

## The hypervisor IPC path (A1, A3, A4 — history)

The path that crossed a **real Type-1 partition boundary** in the earlier
architectures. It is not a network: no bridge, no tap, no `io-sock`. (On the Pi 4
the Linux guest reaches the QNX host over virtio-net,
[Three boards](#three-boards).)

```
 ┌───────────────────────────┐     ┌─────────────────────────┐
 │  QHV host (EL2)           │     │  QNX guest (EL1)        │
 │  qnx-host-client          │     │  qnx-server             │
 │  console initiator + RTT  │     │  console echo endpoint  │
 └─────────────┬─────────────┘     └────────────┬────────────┘
               │ console fd                     │ console fd
               └─── qvm virtio-console vdev ────┘
                  the EL2 / EL1 partition boundary
```

Under A1 and A3 this path sat inside QEMU **TCG**, so any latency on it measures
emulation cost, not transport cost. Under A4 it sat on silicon; no figure of it
is given. **No hypervisor shared-memory or mailbox figure exists on any
architecture**: the `vdev shmem` path was TCG-only, never timed, and its notify
half was deliberately skipped. (A6's `ivshmem` paths were host↔guest under KVM:
polled, and notified — the guest answered through a doorbell, and the host
reached it over a console or by MSI-X.)

---

## Earlier architectures

Closed, not redone; each record keeps the id of the version it ran on. Dates and
sources are in [the plan's table](orin-native-port-plan.md#architecture-versions).

| id | what it was |
|---|---|
| **A1** | cloud leg: QHV `qvm` + one QNX guest under QEMU TCG. Designed for AWS Graviton, built on the local Windows PC, because non-metal Graviton exposes no `/dev/kvm` |
| **A2** | Orin plain leg: QEMU TCG beside L4T, QNX↔Linux IPC over `br0`/tap to a native Linux client |
| **A3** | A1's images unchanged, in TCG on both hosts — the twin comparison on the hypervisor topology |

Closing a phase never meant its target was met. A2's IPC run used a
**rebuilt** IFS rather than the byte-identical image. What each phase
measured is not given (NC QDL v7 4.6(i)).

---

## Build hosts

Every QNX image is built on an **x86_64 host** — SDP 8.0 ships Windows and
Linux x86_64 host tools, and no arm64 or macOS ones. In practice that is a
local Windows PC, which is also the dev driver; an EC2 t3.medium stays
documented as a fallback. The build host runs `mkqnximage` and host-side
tooling only; no guest runs on it beyond the historical TCG legs.

This is **not** parity with a real DRIVE OS customer's build environment, which
is typically a rented or vendor-provided Linux host. A Windows-vs-EC2
build-equivalence check was withdrawn on 2026-05-07 and none is planned.

---

## AWS

A bare-metal session is a test bed, never a runtime host. Non-metal Graviton
exposes no `/dev/kvm` at all ([ADR-002](phase2-topology-decision.md)), so the
`c7g.large` runtime host the design called for was never built. Bare metal is
different: `a1.metal` has `/dev/kvm`, and on 2026-09-20 it was the second host
in a two-host boot comparison on a byte-identical image (`20260920T-kvm-twin`).

On 2026-09-21 the attribution ladder of A6 was run on `a1.metal` too, over TCP
(`20260921T-ladder-a1metal`), and on 2026-09-22 the Orin's
notified-shared-memory ladder was run there: TCP, the D-udp rung, and polled and
notified shared memory (`20260922T-a6-a1metal-kick`). No
throughput figure has been taken on a cloud host, and a `t4g.small` was only
probed for `/dev/kvm`. `c7g.metal` has since been a test bed for the SDV
sessions: the vehicle-signal suite, the over-the-air drill and Autoware's
planning simulator, each with its claims judged in the guest. No result of
these runs is given.
