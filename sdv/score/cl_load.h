/*
 * cl_load.h -- the reader's loader of libcl_score.so, for a plain C program that links nothing of S-CORE (sdv/score; the
 * project's local design notes, not in this tree). The library is opened only when cl_load_open is called, so the program
 * starts and runs where S-CORE does not.
 */
#ifndef CL_LOAD_H
#define CL_LOAD_H

#include <stddef.h>
#include <stdint.h>

#include "cl_score.h"

/* An open reader and the functions of cl_score.h that it is used with, e.g. l.take(l.rx, now_ns, buf, sizeof buf, &len). */
typedef struct {
	cl_score_rx *rx;
	int (*take)(cl_score_rx *, uint64_t, unsigned char *, size_t, size_t *);
	void (*rx_counts)(const cl_score_rx *, uint64_t *, uint64_t *);
	void (*rx_close)(cl_score_rx *);
} cl_load;

/*
 * Open the library at path lib, give it the configuration file, and open a reader of the instance: 0, or -1 with one line
 * on standard error and *l untouched. Once per process, from its one thread (cl_score.h): after a failure there is no
 * second try. The library stays loaded until the process ends, since S-CORE's threads run in it. A forked child must not use
 * the reader or close it: it has the memory but none of those threads. It may only exec or _exit.
 *
 * SIGTERM, SIGINT and SIGUSR1 are blocked meanwhile and the mask is then put back, so that the threads S-CORE starts here
 * have them blocked and the caller's own thread gets them. S-CORE ends the process (SIGABRT) on a configuration file that
 * it can open and not use.
 */
int cl_load_open(cl_load *l, const char *lib, const char *config, const char *instance);

#endif /* CL_LOAD_H */
