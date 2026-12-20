#!/usr/bin/env bash
# run-gate-setup.sh -- the OTA cloud gate's setup on a non-metal c7g instance (VSS_HOST=c7g-vm): no QEMU, no KVM, no
# guest. Docker with the containerd store, the slice's images loaded from the upload bundle by pin, vcan0, the
# broker's pulls, the sim venv and the staged gen, DBC and recordings, then raw/setup.json, which run-ota-drill.sh's
# preflight reads (status DONE, host_mode c7g-vm). A functional session: no field of its record is a measurement.
#
# HOW IT RUNS. Only as remote-ladder.sh's harness phase starts it, detached, on a cloud gate session (scripts/aws/README.md,
# "A c7g-vm session"): LADDER_ENV="HARNESS=run-gate-setup.sh VSS_HOST=c7g-vm", once per session, before run-ota-drill.sh
# GATE=1. Its stem is rec/gate-setup (stdout and stderr in run.log, its status file, raw/ the record). Its environment:
#   W         the session's directory: inputs.env, repo/ (the vss tarball), in/ (the upload bundle)
#   OUT       rec/gate-setup/raw; STATUS rec/gate-setup/status (lib-vss-deadline.sh's vss_status writes it)
#   VSS_IN    $W/in, the upload bundle; VSS_HOME $W/sdv, where the steps leave py312/, venv/, gen/, cache/, recordings/
#   VSS_HOST  c7g-vm, and nothing else: any other value, unset included, is refused before anything runs or is
#             removed (VSS_HOME/setup-work stays as it was; the refusal's record comes from an empty temporary directory)
# It reads no IFS_BIN, DISK, IMAGE, PLAN, K or IMG_ word and boots no image.
#
# THE STEPS, in this order, each behind the deadline's check point (now >= stop_at stops here) and under its cap
# (lib-vss-deadline.sh's vss_capped; every cap ends at stop_at + 10 minutes):
#   preflight  this harness's own: no QEMU runs (one found is refused, never stopped); $W/repo/sdv and the repo's
#              sdv/stack/bundle.py; `bundle.py verify --in VSS_IN` (the system python3); bundle.json's commit equal to
#              inputs.env's REPO_COMMIT (vss_setup.py field)
#   docker vcan load pulls venv stage
#              run-vss-setup.sh's steps of those names, each run alone by its `_step NAME` entry (read only, unchanged:
#              GATE_STEPS below) with VSS_HOST=c7g-vm, the a1.metal path's way (docker.io from apt, vcan from the
#              kernel's modules). IFS_BIN and DISK are given as the word `none`: run-vss-setup.sh requires them set, and
#              only its preflight and guest steps, which this harness never runs, read them
# Never run: run-vss-setup.sh's preflight, net-before, guest, after-docker, probes, 30min-rule and close (each boots or
# reads the guest, or is the guest session's).
#
# THE RECORD, OUT/setup.json: vss_setup.py's record of the steps' facts (VSS_HOME/setup-work, the steps' own work
# directory, never captured) with harness run-gate-setup.sh, its own about (vss_setup.py's names the guest's smokes,
# which never run here) and host_mode c7g-vm; its status, steps, not_run, skip_modes and skip as run-vss-setup.sh's. The steps also leave docker-facts.txt, apt.log and venv.txt in OUT.
#
# THE STATUS LINE, the last one in STATUS: status=DONE; status=TIMEOUT at=<step> reason=deadline|step-timeout;
# status=FAILED at=<step> (preflight included, and a refused VSS_HOST). Every FAILED exits 1, a TIMEOUT 0. Every stop
# syncs; nothing else is swept: the steps start no container that outlives them.
#
# WHAT IT DOES NOT SHOW: that a c7g instance provisions, that Docker, vcan0 or any image works there, or any timing; it
# shows the order of the steps and that no guest, QEMU or KVM step runs, against stand-ins.
set -euo pipefail

