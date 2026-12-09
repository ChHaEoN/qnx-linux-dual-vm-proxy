# qnx-linux-dual-vm-proxy

A study of a QNX safety partition beside Linux, across three boards and a cloud twin: a Jetson Orin Nano runs the
ADAS side on Linux, a Raspberry Pi 4 runs the QNX Hypervisor with a QNX and a Linux guest, and a
Raspberry Pi 5 runs Android Automotive. Earlier, QNX SDP 8.0 ran beside Linux on the Orin as a KVM guest with a
safety monitor. Nothing here is certified, and no measured result is published (see
[Limits](#limits-and-results-policy)).

<!-- The Phase badge is generated from the Status table by scripts/ci/render_badges.py and checked by
     .github/workflows/claims-gate.yml. Change the table and re-run `python scripts/ci/render_badges.py --write`.
     This file is overwrite-only: replace sentences, never strike them through. -->
![Phase](https://img.shields.io/badge/Phase-6-blue)
[![tooling](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/tooling.yml/badge.svg)](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/tooling.yml)
[![claims-gate](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/claims-gate.yml/badge.svg)](https://github.com/ChHaEoN/qnx-linux-dual-vm-proxy/actions/workflows/claims-gate.yml)
![License](https://img.shields.io/badge/License-MIT-blue)
![Arch](https://img.shields.io/badge/arch-aarch64-lightgrey)

![The three boards on one switch, with the cloud twin](docs/architecture.png)

---

## What runs on it

- **Jetson Orin Nano.** Linux (L4T) runs natively with GPU access and hosts Autoware's planning simulator, the SDV stack and a
  vision-language model.
- **Raspberry Pi 4.** The QNX Hypervisor 8.0, built from QNX's public
  [Pi 4 sample](https://gitlab.com/qnx/hypervisor/getting-started) with the project's changes, hosts QNX and Linux
  guests concurrently. The Linux guest boots on a virtual GICv2 from the project's guest configuration, and the QNX guest
  reaches it over virtio-net. The safety monitor's guest image is built and has not yet run.
- **Raspberry Pi 5.** Android Automotive (AAOS 17), built from source, boots natively with its GPU through Mesa's V3D
  driver. Over the boards' switch, its reference vehicle HAL answers a property set from its debug command.

The three boards share one switch with no uplink. Joint operation and communication between boards remain untested.

Under the earlier arrangement, QNX SDP 8.0 booted as a KVM guest beside L4T on the Orin, and its monitor judged the
model's answers with a liveness deadline, Autoware's control commands and VSS vehicle signals, over TCP, UDP, SOME/IP
and shared memory; the same image booted on AWS bare-metal Arm instances as a test bed.

---

## What was built

| Part | Where |
|---|---|
| The earlier partition: QEMU with KVM on L4T hosting the QNX guest, with a `startup-qemu-virt` rebuilt from board source | [`orin-native/`](orin-native/), [`scripts/orin/`](scripts/orin/) |
| The safety monitor: pure POSIX C, ACCEPT or REJECT with a named reason for each claim in a fixed frame, plus a liveness deadline | [`ipc-test/qnx-safety-monitor/`](ipc-test/qnx-safety-monitor/) |
| IPC across the boundary: TCP and UDP over virtio-net; shared memory over `ivshmem`, polled or notified (virtio console, doorbell, MSI-X through the GIC ITS); SOME/IP with vsomeip; a Cyclone DDS variant | [`ipc-test/`](ipc-test/), [`orin-native/someip/`](orin-native/someip/) |
| SDV data and claims: a VSS contract from pinned inputs, a claim bridge and node, lane claims, and a standard-library-only Rust kind 4 codec | [`sdv/`](sdv/) |
| SDV simulation and app: CARLA 1.0 via native ROS 2, recording and replay with a dedicated monitor profile, and a first app | [`sdv/`](sdv/) |
| SDV deployment and cloud: digest-pinned containers, an OTA updater, and a minimal AWS IoT twin | [`sdv/`](sdv/) |
| An edge-AI service on the Linux side: a resident vision-language model on the GPU | [`orin-native/edge-llm/`](orin-native/edge-llm/) |
| A measurement method with pre-registered predictions per harness | [measurement-design.md](docs/measurement-design.md) |
| Bare-metal AWS tooling for test sessions | [`scripts/aws/`](scripts/aws/) |
| A CI gate over the repo's own prose: no figure, no unsupported claim, no run record in the tree | [`scripts/ci/`](scripts/ci/) |

---

## Limits and results policy

- Not certified and not a safety case: QNX SDP 8.0 is not QNX OS for Safety.
- No isolation claim: under KVM, Linux owned the guest's memory. No real-time guarantee and no GPU for QNX.
- The KVM guest's startup was rebuilt by this project: not a QNX-supported configuration, and no timing claim
  attaches to its boot.
- Clause 4.6(i) of the QNX Development License Agreement bars publishing evaluation results without BlackBerry's
  approval, so no measured result or run record is published; they are held locally.
- The three boards are separate machines on a switch: no partition, isolation or timing claim between them; the Pi 4's
  QNX Hypervisor is uncertified.

---

## Status

✅ closed · 🟡 in progress · ⬜ not started

Results for closed phases are held locally under the [results policy](#limits-and-results-policy).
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
| **6** — Polish, public README | 🟡 in progress | — |
| **7** _(stretch)_ — Multi-SoC / domain convergence | 🟡 in progress: three boards, each run on its own; not yet together | [architecture.md](docs/architecture.md#three-boards) |

---

## Setup

Walkthrough: [scripts/README.md](scripts/README.md). QNX SDP 8.0 needs your own licence; this repo ships no
QNX component. Board work needs a 3.3 V USB-TTL adapter on the Orin's J14 header and someone at
the plug to power-cycle a hung run.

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
