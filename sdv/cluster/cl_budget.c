/*
 * cl_budget.c -- the renderer v2's looks, its budget script and its verdict-only budget check (sdv/cluster; cl_budget.h
 * says what they do).
 *
 * Integer C99 only; no clock, socket, signal or Screen call: the check's clock, canvas and post come in through
 * cl_budget_io. Every value in the looks is a simulated display value.
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "cl_app.h"
#include "cl_budget.h"
#include "cl_r2.h"
#include "cl_render.h"

/* qnx-cluster's size and period are the renderer's design size and the check's period. */
typedef char cl_budget_matches_cl_app[(CL_APP_FULL_W == CL_R2_W && CL_APP_FULL_H == CL_R2_H &&
				       CL_APP_PERIOD_MS == CL_BUDGET_PERIOD_MS) ? 1 : -1];

#define LOOKS 11
#define L_LIVE_LATER 0
#define L_LIVE_NOW 1
#define L_HAZARD 2
#define L_QM_MISSING 3
#define L_VALUES_MISSING 4
#define L_BACKUP 5
#define L_NO_DATA 6
#define L_AUTOPILOT 7
#define L_TAKEOVER_1 8
#define L_TAKEOVER_2 9
#define L_BOOT 10

static const char *const look_names[LOOKS] = {
	"live-later", "live-now", "hazard", "qm-missing", "values-missing", "backup-source", "no-data", "autopilot",
	"takeover-1", "takeover-2", "boot"
};

#define LOOK_TO1_ANIM_Q 300	/* the takeover-1 look: about 70 % of the way back to manual */
#define VF_DRIVE (CL_VF_SPEED | CL_VF_SET | CL_VF_GEAR | CL_VF_AX | CL_VF_AY | CL_VF_STEER | CL_VF_HAZARD)
#define VF_STATUS (CL_VF_ODO | CL_VF_TRIP | CL_VF_RANGE | CL_VF_TEMP | CL_VF_CLOCK)

/* The script's segments: the look, its first frame, and its anim_q (-1 its own, -2 manual to autopilot over the
 * segment, -3 back, 0 the manual layout). Takeover 1 is the return animation (about 1 s, 25 frames) and then the
 * manual layout with its card; takeover 2 is the manual layout. The two animations are the script's only frames
 * between the layouts: 48 of 1500. */
static const int segments[][3] = {
	{ L_LIVE_LATER, 0, -1 }, { L_LIVE_NOW, 120, -1 }, { L_HAZARD, 240, -1 }, { L_QM_MISSING, 360, -1 },
	{ L_VALUES_MISSING, 480, -1 }, { L_BACKUP, 600, -1 }, { L_NO_DATA, 720, -1 }, { L_AUTOPILOT, 840, -2 },
	{ L_AUTOPILOT, 865, -1 }, { L_TAKEOVER_1, 990, -3 }, { L_TAKEOVER_1, 1015, 0 }, { L_TAKEOVER_2, 1110, -1 },
	{ L_BOOT, 1230, -1 }, { L_LIVE_LATER, 1375, -1 }
};
#define SEGMENTS ((int)(sizeof segments / sizeof segments[0]))
#define FRAMES ((unsigned)(CL_BUDGET_WINDOW_MS / CL_BUDGET_PERIOD_MS))

static void add_obj(cl_view *v, uint8_t kind, int32_t x_cm, int32_t z_cm)
{
	if (v->q.n_obj < CL_V_OBJ_MAX) {
		v->q.obj[v->q.n_obj].kind = kind;
		v->q.obj[v->q.n_obj].x_cm = x_cm;
		v->q.obj[v->q.n_obj].z_cm = z_cm;
		v->q.n_obj++;
	}
}

/* The drive scene the live looks share. */
static void drive_scene(cl_view *v)
{
	static const char street[] = "Elm Street";

	v->source = CL_V_SRC_PRIMARY;
	v->drive = CL_V_DRIVE_MANUAL;
	v->valid = VF_DRIVE | VF_STATUS;
	v->speed_kmh10 = 486;
	v->set_kmh10 = 500;
	v->ax_cms2 = 85;
	v->ay_cms2 = -40;
	v->steer_d10 = 65;
	v->gear = 3;
	v->odo_km = 12408;
	v->trip_hm = 1243;
	v->range_km = 412;
	v->temp_c = 7;
	v->clock_min = 18 * 60 + 42;
	v->card_age_s = -1;
	v->qm = 1;
	add_obj(v, CL_V_OBJ_CAR, 0, 3000);
	add_obj(v, CL_V_OBJ_CAR, 350, 1500);
	add_obj(v, CL_V_OBJ_CYCLIST, -470, 2200);
	add_obj(v, CL_V_OBJ_MOTORBIKE, 350, 4600);
	v->q.path = 1;
	v->q.path_m = 40;
	v->q.light = 1;
	v->q.light_x_cm = 720;
	v->q.light_z_cm = 3600;
	v->q.light_state = CL_V_LIGHT_GREEN;
	v->q.nav = 1;
	v->q.nav_turn = CL_V_TURN_RIGHT;
	v->q.nav_dist_m = 350;
	memcpy(v->q.street, street, sizeof street);
	v->q.route = 1;
	v->q.route_hm = 124;
	v->q.arrive_min = 19 * 60 + 1;
	v->q.buildings = 1;
}

