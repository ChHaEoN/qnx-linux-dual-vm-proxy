#!/bin/bash
# install-reconcile.sh -- install or remove ota-lite's boot-time reconcile unit (sdv/ota).
#
#   sudo install-reconcile.sh install --python P -- RECONCILE_ARGS...
#   sudo install-reconcile.sh remove
#
# install  copies ota-reconcile.service (beside this script) to /etc/systemd/system/, mode 0644; with --cpuset among
#          the arguments writes the drop-in /etc/systemd/system/ota-reconcile.service.d/cpus.conf ([Service]
#          AllowedCPUs=<that list>), mode 0644, else removes a drop-in left there; writes
#          /etc/sdv-local/ota-reconcile.env, mode 0644, with OTA_PYTHON=P, OTA_LITE=<this directory>/ota_lite.py and
#          OTA_RECONCILE_ARGS=the arguments joined by one space; then `systemctl daemon-reload` and `systemctl enable
#          ota-reconcile.service`. It refuses, before it writes anything:
#            - a P that is not an absolute path; no argument after `--`;
#            - an argument (P and ota_lite.py's path included) with a character outside [A-Za-z0-9_./:=,@+-], since
#              systemd splits $OTA_RECONCILE_ARGS on white space and would read `$` and `%`;
#            - a subcommand name among the arguments (the unit runs reconcile only); --check or --once among them;
#            - arguments without --manifest, --host-role, --arch, --state, --wait-databroker and --valid-until
#              (and --cpuset with --host-role orin);
#            - an option word that is not one of the unit's in full (no abbreviation, no --name=value): the /run
#              options --spool-dir, --status-dir, --runtime-dir, --docker-config, --marker, --lock, --armed-marker
#              and --measurement-marker (absent at boot; the unit never reads the spool or pulls) and --after-start
#              (no hook at boot) are not;
#            - a path the unit reads at boot (--manifest, --state, --vss-gen, --registry-file, --l4t-file, --home, P,
#              and ota_lite.py's own directory) that is relative, or lies under /run, /tmp, /dev/shm or /var/tmp, all
#              emptied at a reboot, with its links resolved or with only its directory's (a link lying there is
#              emptied with it wherever it points); --docker, --openssl, --ip and --sys-net likewise when given as an
#              absolute path (by name, a command is found on the PATH);
#            - a --wait-databroker that is not whole seconds from 0 to 900 (the unit's RuntimeMaxSec=1200 leaves
#              room for two health checks after it; design values);
#            - a --valid-until not of the form YYYY-MM-DDTHH:MM:SSZ, in the past, or more than 24 h ahead (design);
#            - and arguments that `P ota_lite.py reconcile --check` refuses (ota-lite's own reading, as root: the
#              state directory, the manifest, the CPU list required on the orin, the registry file an `ota` or ecr
#              manifest needs; no Docker call), since the unit would refuse them at every boot.
#          It does not start the unit: it runs at the next boot.
# remove   `systemctl stop ota-reconcile.service` first, then `systemctl is-active`: still running (a unit left from a
#          boot waits for a databroker), it refuses, exit 1, and removes nothing. Else `systemctl disable`, removes the
#          unit, the env file and the drop-in with its directory, `systemctl daemon-reload`.
#
# Runs as root. SDV_RECONCILE_ROOT names a stand-in root (every path above, and the four directories emptied at a
# reboot, are put under it) and SDV_SYSTEMCTL a stand-in systemctl: the tests' only way to run it, which never touches
# /etc. Exit 0 when done, 1 when a step failed, 2 when refused.
#
# Running it on a board is a board deployment, by its own approval: installed for a board day, removed at its end.
# Does not demonstrate: that the unit starts at boot or that reconcile succeeds there (it waits for a databroker
# started by hand), or that the board's clock is right (--valid-until is held to it).
set -u

UNIT=ota-reconcile.service
HERE=$(cd "$(dirname "$0")" && pwd -P)
ROOT=${SDV_RECONCILE_ROOT:-}
SYSTEMCTL=${SDV_SYSTEMCTL:-systemctl}
UNIT_DIR=$ROOT/etc/systemd/system
DROP_DIR=$UNIT_DIR/$UNIT.d
DROP_IN=$DROP_DIR/cpus.conf
ENV_DIR=$ROOT/etc/sdv-local
ENV_FILE=$ENV_DIR/ota-reconcile.env
WORD='^[A-Za-z0-9_./:=,@+-]+$'
UNIT_OPTIONS=" --manifest --host-role --arch --state --registry-file --cpuset --home --docker --kuksa --l4t-file --vss-gen"
UNIT_OPTIONS="$UNIT_OPTIONS --openssl --ip --sys-net --wait-databroker --valid-until "
BOOT_PATHS=" --manifest --state --vss-gen --registry-file --l4t-file --home "
CMD_PATHS=" --docker --openssl --ip --sys-net "
VOLATILE="run tmp dev/shm var/tmp"
WAIT_MAX=900
VALID_MAX_S=86400

