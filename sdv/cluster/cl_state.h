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
 * while present[CL_SLOT_HAZARD] is 1 and the mode is CL_MODE_LIVE, and is not known otherwise (the hazard's own
 * rule); cl_state_from_feed writes 0 for an absent slot:
 *   speed_kmh10  tenths of km/h, |v| x 36 rounded up (UN R39, 5.4), never negative;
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
 * THE EXTENSION FAMILY, after those fields: the slots only the feed v2 carries, indexed by CL_XSLOT_* (extension slot i
 * is the feed v2's flag bit 6 + i), with xpresent and xfresh as present and fresh. A v1 datagram leaves all of them
 * absent, and the link's record (cl_link.h) does not carry them. Every one of them, the slowly written ones too, is
 * drawn only while xfresh[slot] is 1, and its value is 0 while it is not:
 *   ay_cms2      cm/s^2, positive left (ISO 8855);
 *   odo_km       the odometer in whole km, trip_hm the trip in hundreds of metres, range_km the range in whole km,
 *                each truncated, so none shows more than was received;
 *   temp_c       the outside temperature in whole degrees C;
 *   engage       CL_ENGAGE_*;
 *   takeover     the takeover request's level, 0 (none) to CL_TAKEOVER_LEVEL_MAX;
 *   takeover_s   the takeover time left in whole seconds, truncated, so it never shows more time than is left. It
 *                belongs to the level it came with: draw it only while xfresh and xpresent of CL_XSLOT_TAKEOVER_LEFT
 *                are both 1, since after a level sent without one the earlier level's time is still fresh.
 * An engaged state with the takeover level absent stays so: the producer fills the level (feed.py), the cluster never
 * guesses it.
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

/* The extension family: the feed v2's further slots. */
#define CL_XSLOT_AY 0
#define CL_XSLOT_ODO 1
#define CL_XSLOT_TRIP 2
#define CL_XSLOT_RANGE 3
#define CL_XSLOT_TEMP 4
#define CL_XSLOT_ENGAGE 5
#define CL_XSLOT_TAKEOVER 6
#define CL_XSLOT_TAKEOVER_LEFT 7
#define CL_XSLOT_COUNT 8

#define CL_MODE_NO_DATA 0
#define CL_MODE_LIVE 1

/* The display ranges (design values, set in the feed design): each value is clamped into its range. */
#define CL_SPEED_KMH10_MAX 3000
#define CL_CTL_KMH10_MAX 3000
#define CL_AX_CMS2_ABS_MAX 2000
#define CL_STEER_D10_ABS_MAX 900
#define CL_AY_CMS2_ABS_MAX 2000
#define CL_ODO_KM_MAX 999999
#define CL_TRIP_HM_MAX 99999
#define CL_RANGE_KM_MAX 9999
#define CL_TEMP_C_ABS_MAX 99
#define CL_TAKEOVER_S_MAX 60

/* The engagement state, and the takeover level's end: a datagram with a value above them is dropped, not clamped. */
#define CL_ENGAGE_MANUAL 0
#define CL_ENGAGE_ENGAGED 1
#define CL_ENGAGE_ENDING 2
#define CL_TAKEOVER_LEVEL_MAX 2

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
	uint8_t xpresent[CL_XSLOT_COUNT];
	uint8_t xfresh[CL_XSLOT_COUNT];
	int32_t ay_cms2;
	int32_t odo_km;
	int32_t trip_hm;
	int32_t range_km;
	int32_t temp_c;
	uint8_t engage;
	uint8_t takeover;
	int32_t takeover_s;
} cl_state;

#endif /* CL_STATE_H */
