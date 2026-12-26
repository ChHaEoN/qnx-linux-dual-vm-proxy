#!/usr/bin/env bash
#
# Phase 3
# launch-qnx-on-orin.sh — start the QNX guest under QEMU on Orin Nano L4T.
# Always runs under KVM (-cpu host -enable-kvm); there is no switch. Use it only
# with an ifs.bin whose startup-qemu-virt we rebuilt (-fno-auto-inc-dec): the
# SDP's shipped one hangs under KVM. This is not a QNX-supported configuration. For an emulated boot use
# launch-qnx-on-orin-tcg.sh. No timing is taken here.
# -snapshot: the guest's disk writes are discarded, so SHA256SUMS keeps holding.
#
# Run on:  Orin Nano L4T, after:
#   1. bash ./provision-orin-r39.sh apply     (and re-login for kvm group)
#   2. sudo ./setup-bridge-orin.sh            (br0 + tap-qnx exist)
#   3. scp output/ifs.bin, output/disk-qemu.vmdk AND output/disk-qemu from the
#      cloud-twin build host (disk-qemu.vmdk is only a descriptor pointing at
#      the raw extent disk-qemu — both are required)
#   4. sha256sum -c ~/output/SHA256SUMS       (twin-sync invariant; do NOT skip)
#
# This script intentionally mirrors scripts/launch-qnx-vm.sh almost
# byte-for-byte. The QEMU args are identical but for -snapshot; the only
# other thing that differs is the host (Orin Nano L4T; the Graviton runtime host was never built).
# That is the load-bearing twin claim — same IFS, same QEMU args,
# different host.

set -euo pipefail

ifs="output/ifs.bin"
disk="output/disk-qemu.vmdk"
disk_extent="output/disk-qemu"   # raw extent the .vmdk descriptor points at

if [[ ! -f "${ifs}" ]]; then
  echo "ERROR: ${ifs} not found." >&2
  echo "       scp it from the cloud-twin build host." >&2
  exit 1
fi
if [[ ! -f "${disk}" ]]; then
  echo "ERROR: ${disk} not found." >&2
  exit 1
fi
if [[ ! -f "${disk_extent}" ]]; then
  echo "ERROR: ${disk_extent} not found — the .vmdk is only a descriptor." >&2
  echo "       scp the raw extent disk-qemu too (twin-sync copies both)." >&2
  exit 1
fi
if [[ ! -f "output/SHA256SUMS" ]]; then
  echo "WARNING: output/SHA256SUMS not found — twin-sync invariant unverified." >&2
  echo "         Strongly recommend running build-host -> sha256sum > SHA256SUMS, scp, then sha256sum -c here." >&2
fi
if ! ip link show tap-qnx >/dev/null 2>&1; then
  echo "ERROR: tap-qnx interface does not exist. Run: sudo ./setup-bridge-orin.sh" >&2
  exit 1
fi

echo "Launching QNX VM on Orin (Ctrl-A X to quit, Ctrl-A C for QEMU monitor) ..."
echo "Host kernel: $(uname -r)  /  CPU: $(awk '/CPU part/{print $4; exit}' /proc/cpuinfo)"

exec qemu-system-aarch64 \
  -machine virt,gic-version=3 \
  -cpu host \
  -enable-kvm \
  -smp 2 \
  -m 1G \
  -snapshot \
  -drive file="${disk}",if=none,id=drv0 \
  -device virtio-blk-device,drive=drv0 \
  -netdev tap,id=n0,ifname=tap-qnx,script=no,downscript=no \
  -device virtio-net-device,netdev=n0,mac=52:54:00:11:11:11 \
  -kernel "${ifs}" \
  -nographic \
  -serial mon:stdio
