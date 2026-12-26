/*
 * cl_layer.h -- the street scene as a second layer under the cluster's (sdv/cluster): what qnx-cluster and
 * qnx-cluster-scene (scene/) say to each other, and the two rules that open the cluster's picture over the scene.
 *
 * Two processes, two windows: the scene is drawn by the GPU below, the cluster by the CPU above. qnx-cluster never
 * waits for the scene, makes no GL call and runs the same with no scene at all. Three shared-memory objects of one
 * 32-bit word each, written by one side and read by the other:
 *
 *   CL_LAYER_LAYOUT_NAME  qnx-cluster writes, the scene reads: the layout's anim_q, 0..CL_R2_ANIM_ONE, with
 *                         CL_LAYER_LAYOUT_SET, so that a word never written is told from the manual layout
 *   CL_LAYER_BEAT_NAME    the scene writes, qnx-cluster reads: a count of the frames it has posted with fresh scene
 *                         data (cl_qm.h). It is trusted for nothing but "it changed".
 *   CL_LAYER_SPEED_NAME   the scene writes, qnx-cluster reads: the car's speed as the scene feed has it for the frame
 *                         last posted [0.1 km/h, no sign], with CL_LAYER_SPEED_SET, or 0 while it has none
 *
 * THE RULE, cl_layer_step. Screen goes on showing a window's last picture after its process has stopped, so a
 * stopped scene would leave an old road on the display. The cluster's picture is therefore open over the scene only
 * while the count moves: after CL_LAYER_SILENT_MS without a change it is covered, by the CPU renderer's own road
 * with "ASSIST VIEW UNAVAILABLE", and it opens (again) only when the count has moved for CL_LAYER_HOLD_MS. The first
 * value read proves nothing, since it may be an ended process's. That is also the way back to the CPU renderer when
 * the GPU does not come up: the scene ends, or never counts, and the cluster is never opened.
 *
 * THE SECOND RULE, cl_match_step: the street, the path and the next turn belong to the speed beside them. They come
 * from another sender than the speed, and nothing but the car's motion is in both feeds. So the picture is open only
 * while the scene's speed is the one the cluster shows, within CL-E05's tolerance (cl_mode.h):
 *   - no speed on the cluster, or none from the scene, for CL_LAYER_APART_MS is not in step; a scene program older
 *     than this rule never has one, and is never opened;
 *   - speeds apart for CL_LAYER_APART_MS end the step; speeds together for CL_LAYER_HOLD_MS, never apart for as long
 *     as that in between, begin it. A shorter gap is one feed's delay behind the other in a change of speed;
 *   - after speeds that were apart, being together is not enough, for two standing cars are together too: the speed
 *     has to change by more than the tolerance meanwhile, and the two to stay together through it;
 *   - or the two made the same change, one a little later than the other, as in a hard stop: each is further than the
 *     tolerance from its speed when they were last in step, they met again within CL_LAYER_LATE_MS of parting, and
 *     were never more than CL_LAYER_LATE_KMH10 apart on the way. The street then opens while the car stands.
 * What it does not see: a street of another moment, or of another drive, in which the car goes as fast. That one is
 * covered through a stand too, but for one case: it was in step, and then came to its stand within those two limits
 * of the car. A drive begun again under a running street jumps by more, or its feed is silent for longer. The two
 * recordings of a drive are held together by its id instead, before they are sent (sdv/vehicle/README.md).
 *
 * The choice is --scene cpu|gpu|none, taken from the command line by cl_layer_args before cl_app_main sees it. cpu,
 * the default, is the picture as it was before this file; gpu is the above and needs --renderer v2; none is the CPU
 * picture with no assist scene at any time (detail level 0).
 *
 * C99, integers only. cl_layer_step and cl_match_step are pure; the rest calls shm_open, fstat, ftruncate and mmap and nothing else.
 */
#ifndef CL_LAYER_H
#define CL_LAYER_H

#include <stdint.h>