SELF="$(readlink -f "${BASH_SOURCE[0]}")"
HERE="$(dirname "$SELF")"
# shellcheck source=lib-vss-deadline.sh
. "$HERE/lib-vss-deadline.sh"
: "${W:?run-gate-setup.sh runs from the harness phase (W)}" "${OUT:?no OUT}" "${STATUS:?no STATUS}"
: "${VSS_IN:?no VSS_IN}" "${VSS_HOME:?no VSS_HOME}"

TOOL="$HERE/vss_setup.py"
SETUP="$HERE/run-vss-setup.sh"
REPO="$W/repo"
STACK="$REPO/sdv/stack"
WORK="$VSS_HOME/setup-work"    # run-vss-setup.sh's WORK: the steps write their facts and skip list there
HOST_MODE="${VSS_HOST-}"
GATE_STEPS=(docker vcan load pulls venv stage)
STEPS=(preflight "${GATE_STEPS[@]}")
CUR=preflight
REFUSED_WORK=""

say() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

fact() {   # STEP KEY TYPE VALUE: one fact for setup.json (vss_setup.py, FACTS)
	local f="$WORK/facts/$1/$2.$3"
	mkdir -p "$(dirname "$f")"
	printf '%s' "$4" > "$f"
}

write_record() {   # STATUS STATUS-LINE AT REASON: setup.json through vss_setup.py's writer, then its harness named
	python3 -B "$TOOL" record --work "$WORK" --out "$OUT/setup.json.tmp" --status "$1" --status-line "$2" --at "$3" \
		--reason "$4" --steps "${STEPS[*]}" --host-mode "$HOST_MODE" \
	&& python3 -B -c 'import json, sys
p = sys.argv[1]
with open(p + ".tmp", encoding="utf-8") as f:
    doc = json.load(f)
doc["harness"] = "run-gate-setup.sh"
doc["about"] = ("run-gate-setup.sh, the record of the cloud gate setup: Docker, the images of the slice, the "
                "upstream pulls, the sim venv, vcan and the staged inputs brought up on this host for the gate run of "
                "run-ota-drill.sh; no guest booted here, and nothing is timed.")
with open(p + ".tmp", "w", encoding="utf-8", newline="\n") as f:
    f.write(json.dumps(doc, indent=1) + "\n")' "$OUT/setup.json" \
	&& mv -f "$OUT/setup.json.tmp" "$OUT/setup.json"
}

finish() {   # STATUS [AT [REASON]]: sync, the record, then the status line; exits
	local st="$1" at="${2:-}" why="${3:-}" line
	trap - EXIT
	set +e
	timeout 120 sync
	case "$st" in
		DONE) line="status=DONE" ;;
		TIMEOUT) line="status=TIMEOUT at=$at reason=$why" ;;
		*) line="status=FAILED at=$at" ;;
	esac
	if ! write_record "$st" "$line" "$at" "$why"; then
		say "setup.json could not be written"
		if [ "$st" = DONE ]; then st=FAILED; at=close; line="status=FAILED at=close"; fi
	fi
	[ -z "$REFUSED_WORK" ] || rm -rf "$REFUSED_WORK"
	[ "$st" != FAILED ] || say "FAILED at $at: $why"
	# shellcheck disable=SC2086  # the status line's words; vss_status writes the status= itself
	vss_status ${line#status=}
	[ "$st" != FAILED ] || exit 1
	exit 0
}

on_exit() {
	local rc=$?
	finish FAILED "${CUR:-preflight}" "the harness stopped unexpectedly (exit $rc)"
}

step_row() {   # N NAME START RC OUTCOME T0: one line of steps.tsv, as run-vss-setup.sh writes it
	printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$(date -u +%FT%TZ)" "$(( $(vss_now) - $6 ))" "$4" "$5" \
		>> "$WORK/steps.tsv"
}

