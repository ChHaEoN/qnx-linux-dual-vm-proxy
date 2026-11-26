/*
 * cl_state.h -- the cluster's display state (sdv/cluster; the project's local design notes, not in this tree).
 *
 * The one state every part of the cluster shares: cl_state_from_feed (cl_feed.c) writes it from an accepted
 * datagram, the feed step writes it from the stream (cl_feed_step and cl_tick), and the renderer draws it
 * (cl_render). The specification fixes its fields; their names and types are an interface, and a change to
 * them is a specification amendment.
 *
 * Per slot, indexed by CL_SLOT_* (slot i is the feed's flag bit i):
 *   present  the slot was present in the last accepted datagram (after the receiver's age backstop);
 *   fresh    the slot was refreshed within the feed step's STALE_MS (cl_state_from_feed: as present).
 * The values, in integer display units, each held within its display range below. A periodic value is drawn only
 * while its slot is fresh, so the cluster never draws a zero it did not receive; the hazard telltale follows hazard
 * while present[CL_SLOT_HAZARD] is 1 and the mode is CL_MODE_LIVE, and is grey otherwise (the hazard's own
 * rule); cl_state_from_feed writes 0 for an absent slot:
 *   speed_kmh10  tenths of km/h, |v| x 36, never negative;
 *   ctl_kmh10    tenths of km/h, |ctl_v| x 36 (Autoware's set speed), never negative;
 *   ax_cms2      cm/s^2, positive forward;
 *   steer_d10    tenths of a degree, positive left (ISO 8855);
 *   gear         CurrentGear: 0 neutral, +n forward gear n, -n reverse gear n (no park value);
 *   hazard       0 or 1, IsSignaling.
 * needle_kmh10 is the needle's eased position (settled at speed_kmh10 by cl_state_from_feed). The needle is drawn
 * only while fresh[CL_SLOT_V] is 1 and the mode is CL_MODE_LIVE, and is hidden otherwise: needle_kmh10 is then no
 * speed received (a datagram over the backstop leaves the mode live with the speed absent and needle_kmh10 at 0).
 * mode is CL_MODE_LIVE or CL_MODE_NO_DATA. A zeroed cl_state is NO DATA with nothing present.
 *
 * Plain C99; integers only.
 */
#ifndef CL_STATE_H
#define CL_STATE_H

#include <stdint.h>

#define CL_SLOT_V 0
#define CL_SLOT_AX 1
#define CL_SLOT_STEER 2
#define CL_SLOT_GEAR 3
#define CL_SLOT_HAZARD 4
#define CL_SLOT_CTL_V 5
#define CL_SLOT_COUNT 6

#define CL_MODE_NO_DATA 0
#define CL_MODE_LIVE 1

/* The display ranges (design values, set in the feed design): each value is clamped into its range. */
#define CL_SPEED_KMH10_MAX 3000
#define CL_CTL_KMH10_MAX 3000
#define CL_AX_CMS2_ABS_MAX 2000
#define CL_STEER_D10_ABS_MAX 900

typedef struct cl_state {
	uint8_t present[CL_SLOT_COUNT];
	uint8_t fresh[CL_SLOT_COUNT];
	int32_t speed_kmh10;
	int32_t ctl_kmh10;
	int32_t ax_cms2;
	int32_t steer_d10;
	int8_t gear;
	uint8_t hazard;
	int32_t needle_kmh10;
	uint8_t mode;
} cl_state;

#endif /* CL_STATE_H */
