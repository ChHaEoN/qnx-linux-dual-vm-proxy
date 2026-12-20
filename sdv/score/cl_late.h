/*
 * cl_late.h -- the two rules that keep an old datagram from being shown as live (sdv/score; the project's local design
 * notes, not in this tree). Plain C, also C++: no clock is read here and nothing of S-CORE is included, so both rules
 * are tested without it. Every time is CLOCK_MONOTONIC in ns, of one host.
 */
#ifndef CL_LATE_H
#define CL_LATE_H

#include <stdint.h>

/* Design values. */
#define CL_LATE_NS 100000000ull		/* a sample stamped more than this before now is late */
#define CL_GAP_NS 100000000ull		/* a loop whose last turn is more than this ago was paused */

/* THE LATE RULE: 1 when a sample stamped stamp_ns is late at now_ns. A stamp after now_ns is age 0, so never late. */
static inline int cl_late(uint64_t stamp_ns, uint64_t now_ns)
{
	return now_ns > stamp_ns && now_ns - stamp_ns > CL_LATE_NS;
}

/*
 * THE GAP RULE: 1 when a loop that turned last at last_ns and turns again at now_ns was paused. What waits in its socket
 * then has no known age: it is emptied, and none of it is published.
 */
static inline int cl_gap(uint64_t last_ns, uint64_t now_ns)
{
	return now_ns > last_ns && now_ns - last_ns > CL_GAP_NS;
}

#endif /* CL_LATE_H */
