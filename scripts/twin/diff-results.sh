#!/usr/bin/env bash
#
# Phase 4
# diff-results.sh — compare a cloud-twin benchmark CSV against a HW-twin
#                   benchmark CSV.
#
# Usage:
#   ./scripts/twin/diff-results.sh results/cloud/cloud-ipc-latest.csv results/hw/orin-ipc-latest.csv
#
# 2026-07-28 rewrite: the original version of this script assumed a CSV
# shape (comment-header `# ifs_sha256: ...` lines + a `metric,p50_us,...`
# body) that neither results/cloud/ nor results/hw/ has ever actually
# produced — that shape was aspirational (written before any real CSV
# existed) and running the old script against real output silently
# misread the first data row as a header and printed nonsense deltas.
# The real, as-built schema (see results/cloud/header.csv and
# results/hw/header.csv, identical on both legs) is a flat, headerless
# body:
#   unix_ts,samples,payload_bytes,p50_ns,p99_ns,max_ns,cycles_per_sec,notes
# This version parses that schema. It does NOT re-implement the old
# ifs_sha256/git_sha invariant check — no CSV-writing client on either
# leg (qnx-host-client/client.c, linux-client/client.c) has ever embedded
# those fields, so there was nothing real to check; re-adding it here
# would just be a second aspirational check. If scripts/twin/sync.sh
# grows that capability later, this script should learn to check it then.
#
# Per docs/digital-twin-design.md §4 (already written, not new guidance):
# the cloud and HW legs do NOT currently run the same IPC topology —
# cloud is single-OS QNX<->QNX over a qvm virtio-console vdev under TCG;
# HW is heterogeneous QNX<->Linux over virtio-net/br0 under TCG (every CSV
# this script compares was recorded under TCG; the later KVM route, with a
# startup-qemu-virt we rebuilt and no QNX support, leaves the caveat below unchanged). A raw
# latency delta therefore confounds host, acceleration, AND
# transport+OS-pair — it is "mechanism-alive vs. heterogeneity", not a
# clean host-only comparison. This script prints the delta (it is still
# real, measured data, worth looking at) but refuses to present it as a
# host-only effect: the warning below is not optional decoration.

set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "Usage: $0 <cloud_csv> <hw_csv>" >&2
  exit 1
fi

cloud_csv="$1"
hw_csv="$2"

if [[ ! -f "${cloud_csv}" ]]; then
  echo "ERROR: cloud CSV not found: ${cloud_csv}" >&2
  exit 1
fi
if [[ ! -f "${hw_csv}" ]]; then
  echo "ERROR: HW CSV not found: ${hw_csv}" >&2
  exit 1
fi

expected_header="unix_ts,samples,payload_bytes,p50_ns,p99_ns,max_ns,cycles_per_sec,notes"

# Take the LAST data row of a headerless CSV (both files are append-only
# "-latest" logs; the most recent run is the one worth comparing).
last_row() {
  local file="$1"
  tail -n 1 -- "${file}"
}

read_field() {
  local row="$1" idx="$2"
  printf '%s' "${row}" | cut -d, -f"${idx}"
}

cloud_row="$(last_row "${cloud_csv}")"
hw_row="$(last_row "${hw_csv}")"

if [[ -z "${cloud_row}" || "${cloud_row}" == "${expected_header}" ]]; then
  echo "ERROR: ${cloud_csv} has no data row (only a header, or is empty)" >&2
  exit 1
fi
if [[ -z "${hw_row}" || "${hw_row}" == "${expected_header}" ]]; then
  echo "ERROR: ${hw_csv} has no data row (only a header, or is empty)" >&2
  exit 1
fi

c_samples=$(read_field "${cloud_row}" 2); c_payload=$(read_field "${cloud_row}" 3)
c_p50=$(read_field "${cloud_row}" 4);     c_p99=$(read_field "${cloud_row}" 5)
c_max=$(read_field "${cloud_row}" 6);     c_notes=$(read_field "${cloud_row}" 8)

h_samples=$(read_field "${hw_row}" 2); h_payload=$(read_field "${hw_row}" 3)
h_p50=$(read_field "${hw_row}" 4);     h_p99=$(read_field "${hw_row}" 5)
h_max=$(read_field "${hw_row}" 6);     h_notes=$(read_field "${hw_row}" 8)

# A row that was cut short, or a field that is no number, is refused here: awk would read it as 0 and print a delta.
check_row() {
  local file="$1" row="$2" commas name idx value
  commas="${row//[^,]/}"
  if (( ${#commas} < 7 )); then
    echo "ERROR: ${file}: the last row has $(( ${#commas} + 1 )) fields, not the 8 of the schema" >&2
    exit 1
  fi
  for name in p50_ns:4 p99_ns:5 max_ns:6; do
    idx="${name#*:}"
    value="$(read_field "${row}" "${idx}")"
    if [[ ! "${value}" =~ ^[0-9]+([.][0-9]+)?$ ]]; then
      echo "ERROR: ${file}: field ${name%:*} of the last row is not a number" >&2
      exit 1
    fi
  done
}
check_row "${cloud_csv}" "${cloud_row}"
check_row "${hw_csv}" "${hw_row}"

echo "[1/3] Rows compared (last row of each file):"
printf "  cloud: %s\n" "${cloud_row}"
printf "  hw   : %s\n" "${hw_row}"

echo
echo "[2/3] Transport/notes (this is the load-bearing caveat, read it):"
printf "  cloud: %s\n" "${c_notes}"
printf "  hw   : %s\n" "${h_notes}"
if [[ "${c_payload}" != "${h_payload}" ]]; then
  echo "  WARN: payload_bytes differs (cloud=${c_payload}, hw=${h_payload}) — deltas below are not even same-message-size" >&2
fi

echo
echo "[3/3] Latency deltas (cloud -> hw), nanoseconds:"
# The delta formula lives in delta.awk, not here, so there is one copy of it.
# The CSVs it reads are not in the tree (NC QDL v7 4.6(i)).
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
awk -v cp50="${c_p50}" -v hp50="${h_p50}" -v cp99="${c_p99}" -v hp99="${h_p99}" \
    -v cmax="${c_max}" -v hmax="${h_max}" -f "${script_dir}/delta.awk"

cat <<'EOF'

*** NOT a host-only comparison — read before quoting these numbers ***
Per docs/digital-twin-design.md §4, this diff confounds THREE variables
at once, not one:
  1. host + ISA    x86_64 Windows PC, QEMU TCG   vs.  Tegra234 A78AE, aarch64
                    ^ what the "cloud" CSV was ACTUALLY recorded on. The ISA
                    differs too, not just the micro-architecture. Graviton3
                    Neoverse-V1 was this leg's DESIGN intent and never ran:
                    non-metal Graviton exposes no /dev/kvm (ADR-002), and no
                    cloud-leg figure was ever taken on AWS.
  2. acceleration  TCG            vs.  TCG   <- this one MATCHES
                    Both CSVs were recorded under TCG, so acceleration is not a
                    confound here. It is not matched by design: no KVM run of
                    this benchmark exists, so this diff stays TCG-vs-TCG.
  3. transport+OS  single-OS QNX<->QNX console     vs.  heterogeneous
                    QNX<->Linux virtio-net/br0
The two sides differ in sample count and in what limited each run.
Read this as "mechanism-alive vs. heterogeneity",
not as evidence about host CPU speed — that comparison does not exist in
this repo.
EOF

echo
echo "Done. See docs/digital-twin-design.md §4/§5 for the methodology and open caveats."