preflight() {
	local s=preflight s0 t0 rc=0 out c_repo c_bundle
	CUR=$s; s0="$(date -u +%FT%TZ)"; t0="$(vss_now)"
	if pgrep -x qemu-system-aar >/dev/null 2>&1; then
		fact $s qemu_running b true
		finish FAILED $s "a QEMU runs: the gate's setup boots no guest, and this harness stops none"
	fi
	fact $s qemu_running b false
	[ -d "$REPO/sdv" ] || finish FAILED $s "no $REPO/sdv: the repo tarball is not the vss form"
	[ -r "$STACK/bundle.py" ] || finish FAILED $s "no $STACK/bundle.py"
	[ -r "$SETUP" ] || finish FAILED $s "no run-vss-setup.sh beside this harness: its steps are run-vss-setup.sh's"
	out="$(vss_capped python3 -B "$STACK/bundle.py" verify --in "$VSS_IN" 2>&1)" || rc=$?
	fact $s verify_exit i "$rc"
	if [ "$rc" != 0 ]; then
		printf '%s\n' "$out" | tail -n 20
		finish FAILED $s "bundle.py verify --in VSS_IN failed (exit $rc)"
	fi
	c_repo="$(sed -n 's/^REPO_COMMIT=\([0-9a-f]\{40\}\)$/\1/p' "$W/inputs.env" 2>/dev/null | head -n 1)"
	c_bundle="$(python3 -B "$TOOL" field --file "$VSS_IN/bundle.json" --key commit 2>/dev/null)" || c_bundle=""
	fact $s repo_commit s "$c_repo"
	fact $s bundle_commit s "$c_bundle"
	if [ -z "$c_repo" ] || [ "$c_bundle" != "$c_repo" ]; then
		finish FAILED $s "bundle.json's commit '$c_bundle' is not inputs.env's REPO_COMMIT '$c_repo'"
	fi
	step_row 1 $s "$s0" 0 ok "$t0"
	say "preflight: the bundle verified, its commit the tarball's; no QEMU"
}

run_step() {   # N NAME: the check point, then run-vss-setup.sh's step NAME alone under its cap
	local n="$1" name="$2" s0 t0 rc=0 outcome=ok
	CUR="$name"
	if vss_past_stop; then finish TIMEOUT "$name" deadline; fi
	s0="$(date -u +%FT%TZ)"; t0="$(vss_now)"
	say "step $n/${#STEPS[@]} $name: start"
	vss_capped env VSS_HOST=c7g-vm IFS_BIN=none DISK=none bash "$SETUP" _step "$name" < /dev/null || rc=$?
	if vss_cap_fired "$rc"; then outcome=step-timeout; elif [ "$rc" != 0 ]; then outcome=failed; fi
	step_row "$n" "$name" "$s0" "$rc" "$outcome" "$t0"
	say "step $n/${#STEPS[@]} $name: end ($outcome, exit $rc)"
	case "$outcome" in
		step-timeout) finish TIMEOUT "$name" step-timeout ;;
		failed) finish FAILED "$name" "$(cat "$WORK/facts/$name/failure.s" 2>/dev/null || echo "exit $rc")" ;;
	esac
}

main() {
	local i
	if [ "$HOST_MODE" != c7g-vm ]; then
		# refused below: VSS_HOME/setup-work stays as it was, and the record is written from an empty work directory
		WORK="$(mktemp -d)"; REFUSED_WORK="$WORK"
	else
		rm -rf "$WORK"
	fi
	mkdir -p "$WORK/facts" "$WORK/state" "$OUT"
	: > "$WORK/steps.tsv"
	trap on_exit EXIT
	say "run-gate-setup.sh VSS_HOST=${HOST_MODE//[^A-Za-z0-9._-]/?}: the cloud gate's setup, no guest; nothing timed"
	if [ "$HOST_MODE" != c7g-vm ]; then
		finish FAILED preflight "VSS_HOST='${HOST_MODE//[^A-Za-z0-9._-]/?}' is not c7g-vm: run-gate-setup.sh is the cloud gate's setup (a metal host runs run-vss-setup.sh)"
	fi
	if ! vss_deadline_load; then finish FAILED preflight "no readable deadline file (lib-vss-deadline.sh)"; fi
	fact preflight deadline_readable b true
	if vss_past_stop; then finish TIMEOUT preflight deadline; fi
	preflight
	for i in "${!GATE_STEPS[@]}"; do run_step "$((i + 2))" "${GATE_STEPS[$i]}"; done
	CUR=close
	finish DONE
}

main
