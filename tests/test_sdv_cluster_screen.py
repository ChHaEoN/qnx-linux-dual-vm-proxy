"""qnx-cluster's Screen half (sdv/cluster/qnx_cluster.c), built with gcc against a stand-in for Screen written here.

The stand-in has the calls qnx_cluster.c makes, names only: its numbers are this file's own. Its window has N buffers with rows
wider than the picture, hands them out in turn, and takes away every access to them while a frame is drawn, so that a frame that
reads or writes a window buffer ends the program. After each post every other buffer is filled with rubbish.

- With --scene gpu each posted picture is the whole frame, for a window of 2, 3 and 4 buffers, over whole and dirty frames, the
  street open and covered: no frame rests on what a window buffer held before. The frame buffer is one, whatever N is.
- Without it, on both routes, the frame goes into Screen's own buffer as before and no buffer of the program's own is made.
- The program frees its buffer at its end, and one that cannot be had ends it before a frame.

What this does NOT show: Screen itself, how fast its buffers are read, or the board.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLUSTER = REPO / "sdv" / "cluster"
SOURCES = ("cl_app.c", "cl_step.c", "cl_feed.c", "cl_render.c", "cl_link.c", "cl_r2.c", "cl_r2_static.c", "cl_budget.c",
           "cl_show.c", "cl_net.c", "cl_layer.c", "cl_mode.c", "cl_backup.c", "../score/cl_load.c")

HYP_H = """
#include <sys/types.h>
struct hyp_shm;
struct hyp_shm *hyp_shm_create(unsigned flags);
int hyp_shm_attach_ext(struct hyp_shm *h, const char *name, unsigned pages, int a, int b, int c, void *d, int mode, gid_t gid);
void *hyp_shm_data(struct hyp_shm *h);
unsigned hyp_shm_size(struct hyp_shm *h);
"""

SCREEN_H = """
typedef struct st_ctx *screen_context_t;
typedef struct st_win *screen_window_t;
typedef struct st_pix *screen_pixmap_t;
typedef struct st_buf *screen_buffer_t;
enum { SCREEN_APPLICATION_CONTEXT = 1, SCREEN_PROPERTY_FORMAT, SCREEN_PROPERTY_USAGE, SCREEN_PROPERTY_BUFFER_SIZE,
       SCREEN_PROPERTY_RENDER_BUFFERS, SCREEN_PROPERTY_POINTER, SCREEN_PROPERTY_STRIDE, SCREEN_PROPERTY_TRANSPARENCY,
       SCREEN_PROPERTY_ZORDER, SCREEN_FORMAT_RGBX8888, SCREEN_FORMAT_RGBA8888, SCREEN_TRANSPARENCY_SOURCE_OVER,
       SCREEN_WAIT_IDLE, SCREEN_USAGE_WRITE = 64, SCREEN_USAGE_NATIVE = 128 };
int screen_create_context(screen_context_t *c, int flags);
int screen_create_window(screen_window_t *w, screen_context_t c);
int screen_create_window_buffers(screen_window_t w, int n);
int screen_post_window(screen_window_t w, screen_buffer_t b, int n, const int *rects, int flags);
int screen_create_pixmap(screen_pixmap_t *p, screen_context_t c);
int screen_create_pixmap_buffer(screen_pixmap_t p);
int screen_blit(screen_context_t c, screen_buffer_t to, screen_buffer_t from, const int *attribs);
int screen_set_window_property_iv(screen_window_t w, int name, const int *v);
int screen_get_window_property_iv(screen_window_t w, int name, int *v);
int screen_get_window_property_pv(screen_window_t w, int name, void **v);
int screen_set_pixmap_property_iv(screen_pixmap_t p, int name, const int *v);
int screen_get_pixmap_property_pv(screen_pixmap_t p, int name, void **v);
int screen_get_buffer_property_iv(screen_buffer_t b, int name, int *v);
int screen_get_buffer_property_pv(screen_buffer_t b, int name, void **v);
"""

DRIVER_C = r"""
#define _GNU_SOURCE
#define main back_main
#include "qnx_cluster.c"
#undef main
#include <signal.h>
#include <sys/mman.h>
#include "cl_budget.h"

#define PAD 48
#define MOST 4

struct st_buf { uint32_t *px; size_t bytes; } bufs[MOST], pixbuf;
struct st_win { int n, now, posts; } win;
static int width, height, stop_after, no_memory;
static uint32_t posted[1920 * 1080];

static void lock(int on)
{
	int i;

	for (i = 0; i < win.n; i++)
		if (mprotect(bufs[i].px, bufs[i].bytes, on ? PROT_NONE : PROT_READ | PROT_WRITE) != 0)
			exit(90);
}

