#!/bin/sh
# sdv-set.sh: which cluster set runs on the Pi 4's QNX host, and that one always does (sdv/cluster/README.md). In the image
# as /proc/boot/sdv-set.sh; the start script runs `sdv-set.sh boot &`, the console or ssh the other commands.
#
#   boot            run the set marked for one try, else the one marked good, else the image's own
#   check ID        is the set /sdv/cluster/ID whole? A set with gw.args also needs /tmp_discovery on its RAM disk
#   try ID          mark it for one try: it is used at the next boot, once
#   good            mark the set that runs now as good
#   drop            remove both marks: the next boot uses the image's own set
#   status          what runs, what is marked, and whether the display program was given up
#   stop            stop the cluster and the loader, in its pause too; nothing is started before the next boot
#   pull USER DIR ID  fetch DIR/ID from the peer (the Orin) into /sdv/cluster/ID and check it
#
# A set is a folder named by the first 16 digits of the SHA-256 of its file SUMS; SUMS names every other file in it.
# A mark is a file (/sdv/cluster/try, /sdv/cluster/ok) that holds such a name. The loader writes nothing on the card
# but the removal of `try`. POSIX shell only.
#
# A set whose cl-super gives up (its budget of starts is spent) makes way for the next one. The image's own is the last, so
# it is never given up: it is started again AGAIN_S later, for as long as it takes. It takes the feed from the Orin alone,
# after a round in which it gave up too. Only where the file of the addresses is not there or fails the host's rule does it hear
# no host at all and show NO DATA: that is better than a dark panel, and better than values from an unknown sender. A round that
# gave up may have been unable to bind its sockets to this host's address or to loopback, so the rounds after it name the
# sender alone. For the same reason a set whose options name no sender is refused. A cl-super that is asked to stop ends with
# 0, and then nothing is started any more. One loader runs at a time; two `boot` at the same moment are not kept apart, since
# the mark is read and then written.

CARD=/sdv/cluster
IMG=/proc/boot
RUN=/tmp/sdv-set.run
LOG=/tmp/qh-cluster.txt
NET=/tmp/sdv-net
IMG_ARGS="--renderer v2 --heartbeat --size 1920x1080"
NOBODY=127.0.0.1	# the sender that is named when the Orin's address is not known: nothing on this host sends a feed
AGAIN_S=5
MINE=/tmp/sdv-set.pid
STOP=/tmp/sdv-set.stop
DOWN=/tmp/sdv-set.down	# cl-super's sign: there while the display program is given up, until one lasts again

say() { echo "sdv-set: $*"; }

sha() {
	x=$(openssl dgst -sha256 -r "$1" 2>/dev/null) || return 1
	echo "${x%% *}"
}

# Wait until the card holds everything written so far: fsync() waits for the writing, `sync` alone need not.
settle() { echo x | dd of=$CARD/.sync conv=fsync 2>/dev/null; }

# The name a mark holds, in $id; empty when there is no mark or what it holds is no set's name.
mark() {
	id=
	[ -f "$CARD/$1" ] && read -r id < "$CARD/$1"
	case $id in *[!0-9a-f]*) id= ;; esac
	[ ${#id} -eq 16 ] || id=
}

# One line of options from file $1, in $args: plain characters only, so it cannot end cl-super's group or name a pattern.
options() {
	args=
	read -r args < "$1"
	case $args in *[!A-Za-z0-9\ ./_=:,-]*) return 1 ;; esac
}

# The options $1 with the word PEER_ADDR as the Orin's address and HOST_ADDR as this host's, in $args, from the file
# sdv-host.sh net wrote: a set names the word and never holds an address. 1 when a word has no address.
ends() {
	args=
	case " $1 " in
	*" PEER_ADDR "*|*" HOST_ADDR "*)
		[ -f $NET ] || return 1
		. $NET
		[ -n "$PEER_ADDR" ] && [ -n "$HOST_ADDR" ] || return 1
		;;
	esac
	for w in $1; do
		case $w in PEER_ADDR) w=$PEER_ADDR ;; HOST_ADDR) w=$HOST_ADDR ;; esac
		args="$args${args:+ }$w"
	done
}

# Is S-CORE's folder on its own RAM disk, scdisk? Without one its programs do not meet. On this host a script
# asks about the one path it needs; `mount` with no argument and `df` with no path are not run.
found() { case "$(df -k /tmp_discovery 2>/dev/null)" in *scdisk*) ;; *) return 1 ;; esac; }

