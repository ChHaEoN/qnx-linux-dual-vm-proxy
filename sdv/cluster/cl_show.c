/*
 * cl_show.c -- the cluster's parts joined for the renderer v2: the mode's inputs, its step, the view, the trail, and
 * the table qnx-cluster reaches them by (sdv/cluster; cl_show.h says what it does, cl_app.h what the table promises).
 *
 * Integer C99 only; no clock, socket, signal or Screen call: the times, the datagrams, the canvas and the files come
 * in.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cl_app.h"
#include "cl_backup.h"
#include "cl_budget.h"
#include "cl_mode.h"
#include "cl_r2.h"
#include "cl_show.h"
#include "cl_step.h"

/* The mode's numbers are the view's, so that source, drive and card are copied. */
typedef char cl_show_numbers_match[(CL_MODE_SRC_BOOT == CL_V_SRC_BOOT && CL_MODE_SRC_NO_DATA == CL_V_SRC_NO_DATA &&
				    CL_MODE_SRC_PRIMARY == CL_V_SRC_PRIMARY && CL_MODE_SRC_BACKUP == CL_V_SRC_BACKUP &&
				    CL_MODE_DRIVE_MANUAL == CL_V_DRIVE_MANUAL &&
				    CL_MODE_DRIVE_AUTO == CL_V_DRIVE_AUTO && CL_MODE_DRIVE_TO1 == CL_V_DRIVE_TO1 &&
				    CL_MODE_DRIVE_TO2 == CL_V_DRIVE_TO2 &&
				    CL_MODE_CARD_NONE == CL_V_CARD_NONE && CL_MODE_CARD_E01 == CL_V_CARD_E01 &&
				    CL_MODE_CARD_E02 == CL_V_CARD_E02 && CL_MODE_CARD_E04 == CL_V_CARD_E04 &&
				    CL_MODE_ANIM_ONE == CL_R2_ANIM_ONE &&
				    CL_APP_LEVEL_DEFAULT == CL_R2_LEVEL_DEFAULT) ? 1 : -1];

/* The counters' names: the feed v2's by CL_DROP2_* (clfeed.py's DROP2_CODES; its length and magic are v1's drops) and
 * the backup's by CL_BACKUP_DROP_* (clbackup.py's DROP_CODES). */
static const char *const drop2_name[CL_DROP2_COUNT] = {
	"", "length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero", "age-without-fast",
	"not-finite", "hazard-range", "seq-zero", "engage-range", "takeover-range", "left-without-level"
};
static const char *const backup_drop_name[CL_BACKUP_DROPS] = {
	"", "length", "magic", "version", "flags-reserved", "reserved-nonzero", "absent-nonzero", "age-alone",
	"seq-zero", "order"
};

void cl_show_init(cl_show *s, cl_r2 *r2, int level)
{
	memset(s, 0, sizeof *s);
	s->r2 = r2;
	s->level = level;
	cl_mode_init(&s->mode);
	cl_backup_rx_init(&s->backup);
}

/* ------------------------------------------------------------------ the mapping */

/* The mode's missing fields as the view's. */
static uint16_t missing_fields(uint16_t missing)
{
	static const struct {
		uint16_t miss, field;
	} map[] = {
		{ CL_MODE_MISS_SLOT(CL_SLOT_V), CL_VF_SPEED }, { CL_MODE_MISS_SLOT(CL_SLOT_AX), CL_VF_AX },
		{ CL_MODE_MISS_SLOT(CL_SLOT_STEER), CL_VF_STEER }, { CL_MODE_MISS_SLOT(CL_SLOT_GEAR), CL_VF_GEAR },
		{ CL_MODE_MISS_SLOT(CL_SLOT_HAZARD), CL_VF_HAZARD }, { CL_MODE_MISS_SLOT(CL_SLOT_CTL_V), CL_VF_SET },
		{ CL_MODE_MISS_XSLOT(CL_XSLOT_AY), CL_VF_AY }, { CL_MODE_MISS_XSLOT(CL_XSLOT_ODO), CL_VF_ODO },
		{ CL_MODE_MISS_XSLOT(CL_XSLOT_TRIP), CL_VF_TRIP }, { CL_MODE_MISS_XSLOT(CL_XSLOT_RANGE), CL_VF_RANGE },
		{ CL_MODE_MISS_XSLOT(CL_XSLOT_TEMP), CL_VF_TEMP }, { CL_MODE_MISS_AUTOPILOT, CL_VF_AUTOPILOT }
	};
	uint16_t fields = 0;
	unsigned int i;

	for (i = 0; i < sizeof map / sizeof map[0]; i++)
		if (missing & map[i].miss)
			fields |= map[i].field;
	return fields;
}