die() { echo "install-reconcile.sh: refused: $*" >&2; exit 2; }
fail() { echo "install-reconcile.sh: $*" >&2; exit 1; }

# boot_safe WHAT PATH: refused unless PATH is absolute and lies under none of the directories a reboot empties, in
# either of two forms: with every link resolved (where the file is), and with only its directory's links resolved
# (where the name is: a link there, as a venv's python is, is emptied with the directory wherever it points)
boot_safe() {
	case "$2" in
	/*) ;;
	*) die "$1 is not an absolute path: the unit reads it at boot" ;;
	esac
	real=$(realpath -m -- "$2") || die "$1 cannot be resolved"
	lex=$(realpath -m -- "$(dirname -- "$2")") || die "$1's directory cannot be resolved"
	lex=${lex%/}/$(basename -- "$2")
	for v in $VOLATILE; do
		base=$(realpath -m -- "$ROOT/$v")
		for p in "$real" "$lex"; do
			case "$p/" in
			"$base"/*) die "$1 lies under /$v, which a reboot empties: the unit reads it at boot" ;;
			esac
		done
	done
}

[ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || die "run it as root (sudo), or with SDV_RECONCILE_ROOT naming a stand-in root"

cmd=${1:-}
[ $# -eq 0 ] || shift

case "$cmd" in
install)
	python=""
	while [ $# -gt 0 ]; do
		case "$1" in
		--python)
			[ $# -ge 2 ] || die "--python needs a value"
			python=$2
			shift 2 ;;
		--)
			shift
			break ;;
		*)
			die "unknown option $1 (reconcile's arguments follow --)" ;;
		esac
	done
	[ -n "$python" ] || die "--python is required: the Python ota-lite runs under"
	case "$python" in
	/*) ;;
	*) die "--python is not an absolute path" ;;
	esac
	[ $# -gt 0 ] || die "no reconcile arguments after --"
	for w in "$python" "$HERE/ota_lite.py" "$@"; do
		[[ "$w" =~ $WORD ]] || die "an argument holds a character outside [A-Za-z0-9_./:=,@+-]: systemd would split or expand it"
	done
	for w in "$@"; do
		case "$w" in
		run | reconcile | unit | teardown | reprocess | check)
			die "a subcommand among the arguments: the unit runs reconcile only" ;;
		esac
	done
	needs="--manifest --host-role --arch --state --wait-databroker --valid-until"
	prev=""
	for w in "$@"; do
		{ [ "$prev" = --host-role ] && [ "$w" = orin ]; } && needs="$needs --cpuset"
		prev=$w
	done
	for need in $needs; do
		found=0
		for w in "$@"; do
			[ "$w" != "$need" ] || found=1
		done
		[ "$found" = 1 ] || die "$need is required"
	done
	for w in "$@"; do
		[ "$w" != --check ] || die "--check among the arguments: the unit runs reconcile itself"
		[ "$w" != --once ] || die "--once: reconcile runs once by itself"
	done
	for w in "$@"; do
		case "$w" in
		-*) ;;
		*) continue ;;
		esac
		case "$UNIT_OPTIONS" in
		*" $w "*) continue ;;
		esac
		case "$w" in
		--spool-dir | --status-dir | --runtime-dir | --docker-config | --marker | --lock | --armed-marker | --measurement-marker)
			die "$w among the arguments: a /run path is absent at boot, and the unit never reads the spool or pulls" ;;
		--after-start)
			die "--after-start among the arguments: a hold or placement hook has no business at boot" ;;
		*)
			die "$w is not one of the unit's options in full (no abbreviation, no --name=value)" ;;
		esac
	done
	boot_safe --python "$python"
	boot_safe "ota_lite.py's directory" "$HERE"
	cpuset=""
	wait=""
	until=""
	prev=""
	for w in "$@"; do
		case "$BOOT_PATHS" in
		*" $prev "*) boot_safe "$prev" "$w" ;;
		esac
		case "$CMD_PATHS" in
		*" $prev "*)
			case "$w" in
			/*) boot_safe "$prev" "$w" ;;
			esac ;;
		esac
		case "$prev" in
		--cpuset) cpuset=$w ;;
		--wait-databroker) wait=$w ;;
		--valid-until) until=$w ;;
		esac
		prev=$w
	done
	if [ -n "$wait" ]; then
		[[ "$wait" =~ ^(0|[1-9][0-9]{0,3})$ ]] || die "--wait-databroker is not whole seconds from 0 to $WAIT_MAX"
		[ "$wait" -le "$WAIT_MAX" ] || die "--wait-databroker is over $WAIT_MAX s: the unit's RuntimeMaxSec leaves room for that"
	fi
	if [ -n "$until" ]; then
		[[ "$until" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] \
			|| die "--valid-until is not of the form YYYY-MM-DDTHH:MM:SSZ (UTC)"
		until_s=$(date -u -d "$until" +%s 2>/dev/null) || die "--valid-until is not a time"
		now_s=$(date -u +%s)
		[ "$until_s" -gt "$now_s" ] || die "--valid-until is in the past"
		[ "$until_s" -le $((now_s + VALID_MAX_S)) ] || die "--valid-until is more than 24 h ahead: the unit lives one day"
	fi
	out=$("$python" -B "$HERE/ota_lite.py" reconcile --check "$@" 2>&1)
	rc=$?
	[ "$rc" = 0 ] || die "ota_lite.py reconcile refuses these arguments (exit $rc), so the unit would at every boot: ${out##*$'\n'}"
	mkdir -p "$UNIT_DIR" "$ENV_DIR" || fail "the unit's directories cannot be made"
	install -m 0644 "$HERE/$UNIT" "$UNIT_DIR/$UNIT" || fail "the unit cannot be installed"
	if [ -n "$cpuset" ]; then
		mkdir -p "$DROP_DIR" || fail "the drop-in's directory cannot be made"
		printf '[Service]\nAllowedCPUs=%s\n' "$cpuset" > "$DROP_DIR/.cpus.conf.tmp" || fail "the drop-in cannot be written"
		chmod 0644 "$DROP_DIR/.cpus.conf.tmp" && mv -f "$DROP_DIR/.cpus.conf.tmp" "$DROP_IN" \
			|| fail "the drop-in cannot be put in place"
	else
		rm -f "$DROP_IN" || fail "a drop-in left there cannot be removed"
		[ ! -d "$DROP_DIR" ] || rmdir "$DROP_DIR" || fail "the drop-in's directory cannot be removed"
	fi
	tmp=$ENV_DIR/.ota-reconcile.env.tmp
	{
		printf 'OTA_PYTHON=%s\n' "$python"
		printf 'OTA_LITE=%s\n' "$HERE/ota_lite.py"
		printf 'OTA_RECONCILE_ARGS=%s\n' "$*"
	} > "$tmp" || fail "the environment file cannot be written"
	chmod 0644 "$tmp" && mv -f "$tmp" "$ENV_FILE" || fail "the environment file cannot be put in place"
	"$SYSTEMCTL" daemon-reload || fail "systemctl daemon-reload failed"
	"$SYSTEMCTL" enable "$UNIT" || fail "systemctl enable $UNIT failed"
	echo "install-reconcile.sh: $UNIT installed and enabled; it runs at the next boot"
	;;
remove)
	[ $# -eq 0 ] || die "remove takes no argument"
	"$SYSTEMCTL" stop "$UNIT"
	state=$("$SYSTEMCTL" is-active "$UNIT")
	case "$state" in
	active | activating | deactivating | reloading | refreshing)
		fail "$UNIT is still $state after systemctl stop: nothing is removed" ;;
	esac
	"$SYSTEMCTL" disable "$UNIT" || fail "systemctl disable $UNIT failed"
	rm -f "$UNIT_DIR/$UNIT" "$ENV_FILE" "$DROP_IN" || fail "the unit's files cannot be removed"
	[ ! -d "$DROP_DIR" ] || rmdir "$DROP_DIR" || fail "the drop-in's directory cannot be removed"
	"$SYSTEMCTL" daemon-reload || fail "systemctl daemon-reload failed"
	echo "install-reconcile.sh: $UNIT stopped, disabled and removed"
	;;
*)
	die "usage: install-reconcile.sh install --python P -- RECONCILE_ARGS... | remove"
	;;
esac