#define CL_LAYER_LAYOUT_NAME "/cl-scene-layout"
#define CL_LAYER_BEAT_NAME "/cl-scene-beat"
#define CL_LAYER_SPEED_NAME "/cl-scene-speed"
#define CL_LAYER_LAYOUT_SET 0x5C000000u
#define CL_LAYER_SPEED_SET 0x5D000000u
#define CL_LAYER_SILENT_MS 500	/* design value */
#define CL_LAYER_HOLD_MS 1000	/* design value */
#define CL_LAYER_APART_MS 500	/* design value, CL-E05's */
#define CL_LAYER_LATE_MS 6000	/* design value: a hard stop from a motorway's speed, and the lag */
#define CL_LAYER_LATE_KMH10 200	/* design value: what a hard stop makes of a lag a little over CL_LAYER_APART_MS */

#define CL_SCENE_CPU 0
#define CL_SCENE_GPU 1
#define CL_SCENE_NONE 2

typedef struct cl_layer {	/* all zero at the start, and that is covered */
	int seen;		/* a count has been read */
	int moving;		/* it has changed since, and has not been silent since */
	int open;
	uint32_t last;
	uint64_t changed_ms;	/* when it last changed, or was first read */
	uint64_t moving_ms;	/* when it began to move */
} cl_layer;

/* One step at now_ms: readable says whether there is a count to read. 1: open, 0: covered. */
int cl_layer_step(cl_layer *l, int readable, uint32_t count, uint64_t now_ms);

typedef struct cl_match {	/* all zero at the start, and that is not in step */
	int step;		/* the two are of one moment */
	int apart;		/* the speeds are apart, since apart_ms */
	int together;		/* they are together, since together_ms, with lo..hi shown meanwhile */
	int doubt;		/* they were apart for CL_LAYER_APART_MS, and no change of speed has cleared it */
	int lost;		/* a speed is missing, since lost_ms */
	int left;		/* was and street_was are the two speeds when last in step, and they may be late since */
	int32_t lo, hi;
	int32_t was, street_was;
	uint64_t apart_ms;
	uint64_t together_ms;
	uint64_t lost_ms;
	uint64_t left_ms;	/* when the two parted, once in doubt */
} cl_match;

/* One step at now_ms: known says that both speeds are there, shown is the cluster's and street the scene's, both in
 * 0.1 km/h without a sign. 1: in step, 0: not. */
int cl_match_step(cl_match *m, int known, int32_t shown, int32_t street, uint64_t now_ms);

/* Take --scene and its value out of the arguments. The CL_SCENE_* value, or -1 after a line on stderr. */
int cl_layer_args(int *argc, char **argv);

/*
 * The named object's word. cl_layer_make makes it if it is not there (0600) and never removes it, so that a reader
 * keeps its mapping over the writer's end and new start; cl_layer_find maps one that is there, read only. NULL when
 * there is none or it is too short. With fd not NULL the object stays open there, for cl_layer_there.
 */
volatile uint32_t *cl_layer_make(const char *name, int *fd);
const volatile uint32_t *cl_layer_find(const char *name, int *fd);

/* 1 while the object still holds its word. Another process may have cut it short, and a touch would then be a SIGBUS:
 * every program asks before each one. A cut between the question and the touch is not caught. */
int cl_layer_there(int fd);

/* The same question for a word of cl_layer_make's own, before each touch: the word, or, when it was cut short, the word made
 * again and mapped anew, 0 until it is written. NULL when it cannot be. One call of the system while nothing is wrong. */
volatile uint32_t *cl_layer_held(const char *name, volatile uint32_t *word, int *fd);

/* The word whole, from and to the other process. */
uint32_t cl_layer_load(const volatile uint32_t *word);
void cl_layer_store(volatile uint32_t *word, uint32_t value);

uint32_t cl_layer_layout(int anim_q);			/* the layout's word */
int cl_layer_anim(uint32_t word, int *anim_q);		/* 0 and *anim_q, or -1 for a word that is none */
uint32_t cl_layer_speed(int32_t cms);			/* the speed's word, from a speed with a sign in cm/s */
int cl_layer_kmh10(uint32_t word, int32_t *kmh10);	/* 0 and *kmh10, or -1 for a word that is none */

#endif /* CL_LAYER_H */