static uint8_t chip_of(const cl_mode *m)
{
	if (m->chips & CL_MODE_CHIP_E01)
		return CL_V_CHIP_E01;
	if (m->chips & CL_MODE_CHIP_E05)
		return CL_V_CHIP_E05;
	if (m->chips & CL_MODE_CHIP_E02)
		return CL_V_CHIP_E02;
	if (m->chips & CL_MODE_CHIP_E03)
		return m->missing & CL_MODE_MISS_AUTOPILOT ? CL_V_CHIP_E03_AUTOPILOT : CL_V_CHIP_E03;
	return CL_V_CHIP_NONE;
}

/* v's number and its bit, when on. */
static void give(cl_view *v, uint16_t field, int on, int32_t *to, int32_t value)
{
	if (on) {
		v->valid |= field;
		*to = value;
	}
}

/* The values the primary alone carries, each while its slot is fresh. */
static void primary_values(cl_view *v, const cl_state *st)
{
	give(v, CL_VF_SET, st->fresh[CL_SLOT_CTL_V], &v->set_kmh10, st->ctl_kmh10);
	give(v, CL_VF_AX, st->fresh[CL_SLOT_AX], &v->ax_cms2, st->ax_cms2);
	give(v, CL_VF_STEER, st->fresh[CL_SLOT_STEER], &v->steer_d10, st->steer_d10);
	give(v, CL_VF_AY, st->xfresh[CL_XSLOT_AY], &v->ay_cms2, st->ay_cms2);
	give(v, CL_VF_ODO, st->xfresh[CL_XSLOT_ODO], &v->odo_km, st->odo_km);
	give(v, CL_VF_TRIP, st->xfresh[CL_XSLOT_TRIP], &v->trip_hm, st->trip_hm);
	give(v, CL_VF_RANGE, st->xfresh[CL_XSLOT_RANGE], &v->range_km, st->range_km);
	give(v, CL_VF_TEMP, st->xfresh[CL_XSLOT_TEMP], &v->temp_c, st->temp_c);
}

void cl_show_view(const cl_mode *m, const cl_mode_in *in, cl_view *v)
{
	const cl_state *st = &in->primary;
	int primary = m->source == CL_MODE_SRC_PRIMARY;

	memset(v, 0, sizeof *v);
	v->source = m->source;
	v->dark = m->dark;
	v->card_age_s = -1;
	if (m->source == CL_MODE_SRC_NO_DATA) {
		v->card = m->card;
		if (in->since_accepted_ms / 1000u < CL_SHOW_AGE_S_MAX)
			v->card_age_s = (int32_t)(in->since_accepted_ms / 1000u);
	}
	if (!primary && m->source != CL_MODE_SRC_BACKUP)
		return;
	v->drive = primary ? m->drive : CL_V_DRIVE_MANUAL;
	v->chip = chip_of(m);
	v->e03 = missing_fields(m->missing);
	v->reverse = m->reverse;
	v->qm = m->qm;

	if (m->speed_src == CL_MODE_FROM_PRIMARY) {
		v->valid |= CL_VF_SPEED;
		v->speed_kmh10 = st->speed_kmh10;
		v->needle_kmh10 = st->needle_kmh10;
	} else if (m->speed_src == CL_MODE_FROM_BACKUP) {
		v->valid |= CL_VF_SPEED;
		v->speed_backup = 1;
		v->speed_kmh10 = in->backup.speed_kmh10;
		v->needle_kmh10 = in->backup.speed_kmh10;
	}
	if (m->gear_src == CL_MODE_FROM_PRIMARY) {
		v->valid |= CL_VF_GEAR;
		v->gear = st->gear;
	} else if (m->gear_src == CL_MODE_FROM_BACKUP) {
		v->valid |= CL_VF_GEAR;
		v->gear_backup = 1;
		v->gear = in->backup.gear;
	}
	if (primary) {
		primary_values(v, st);
		give(v, CL_VF_TAKEOVER, m->countdown, &v->takeover_s, st->takeover_s);
	}
	if (st->present[CL_SLOT_HAZARD]) {
		v->valid |= CL_VF_HAZARD;
		v->hazard = m->hazard;
	}
}

