/*
 * qnx_cluster.c -- qnx-cluster's QNX back end: the Screen calls and the link region's attach (sdv/cluster).
 *
 * The one file of the cluster that is not portable. It holds the Screen calls listed below, software 2D drawing into
 * Screen's own buffers, and nothing else of Screen, and hands cl_app_main (cl_app.c, which cl_app.h describes) a
 * display, every address and the feed's port 7190 for the socket, the backup source's port CL_BACKUP_PORT (7193), the
 * frame period, and for --source link the link's port CL_LINK_PORT (7192) and the attach of its region. --route picks
 * one of two routes:
 *
 *   both     screen_create_context(&ctx, SCREEN_APPLICATION_CONTEXT); screen_create_window; on the window
 *            SCREEN_PROPERTY_FORMAT SCREEN_FORMAT_RGBX8888, SCREEN_PROPERTY_USAGE SCREEN_USAGE_WRITE |
 *            SCREEN_USAGE_NATIVE and SCREEN_PROPERTY_BUFFER_SIZE the size: --size, or without it the window's own
 *            SCREEN_PROPERTY_BUFFER_SIZE, read before anything is set and taken as the display's;
 *            screen_create_window_buffers(win, 2).
 *   window   each frame: the window's SCREEN_PROPERTY_RENDER_BUFFERS, the first of them taken; its
 *            SCREEN_PROPERTY_POINTER, SCREEN_PROPERTY_STRIDE and SCREEN_PROPERTY_BUFFER_SIZE; the frame drawn there;
 *            screen_post_window(win, buf, 1, the whole buffer, 0).
 *   pixmap   once: screen_create_pixmap, the same three properties on it, screen_create_pixmap_buffer, and the
 *            pixmap's SCREEN_PROPERTY_RENDER_BUFFERS, its one buffer. Each frame: the frame drawn into the pixmap's
 *            buffer, screen_blit of the whole of it into the window's first render buffer, then screen_post_window
 *            with SCREEN_WAIT_IDLE, so that the blit has read the pixmap before the next frame writes it again.
 *
 * A buffer is drawn into only when its pointer is set and aligned for a pixel, its stride is a whole number of pixels
 * and at least the width, and its size is the size set; otherwise the frame fails and qnx-cluster exits 1, so nothing
 * is written outside a buffer. No event is read, and the context, the window and the pixmap go with the process. No
 * window size, position or z-order is set, but for --scene gpu (cl_layer.h): the window's format is then
 * SCREEN_FORMAT_RGBA8888, its SCREEN_PROPERTY_TRANSPARENCY SCREEN_TRANSPARENCY_SOURCE_OVER and its
 * SCREEN_PROPERTY_ZORDER BACK_Z_OVER, above the scene's window, and only the window route is taken. No GL library is
 * linked in either case.
 *
 * With --scene gpu the frame is drawn in one buffer of the program's own, and show() copies it whole into the window's
 * render buffer. The window's buffers are asked for to be written, and a frame reads back what it blends over, which
 * such buffers are not made for. One buffer is enough for any number of the window's,
 * since each post writes every pixel.
 * It is made with the display and freed at the end.
 *
 * THE LINK'S REGION (--source link --link shmem): the vdev-shmem region named cl-qcs1, which qnx-cluster-guest makes
 * through its factory, attached from this host by hyp_shm_create, then hyp_shm_attach_ext by the name, one page asked
 * for, with no notification channel (no poke: the host reads the region once a frame period), then hyp_shm_data for
 * the data's address and hyp_shm_size for its size. Both sizes are taken as 4 KiB pages, and cl_app.c refuses a region
 * smaller than CL_LINK_SHM_BYTES. Anything but 0 from the attach is taken as a failure. Each of the three steps that
 * can fail prints its own line, naming the step and no value. The attach has run on the Raspberry Pi 4 under the QNX
 * Hypervisor, functionally, with a guest's records drawn from the region; the sizes' unit and the region's caching
 * were not checked apart from that. The attachment is never detached and goes with the process. <hyp_shm.h> is the
 * SDP's, included at build time and never copied here.
 *
 * Built only by qcc (sdv/cluster/Makefile's qnx-cluster target: -lhyp -lscreen -lsocket -lm). The binary is
 * QNX-derived and is never committed. Nothing of the safety monitor is used.
 */
#define _POSIX_C_SOURCE 200809L

#include <netinet/in.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <unistd.h>

#include <hyp_shm.h>
#include <screen/screen.h>

#include "cl_app.h"
#include "cl_backup.h"
#include "cl_feed.h"
#include "cl_layer.h"
#include "cl_link.h"
#include "cl_render.h"
#include "cl_show.h"

