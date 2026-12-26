# qnx-linux-dual-vm-proxy

A study of QNX beside Linux in a vehicle, across three boards and a cloud twin: a Jetson Orin Nano runs the
SDV stack on Linux, a Raspberry Pi 4 runs the QNX Hypervisor, whose host draws the instrument cluster beside a Linux
guest, and a Raspberry Pi 5 runs Android Automotive. Nothing here is certified, and no measured result is given (see
[Limits](#limits-and-results-policy)).

<!-- The Phase badge is generated from the Status table by scripts/ci/render_badges.py and checked by
     .github/workflows/claims-gate.yml. Change the table and re-run `python scripts/ci/render_badges.py --write`.
     This file is overwrite-only: replace sentences, never strike them through. -->
![Phase](https://img.shields.io/badge/Phase-6-blue)
[![tooling](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/tooling.yml/badge.svg)](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/tooling.yml)
[![claims-gate](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/claims-gate.yml/badge.svg)](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/claims-gate.yml)
[![score-build](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/score-build.yml/badge.svg)](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/score-build.yml)
![License](https://img.shields.io/badge/License-MIT-blue)
![Arch](https://img.shields.io/badge/arch-aarch64-lightgrey)

![The three boards on one switch, with the cloud twin](docs/architecture.png)

---

## What runs on it

- **Jetson Orin Nano.** Linux (L4T) runs natively and hosts the SDV stack, which plays back a recorded, simulated drive for the
  other boards. Autoware's planning simulator and a vision-language model have run here separately.
- **Raspberry Pi 4.** The QNX Hypervisor 8.0, built from QNX's public
  [Pi 4 sample](https://gitlab.com/qnx/hypervisor/getting-started) with the project's changes. The QNX host draws the
  instrument cluster with the project's own renderer and restarts it if it dies or freezes. One Debian guest runs
  containers and takes app updates, rolling back a failed one.
- **Raspberry Pi 5.** Android Automotive (AAOS 17), built from source, boots natively with its GPU through Mesa's V3D
  driver. The project's cockpit app shows vehicle values that the Orin's bridge writes into the vehicle HAL.

The boards have run together on one switch with no uplink: the Orin fed the cluster and the cockpit, and gave the time.
The cluster's feed has run as plain UDP and through Eclipse S-CORE's communication library on the Orin and the QNX host.

Earlier, QNX SDP 8.0 booted as a KVM guest beside L4T on the Orin, and its safety monitor judged the model's answers,
Autoware's control commands and VSS vehicle signals; the same image booted on AWS bare-metal Arm instances as a test
bed.

---

## What was built

| Part | Where |
|---|---|
| The earlier partition: QEMU with KVM on L4T hosting the QNX guest, with a `startup-qemu-virt` rebuilt from board source | [`orin-native/`](orin-native/), [`scripts/orin/`](scripts/orin/) |
| The earlier safety monitor: POSIX C, ACCEPT or REJECT with a reason per claim, plus a liveness deadline | [`ipc-test/qnx-safety-monitor/`](ipc-test/qnx-safety-monitor/) |
| IPC across the boundary: TCP and UDP over virtio-net; shared memory over `ivshmem`, polled or notified; SOME/IP with vsomeip; a Cyclone DDS variant | [`ipc-test/`](ipc-test/), [`orin-native/someip/`](orin-native/someip/) |
| SDV data and claims: a VSS contract, a claim bridge and node, lane claims, a Rust codec | [`sdv/`](sdv/) |
| SDV simulation and apps: CARLA 1.0 via native ROS 2, recording and replay, three apps | [`sdv/`](sdv/) |
| The whole vehicle on one PC, with stand-ins | [`sdv/showall/`](sdv/showall/) |
| The instrument cluster and its feed, with an S-CORE path and a 3D street view | [`sdv/cluster/`](sdv/cluster/), [`sdv/score/`](sdv/score/) |
| The Android Automotive bridge and cockpit app | [`sdv/aaos/`](sdv/aaos/) |
| SDV deployment and cloud: digest-pinned containers, signed updates, one start command, a software list, shared time, a minimal AWS IoT twin | [`sdv/`](sdv/) |
| An edge-AI service on the Linux side: a resident vision-language model on the GPU | [`orin-native/edge-llm/`](orin-native/edge-llm/) |
| A measurement method with pre-registered predictions | [measurement-design.md](docs/measurement-design.md) |
| Bare-metal AWS tooling for test sessions | [`scripts/aws/`](scripts/aws/) |
| A CI gate over the repo's prose: no figure, unsupported claim or run record | [`scripts/ci/`](scripts/ci/) |

---

## Limits and results policy

- Not certified and not a safety case: QNX SDP 8.0 is not QNX OS for Safety.
- No isolation claim: under KVM, Linux owned the guest's memory. No real-time guarantee and no GPU for QNX.
- The KVM guest's startup was rebuilt by this project: not a QNX-supported configuration, and no timing claim
  attaches to its boot.
- Clause 4.6(i) of the QNX Development License Agreement bars giving evaluation results to third parties without
  BlackBerry's approval, so no measured result or run record is given.
- The three boards are separate machines on a switch: no partition, isolation or timing claim between them; the Pi 4's
  QNX Hypervisor is uncertified.

---

## Status

✅ closed · 🟡 in progress · ⬜ not started

Closing a phase does not imply that all its targets were met.

| Phase | Status | Where to read |
|---|---|---|
| **0** — Bootstrap, BSP research, twin re-scope | ✅ closed | [bsp-selection.md](docs/bsp-selection.md) |
| **1** — Cloud twin bring-up: QHV `qvm` + QNX guest under TCG | ✅ closed as A1 history | [ADR-002](docs/phase2-topology-decision.md) |
| **2** — Cloud twin IPC + latency | ✅ closed as A1 history | [digital-twin-design.md](docs/digital-twin-design.md) |
| **3** — Hardware twin port (Orin Nano) | ✅ closed as A2 history | [orin-port.md](docs/orin-port.md) |
| **3b** — Native QNX on the Orin, then A6 | ✅ closed as A4-A6 history | [the plan](docs/orin-native-port-plan.md) |
| **4** — Twin diff + DRIVE OS comparison | ✅ closed | [drive-os-comparison.md](docs/drive-os-comparison.md) |
| **5** — FuSa & Cybersecurity overlay | ⬜ not started as a dedicated phase | [fusa/](docs/fusa/), [cyber/](docs/cyber/) |
| **6** — Polish, README | 🟡 in progress | — |
| **7** _(stretch)_ — Multi-SoC / domain convergence | 🟡 in progress: three boards, run together on one switch | [architecture.md](docs/architecture.md#three-boards) |

---

## Setup

Walkthrough: [scripts/README.md](scripts/README.md). QNX SDP 8.0 needs your own licence; this repo ships no
QNX component. Board work needs a 3.3 V USB-TTL adapter on the Orin's J14 header and someone at the plug.

## Repository layout

| Path | What |
|---|---|
| [`orin-native/`](orin-native/) | native-port source, the A6 harnesses, the edge-AI service, SOME/IP tooling |
| [`sdv/`](sdv/) | the software-defined-vehicle slice |
| [`ipc-test/`](ipc-test/) | the safety monitor, servers, clients and the shared frame (C99) |
| [`scripts/`](scripts/) | bring-up, AWS bare-metal tooling, the CI gate |
| [`tests/`](tests/) | unit tests on synthetic data |

## License

[MIT](LICENSE) for the source, scripts and documentation here; [NOTICE](NOTICE) gives its scope. QNX SDP and Linux
distributions stay under their own licences and are not redistributed.
