# Architecture

The structural picture: what is being proxied, the three boards of the current
direction, the earlier arrangements and how each was put together, and what the
IPC path physically is on each one.

- The **three boards** — the Orin, a Raspberry Pi 4 and a Raspberry Pi 5 on one
  switch, with the cloud twin — are in [Three boards](#three-boards), with the
  system picture [architecture.png](architecture.png). The earlier A6
  arrangement's layered picture is [a6-layers.png](a6-layers.png).
- The **verdicts** — what this validates against DRIVE OS and what it cannot —
  are in [drive-os-comparison.md](drive-os-comparison.md). There is one
  comparison table in this repo and it lives there.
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

Three things make that real and are absent here: a **certified** Type-1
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
The Orin runs the ADAS side, the Raspberry Pi 4 holds the QNX partition under
the QNX Hypervisor, and the Raspberry Pi 5 runs Android Automotive. The three
boards are separate machines on one Ethernet switch with no uplink.

![The three boards on one switch, with the cloud twin](architecture.png)

```
 cloud twin (AWS IoT, minimal)
     ┆ planned from the Orin's Linux side only; not yet run there
 ┌───┴───────────────────┐  ┌──────────────────────┐  ┌──────────────────────┐
 │ Jetson Orin Nano      │  │ Raspberry Pi 4       │  │ Raspberry Pi 5       │
 │ L4T on the metal, GPU │  │ QNX Hypervisor host  │  │ AAOS, native         │
 │ Autoware, SDV stack,  │  │ QNX guest and Linux  │  │ GPU via Mesa's V3D   │
 │ vision model          │  │ guest, virtio-net    │  │ reference VHAL       │
 └───────────┬───────────┘  └───────────┬──────────┘  └───────────┬──────────┘
             └──────────────────────────┴─────────────────────────┘
                           Ethernet switch, no uplink
```

**Jetson Orin Nano.** L4T on the metal keeps the GPU and runs the ADAS side:
Autoware's planning simulator, the SDV stack and a vision-language model. QNX no
longer runs on the Orin; [A6](#a6--the-earlier-arrangement-qnx-as-a-kvm-guest-on-the-orin)
below is the earlier arrangement in which it did. The Orin has not yet run on
the boards' switch.

**Raspberry Pi 4.** The QNX Hypervisor 8.0 host boots on the Pi 4 from an image
the project builds on the PC from QNX's public
[Pi 4 sample](https://gitlab.com/qnx/hypervisor/getting-started), with the
project's changes; the host is hardened with its own credentials, no remote
target agent and a static address. A QNX guest boots under it. A Linux guest, a
kernel built by the project, boots under it on a virtual GICv2 interrupt
controller that the project's guest configuration presents. Both guests run at
once, and the QNX guest reaches the Linux guest over virtio-net. None of the
sample's files, the build files or the images are in this repo. What it does not
show: the safety monitor has not yet run in the QNX guest (its guest image is
built, never booted); the result is functional only, with no timing (see
[A4 and A5](#a4-and-a5--the-hypervisor-on-silicon-and-why-it-is-not-the-direction));
no shared memory between the guests is claimed; this QNX Hypervisor is
uncertified, and no GPU use is claimed on the Pi 4.

**Raspberry Pi 5.** Android Automotive (AAOS 17, raspberry-vanilla's car
target), built from source on the build PC, boots natively on the Pi 5 to the
car launcher, with the GPU through Mesa's V3D driver. It is reached by adb over
the boards' switch, and its reference VHAL is listed and answers a property set
through its debug command. The boot needs a small device-side workaround of the
project's, kept outside this repo. The AAOS bridge in
[`sdv/aaos/`](../sdv/aaos/) has a board form beside its emulator form: every
board value is the board's own, read from its VHAL's debug command over adb, and
an unset value refuses the form. Driven from the build PC over the boards'
switch, the board form's start check and its file mode ran on the Pi 5, its live
mode ran beside a demo replay, and its sink reconnected after one restart of the
adb server and after one reboot of the board. What it does not show: not every
term of those runs was read, and what was not is not claimed; the reboot case
relied on the board's address restored by hand; the Orin's SDV stack has not
driven the board; nothing partitions AAOS from QNX; no real head unit, vehicle
network or Google services are involved.

**Not yet run:** the Orin and the Pi 4 on the boards' switch; the twin fed from
the Orin; the three boards at once; any exchange between boards, the
Orin's claims to the Pi 4's QNX guest among them; the safety monitor in a Pi 4
QNX guest; the Orin's SDV stack driving the Pi 5's VHAL. The picture draws these
dashed.

**How it relates to the pattern proxied.** On the Pi 4 a QNX guest and a Linux
guest share one SoC under a Type-1 hypervisor, which is the pattern's shape —
uncertified and with no GPU use claimed. The ADAS side that the
pattern puts in the Linux partition now runs on a separate board, so the
Orin-to-Pi-4 path, once it runs, crosses a switch between machines, not a
partition boundary. An ADAS board beside a board running AAOS echoes the
cockpit SoC beside an ADAS SoC of [future-multi-soc.md](future-multi-soc.md)
only in shape: a Pi 4 is not a cockpit SoC, AAOS does not run under the
hypervisor, and an ordinary switch gives no partition, isolation or timing
property.

---

## A6 — the earlier arrangement: QNX as a KVM guest on the Orin

A6 was the arrangement on the Orin until the direction moved the QNX partition
to the Pi 4 (2026-12-04). What ran under it stays true as stated here and in
README, in the past tense; QNX no longer runs on the Orin.

Linux was on the metal and kept the GPU. QNX was a KVM guest beside it. The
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
virtio-net, the guest's `io-sock`, its scheduler and the monitor. The figures
are in record `20260921T-ladder`, held
locally (NC QDL v7 4.6(i)). Method and sample sizes:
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

**Every rung's record is held locally** under NC QDL v7 4.6(i). It is not
withdrawn — it stopped being the direction because **under it no OS can use the GPU** on Tegra234: the iGPU has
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
the guests exchange over virtio-net under the QNX Hypervisor,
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
emulation cost, not transport cost. Under A4 it sat on silicon; that record is
held locally. **No hypervisor shared-memory or mailbox figure exists on any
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
**rebuilt** IFS rather than the byte-identical image. What each phase reached,
and the investigations still open, are held locally with the rest of the
functional record (NC QDL v7 4.6(i)).

---

## Build hosts

Every QNX image is built on an **x86_64 host** — SDP 8.0 ships Windows and
Linux x86_64 host tools, and no arm64 or macOS ones. In practice that is the
owner's Windows PC, which is also the dev driver; an EC2 t3.medium stays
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
in a two-host boot comparison on a byte-identical image (`20260920T-kvm-twin`,
held locally).

On 2026-09-21 the attribution ladder of A6 was run on `a1.metal` too, over TCP
(`20260921T-ladder-a1metal`, held locally), and on 2026-09-22 the Orin's
notified-shared-memory ladder was run there: TCP, the D-udp rung, and polled and
notified shared memory (`20260922T-a6-a1metal-kick`, held locally). No
throughput figure has been taken on a cloud host, and a `t4g.small` was only
probed for `/dev/kvm`. `c7g.metal` has since been a test bed for the SDV
sessions: the vehicle-signal suite, the over-the-air drill and Autoware's
planning simulator, each with its claims judged in the guest (records held
locally).