/* ------------------------------------------------------------------ the frame */

/* Every input of one mode step at now_ms, in cl_mode_in's order. */
static void inputs(cl_show *s, const cl_step *step, uint64_t longest_gap_ms, uint64_t now_ms, cl_mode_in *in)
{
	/* After a step this long the datagrams just read waited in the socket for a time nobody knows. */
	int late = s->mode.begun && now_ms > s->mode.now_ms && now_ms - s->mode.now_ms >= CL_STALE_MS;

	memset(in, 0, sizeof *in);
	cl_backup_rx_tick(&s->backup, now_ms);
	in->primary = step->state;
	in->since_accepted_ms = cl_step_since_accepted(step);
	in->since_rejected_ms = cl_step_since_rejected(step);
	in->longest_gap_ms = longest_gap_ms;
	if (!late) {
		in->backup.speed_fresh = s->backup.speed_fresh;
		in->backup.gear_fresh = s->backup.gear_fresh;
		in->backup.speed_kmh10 = s->backup.speed_kmh10;
		in->backup.gear = s->backup.gear;
	}
	in->qm_fresh = s->qm_fresh;
	in->link = (uint8_t)s->net.state;
	in->policy = s->policy;
}

void cl_show_step(cl_show *s, const cl_step *step, uint64_t longest_gap_ms, int clock_min, uint64_t now_ms, cl_view *v)
{
	cl_mode_in in;

	inputs(s, step, longest_gap_ms, now_ms, &in);
	s->mode = cl_mode_step(s->mode, &in, now_ms);
	cl_show_view(&s->mode, &in, v);
	give(v, CL_VF_CLOCK, clock_min != CL_SHOW_CLOCK_UNKNOWN, &v->clock_min, clock_min);
	v->n_trail = s->n_trail;
	memcpy(v->trail_ax, s->trail_ax, sizeof v->trail_ax);
	memcpy(v->trail_ay, s->trail_ay, sizeof v->trail_ay);
}

/* The trail after v was drawn: its point, or nothing when it had none. */
static void add_point(cl_show *s, const cl_view *v)
{
	const uint16_t both = CL_VF_AX | CL_VF_AY;

	if (v->source != CL_V_SRC_PRIMARY || (v->valid & both) != both) {
		s->n_trail = 0;
		return;
	}
	if (s->n_trail == CL_V_TRAIL_MAX) {
		memmove(s->trail_ax, s->trail_ax + 1, sizeof s->trail_ax - sizeof s->trail_ax[0]);
		memmove(s->trail_ay, s->trail_ay + 1, sizeof s->trail_ay - sizeof s->trail_ay[0]);
		s->n_trail--;
	}
	s->trail_ax[s->n_trail] = (int16_t)v->ax_cms2;
	s->trail_ay[s->n_trail] = (int16_t)v->ay_cms2;
	s->n_trail++;
}

int cl_show_frame(cl_show *s, const cl_canvas *canvas, const cl_view *v, uint64_t now_ms)
{
	if (cl_r2_frame(s->r2, canvas, v, now_ms, s->mode.anim_q, s->level, NULL) < 0)
		return -1;
	add_point(s, v);
	return 0;
}

int cl_show_shot(const cl_step *step, cl_view *v)
{
	const uint64_t end = CL_MODE_BULB_MS + CL_MODE_HOLD_MS + CL_MODE_ANIM_MS;
	cl_mode_in in;
	cl_mode mode;
	uint64_t t;

	memset(&in, 0, sizeof in);
	in.primary = step->state;
	in.since_rejected_ms = CL_STEP_NEVER;
	in.longest_gap_ms = CL_SHOW_SHOT_STEP_MS;
	cl_mode_init(&mode);
	for (t = 0; t <= end; t += CL_SHOW_SHOT_STEP_MS)
		mode = cl_mode_step(mode, &in, t);
	cl_show_view(&mode, &in, v);
	return mode.anim_q;
}

void cl_show_counts(const cl_show *s, const cl_step *step, FILE *out)
{
	int i;

	fprintf(out, "qnx-cluster: feed2 dropped");
	for (i = CL_DROP2_FLAGS; i < CL_DROP2_COUNT; i++)
		fprintf(out, " %s %llu", drop2_name[i], (unsigned long long)step->drops2[i]);
	fprintf(out, "\nqnx-cluster: backup accepted %llu restarts %llu dropped",
		(unsigned long long)s->backup.accepted, (unsigned long long)s->backup.restarts);
	for (i = CL_BACKUP_DROP_LENGTH; i < CL_BACKUP_DROPS; i++)
		fprintf(out, " %s %llu", backup_drop_name[i], (unsigned long long)s->backup.drops[i]);
	fprintf(out, "\n");
}

