/*
 * cl_net.h -- the state of the network link the cluster's feeds come over (sdv/cluster), for the card CL-E04.
 *
 * WHICH INTERFACE. The one --feed-link names, and it has to be the one the cable is in. The feeds' address does not
 * lead there: on the Pi 4's host it is the bridge's, and a bridge is up while any member of it is, the guest's device
 * among them. Without the option nothing is read, the state is "not exposed", and a lost link is a silent feed.
 *
 * WHAT IS READ. getifaddrs(), every CL_NET_PERIOD_MS. On QNX the link state of the interface's AF_LINK entry (struct
 * if_data); elsewhere IFF_RUNNING. An interface taken down (no IFF_UP) is a link that is down.
 *
 * WHAT IS NOT KNOWN IS NOT DOWN. "Not exposed" stands for a call that fails, a driver that gives no link state, and a
 * name that has not been there since the start (a wrong name must not blame a cable). A name that was there and is gone
 * is down.
 *
 * WHAT UP DOES NOT SAY. It is this end's link: with a switch between the boards, a cable pulled at the other board
 * leaves it up, and that is a silent feed here. The call goes to the network stack, as each receive does, and one that
 * hangs it hangs the cluster; the heartbeat is what ends that.
 */
#ifndef CL_NET_H
#define CL_NET_H

#include <stdint.h>

#define CL_NET_PERIOD_MS 200	/* design value: below CL_STALE_MS, so that the card names the link from the start */
#define CL_NET_NAME_MAX 16	/* an interface's name with its end */

typedef struct cl_net {		/* all zero: no interface, not exposed */
	const char *name;	/* the interface, or NULL */
	int state;		/* CL_MODE_LINK_* */
	int read;		/* read_ms is a time */
	int was_there;		/* the interface has been found */
	uint64_t read_ms;
} cl_net;

/* The interface's state now: CL_MODE_LINK_UP, _DOWN or _NOT_EXPOSED; -1 when there is no interface of that name. */
int cl_net_read(const char *name);

/* One step at now_ms: reads when the period is over. The state, CL_MODE_LINK_*. */
int cl_net_step(cl_net *n, uint64_t now_ms);

#endif /* CL_NET_H */
