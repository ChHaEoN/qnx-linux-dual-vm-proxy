/*
 * cl_net.c -- the state of the network link (cl_net.h).
 */
#ifndef __QNXNTO__
#define _DEFAULT_SOURCE		/* getifaddrs and IFF_* under -std=c99 */
#endif

#include "cl_net.h"

#include <sys/types.h>
#include <sys/socket.h>
#include <net/if.h>
#include <ifaddrs.h>
#include <string.h>

#include "cl_mode.h"

/* What one entry of the interface says of its link: CL_MODE_LINK_*. */
static int state_of(const struct ifaddrs *a)
{
	if (!(a->ifa_flags & IFF_UP))
		return CL_MODE_LINK_DOWN;
#ifdef __QNXNTO__
	if (a->ifa_addr && a->ifa_addr->sa_family == AF_LINK && a->ifa_data) {
		const struct if_data *d = a->ifa_data;

		if (d->ifi_link_state == LINK_STATE_UP)
			return CL_MODE_LINK_UP;
		if (d->ifi_link_state == LINK_STATE_DOWN)
			return CL_MODE_LINK_DOWN;
	}
	return CL_MODE_LINK_NOT_EXPOSED;
#else
	return a->ifa_flags & IFF_RUNNING ? CL_MODE_LINK_UP : CL_MODE_LINK_DOWN;
#endif
}

int cl_net_read(const char *name)
{
	struct ifaddrs *all = NULL, *a;
	int state = -1;

	if (getifaddrs(&all) != 0)
		return CL_MODE_LINK_NOT_EXPOSED;
	/* an interface has an entry for its link and one for each address: the first that knows the state is taken */
	for (a = all; a && state <= CL_MODE_LINK_NOT_EXPOSED; a = a->ifa_next)
		if (a->ifa_name && strcmp(a->ifa_name, name) == 0)
			state = state_of(a);
	freeifaddrs(all);
	return state;
}

int cl_net_step(cl_net *n, uint64_t now_ms)
{
	int state;

	if (!n->name || (n->read && now_ms >= n->read_ms && now_ms - n->read_ms < CL_NET_PERIOD_MS))
		return n->state;
	n->read = 1;
	n->read_ms = now_ms;
	state = cl_net_read(n->name);
	if (state < 0)
		state = n->was_there ? CL_MODE_LINK_DOWN : CL_MODE_LINK_NOT_EXPOSED;
	else
		n->was_there = 1;
	n->state = state;
	return state;
}