/* ------------------------------------------------------------------ qnx-cluster's table (cl_app.h) */

static int scene_chosen = CL_SCENE_CPU;
static uint8_t policy_chosen;
static const char *link_chosen;

int cl_show_args(int *argc, char **argv)
{
	const char *name = NULL;
	int i, n = 1, v2 = 0, given = 0, afresh = 0;

	for (i = 1; i < *argc; i++) {
		const char *value = i + 1 < *argc ? argv[i + 1] : "";

		if (strcmp(argv[i], "--feed-link") == 0) {
			if (name || !value[0] || strlen(value) >= CL_NET_NAME_MAX) {
				fprintf(stderr, "qnx-cluster: --feed-link: once, an interface's name\n");
				return -1;
			}
			name = value;
			i++;
			continue;
		}
		if (strcmp(argv[i], "--takeover-alert") != 0) {
			v2 |= strcmp(argv[i], "--renderer") == 0 && strcmp(value, "v2") == 0;
			argv[n++] = argv[i];
			continue;
		}
		if (given++ || (strcmp(value, "steady") != 0 && strcmp(value, "afresh") != 0)) {
			fprintf(stderr, "qnx-cluster: --takeover-alert: once, steady or afresh\n");
			return -1;
		}
		afresh = strcmp(value, "afresh") == 0;
		i++;
	}
	if (afresh && !v2) {
		fprintf(stderr, "qnx-cluster: --takeover-alert afresh is taken with --renderer v2 only\n");
		return -1;
	}
	if (name && !v2) {
		fprintf(stderr, "qnx-cluster: --feed-link is taken with --renderer v2 only\n");
		return -1;
	}
	argv[n] = NULL;
	*argc = n;
	link_chosen = name;
	policy_chosen = v2 && (afresh || !given) ? CL_MODE_ALERT_AFRESH : 0;
	return 0;
}

void cl_show_scene(int scene)
{
	scene_chosen = scene;
}

/* Whether the scene is of the moment of v's speed: cl_match_step over what the scene says its own is. One line on
 * stdout when the two are found apart. */
static int in_step(cl_show *s, const cl_view *v, uint64_t now_ms)
{
	int32_t street = 0;
	int known, step, doubt = s->match.doubt;

	if (!s->speed)
		s->speed = cl_layer_find(CL_LAYER_SPEED_NAME, &s->speed_fd);
	known = s->speed && cl_layer_there(s->speed_fd) && cl_layer_kmh10(cl_layer_load(s->speed), &street) == 0 &&
		(v->valid & CL_VF_SPEED);
	step = cl_match_step(&s->match, known, v->speed_kmh10, street, now_ms);
	if (s->match.doubt && !doubt) {
		printf("qnx-cluster: the street is of another speed\n");
		fflush(stdout);
	}
	return step;
}

/* The two layers' step of one frame, v's: the layout for the scene below, and the picture open over it or covered. One
 * line on stdout when that changes. */
static void step_layers(cl_show *s, const cl_view *v, uint64_t now_ms)
{
	int was = s->open, there;

	if (s->scene != CL_SCENE_GPU)
		return;
	if (s->layout)
		s->layout = cl_layer_held(CL_LAYER_LAYOUT_NAME, s->layout, &s->layout_fd);
	if (s->layout)
		cl_layer_store(s->layout, cl_layer_layout(s->mode.anim_q));
	if (!s->beat)
		s->beat = cl_layer_find(CL_LAYER_BEAT_NAME, &s->beat_fd);
	there = s->beat && cl_layer_there(s->beat_fd);
	s->open = cl_layer_step(&s->layer, there, there ? cl_layer_load(s->beat) : 0u, now_ms);
	s->open = in_step(s, v, now_ms) && s->open;
	if (s->open != was) {
		printf("qnx-cluster: scene %s\n", s->open ? "open" : "covered");
		fflush(stdout);
	}
	cl_r2_open(s->r2, s->open);
}

