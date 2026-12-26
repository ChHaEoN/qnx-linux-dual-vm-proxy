/*
 * cl_layer.c -- the cluster's two layers (cl_layer.h).
 */
#define _POSIX_C_SOURCE 200809L

#include "cl_layer.h"

#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include "cl_mode.h"
#include "cl_r2.h"

int cl_layer_step(cl_layer *l, int readable, uint32_t count, uint64_t now_ms)
{
	if (!readable || (l->seen && now_ms < l->changed_ms)) {	/* no count, or a clock that ran back: from the start */
		memset(l, 0, sizeof *l);
		return 0;
	}
	if (!l->seen) {
		l->seen = 1;
		l->last = count;
		l->changed_ms = now_ms;
		return 0;
	}
	if (now_ms - l->changed_ms >= CL_LAYER_SILENT_MS) {
		l->moving = 0;
		l->open = 0;
	}
	if (count != l->last) {
		l->last = count;
		l->changed_ms = now_ms;
		if (!l->moving) {
			l->moving = 1;
			l->moving_ms = now_ms;
		}
	}
	if (l->moving && now_ms - l->moving_ms >= CL_LAYER_HOLD_MS)
		l->open = 1;
	return l->open;
}

/* a and b are further apart than CL-E05's tolerance at the speed at. */
static int beyond(int32_t a, int32_t b, int32_t at)
{
	int64_t d = a > b ? (int64_t)a - b : (int64_t)b - a;

	return d * 100 > (int64_t)CL_MODE_E05_TOL_KMH10 * 100 + (int64_t)CL_MODE_E05_TOL_PCT * at;
}

/* The two made the same change of speed, one a little later: cl_layer.h, the second rule's last point. */
static int late_only(const cl_match *m, int32_t shown, int32_t street)
{
	return m->left && m->together_ms - m->left_ms <= CL_LAYER_LATE_MS && beyond(m->was, shown, m->was) &&
		beyond(m->street_was, street, m->street_was);
}

int cl_match_step(cl_match *m, int known, int32_t shown, int32_t street, uint64_t now_ms)
{
	if ((m->apart && now_ms < m->apart_ms) || (m->together && now_ms < m->together_ms) || (m->lost && now_ms < m->lost_ms))
		memset(m, 0, sizeof *m);		/* a clock that ran back: from the start */
	if (!known) {
		if (!m->lost) {
			m->lost = 1;
			m->lost_ms = now_ms;
		}
		if (now_ms - m->lost_ms >= CL_LAYER_APART_MS)
			m->step = m->apart = m->together = m->left = 0;
		return m->step;
	}
	m->lost = 0;
	if (beyond(shown, street, shown)) {
		if (shown - street > CL_LAYER_LATE_KMH10 || street - shown > CL_LAYER_LATE_KMH10)
			m->left = 0;
		if (!m->apart) {
			m->apart = 1;
			m->apart_ms = now_ms;
		}
		if (now_ms - m->apart_ms >= CL_LAYER_APART_MS) {
			if (m->step)
				m->left_ms = m->apart_ms;
			m->step = m->together = 0;
			m->doubt = 1;
		}
		return m->step;
	}
	m->apart = 0;
	if (!m->together) {
		m->together = 1;
		m->together_ms = now_ms;
		m->lo = m->hi = shown;
	}
	m->lo = shown < m->lo ? shown : m->lo;
	m->hi = shown > m->hi ? shown : m->hi;
	if (now_ms - m->together_ms >= CL_LAYER_HOLD_MS && (!m->doubt || beyond(m->lo, m->hi, m->hi) || late_only(m, shown, street))) {
		m->step = 1;
		m->doubt = 0;
	}
	if (m->step) {
		m->left = 1;
		m->was = shown;
		m->street_was = street;
	}
	return m->step;
}