int screen_create_context(screen_context_t *c, int flags) { (void)c; (void)flags; return 0; }
int screen_create_window(screen_window_t *w, screen_context_t c) { (void)c; *w = &win; return 0; }
static void make(struct st_buf *b)
{
	b->bytes = (size_t)(width + PAD) * (size_t)height * 4u;
	b->px = mmap(NULL, b->bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (b->px == MAP_FAILED)
		exit(91);
	memset(b->px, 0xA5, b->bytes);
}
int screen_create_window_buffers(screen_window_t w, int n)
{
	int i;

	if (!w->n)
		w->n = n;	/* unless the driver asked for another number */
	for (i = 0; i < w->n; i++)
		make(&bufs[i]);
	return 0;
}
int screen_post_window(screen_window_t w, screen_buffer_t b, int n, const int *r, int flags)
{
	int i, y;

	(void)flags;
	if (b != &bufs[w->now] || n != 1 || r[0] || r[1] || r[2] != width || r[3] != height)
		exit(92);
	for (y = 0; y < height; y++)
		memcpy(posted + y * width, b->px + y * (width + PAD), (size_t)width * 4u);
	for (i = 0; i < w->n; i++)
		if (i != w->now)
			memset(bufs[i].px, 0x5A, bufs[i].bytes);
	w->now = (w->now + 1) % w->n;
	if (++w->posts == stop_after)
		raise(SIGTERM);
	return 0;
}
int screen_create_pixmap(screen_pixmap_t *p, screen_context_t c) { (void)c; *p = (screen_pixmap_t)&pixbuf; return 0; }
int screen_create_pixmap_buffer(screen_pixmap_t p) { (void)p; make(&pixbuf); return 0; }
int screen_blit(screen_context_t c, screen_buffer_t to, screen_buffer_t from, const int *a)
{
	(void)c;
	(void)a;
	memcpy(to->px, from->px, to->bytes);
	return 0;
}
int screen_set_window_property_iv(screen_window_t w, int name, const int *v)
{
	(void)w;
	if (name == SCREEN_PROPERTY_BUFFER_SIZE) {
		width = v[0];
		height = v[1];
	}
	return 0;
}
int screen_get_window_property_iv(screen_window_t w, int name, int *v) { (void)w; (void)name; v[0] = 1920; v[1] = 1080; return 0; }
int screen_get_window_property_pv(screen_window_t w, int name, void **v) { (void)name; v[0] = &bufs[w->now]; return 0; }
int screen_set_pixmap_property_iv(screen_pixmap_t p, int name, const int *v) { (void)p; (void)name; (void)v; return 0; }
int screen_get_pixmap_property_pv(screen_pixmap_t p, int name, void **v) { (void)p; (void)name; v[0] = &pixbuf; return 0; }
int screen_get_buffer_property_iv(screen_buffer_t b, int name, int *v)
{
	(void)b;
	if (name == SCREEN_PROPERTY_STRIDE) {
		v[0] = (width + PAD) * 4;
	} else {
		v[0] = width;
		v[1] = height;
	}
	return 0;
}
int screen_get_buffer_property_pv(screen_buffer_t b, int name, void **v) { (void)name; v[0] = b->px; return 0; }
struct hyp_shm *hyp_shm_create(unsigned f) { (void)f; return NULL; }
int hyp_shm_attach_ext(struct hyp_shm *h, const char *n, unsigned p, int a, int b, int c, void *d, int m, gid_t g)
{ (void)h; (void)n; (void)p; (void)a; (void)b; (void)c; (void)d; (void)m; (void)g; return -1; }
void *hyp_shm_data(struct hyp_shm *h) { (void)h; return NULL; }
unsigned hyp_shm_size(struct hyp_shm *h) { (void)h; return 0; }

void *__real_calloc(size_t n, size_t size);
void *__wrap_calloc(size_t n, size_t size) { return no_memory && n == 1920 * 1080 ? NULL : __real_calloc(n, size); }

/* Any free port of the loopback, so that no other test's socket is met. */
int __real_bind(int fd, const struct sockaddr *a, socklen_t n);
int __wrap_bind(int fd, const struct sockaddr *a, socklen_t n)
{
	struct sockaddr_in in = *(const struct sockaddr_in *)(const void *)a;

	in.sin_port = 0;
	in.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	return __real_bind(fd, (const struct sockaddr *)&in, n);
}

/* frames N: the budget's scripted frames, the street open over a part of them, each drawn while no window buffer can be
 * touched, and each post compared with the same frame drawn whole. */
static int frames(int n)
{
	cl_r2 *r = cl_r2_create(CL_R2_W, CL_R2_H, 0);
	cl_canvas whole = { malloc(sizeof posted), CL_R2_W, CL_R2_H, CL_R2_W }, c;
	const uint32_t *own;
	unsigned i, dirty = 0, wrong = 0, opened = 0;
	cl_app_display d;

	win.n = n;
	back.over = 1;
	if (!r || !whole.pixels || cl_r2_layered(r) != 0 || open_display(&d, CL_APP_ROUTE_WINDOW, 1920, 1080) != 0)
		return 93;
	own = back.own;
	for (i = 0; i < cl_budget_frames() && i < 128; i++) {
		cl_r2_rects rects;
		cl_view v;
		uint64_t t;
		int anim;

		cl_budget_script(i, &v, &t, &anim);
		cl_r2_open(r, i % 16 >= 6);
		if (d.frame(d.impl, &c) != 0)
			return 94;
		lock(1);
		if (cl_r2_frame(r, &c, &v, t, anim, 2, &rects) < 0)
			return 95;
		lock(0);
		if (d.show(d.impl) != 0)
			return 96;
		cl_r2_draw(r, &whole, &v, t, anim, 2, 1, NULL);
		wrong += memcmp(posted, whole.pixels, sizeof posted) != 0;
		dirty += rects.n > 1;
		opened += i % 16 >= 6;
		if (c.pixels != own)
			return 97;
	}
	printf("frames %u wrong %u dirty %u opened %u\n", i, wrong, dirty, opened);
	free(back.own);
	free(whole.pixels);
	cl_r2_destroy(r);
	return 0;
}

/* plain ROUTE: without the scene the canvas is Screen's own buffer */
static int plain(int route)
{
	cl_app_display d;
	cl_canvas c;

	if (open_display(&d, route, 1920, 1080) != 0 || d.frame(d.impl, &c) != 0)
		return 94;
	printf("own %d screen's %d\n", back.own != NULL,
		c.pixels == (route == CL_APP_ROUTE_PIXMAP ? pixbuf.px : bufs[0].px) && c.stride == width + PAD);
	return 0;
}

int __real_shm_open(const char *name, int flags, mode_t mode);
int __wrap_shm_open(const char *name, int flags, mode_t mode)
{
	char own[64];
	int fd;

	snprintf(own, sizeof own, "%s-test-%d", name, (int)getpid());
	fd = __real_shm_open(own, flags, mode);
	shm_unlink(own);
	return fd;
}

int main(int argc, char **argv)
{
	int r;

	if (strcmp(argv[1], "frames") == 0)
		return frames(atoi(argv[2]));
	if (strcmp(argv[1], "plain") == 0)
		return plain(strcmp(argv[2], "pixmap") == 0 ? CL_APP_ROUTE_PIXMAP : CL_APP_ROUTE_WINDOW);
	stop_after = 3;
	no_memory = strcmp(argv[1], "nomemory") == 0;
	r = back_main(argc - 1, argv + 1);
	fprintf(stderr, "exit %d posts %d freed %d corner %08x\n", r, win.posts, back.own == NULL, (unsigned)posted[0]);
	return 0;
}
"""


@pytest.fixture(scope="module")
def drv(tmp_path_factory):
    if shutil.which("gcc") is None or not sys.platform.startswith("linux"):
        if os.environ.get("SDV_REQUIRE_GEN") == "1":
            pytest.fail("needs gcc on Linux")
        pytest.skip("needs gcc on Linux: runs in WSL and in CI's tooling job")
    d = tmp_path_factory.mktemp("screen")
    (d / "screen").mkdir()
    (d / "screen" / "screen.h").write_text(SCREEN_H, encoding="ascii")
    (d / "hyp_shm.h").write_text(HYP_H, encoding="ascii")
    (d / "d.c").write_text(DRIVER_C, encoding="ascii")
    r = subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-ffp-contract=off", "-O2", "-I", str(d), "-I", str(CLUSTER),
                        "-Wl,--wrap=calloc,--wrap=bind,--wrap=shm_open", "-o", str(d / "d"), str(d / "d.c"),
                        *(str(CLUSTER / s) for s in SOURCES), "-lm", "-ldl"],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    return str(d / "d")


def run(drv, *args):
    """The words of cl_layer.h that it makes go away with it, and it writes into no running cluster's."""
    return subprocess.run([drv, *args], capture_output=True, text=True, timeout=300, check=False)


@pytest.mark.parametrize("buffers", ["2", "3", "4"])
def test_with_the_street_no_frame_touches_a_window_buffer_and_every_post_is_the_whole_frame(drv, buffers):
    r = run(drv, "frames", buffers)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    m = re.fullmatch(r"frames (\d+) wrong (\d+) dirty (\d+) opened (\d+)\n", r.stdout)
    assert m and int(m.group(2)) == 0 and int(m.group(1)) > 20 and int(m.group(3)) > 10 and int(m.group(4)) > 10, r.stdout


@pytest.mark.parametrize("route", ["window", "pixmap"])
def test_without_the_street_the_frame_goes_into_screen_s_own_buffer(drv, route):
    assert run(drv, "plain", route).stdout == "own 0 screen's 1\n"


def test_the_program_frees_its_frame_at_its_end(drv):
    r = run(drv, "qnx-cluster", "--renderer", "v2", "--scene", "gpu")
    m = re.search(r"^exit 0 posts (\d+) freed 1 corner ([0-9a-f]{8})$", r.stderr, re.M)
    assert m and int(m.group(1)) >= 3 and m.group(2) not in ("a5a5a5a5", "5a5a5a5a", "00000000"), r.stderr


def test_no_memory_for_the_frame_ends_the_program_before_a_frame(drv):
    r = run(drv, "nomemory", "--renderer", "v2", "--scene", "gpu")
    assert "qnx-cluster: no memory for the frame\n" in r.stderr and "exit 1 posts 0 freed 1 " in r.stderr, r.stderr