int cl_budget_looks(void)
{
	return LOOKS;
}

const char *cl_budget_look_name(int i)
{
	return i >= 0 && i < LOOKS ? look_names[i] : NULL;
}

int cl_budget_look(int i, cl_view *v, int *anim_q)
{
	if (i < 0 || i >= LOOKS || !v || !anim_q)
		return -1;
	memset(v, 0, sizeof *v);
	drive_scene(v);
	switch (i) {
	case L_LIVE_NOW:
		v->speed_kmh10 = 312;
		v->ax_cms2 = -180;
		v->steer_d10 = -40;
		v->q.n_obj = 0;
		add_obj(v, CL_V_OBJ_CAR, 0, 1200);
		add_obj(v, CL_V_OBJ_CAR, -350, 800);
		add_obj(v, CL_V_OBJ_CYCLIST, 470, 1800);
		v->q.path_m = 12;
		v->q.light_z_cm = 2400;
		v->q.light_state = CL_V_LIGHT_RED;
		v->q.nav_dist_m = 40;
		break;
	case L_HAZARD:
		v->hazard = 1;
		v->speed_kmh10 = 0;
		v->ax_cms2 = 0;
		v->ay_cms2 = 0;
		v->steer_d10 = 0;
		v->gear = 0;
		v->valid &= (uint16_t)~CL_VF_SET;
		v->q.path = 0;
		break;
	case L_QM_MISSING:
		v->qm = 0;
		break;
	case L_VALUES_MISSING:
		v->valid &= (uint16_t)~(CL_VF_SPEED | CL_VF_GEAR);
		v->e03 = CL_VF_SPEED | CL_VF_GEAR;
		v->chip = CL_V_CHIP_E03;
		break;
	case L_BACKUP:
		v->source = CL_V_SRC_BACKUP;
		v->chip = CL_V_CHIP_E01;
		v->speed_backup = 1;
		v->gear_backup = 1;
		v->qm = 0;
		v->valid = CL_VF_SPEED | CL_VF_GEAR | CL_VF_CLOCK;	/* the backup source carries no more */
		break;
	case L_NO_DATA:
		memset(v, 0, sizeof *v);
		v->source = CL_V_SRC_NO_DATA;
		v->valid = CL_VF_CLOCK;
		v->clock_min = 18 * 60 + 42;
		v->card = CL_V_CARD_E01;
		v->card_age_s = 3;
		break;
	case L_AUTOPILOT:
	case L_TAKEOVER_1:
	case L_TAKEOVER_2:
		v->drive = i == L_AUTOPILOT ? CL_V_DRIVE_AUTO : i == L_TAKEOVER_1 ? CL_V_DRIVE_TO1 : CL_V_DRIVE_TO2;
		v->speed_kmh10 = 1180;
		v->set_kmh10 = 1200;
		v->steer_d10 = 12;
		v->q.path_m = 90;
		v->q.light = 0;
		v->q.n_obj = 0;
		add_obj(v, CL_V_OBJ_CAR, 0, 4200);
		add_obj(v, CL_V_OBJ_CAR, -350, 2400);
		add_obj(v, CL_V_OBJ_CAR, 350, 6500);
		v->q.nav_turn = CL_V_TURN_STRAIGHT;
		v->q.nav_dist_m = 2400;
		if (i != L_AUTOPILOT) {
			v->valid |= CL_VF_TAKEOVER;
			v->takeover_s = i == L_TAKEOVER_1 ? 8 : 3;
		}
		if (i == L_TAKEOVER_2)
			v->valid &= (uint16_t)~CL_VF_SET;	/* the control released */
		break;
	case L_BOOT:
		memset(v, 0, sizeof *v);
		v->source = CL_V_SRC_BOOT;
		v->valid = CL_VF_CLOCK;
		v->clock_min = 7 * 60 + 5;
		v->card_age_s = -1;
		break;
	default:
		break;
	}
	v->needle_kmh10 = v->speed_kmh10;
	/* autopilot's layout; takeover 1 a frame about 70 % into the return animation; manual and takeover 2 manual's
	 * layout */
	*anim_q = v->drive == CL_V_DRIVE_AUTO ? CL_R2_ANIM_ONE : v->drive == CL_V_DRIVE_TO1 ? LOOK_TO1_ANIM_Q : 0;
	return 0;
}

