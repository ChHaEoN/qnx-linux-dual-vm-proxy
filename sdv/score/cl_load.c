/*
 * cl_load.c -- see cl_load.h.
 */
#define _POSIX_C_SOURCE 200809L

#include "cl_load.h"

#include <dlfcn.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>

static int fail(const char *what)
{
	fprintf(stderr, "cl_load: %s\n", what);
	return -1;
}

/* A function of the library into the pointer at fn (C has no cast from dlsym's void * to a function). */
static int symbol(void *lib, const char *name, void *fn)
{
	void *found = dlsym(lib, name);

	memcpy(fn, &found, sizeof found);
	return found ? 0 : -1;
}

static int open_reader(cl_load *l, const char *lib, const char *config, const char *instance)
{
	void *h = dlopen(lib, RTLD_NOW | RTLD_LOCAL);
	int (*init)(const char *);
	cl_score_rx *(*rx_open)(const char *);
	const char *why;

	if (!h) {
		why = dlerror();
		return fail(why ? why : "the library cannot be opened");
	}
	if (symbol(h, "cl_score_init", &init) || symbol(h, "cl_score_rx_open", &rx_open) ||
	    symbol(h, "cl_score_take", &l->take) || symbol(h, "cl_score_rx_counts", &l->rx_counts) ||
	    symbol(h, "cl_score_rx_close", &l->rx_close))
		return fail("a function of cl_score.h is missing in the library");
	if (init(config) != 0)
		return fail("cl_score_init refused the configuration");
	l->rx = rx_open(instance);
	return l->rx ? 0 : fail("the configuration does not name the instance");
}

int cl_load_open(cl_load *l, const char *lib, const char *config, const char *instance)
{
	sigset_t mine, before;
	cl_load got;
	int r;

	sigemptyset(&mine);
	sigaddset(&mine, SIGTERM);
	sigaddset(&mine, SIGINT);
	sigaddset(&mine, SIGUSR1);
	if (pthread_sigmask(SIG_BLOCK, &mine, &before) != 0)
		return fail("the signals cannot be blocked");
	r = open_reader(&got, lib, config, instance);
	if (pthread_sigmask(SIG_SETMASK, &before, NULL) != 0)
		r = fail("the signal mask cannot be put back");
	if (r == 0)
		*l = got;
	return r;
}
