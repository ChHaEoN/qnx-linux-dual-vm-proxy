/*
 * cluster_pc.c -- cluster-pc: qnx-cluster's own program on a Linux PC, its display a pair of buffers in memory whose
 * posted frames are written as pictures (sdv/cluster).
 *
 *   cluster-pc DIR EVERY MAX [qnx-cluster's arguments]
 *
 * writes every EVERYth posted frame (the first, then each EVERYth after it) as DIR/frame-NNNNNN.ppm, NNNNNN counting
 * the posts from 0, at most MAX of them, and runs on until SIGTERM or SIGINT. DIR must be there. Everything else is
 * cl_app_main as on the board: the command line, the two sockets at their own ports, here on loopback only, the modes
 * and the renderers. To look at a drive, with the feed on the same PC:
 *
 *   cluster-pc OUT 25 60 --renderer v2 &
 *   python3 -B sdv/cluster/feed.py play sdv/cluster/day3-play.jsonl --feed v2 --to 127.0.0.1
 *
 * --size is 1920x1080 unless given, and --source link has no region here. It shows no display, no Screen call and no
 * timing: writing a picture takes what time it takes. C99 and POSIX, built by `make cluster-pc`.
 */
#define _POSIX_C_SOURCE 200809L

#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cl_app.h"
#include "cl_backup.h"
#include "cl_feed.h"
#include "cl_layer.h"
#include "cl_link.h"
#include "cl_render.h"
#include "cl_show.h"

#define PC_BUFFERS 2	/* as qnx_cluster.c's window has */

static struct pc {
	const char *dir;
	long every, max, shown, written;
	cl_canvas buf[PC_BUFFERS];
} pc;

static int frame(void *impl, cl_canvas *c)
{
	struct pc *p = impl;

	*c = p->buf[p->shown % PC_BUFFERS];
	return 0;
}

static int show(void *impl)
{
	struct pc *p = impl;
	long n = p->shown++;
	char path[4096];
	FILE *f;
	int r;

	if (n % p->every != 0 || p->written >= p->max)
		return 0;
	if (snprintf(path, sizeof path, "%s/frame-%06ld.ppm", p->dir, n) >= (int)sizeof path)
		return -1;
	f = fopen(path, "wb");
	if (!f) {
		fprintf(stderr, "cluster-pc: a picture cannot be written\n");
		return -1;
	}
	r = cl_ppm_write(f, &p->buf[n % PC_BUFFERS]);
	if (fclose(f) != 0 || r != 0) {
		fprintf(stderr, "cluster-pc: a picture cannot be written\n");
		return -1;
	}
	p->written++;
	return 0;
}

static int open_display(cl_app_display *d, int route, int width, int height)
{
	int i;

	(void)route;
	d->width = width ? width : CL_APP_FULL_W;
	d->height = width ? height : CL_APP_FULL_H;
	for (i = 0; i < PC_BUFFERS; i++) {
		pc.buf[i].pixels = calloc((size_t)d->width * (size_t)d->height, sizeof(uint32_t));
		if (!pc.buf[i].pixels) {
			fprintf(stderr, "cluster-pc: no memory for the buffers\n");
			return -1;
		}
		pc.buf[i].width = d->width;
		pc.buf[i].height = d->height;
		pc.buf[i].stride = d->width;
	}
	d->frame = frame;
	d->show = show;
	d->impl = &pc;
	return 0;
}

/* A decimal number of 1..9 digits, at least lo; -1 when it is not one. */
static long number(const char *s, long lo)
{
	size_t n = strspn(s, "0123456789");
	long v = n && n < 10 && !s[n] ? strtol(s, NULL, 10) : -1;

	return v >= lo ? v : -1;
}

int main(int argc, char **argv)
{
	cl_app_platform p;
	int scene = cl_layer_args(&argc, argv);

	if (scene < 0 || cl_show_args(&argc, argv) != 0)
		return 2;
	cl_show_scene(scene);
	if (argc > 3) {
		pc.dir = argv[1];
		pc.every = number(argv[2], 1);
		pc.max = number(argv[3], 0);
	}
	if (argc < 4 || pc.every < 0 || pc.max < 0) {
		fprintf(stderr, "cluster-pc: usage: cluster-pc DIR EVERY MAX [qnx-cluster's arguments]\n");
		return 2;
	}
	memset(&p, 0, sizeof p);
	p.open = open_display;
	p.addr = INADDR_LOOPBACK;
	p.port = CL_FEED_PORT;
	p.backup_port = CL_BACKUP_PORT;
	p.period_ms = CL_APP_PERIOD_MS;
	p.link_port = CL_LINK_PORT;
	p.score_open = cl_load_open;
	p.r2 = &cl_app_r2_ops;
	argv[3] = argv[0];
	return cl_app_main(argc - 3, argv + 3, &p);
}