int cl_layer_args(int *argc, char **argv)
{
	static const char *const name[] = { "cpu", "gpu", "none" };
	int i, k, n = 1, scene = -1, v2 = 0;

	for (i = 1; i < *argc; i++) {
		if (strcmp(argv[i], "--scene") != 0) {
			v2 |= strcmp(argv[i], "--renderer") == 0 && i + 1 < *argc && strcmp(argv[i + 1], "v2") == 0;
			argv[n++] = argv[i];
			continue;
		}
		for (k = 0; k < 3 && (i + 1 >= *argc || strcmp(argv[i + 1], name[k]) != 0); k++)
			;
		if (k == 3 || scene >= 0) {
			fprintf(stderr, "qnx-cluster: --scene: once, cpu, gpu or none\n");
			return -1;
		}
		scene = k;
		i++;
	}
	if (scene > CL_SCENE_CPU && !v2) {
		fprintf(stderr, "qnx-cluster: --scene gpu and none are taken with --renderer v2 only\n");
		return -1;
	}
	argv[n] = NULL;
	*argc = n;
	return scene < 0 ? CL_SCENE_CPU : scene;
}

static void *word_at(int fd, int prot)
{
	void *p = mmap(NULL, sizeof(uint32_t), prot, MAP_SHARED, fd, 0);

	return p == MAP_FAILED ? NULL : p;
}

/* p, with its object kept open in *keep or closed. */
static void *done(void *p, int fd, int *keep)
{
	if (p && keep)
		*keep = fd;
	else
		close(fd);
	return p;
}

int cl_layer_there(int fd)
{
	struct stat st;

	return fstat(fd, &st) == 0 && st.st_size >= (off_t)sizeof(uint32_t);
}

volatile uint32_t *cl_layer_make(const char *name, int *keep)
{
	void *p = NULL;
	int fd = shm_open(name, O_RDWR | O_CREAT, 0600);

	if (fd < 0)
		return NULL;
	if (ftruncate(fd, (off_t)sizeof(uint32_t)) == 0)
		p = word_at(fd, PROT_READ | PROT_WRITE);
	return done(p, fd, keep);
}

volatile uint32_t *cl_layer_held(const char *name, volatile uint32_t *word, int *fd)
{
	if (cl_layer_there(*fd))
		return word;
	(void)munmap((void *)(uintptr_t)word, sizeof(uint32_t));
	close(*fd);
	*fd = -1;
	return cl_layer_make(name, fd);
}

const volatile uint32_t *cl_layer_find(const char *name, int *keep)
{
	void *p = NULL;
	int fd = shm_open(name, O_RDONLY, 0);

	if (fd < 0)
		return NULL;
	if (cl_layer_there(fd))
		p = word_at(fd, PROT_READ);
	return done(p, fd, keep);
}

uint32_t cl_layer_load(const volatile uint32_t *word)
{
	return __atomic_load_n(word, __ATOMIC_ACQUIRE);
}

void cl_layer_store(volatile uint32_t *word, uint32_t value)
{
	__atomic_store_n(word, value, __ATOMIC_RELEASE);
}

uint32_t cl_layer_layout(int anim_q)
{
	return CL_LAYER_LAYOUT_SET | (uint32_t)anim_q;
}

int cl_layer_anim(uint32_t word, int *anim_q)
{
	uint32_t v = word & 0xFFFFFFu;

	if ((word & 0xFF000000u) != CL_LAYER_LAYOUT_SET || v > CL_R2_ANIM_ONE)
		return -1;
	*anim_q = (int)v;
	return 0;
}

uint32_t cl_layer_speed(int32_t cms)
{
	int64_t v = cms < 0 ? -(int64_t)cms : cms;

	v = (v * 36 + 50) / 100;
	return CL_LAYER_SPEED_SET | (uint32_t)(v < 0xFFFFFF ? v : 0xFFFFFF);
}

int cl_layer_kmh10(uint32_t word, int32_t *kmh10)
{
	if ((word & 0xFF000000u) != CL_LAYER_SPEED_SET)
		return -1;
	*kmh10 = (int32_t)(word & 0xFFFFFFu);
	return 0;
}
