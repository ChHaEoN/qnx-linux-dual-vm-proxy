/*
 * cl_super.h -- the cluster's supervisor, portable: it keeps its children running (sdv/cluster).
 *
 * cl-super starts each program of a small table, starts it again when it ends, and ends it when its heartbeat stops.
 * Each child has its own back-off and its own restart budget, and nothing one child does restarts, delays or stops
 * another. A renderer started again begins with no value (cl_mode.h's BOOT); the supervisor holds none.
 *
 * THE HEARTBEAT. A child given a heartbeat gets a pipe's write end as descriptor CL_SUPER_HEARTBEAT_FD, not blocking
 * (a write to a full pipe fails with EAGAIN), and writes a byte of any value once per frame. From its first byte on
 * it must never be silent for the child's silent_ms; before that it has grace_ms from its start. A child that closes
 * its end and lives is silent from then on. A child with no heartbeat has no descriptor above 2 and is only watched
 * for its end.
 *
 * A CHILD'S END. Any end is a failure, exit 0 too. A silent child is sent SIGTERM, and SIGKILL after term_ms. It is
 * reaped before anything else is done about it. It is started again after backoff_ms: the first value, then the
 * second, then the third from there on; a run of window_ms or longer begins at the first again. A command that cannot
 * be run ends with 127, as a shell says it.
 *
 * THE BUDGET. At most `starts` starts within any window_ms, the first one among them. When the next would be one
 * more, the child stays down for good, and one line says so. The others go on; with none left cl_super_run returns 1:
 * what started the supervisor then takes another set of programs, or starts it again (host/sdv-set.sh).
 *
 * THE SIGN. With --sign FILE the supervisor keeps a file for a second party on the same host: as long as a
 * child is given up it is there, with a line for each such child. It appears whole, under its name, by a rename.
 * It outlives the supervisor, since a supervisor whose children are all given up ends: one started later with the same
 * FILE leaves it until each of its children has run for window_ms without an end. So it is there from the moment a
 * program is given up until one is known to last again. A file that cannot be written is one line on stderr and changes
 * nothing else. What the driver is shown is not decided here.
 *
 * THE STOP. SIGTERM, SIGINT or SIGHUP: no child is started any more, each one that runs is sent SIGTERM, then SIGKILL
 * after term_ms, all are reaped, and cl_super_run returns 0.
 *
 * Each end is one line on stderr, `cl-super: NAME: CAUSE; start N in MS ms` or `...; down: N starts in MS ms are
 * spent`, CAUSE being `exit CODE` or `signal NUMBER`, after `no heartbeat, ` when that is why it was ended.
 *
 * Every descriptor the supervisor was started with, the standard three apart, is closed in the children, up to the soft
 * limit on open files and at most 65535: one above either is passed on.
 *
 * A SUPERVISOR THAT IS KILLED takes its children with it on Linux: the kernel sends each one SIGKILL when the
 * supervisor ends, however that was. A program that a child itself started is not covered. QNX has no
 * such call: there the children go on, and what starts the supervisor ends them (host/sdv-set.sh).
 *
 * The life of one child (cl_super_life) is kept apart from the system calls and reads no clock, so that its bounds
 * can be held to the millisecond. C99 and POSIX only, but for that one call; integers only.
 */
#ifndef CL_SUPER_H
#define CL_SUPER_H

#include <stdint.h>

#define CL_SUPER_CHILDREN_MAX 8
#define CL_SUPER_NAME_MAX 32
#define CL_SUPER_STARTS_MAX 16		/* the most a budget may be */
#define CL_SUPER_BACKOFFS 3
#define CL_SUPER_HEARTBEAT_FD 3
#define CL_SUPER_SILENT_MS 1000		/* design value: the heartbeat to give a renderer on the command line */
#define CL_SUPER_SILENT_MAX_MS 60000
#define CL_SUPER_SIGN_MAX 200

/* The supervisor's values; cl_super_design holds the design's, and a test gives its own. */
typedef struct cl_super_values {
	uint32_t backoff_ms[CL_SUPER_BACKOFFS];
	int starts;			/* 1..CL_SUPER_STARTS_MAX */
	uint32_t window_ms;
	uint32_t term_ms;		/* from SIGTERM to SIGKILL */
	uint32_t grace_ms;		/* from a start to the first byte */
} cl_super_values;

