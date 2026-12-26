/*
 * cl_super_main.c -- cl-super, the cluster's supervisor with the design's values (sdv/cluster; cl_super.h says what it
 * does). It exits with 0 after a stop, 1 when no child is left or it cannot go on, and 2 on a command line it refuses.
 */
#include <stdio.h>
#include <string.h>

#include "cl_super.h"

int main(int argc, char **argv)
{
	cl_super_spec specs[CL_SUPER_CHILDREN_MAX];
	const char *sign = NULL;
	int n = -1;

	if (argc > 2 && strcmp(argv[1], "--sign") == 0) {
		sign = argv[2];
		argc -= 2;
		argv += 2;
	}
	if (!sign || (strchr(sign, '/') && strlen(sign) <= CL_SUPER_SIGN_MAX))
		n = cl_super_parse(argc - 1, argv + 1, specs, CL_SUPER_CHILDREN_MAX);
	else
		fprintf(stderr, "cl-super: --sign takes a path with a /, of at most %d characters\n",
			CL_SUPER_SIGN_MAX);

	if (n < 1) {
		fprintf(stderr,
			"usage: cl-super [--sign FILE] --child NAME [--heartbeat MS] -- COMMAND [ARG...] ';'"
			" [--child ...]\n"
			"  MS: the longest silence after a child's first byte (design value %d), each written to\n"
			"  descriptor %d\n"
			"  FILE: there while a child is given up, until every child has lasted again\n",
			CL_SUPER_SILENT_MS, CL_SUPER_HEARTBEAT_FD);
		return 2;
	}
	return cl_super_run_signed(&cl_super_design, specs, n, sign);
}
