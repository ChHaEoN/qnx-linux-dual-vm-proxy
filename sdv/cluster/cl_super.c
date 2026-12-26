/*
 * cl_super.c -- the cluster's supervisor (sdv/cluster; the rules are in cl_super.h).
 *
 * POSIX only, one thread: poll() on the heartbeat pipes and on a pipe the signal handlers write to, and the one clock
 * read (CLOCK_MONOTONIC). The first part, a child's life, makes no system call. Integers only. The one call beyond
 * POSIX is Linux's prctl(), in run_child().
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/prctl.h>
#endif

#include "cl_super.h"

#define SUPER_EXEC_FAILED 127
#define SUPER_FD_SCAN_MAX 65536		/* inherited descriptors are looked for below this */
#define SUPER_POLL_MAX_MS 60000

const cl_super_values cl_super_design = { { 500, 1000, 2000 }, 10, 60000, 500, 5000 };

/* ------------------------------------------------------------ a child's life */

void cl_super_life_init(cl_super_life *life, uint32_t silent_ms, uint64_t now_ms)
{
	memset(life, 0, sizeof *life);
	life->silent_ms = silent_ms;
	life->state = CL_SUPER_WAITING;
	life->due_ms = now_ms;
}

uint64_t cl_super_deadline(const cl_super_life *life, const cl_super_values *v)
{
	if (life->state == CL_SUPER_WAITING || life->state == CL_SUPER_TERMED)
		return life->due_ms;
	if (life->state == CL_SUPER_RUNNING && life->silent_ms != 0)
		return life->heard_ms + (life->beaten ? life->silent_ms : v->grace_ms);
	return CL_SUPER_NEVER;
}

static int term(cl_super_life *life, const cl_super_values *v, uint64_t now_ms)
{
	life->state = CL_SUPER_TERMED;
	life->due_ms = now_ms + v->term_ms;
	return CL_SUPER_DO_TERM;
}

int cl_super_tick(cl_super_life *life, const cl_super_values *v, uint64_t now_ms)
{
	if (now_ms < cl_super_deadline(life, v))
		return CL_SUPER_DO_NOTHING;
	switch (life->state) {
	case CL_SUPER_WAITING:
		return CL_SUPER_DO_START;
	case CL_SUPER_RUNNING:
		return term(life, v, now_ms);
	case CL_SUPER_TERMED:
		life->state = CL_SUPER_KILLED;
		return CL_SUPER_DO_KILL;
	default:
		return CL_SUPER_DO_NOTHING;
	}
}

void cl_super_started(cl_super_life *life, const cl_super_values *v, uint64_t now_ms)
{
	life->start_ms[life->starts % (uint64_t)v->starts] = now_ms;
	life->starts++;
	life->state = CL_SUPER_RUNNING;
	life->beaten = 0;
	life->heard_ms = now_ms;
}

void cl_super_beat(cl_super_life *life, uint64_t now_ms)
{
	life->beaten = 1;
	life->heard_ms = now_ms;
}

void cl_super_exited(cl_super_life *life, const cl_super_values *v, uint64_t now_ms)
{
	uint64_t last = life->start_ms[(life->starts - 1) % (uint64_t)v->starts];

	if (life->stopping) {
		life->state = CL_SUPER_STOPPED;
		return;
	}
	if (now_ms - last >= v->window_ms)
		life->backoff = 0;
	life->due_ms = now_ms + v->backoff_ms[life->backoff];
	if (life->backoff < CL_SUPER_BACKOFFS - 1)
		life->backoff++;
	/* The place of the next start holds the oldest of the last v->starts ones. */
	if (life->starts >= (uint64_t)v->starts &&
	    life->due_ms - life->start_ms[life->starts % (uint64_t)v->starts] < v->window_ms)
		life->state = CL_SUPER_DOWN;
	else
		life->state = CL_SUPER_WAITING;
}

int cl_super_stop(cl_super_life *life, const cl_super_values *v, uint64_t now_ms)
{
	life->stopping = 1;
	if (life->state == CL_SUPER_WAITING)
		life->state = CL_SUPER_STOPPED;
	if (life->state == CL_SUPER_RUNNING)
		return term(life, v, now_ms);
	return CL_SUPER_DO_NOTHING;
}