/* The script's moving values at frame j of a segment (the trail takes them at the frames before). */
static int32_t wob_ax(int j)
{
	return (j % 16) * 4 - 32;
}

static int32_t wob_ay(int j)
{
	return (j % 12) * 5 - 30;
}

unsigned cl_budget_frames(void)
{
	return FRAMES;
}

int cl_budget_script(unsigned i, cl_view *v, uint64_t *t_ms, int *anim_q)
{
	int s = 0, look, j, end, len, k;

	i %= FRAMES;
	while (s + 1 < SEGMENTS && (unsigned)segments[s + 1][1] <= i)
		s++;
	look = segments[s][0];
	j = (int)i - segments[s][1];
	end = s + 1 < SEGMENTS ? segments[s + 1][1] : (int)FRAMES;
	len = end - segments[s][1];
	(void)cl_budget_look(look, v, anim_q);
	if (segments[s][2] == -2)
		*anim_q = (j + 1) * CL_R2_ANIM_ONE / len;
	else if (segments[s][2] == -3)
		*anim_q = CL_R2_ANIM_ONE - (j + 1) * CL_R2_ANIM_ONE / len;
	else if (segments[s][2] >= 0)
		*anim_q = segments[s][2];
	*t_ms = (uint64_t)i * CL_BUDGET_PERIOD_MS;
	/* the values move a little from frame to frame; the G-ball's trail holds the frames before this one */
	v->n_trail = (uint8_t)(j < 6 ? j : 6);
	for (k = 0; k < v->n_trail; k++) {
		v->trail_ax[k] = (int16_t)(v->ax_cms2 + wob_ax(j - v->n_trail + k));
		v->trail_ay[k] = (int16_t)(v->ay_cms2 + wob_ay(j - v->n_trail + k));
	}
	v->speed_kmh10 += (j % 40) * 5;
	v->needle_kmh10 = v->speed_kmh10;
	v->steer_d10 += j % 20 - 10;
	v->ax_cms2 += wob_ax(j);
	v->ay_cms2 += wob_ay(j);
	v->trip_hm += j / 30;
	v->q.nav_dist_m -= v->q.nav_dist_m > j / 2 ? j / 2 : 0;
	for (k = 0; k < v->q.n_obj; k++)
		v->q.obj[k].z_cm -= v->q.obj[k].z_cm > 600 + j * 4 ? j * 4 : 0;
	if (v->card_age_s >= 0)
		v->card_age_s += j / 25;
	if (v->takeover_s > j / 25)
		v->takeover_s -= j / 25;
	return look;
}

int cl_budget_check(cl_r2 *r, const char *levels, unsigned frames, const cl_budget_io *io, FILE *out)
{
	int order[3], n, l;

	if (!r || !levels || !io || !out || !io->now_us || !io->frame || !io->show || frames == 0)
		return -2;
	if (strcmp(levels, "all") == 0) {
		order[0] = 2;
		order[1] = 1;
		order[2] = 0;
		n = 3;
	} else if (levels[0] >= '0' && levels[0] <= '2' && levels[1] == '\0') {
		order[0] = levels[0] - '0';
		n = 1;
	} else {
		return -2;
	}
	for (l = 0; l < n; l++) {
		unsigned i, over = 0;
		int safe = 1;

		for (i = 0; i < frames; i++) {
			uint64_t t0, t1, t;
			cl_canvas c;
			cl_view v;
			int anim, drawn;
			unsigned mask;

			if (io->now_us(io->ctx, &t0) != 0)
				return -1;
			(void)cl_budget_script(i, &v, &t, &anim);
			if (io->frame(io->ctx, &c) != 0)
				return -1;
			drawn = cl_r2_frame(r, &c, &v, t, anim, order[l], NULL);
			if (drawn < 0)
				return -1;
			mask = io->mask ? io->mask(io->ctx, (unsigned)drawn) : (unsigned)drawn;
			if (!(mask & CL_R2_DRAWN_SAFETY))
				safe = 0;
			if (io->show(io->ctx) != 0 || io->now_us(io->ctx, &t1) != 0 || t1 < t0)
				return -1;
			if (t1 - t0 > (uint64_t)CL_BUDGET_PERIOD_MS * 1000u)
				over++;
		}
		safe = safe && (uint64_t)over * 100u <= (uint64_t)frames * CL_BUDGET_OVERRUNS_PER_100;
		fprintf(out, "CLB L%d %s\n", order[l], safe ? "PASS" : "FAIL");
		fflush(out);
	}
	return 0;
}
