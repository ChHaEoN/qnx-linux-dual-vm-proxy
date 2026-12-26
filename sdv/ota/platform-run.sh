#!/bin/sh
# platform-run.sh -- what sdv-platform-switch asks of a set: its programs stopped, started or checked (sdv/ota/PLATFORM.md).
#
#     platform-run.sh start|stop|check SET ARGS
#
# SET is the version's own directory: only its own files are run. ARGS is a directory of the owner's with two files, one word a line:
# `vehicle`, what `vehicle.py up` is given, and `updater`, what `ota_lite.py unit start` is given. A word that begins with {set}/
# names a file of SET. Without both files it starts nothing.
#
# start: the vehicle's programs, then the updater. A part that shows nothing yet is no failure here: the check decides.
# stop:  the updater first, so that no application is switched while the broker goes, then the vehicle's programs.
# check: no part of the vehicle has failed, and the updater's unit is active.
[ $# -eq 3 ] || { echo "platform-run.sh start|stop|check SET ARGS" >&2; exit 2; }
WHAT=$1 SET=$2 ARGS=$3
VEHICLE=$SET/sdv/vehicle/vehicle.py UPDATER=$SET/sdv/ota/ota_lite.py

run() {	# FILE PROGRAM WORDS...: the program with the words, then the file's lines, each one word
	f=$1
	shift
	while IFS= read -r a || [ -n "$a" ]; do
		case $a in "{set}/"*) a=$SET/${a#"{set}/"} ;; esac
		set -- "$@" "$a"
	done < "$f"
	python3 -B "$@" < /dev/null
}

case $WHAT in
start)
	[ -r "$ARGS/vehicle" ] && [ -r "$ARGS/updater" ] || { echo "platform-run: no words for the vehicle or the updater in ARGS" >&2; exit 2; }
	run "$ARGS/vehicle" "$VEHICLE" up
	rc=$?
	[ $rc -eq 0 ] || [ $rc -eq 3 ] || exit 1
	run "$ARGS/updater" "$UPDATER" unit start || exit 1
	;;
stop)
	python3 -B "$UPDATER" unit stop < /dev/null || exit 1
	python3 -B "$VEHICLE" down < /dev/null || exit 1
	;;
check)
	python3 -B "$VEHICLE" status < /dev/null || exit 1
	python3 -B "$UPDATER" unit status < /dev/null || exit 1
	;;
*)
	echo "platform-run.sh start|stop|check SET ARGS" >&2
	exit 2
	;;
esac
