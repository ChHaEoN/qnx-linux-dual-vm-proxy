/*
 * cl_super_main.c -- cl-super, the cluster's supervisor with the design's values (sdv/cluster; cl_super.h says what it
 * does). It exits with 0 after a stop, 1 when no child is left or it cannot go on, and 2 on a command line it refuses.
 */
#include <stdio.h>

#include "cl_super.h"

int main(int argc, char **argv)
{
	cl_super_spec specs[CL_SUPER_CHILDREN_MAX];
	int n = cl_super_parse(argc - 1, argv + 1, specs, CL_SUPER_CHILDREN_MAX);

	if (n < 1) {
		fprintf(stderr,
			"usage: cl-super --child NAME [--heartbeat MS] -- COMMAND [ARG...] ';' [--child ...]\n"
			"  MS: the longest silence after a child's first byte (design value %d), each written to\n"
			"  descriptor %d\n", CL_SUPER_SILENT_MS, CL_SUPER_HEARTBEAT_FD);
		return 2;
	}
	return cl_super_run(&cl_super_design, specs, n);
}