# Do the options $1 name the one sender, by one of the options $2...?
named() {
	line=" $1 "
	shift
	for o in "$@"; do
		case $line in *" $o "[!-]*) return 0 ;; esac
	done
	return 1
}

# Is the set $1 whole, and has the host what it needs? Else $why says what is wrong.
whole() {
	d=$CARD/$1
	why="not a set's name"
	case $1 in ""|*[!0-9a-f]*) return 1 ;; esac
	[ ${#1} -eq 16 ] || return 1
	why="no SUMS"
	[ -f "$d/SUMS" ] || return 1
	why="SUMS is not the one the name says"
	s=$(sha "$d/SUMS") || return 1
	case $s in "$1"*) ;; *) return 1 ;; esac
	n=1
	while read -r want name rest; do
		why="a name in SUMS that is not allowed"
		case $name in ""|*/*|.*|SUMS|libc.so*|ldqnx*) return 1 ;; esac
		why="$name missing"
		[ -z "$rest" ] && [ -f "$d/$name" ] || return 1
		why="$name differs"
		[ "$(sha "$d/$name")" = "$want" ] || return 1
		n=$((n + 1))
	done < "$d/SUMS"
	why="a file SUMS does not name"
	set -- "$d"/*
	[ $# -eq "$n" ] || return 1
	why="no program or options"
	[ -x "$d/qnx-cluster" ] && [ -f "$d/args" ] && options "$d/args" || return 1
	[ ! -f "$d/gw.args" ] || { [ -x "$d/cl-gw" ] && options "$d/gw.args"; } || return 1
	why="its options name no sender for the feed"
	options "$d/args" && named "$args" --feed-ends --feed-peer || return 1
	[ ! -f "$d/gw.args" ] || { options "$d/gw.args" && named "$args" --ends --peer; } || return 1
	why="its options need the peer's address, and /tmp/sdv-net has none"
	options "$d/args" && ends "$args" || return 1
	why="the gateway needs /tmp_discovery on its RAM disk, and it is not"
	[ ! -f "$d/gw.args" ] || found || return 1
	why=
}

# Run the programs in folder $1 with the options $2, from that folder, until cl-super ends; its exit code.
# The gateway has a cl-super of its own, so that the cluster's ends when the cluster is down.
run() {
	(
		cd "$1" || exit 1
		set -f
		LD_LIBRARY_PATH=$1:$LD_LIBRARY_PATH
		export LD_LIBRARY_PATH
		gw=
		if [ "$1" != "$IMG" ] && [ -f gw.args ]; then
			options gw.args
			$IMG/cl-super --child gw -- "$1/cl-gw" $args ';' > /tmp/qh-gw.txt 2>&1 &
			gw=$!
		fi
		beat=
		case " $2 " in *" --heartbeat "*) beat="--heartbeat 1000" ;; esac
		$IMG/cl-super --sign $DOWN --child cluster $beat -- "$1/qnx-cluster" $2 ';' >> $LOG 2>&1
		rc=$?
		if [ -n "$gw" ]; then
			kill "$gw" 2>/dev/null
			wait "$gw"
		fi
		exit $rc
	)
}

# Does a loader run? Its process number is in $MINE.
alive() {
	pid=
	[ -f $MINE ] && read -r pid < $MINE
	case $pid in ""|*[!0-9]*) return 1 ;; esac
	kill -0 "$pid" 2>/dev/null
}

# End the programs $* that a cl-super left behind, the ones that hang too: the next round is to find none.
clear_away() {
	slay -f -Q "$@" > /dev/null 2>&1
	sleep 1
	slay -f -Q -s 9 "$@" > /dev/null 2>&1
}

# Was a stop asked for while no cl-super ran?
stopped() { [ -e $STOP ] && say "stopped on request"; }

boot() {
	! alive || { say "a loader runs already"; exit 1; }
	echo $$ > $MINE
	rm -f $STOP
	last=
	for m in try ok; do
		mark $m
		if [ $m = try ] && [ -e $CARD/try ]; then
			# gone, and gone on the card, before anything of the set is used
			rm -f $CARD/try && settle && [ ! -e $CARD/try ] || { say "try not confirmed as removed: not used"; continue; }
		fi
		[ -n "$id" ] && [ "$id" != "$last" ] || continue
		last=$id
		whole "$id" || { say "$m $id refused: $why"; continue; }
		options "$CARD/$id/args" && ends "$args"
		echo "$id" > $RUN
		say "$m $id starts"
		run "$CARD/$id" "$args"
		rc=$?
		[ $rc -ne 0 ] || { say "$id stopped on request"; return 0; }
		say "$id is down (cl-super $rc)"
		clear_away qnx-cluster cl-gw
		! stopped || return 0
	done
	echo image > $RUN
	bound=1 told=
	while ! stopped; do
		# asked at each round: the file may come late
		if sh $IMG/sdv-host.sh ends; then
			. $NET
			from="--feed-ends $NET"
			[ -n "$bound" ] || from="--feed-peer $PEER_ADDR"
		else
			from="--feed-peer $NOBODY"
			[ -z "$bound" ] || from="--feed-bind $NOBODY $from"
			line="$NET gives no two good addresses: the image's cluster hears no host and shows NO DATA"
			[ -n "$told" ] || say "$line"
			told=1
			say "$line" >> $LOG
		fi
		say "image starts"
		run $IMG "$IMG_ARGS $from"
		rc=$?
		[ $rc -ne 0 ] || { say "image stopped on request"; return 0; }
		say "image is down (cl-super $rc): again in $AGAIN_S s"
		clear_away qnx-cluster				# a cl-super that was killed leaves it running
		cp $LOG $LOG.1 2>/dev/null			# the log is in memory: the last round's and this one's
		: > $LOG
		if [ $rc -eq 1 ] && [ -n "$bound" ]; then	# it gave up: an address it cannot bind to may be why
			bound=
			line="until the next boot the image's cluster names its sender and binds to no address"
			say "$line"
			say "$line" >> $LOG
		fi
		sleep $AGAIN_S
	done
}

# Write mark $1 for set $2: whole under another name first, so a full card or a power cut leaves the old mark.
put() {
	echo "$2" > $CARD/.new 2>/dev/null
	new=
	[ -f $CARD/.new ] && read -r new < $CARD/.new
	if [ "$new" != "$2" ] || ! mv -f $CARD/.new $CARD/"$1"; then
		rm -f $CARD/.new
		say "$1 NOT written"
		return 1
	fi
	settle || { say "$1 may be lost: the card did not confirm it"; return 1; }
	say "$1 $2 written"
}

case $1 in
boot)
	boot
	;;
check)
	whole "$2" && say "$2 whole" || { say "$2 refused: $why"; exit 1; }
	;;
try)
	whole "$2" || { say "$2 refused: $why"; exit 1; }
	put try "$2"
	;;
good)
	id=
	[ -f $RUN ] && read -r id < $RUN
	whole "$id" || { say "nothing to mark: ${id:-nothing} runs"; exit 1; }
	put ok "$id"
	;;
drop)
	rm -f $CARD/try $CARD/ok && settle && [ ! -e $CARD/try ] && [ ! -e $CARD/ok ] && say "marks removed"
	;;
status)
	id=
	[ -f $RUN ] && read -r id < $RUN
	say "runs ${id:-nothing}"
	for m in try ok; do mark $m; say "$m ${id:-none}"; done
	if [ -f $DOWN ]; then
		while read -r line; do say "display given up: $line"; done < $DOWN
	else
		say "display not given up"
	fi
	;;
stop)
	: > $STOP
	n=0
	while alive && [ $n -lt 15 ]; do
		slay -f -Q cl-super > /dev/null 2>&1
		sleep 1
		n=$((n + 1))
	done
	! alive || { say "the loader still runs"; exit 1; }
	say "no loader runs"
	;;
pull)
	[ $# -eq 4 ] && [ -f /tmp/sdv-net ] || { say "pull USER DIR ID, after sdv-host.sh net"; exit 2; }
	. /tmp/sdv-net
	whole "$4" && { say "$4 is here and whole"; exit 0; }
	[ "$why" != "not a set's name" ] || { say "$4: $why"; exit 2; }
	mkdir -p $CARD && rm -rf "${CARD:?}/$4" || exit 1
	scp -q -r -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/sdv/etc/known_hosts \
		-i /sdv/etc/id_ed25519 "$2@$PEER_ADDR:$3/$4" $CARD/ || { say "$4 not fetched"; exit 1; }
	whole "$4" && say "$4 whole" || { say "$4 refused: $why"; exit 1; }
	;;
*)
	echo "usage: sdv-set.sh boot | check ID | try ID | good | drop | status | stop | pull USER DIR ID"
	exit 2
	;;
esac