/* ------------------------------------------------------------ the command line */

static int refuse(const char *why)
{
	fprintf(stderr, "cl-super: %s\n", why);
	return -1;
}

static int name_ok(const char *s)
{
	static const char may[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-";
	size_t n = strlen(s);

	return n >= 1 && n <= CL_SUPER_NAME_MAX && strspn(s, may) == n;
}

/* A decimal number 1..max, or 0 for anything else. */
static uint32_t number(const char *s, uint32_t max)
{
	uint32_t n = 0;

	if (!*s)
		return 0;
	for (; *s; s++) {
		if (*s < '0' || *s > '9')
			return 0;
		n = n * 10 + (uint32_t)(*s - '0');
		if (n > max)
			return 0;
	}
	return n;
}

int cl_super_parse(int argc, char **argv, cl_super_spec *specs, int max)
{
	int i = 0, j, n = 0;

	if (argc < 1)
		return refuse("no child is given");
	while (i < argc) {
		cl_super_spec *s = &specs[n];

		if (strcmp(argv[i], "--child") != 0)
			return refuse("a group begins with --child");
		if (n == max)
			return refuse("too many children");
		if (i + 1 >= argc || !name_ok(argv[i + 1]))
			return refuse("--child takes a name of letters, digits, _ and -");
		s->name = argv[i + 1];
		s->silent_ms = 0;
		for (j = 0; j < n; j++)
			if (strcmp(specs[j].name, s->name) == 0)
				return refuse("two children have one name");
		i += 2;
		if (i < argc && strcmp(argv[i], "--heartbeat") == 0) {
			s->silent_ms = i + 1 < argc ? number(argv[i + 1], CL_SUPER_SILENT_MAX_MS) : 0;
			if (s->silent_ms == 0)
				return refuse("--heartbeat takes a number of ms in its range");
			i += 2;
		}
		if (i >= argc || strcmp(argv[i], "--") != 0)
			return refuse("a child's command begins after --");
		i++;
		for (j = i; j < argc && strcmp(argv[j], ";") != 0; j++)
			;
		if (j >= argc)
			return refuse("a child's command ends with ;");
		argv[j] = NULL;
		s->argv = &argv[i];
		if (j == i || !strchr(argv[i], '/'))
			return refuse("a child's command is a path with a /");
		i = j + 1;
		n++;
	}
	return n;
}

/* ------------------------------------------------------------ the children */

typedef struct child {
	const cl_super_spec *spec;
	cl_super_life life;
	pid_t pid;		/* 0: none */
	int fd;			/* the heartbeat pipe's read end, -1: none */
	int silent;		/* it was ended for its silence */
	char last[96];		/* how it ended when it was given up */
} child;

static volatile sig_atomic_t stop_flag;
static int wake_pipe[2] = { -1, -1 };

static void wake(void)
{
	int e = errno;
	ssize_t r = write(wake_pipe[1], "", 1);	/* a full pipe wakes poll() as well */

	(void)r;
	errno = e;
}

static void on_stop(int sig)
{
	(void)sig;
	stop_flag = 1;
	wake();
}

static void on_child(int sig)
{
	(void)sig;
	wake();
}

static int mono_ms(uint64_t *ms)
{
	struct timespec ts;

	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
		return -1;
	*ms = (uint64_t)ts.tv_sec * 1000 + (uint64_t)(ts.tv_nsec / 1000000);
	return 0;
}

static int set_flag(int fd, int get, int set, int flag)
{
	int fl = fcntl(fd, get);

	return fl < 0 || fcntl(fd, set, fl | flag) < 0 ? -1 : 0;
}

/* A pipe whose ends are close-on-exec and do not block. 0, or -1 with both closed. */
static int open_pipe(int p[2])
{
	int i;

	if (pipe(p) != 0) {
		p[0] = p[1] = -1;
		return -1;
	}
	for (i = 0; i < 2; i++)
		if (set_flag(p[i], F_GETFD, F_SETFD, FD_CLOEXEC) != 0 ||
		    set_flag(p[i], F_GETFL, F_SETFL, O_NONBLOCK) != 0) {
			close(p[0]);
			close(p[1]);
			p[0] = p[1] = -1;
			return -1;
		}
	return 0;
}

static void handle(int sig, void (*handler)(int))
{
	struct sigaction sa;

	memset(&sa, 0, sizeof sa);
	sa.sa_handler = handler;
	sigemptyset(&sa.sa_mask);
	sigaction(sig, &sa, NULL);
}

/*
 * In the new child, with every signal blocked: the signals as a program expects them, the heartbeat's end at its place,
 * and the program. Every other descriptor above 2 is close-on-exec. super is the supervisor's process: on Linux the
 * kernel kills the child when that ends, and a child whose supervisor went before the kernel was asked does not begin.
 */
static void run_child(const cl_super_spec *spec, int beat, pid_t super)
{
	static const int sigs[] = { SIGTERM, SIGINT, SIGHUP, SIGCHLD, SIGPIPE };
	sigset_t none;
	unsigned int i;

#ifdef __linux__
	if (prctl(PR_SET_PDEATHSIG, SIGKILL) != 0 || getppid() != super)
		_exit(SUPER_EXEC_FAILED);
#else
	(void)super;
#endif
	for (i = 0; i < sizeof sigs / sizeof sigs[0]; i++)
		handle(sigs[i], SIG_DFL);
	/* beat is never the heartbeat's number already: the wake pipe, opened first, or an inherited one has that. */
	if (beat >= 0 && dup2(beat, CL_SUPER_HEARTBEAT_FD) < 0)
		_exit(SUPER_EXEC_FAILED);
	sigemptyset(&none);
	sigprocmask(SIG_SETMASK, &none, NULL);
	execv(spec->argv[0], spec->argv);
	_exit(SUPER_EXEC_FAILED);
}

static void ended(child *c, const cl_super_values *v, uint64_t now, const char *cause, int code)
{
	const char *quiet = c->silent ? "no heartbeat, " : "";

	if (c->fd >= 0)
		close(c->fd);
	c->fd = -1;
	c->pid = 0;
	c->silent = 0;
	cl_super_exited(&c->life, v, now);
	if (c->life.state == CL_SUPER_DOWN) {
		snprintf(c->last, sizeof c->last, "%s%s %d; down: %d starts in %lu ms are spent", quiet, cause, code,
			v->starts, (unsigned long)v->window_ms);
		fprintf(stderr, "cl-super: %s: %s\n", c->spec->name, c->last);
	} else if (c->life.state == CL_SUPER_WAITING)
		fprintf(stderr, "cl-super: %s: %s%s %d; start %llu in %llu ms\n", c->spec->name, quiet, cause, code,
			(unsigned long long)(c->life.starts + 1), (unsigned long long)(c->life.due_ms - now));
}

static void start(child *c, const cl_super_values *v, uint64_t now)
{
	int p[2] = { -1, -1 };
	sigset_t all, old;
	pid_t super = getpid();
	int e;

	cl_super_started(&c->life, v, now);
	if (c->spec->silent_ms != 0 && open_pipe(p) != 0) {
		ended(c, v, now, "no pipe, error", errno);
		return;
	}
	/* Blocked over the fork: a signal before the child's exec must not run the supervisor's handler there. */
	sigfillset(&all);
	sigprocmask(SIG_BLOCK, &all, &old);
	c->pid = fork();
	e = errno;
	if (c->pid == 0)
		run_child(c->spec, p[1], super);
	sigprocmask(SIG_SETMASK, &old, NULL);
	c->fd = p[0];
	if (p[1] >= 0)
		close(p[1]);
	if (c->pid < 0)
		ended(c, v, now, "no process, error", e);
}

/* Take what came on the heartbeat pipe, at most one buffer: a child that floods it holds nobody up. */
static void hear(child *c, uint64_t now)
{
	char buf[4096];
	ssize_t r;

	if (c->fd < 0)
		return;
	r = read(c->fd, buf, sizeof buf);
	if (r > 0) {
		cl_super_beat(&c->life, now);
	} else if (r == 0) {		/* its end is closed: nothing can come, and poll() would return at once */
		close(c->fd);
		c->fd = -1;
	}
}

/* Reap the child if it has ended. Its own pid only. */
static void reap(child *c, const cl_super_values *v, uint64_t now)
{
	int st;
	pid_t r;

	if (c->pid <= 0)
		return;
	r = waitpid(c->pid, &st, WNOHANG);
	if (r == 0 || (r < 0 && errno == EINTR))
		return;
	if (r < 0)
		ended(c, v, now, "lost, error", errno);
	else if (WIFSIGNALED(st))
		ended(c, v, now, "signal", WTERMSIG(st));
	else if (WIFEXITED(st))
		ended(c, v, now, "exit", WEXITSTATUS(st));
}

/* A signal goes to a child that was made, never to kill(0, ...) or kill(-1, ...). */
static void act(child *c, const cl_super_values *v, int what, uint64_t now)
{
	if (what == CL_SUPER_DO_START)
		start(c, v, now);
	else if (what == CL_SUPER_DO_TERM && c->pid > 0)
		kill(c->pid, SIGTERM);
	else if (what == CL_SUPER_DO_KILL && c->pid > 0)
		kill(c->pid, SIGKILL);
}

/* Descriptors 0, 1 and 2 open, so that no pipe becomes one of them, and those above them not for the children. */
static int own_descriptors(void)
{
	long max = sysconf(_SC_OPEN_MAX);
	int fd;

	do
		fd = open("/dev/null", O_RDWR);
	while (fd >= 0 && fd <= 2);
	if (fd < 0)
		return -1;
	close(fd);
	if (max < 0 || max > SUPER_FD_SCAN_MAX)
		max = SUPER_FD_SCAN_MAX;
	for (fd = 3; fd < (int)max; fd++)
		(void)set_flag(fd, F_GETFD, F_SETFD, FD_CLOEXEC);
	return 0;
}

static int setup(uint64_t *now)
{
	sigset_t none;

	stop_flag = 0;
	if (own_descriptors() != 0 || open_pipe(wake_pipe) != 0 || mono_ms(now) != 0)
		return -1;
	handle(SIGPIPE, SIG_IGN);	/* a reader of the log that goes away ends no cluster */
	handle(SIGCHLD, on_child);
	handle(SIGTERM, on_stop);
	handle(SIGINT, on_stop);
	handle(SIGHUP, on_stop);
	sigemptyset(&none);		/* a mask is inherited, and one could hold these signals back */
	sigprocmask(SIG_SETMASK, &none, NULL);
	return 0;
}

/* Wait for a signal, a heartbeat, the next deadline or until. 0, or -1 when poll() cannot. */
static int wait_for_any(const child *c, int n, const cl_super_values *v, uint64_t now, uint64_t until)
{
	struct pollfd fds[CL_SUPER_CHILDREN_MAX + 1];
	uint64_t wait = until > now && until - now < SUPER_POLL_MAX_MS ? until - now : SUPER_POLL_MAX_MS;
	char buf[64];
	int i;

	fds[0].fd = wake_pipe[0];
	fds[0].events = POLLIN;
	for (i = 0; i < n; i++) {
		uint64_t due = cl_super_deadline(&c[i].life, v);

		if (due <= now)
			wait = 0;
		else if (due - now < wait)
			wait = due - now;
		fds[i + 1].fd = c[i].fd;	/* poll() passes over a -1 */
		fds[i + 1].events = POLLIN;
	}
	if (poll(fds, (nfds_t)n + 1, (int)wait) < 0 && errno != EINTR)
		return -1;
	while (read(wake_pipe[0], buf, sizeof buf) == (ssize_t)sizeof buf)
		;
	return 0;
}

static int any_left(const child *c, int n)
{
	int i;

	for (i = 0; i < n; i++)
		if (c[i].life.state != CL_SUPER_DOWN && c[i].life.state != CL_SUPER_STOPPED)
			return 1;
	return 0;
}

/* ------------------------------------------------------------ the sign */

typedef struct sign {
	const char *path;	/* NULL: none is kept */
	int there;		/* the file may be there */
	int down;		/* how many children it was last written for */
} sign;

/* The file with a line for each child that is given up, whole or not at all. */
static int sign_write(const sign *s, const child *c, int n)
{
	char part[CL_SUPER_SIGN_MAX + 8];
	int i, bad = 0;
	FILE *f;

	snprintf(part, sizeof part, "%s.new", s->path);
	f = fopen(part, "w");
	if (!f)
		return -1;
	for (i = 0; i < n; i++)
		if (c[i].life.state == CL_SUPER_DOWN)
			bad |= fprintf(f, "%s: %s\n", c[i].spec->name, c[i].last) < 0;
	bad |= fclose(f) != 0;
	return bad || rename(part, s->path) != 0 ? -1 : 0;
}

/* Keep the sign as the children are now. When it is next due to go, or CL_SUPER_NEVER. */
static uint64_t sign_keep(sign *s, const child *c, int n, const cl_super_values *v, uint64_t now)
{
	uint64_t last = 0;
	int i, down = 0, running = 0;

	if (!s->path)
		return CL_SUPER_NEVER;
	for (i = 0; i < n; i++) {
		const cl_super_life *l = &c[i].life;

		down += l->state == CL_SUPER_DOWN;
		running += l->state == CL_SUPER_RUNNING;
		if (l->starts != 0 && l->start_ms[(l->starts - 1) % (uint64_t)v->starts] > last)
			last = l->start_ms[(l->starts - 1) % (uint64_t)v->starts];
	}
	if (down > s->down) {
		s->down = down;
		s->there = 1;
		if (sign_write(s, c, n) != 0)
			fprintf(stderr, "cl-super: the sign is not written, error %d\n", errno);
	}
	if (!s->there || running < n)
		return CL_SUPER_NEVER;
	if (now < last + v->window_ms)
		return last + v->window_ms;
	(void)unlink(s->path);
	s->there = 0;
	return CL_SUPER_NEVER;
}

int cl_super_run(const cl_super_values *v, const cl_super_spec *specs, int n)
{
	return cl_super_run_signed(v, specs, n, NULL);
}

int cl_super_run_signed(const cl_super_values *v, const cl_super_spec *specs, int n, const char *path)
{
	sign s = { path, 1, 0 };	/* one left by the supervisor before */
	uint64_t due;
	child c[CL_SUPER_CHILDREN_MAX];
	uint64_t now;
	int i, w, stopping = 0, failed = 0;

	if (n < 1 || n > CL_SUPER_CHILDREN_MAX || v->starts < 1 || v->starts > CL_SUPER_STARTS_MAX ||
	    setup(&now) != 0) {
		fprintf(stderr, "cl-super: cannot be set up\n");
		return 1;
	}
	memset(c, 0, sizeof c);
	for (i = 0; i < n; i++) {
		c[i].spec = &specs[i];
		c[i].fd = -1;
		cl_super_life_init(&c[i].life, specs[i].silent_ms, now);
	}
	for (;;) {
		if ((stop_flag || failed) && !stopping) {
			stopping = 1;
			for (i = 0; i < n; i++)
				act(&c[i], v, cl_super_stop(&c[i].life, v, now), now);
		}
		for (i = 0; i < n; i++) {
			int what = cl_super_tick(&c[i].life, v, now);

			if (what == CL_SUPER_DO_TERM)
				c[i].silent = 1;
			act(&c[i], v, what, now);
		}
		due = sign_keep(&s, c, n, v, now);
		if (!any_left(c, n))
			break;
		w = wait_for_any(c, n, v, now, due);
		if ((mono_ms(&now) != 0 || w != 0) && !failed) {	/* the clock is read when poll() failed too */
			fprintf(stderr, "cl-super: cannot wait for its children, error %d\n", errno);
			failed = 1;
		}
		/* What came before now is heard before the silence at now is judged, and an end before either. */
		for (i = 0; i < n; i++) {
			hear(&c[i], now);
			reap(&c[i], v, now);
		}
	}
	handle(SIGCHLD, SIG_DFL);
	return stopping && !failed ? 0 : 1;
}