extern const cl_super_values cl_super_design;

/* One child of the table. */
typedef struct cl_super_spec {
	const char *name;
	char *const *argv;		/* argv[0] is the program's path, taken as it is: no search, no shell */
	uint32_t silent_ms;		/* 0: no heartbeat */
} cl_super_spec;

/* The states of a child's life, and what has to be done about it. */
#define CL_SUPER_WAITING 0		/* for its next start, the first one too */
#define CL_SUPER_RUNNING 1
#define CL_SUPER_TERMED 2		/* sent SIGTERM */
#define CL_SUPER_KILLED 3		/* sent SIGKILL */
#define CL_SUPER_DOWN 4			/* its budget is spent */
#define CL_SUPER_STOPPED 5
#define CL_SUPER_DO_NOTHING 0
#define CL_SUPER_DO_START 1
#define CL_SUPER_DO_TERM 2
#define CL_SUPER_DO_KILL 3
#define CL_SUPER_NEVER UINT64_MAX

typedef struct cl_super_life {
	uint32_t silent_ms;
	uint8_t state;
	uint8_t stopping;
	uint8_t beaten;				/* a byte came since the last start */
	uint8_t backoff;			/* which back-off is next */
	uint64_t starts;			/* how many were made */
	uint64_t start_ms[CL_SUPER_STARTS_MAX];	/* when, the last ones, start n at n % the budget */
	uint64_t heard_ms;			/* the last start or byte */
	uint64_t due_ms;			/* WAITING: the next start; TERMED: SIGKILL */
} cl_super_life;

/* A child to be started at now_ms. */
void cl_super_life_init(cl_super_life *life, uint32_t silent_ms, uint64_t now_ms);
/* What is due at now_ms: CL_SUPER_DO_*. After DO_START the caller calls cl_super_started, worked the start or not. */
int cl_super_tick(cl_super_life *life, const cl_super_values *v, uint64_t now_ms);
void cl_super_started(cl_super_life *life, const cl_super_values *v, uint64_t now_ms);
/* A byte or more came. */
void cl_super_beat(cl_super_life *life, uint64_t now_ms);
/* The child has ended and was reaped, or its start did not work. */
void cl_super_exited(cl_super_life *life, const cl_super_values *v, uint64_t now_ms);
/* The supervisor stops: DO_TERM when the child has to be sent it. */
int cl_super_stop(cl_super_life *life, const cl_super_values *v, uint64_t now_ms);
/* When cl_super_tick next has something to do; CL_SUPER_NEVER when only an event changes anything. */
uint64_t cl_super_deadline(const cl_super_life *life, const cl_super_values *v);

/*
 * The command line without the program's name: one or more groups `--child NAME [--heartbeat MS] -- PATH [ARG...] ;`,
 * at most max, into specs. NAME is 1 to CL_SUPER_NAME_MAX of A-Z a-z 0-9 _ - and no other group's; MS is
 * 1..CL_SUPER_SILENT_MAX_MS; PATH holds a `/`. Each `;` in argv becomes the NULL that ends its group's argv. Returns
 * the number of groups, or -1 after one line on stderr.
 */
int cl_super_parse(int argc, char **argv, cl_super_spec *specs, int max);

/*
 * Run the n children (1..CL_SUPER_CHILDREN_MAX) until a stop (0) or until none is left (1; also when the supervisor's
 * own pipe, clock or poll() fails, after a line and after its children are ended). It sets the process's handlers of
 * SIGTERM, SIGINT, SIGHUP and SIGCHLD, ignores SIGPIPE, and marks every inherited descriptor above 2 close-on-exec.
 */
int cl_super_run(const cl_super_values *v, const cl_super_spec *specs, int n);
/* The same with THE SIGN at path sign, 1 to CL_SUPER_SIGN_MAX characters; NULL is none. */
int cl_super_run_signed(const cl_super_values *v, const cl_super_spec *specs, int n, const char *sign);

#endif /* CL_SUPER_H */