#define BACK_WINDOW_BUFFERS 2	/* window buffers */
#define BACK_Z_OVER 20		/* above scene/scene_screen.cpp's window (design value) */
#define BACK_REGION_NAME "cl-qcs1"	/* the link's vdev-shmem region (design value) */
#define BACK_REGION_PAGES 1u	/* the region asked for: one page */
#define BACK_PAGE_BYTES 4096u	/* the unit taken for the region's sizes */
#define BACK_REGION_MODE 0600	/* the attach's mode: this user alone */

static struct back {
	screen_context_t ctx;
	screen_window_t win;
	screen_pixmap_t pix;
	screen_buffer_t pbuf;	/* the pixmap's buffer, on the pixmap route */
	screen_buffer_t wbuf;	/* the window's render buffer of this frame */
	int route, width, height;
	int over;	/* --scene gpu: the window lies over the scene's, and */
	uint32_t *own;	/* the frame is drawn here, width x height, then copied */
	cl_canvas real;	/* into this frame's window buffer */
} back;

static int fail(const char *what)
{
	fprintf(stderr, "qnx-cluster: %s\n", what);
	return -1;
}

/* buf's memory as the frame's canvas: 0, or -1 when it is not one width x height buffer of 32-bit pixels. */
static int canvas_of(const struct back *b, screen_buffer_t buf, cl_canvas *c)
{
	void *ptr = NULL;
	int stride = 0, size[2] = { 0, 0 };

	if (screen_get_buffer_property_pv(buf, SCREEN_PROPERTY_POINTER, &ptr) != 0 ||
	    screen_get_buffer_property_iv(buf, SCREEN_PROPERTY_STRIDE, &stride) != 0 ||
	    screen_get_buffer_property_iv(buf, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0)
		return -1;
	if (!ptr || (uintptr_t)ptr % sizeof(uint32_t) != 0 || stride % (int)sizeof(uint32_t) != 0 ||
	    stride / (int)sizeof(uint32_t) < b->width || size[0] != b->width || size[1] != b->height)
		return -1;
	c->pixels = ptr;
	c->width = b->width;
	c->height = b->height;
	c->stride = stride / (int)sizeof(uint32_t);
	return 0;
}

static int frame(void *impl, cl_canvas *c)
{
	struct back *b = impl;
	void *rb[BACK_WINDOW_BUFFERS] = { NULL, NULL };	/* one handle per buffer created: as many as can be free */

	if (screen_get_window_property_pv(b->win, SCREEN_PROPERTY_RENDER_BUFFERS, rb) != 0 || !rb[0])
		return fail("the window's render buffer cannot be read");
	b->wbuf = rb[0];
	if (canvas_of(b, b->route == CL_APP_ROUTE_PIXMAP ? b->pbuf : b->wbuf, c) != 0)
		return fail("the buffer cannot be drawn into");
	if (b->over) {
		b->real = *c;
		c->pixels = b->own;
		c->stride = c->width;
	}
	return 0;
}

/* The frame drawn in own, into the window's buffer: written only, never read. */
static void copy_out(const struct back *b)
{
	int y;

	for (y = 0; y < b->height; y++)
		memcpy(b->real.pixels + (size_t)y * (size_t)b->real.stride, b->own + (size_t)y * (size_t)b->width,
		       sizeof(uint32_t) * (size_t)b->width);
}

static int show(void *impl)
{
	struct back *b = impl;
	int rect[4];

	rect[0] = 0;
	rect[1] = 0;
	rect[2] = b->width;
	rect[3] = b->height;
	if (b->route == CL_APP_ROUTE_PIXMAP) {
		if (screen_blit(b->ctx, b->wbuf, b->pbuf, NULL) != 0)
			return fail("the pixmap cannot be blitted");
		if (screen_post_window(b->win, b->wbuf, 1, rect, SCREEN_WAIT_IDLE) != 0)
			return fail("the window cannot be posted");
		return 0;
	}
	if (b->over)
		copy_out(b);
	if (screen_post_window(b->win, b->wbuf, 1, rect, 0) != 0)
		return fail("the window cannot be posted");
	return 0;
}

static int open_display(cl_app_display *d, int route, int width, int height)
{
	int format = back.over ? SCREEN_FORMAT_RGBA8888 : SCREEN_FORMAT_RGBX8888;
	int transparency = SCREEN_TRANSPARENCY_SOURCE_OVER, z = BACK_Z_OVER;
	int usage = SCREEN_USAGE_WRITE | SCREEN_USAGE_NATIVE;
	int size[2];
	void *pb = NULL;

	if (back.over && route == CL_APP_ROUTE_PIXMAP)
		return fail("--scene gpu takes --route window only");
	back.route = route;
	if (screen_create_context(&back.ctx, SCREEN_APPLICATION_CONTEXT) != 0)
		return fail("the Screen context cannot be created");
	if (screen_create_window(&back.win, back.ctx) != 0)
		return fail("the window cannot be created");
	size[0] = width;
	size[1] = height;
	if (width == 0 && screen_get_window_property_iv(back.win, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0)
		return fail("the window's buffer size cannot be read");
	if (size[0] < CL_DESIGN_W || size[0] > CL_CANVAS_MAX || size[1] < CL_DESIGN_H || size[1] > CL_CANVAS_MAX)
		return fail("the display's buffers are outside the canvas bounds: give --size");
	if (back.over) {
		back.own = calloc((size_t)size[0] * (size_t)size[1], sizeof(uint32_t));
		if (!back.own)
			return fail("no memory for the frame");
	}
	if (screen_set_window_property_iv(back.win, SCREEN_PROPERTY_FORMAT, &format) != 0 ||
	    screen_set_window_property_iv(back.win, SCREEN_PROPERTY_USAGE, &usage) != 0 ||
	    screen_set_window_property_iv(back.win, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0 ||
	    (back.over &&
	     (screen_set_window_property_iv(back.win, SCREEN_PROPERTY_TRANSPARENCY, &transparency) != 0 ||
	      screen_set_window_property_iv(back.win, SCREEN_PROPERTY_ZORDER, &z) != 0)) ||
	    screen_create_window_buffers(back.win, BACK_WINDOW_BUFFERS) != 0)
		return fail("the window's buffers cannot be created");
	if (route == CL_APP_ROUTE_PIXMAP) {
		if (screen_create_pixmap(&back.pix, back.ctx) != 0 ||
		    screen_set_pixmap_property_iv(back.pix, SCREEN_PROPERTY_FORMAT, &format) != 0 ||
		    screen_set_pixmap_property_iv(back.pix, SCREEN_PROPERTY_USAGE, &usage) != 0 ||
		    screen_set_pixmap_property_iv(back.pix, SCREEN_PROPERTY_BUFFER_SIZE, size) != 0 ||
		    screen_create_pixmap_buffer(back.pix) != 0 ||
		    screen_get_pixmap_property_pv(back.pix, SCREEN_PROPERTY_RENDER_BUFFERS, &pb) != 0 || !pb)
			return fail("the pixmap cannot be created");
		back.pbuf = pb;
	}
	back.width = size[0];
	back.height = size[1];
	d->width = size[0];
	d->height = size[1];
	d->frame = frame;
	d->show = show;
	d->impl = &back;
	return 0;
}

/* The link's region, attached by its name: its data's address and size. 0, or -1 after one line. */
static int open_region(void **data, size_t *bytes)
{
	struct hyp_shm *h = hyp_shm_create(0);
	void *ptr;

	if (!h)
		return fail("the link's region: hyp_shm_create failed");
	/* anything but 0 is taken as a failure */
	if (hyp_shm_attach_ext(h, BACK_REGION_NAME, BACK_REGION_PAGES, -1, 0, 0, NULL, BACK_REGION_MODE,
			       getegid()) != 0)
		return fail("the link's region: hyp_shm_attach_ext failed");
	ptr = hyp_shm_data(h);
	if (!ptr)
		return fail("the link's region: hyp_shm_data gave no address");
	*data = ptr;
	*bytes = (size_t)hyp_shm_size(h) * BACK_PAGE_BYTES;
	return 0;
}

int main(int argc, char **argv)
{
	cl_app_platform p;
	int scene = cl_layer_args(&argc, argv), r;

	if (scene < 0 || cl_show_args(&argc, argv) != 0)
		return 2;
	cl_show_scene(scene);
	back.over = scene == CL_SCENE_GPU;
	p.open = open_display;
	p.addr = INADDR_ANY;
	p.port = CL_FEED_PORT;
	p.backup_port = CL_BACKUP_PORT;
	p.period_ms = CL_APP_PERIOD_MS;
	p.link_region = open_region;
	p.link_port = CL_LINK_PORT;
	p.score_open = cl_load_open;
	p.r2 = &cl_app_r2_ops;
	p.now_us = NULL;
	p.clock_min = NULL;
	r = cl_app_main(argc, argv, &p);
	free(back.own);
	back.own = NULL;
	return r;
}
