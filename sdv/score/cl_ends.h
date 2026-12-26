/*
 * cl_ends.h -- the feed's two ends from a file (sdv/score): the address this host takes the feed on, and the one sender it takes
 * it from. The Pi 4's host writes the file at its start, so a start line names the file and holds no address.
 *
 * Two lines, in either order, and nothing else: HOST_ADDR=A and PEER_ADDR=B. The file is read once, at the start. The caller holds
 * the two words to its own rule for an address, as if they had been given as options.
 *
 * Plain C and C++, header only: qnx-cluster and qnx-cluster-scene (sdv/cluster) include it as well as cl-gw.
 */
#ifndef CL_ENDS_H
#define CL_ENDS_H

#include <stdio.h>
#include <string.h>

#define CL_ENDS_BYTES 16	/* an IPv4 literal with its end */
#define CL_ENDS_REFUSED "the file does not give HOST_ADDR and PEER_ADDR, each an IPv4 literal in loopback or RFC 1918"

typedef struct cl_ends {
	char host[CL_ENDS_BYTES], peer[CL_ENDS_BYTES];
} cl_ends;

/* One line of the file into its place: 0, or -1 when it is no such line, is cut, or comes a second time. */
static inline int cl_ends_line(const char *line, cl_ends *ends)
{
	char *to = strncmp(line, "HOST_ADDR=", 10) == 0 ? ends->host : strncmp(line, "PEER_ADDR=", 10) == 0 ? ends->peer : NULL;
	size_t len = strcspn(line, "\n");

	if (!to || to[0] != '\0' || line[len] != '\n' || len <= 10 || len - 10 >= CL_ENDS_BYTES)
		return -1;
	memcpy(to, line + 10, len - 10);	/* its end is there: *ends began as zeros */
	return 0;
}

/* The file at path into *ends: 0, or -1 when it cannot be read or is not the two lines. */
static inline int cl_ends_read(const char *path, cl_ends *ends)
{
	char line[32];		/* more than the longest line that is taken */
	FILE *f = fopen(path, "r");
	int bad = 0;

	memset(ends, 0, sizeof *ends);
	if (!f)
		return -1;
	while (!bad && fgets(line, sizeof line, f))
		bad = cl_ends_line(line, ends) != 0;
	bad = bad || ferror(f) || ends->host[0] == '\0' || ends->peer[0] == '\0';
	fclose(f);
	return bad ? -1 : 0;
}

#endif /* CL_ENDS_H */