/* One line on stdout when the source or the card is another than the last one said. */
static void say(cl_show *s, const cl_view *v)
{
	static const char *const source[] = { "BOOT", "NO-DATA", "PRIMARY", "BACKUP" };
	static const char *const card[] = { "none", "E01", "E02", "E04" };

	if (s->said && s->said_source == v->source && s->said_card == v->card)
		return;
	s->said = 1;
	s->said_source = v->source;
	s->said_card = v->card;
	printf("qnx-cluster: shows %s card %s\n", source[v->source], card[v->card]);
	fflush(stdout);
}

static void *ops_create(int width, int height, int swap_rb, int level)
{
	cl_show *s = malloc(sizeof *s);
	cl_r2 *r2 = s ? cl_r2_create(width, height, swap_rb) : NULL;

	if (!r2 || (scene_chosen == CL_SCENE_GPU && cl_r2_layered(r2) != 0)) {
		cl_r2_destroy(r2);
		free(s);
		return NULL;
	}
	cl_show_init(s, r2, scene_chosen == CL_SCENE_NONE ? 0 : level);
	s->scene = scene_chosen;
	s->policy = policy_chosen;
	s->net.name = link_chosen;
	if (s->scene == CL_SCENE_GPU) {
		s->layout = cl_layer_make(CL_LAYER_LAYOUT_NAME, &s->layout_fd);
		if (!s->layout)		/* the scene then keeps to the manual layout, and the cluster runs on */
			fprintf(stderr, "qnx-cluster: the layout cannot be told to the scene\n");
	}
	return s;
}

static void ops_destroy(void *show)
{
	cl_show *s = show;

	cl_r2_destroy(s->r2);
	free(s);
}

static void ops_backup(void *show, uint64_t now_ms, uint64_t from, const unsigned char *buf, size_t len)
{
	(void)cl_backup_rx_live(&((cl_show *)show)->backup, now_ms, from, buf, len);
}

static int ops_draw(void *show, const cl_canvas *canvas, const cl_step *step, uint64_t longest_gap_ms, int clock_min,
		    uint64_t now_ms)
{
	cl_view v;

	(void)cl_net_step(&((cl_show *)show)->net, now_ms);
	cl_show_step(show, step, longest_gap_ms, clock_min, now_ms, &v);
	step_layers(show, &v, now_ms);
	if (cl_show_frame(show, canvas, &v, now_ms) != 0)
		return -1;
	say(show, &v);
	return 0;
}

static int ops_dump(void *show, FILE *f, const cl_step *step, uint64_t longest_gap_ms, int clock_min, uint64_t now_ms,
		    int width, int height)
{
	cl_show *s = show;
	cl_view v;

	cl_show_step(s, step, longest_gap_ms, clock_min, now_ms, &v);
	return cl_r2_dump_live(s->r2, f, &v, 0, s->mode.anim_q, s->level, width, height);
}

static int ops_shot(FILE *f, const cl_step *step, int level, int width, int height)
{
	cl_view v;
	int anim_q = cl_show_shot(step, &v);

	return cl_r2_dump_ppm(f, &v, 0, anim_q, level, width, height);
}

static void ops_counts(void *show, const cl_step *step, FILE *out)
{
	cl_show_counts(show, step, out);
}

struct app_io {
	const cl_app_display *d;
	int (*now_us)(uint64_t *us);
};

static int app_now(void *ctx, uint64_t *us)
{
	return ((struct app_io *)ctx)->now_us(us);
}

static int app_frame(void *ctx, cl_canvas *c)
{
	const cl_app_display *d = ((struct app_io *)ctx)->d;

	return d->frame(d->impl, c);
}

static int app_show(void *ctx)
{
	const cl_app_display *d = ((struct app_io *)ctx)->d;

	return d->show(d->impl);
}

static int ops_budget(void *show, const char *levels, const cl_app_display *d, int (*now_us)(uint64_t *us), FILE *out)
{
	struct app_io a;
	cl_budget_io io;

	a.d = d;
	a.now_us = now_us;
	io.now_us = app_now;
	io.frame = app_frame;
	io.show = app_show;
	io.mask = NULL;
	io.ctx = &a;
	return cl_budget_check(((cl_show *)show)->r2, levels, cl_budget_frames(), &io, out);
}

const cl_app_r2 cl_app_r2_ops = {
	ops_create, ops_destroy, ops_backup, ops_draw, ops_dump, ops_shot, ops_budget, ops_counts, drop2_name
};
