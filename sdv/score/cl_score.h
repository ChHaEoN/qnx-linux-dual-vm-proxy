/*
 * cl_score.h -- one datagram stream over S-CORE's mw::com (LoLa shared memory) behind a C interface (sdv/score; the
 * project's local design notes, not in this tree).
 *
 * A provider publishes datagrams of one service instance and a reader takes them, on the same host. The service has one
 * event, Datagram: { uint64 stamp_ns; uint32 len; uint32 layout; uint8 data[CL_SCORE_BYTES]; }, 8 slots, 2 subscribers
 * (pi4.json, orin.json); layout is one fixed number of this library's. Two reader processes of one user need a configuration with an applicationID of their own each:
 * without it the second is not refused, and S-CORE ends one of the two (abort) when it closes, as a rule the one that
 * closes last. An instance is named by its instanceSpecifier in the configuration.
 *
 * Stamps and now_ns are this host's CLOCK_MONOTONIC in ns, the caller's to read: no function here reads a clock.
 *
 * No C++ exception and no S-CORE type crosses this header. The library starts S-CORE's own threads; its calls are not
 * thread safe, so a process makes all of them from one thread. S-CORE ends the process (SIGABRT) on a configuration file
 * that it can open and not use. Its log lines go to the process's standard output and error and may name it.
 */
#ifndef CL_SCORE_H
#define CL_SCORE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* The most bytes one datagram carries (the limit of S-CORE's own SOME/IP routing module). */
#define CL_SCORE_BYTES 1400
/* Design value: a reader with no provider looks for one at most this often. */
#define CL_SCORE_FIND_NS 100000000ull

typedef struct cl_score_tx cl_score_tx;
typedef struct cl_score_rx cl_score_rx;

/*
 * Once per process, before any other call: 0, or -1 when config_path is no regular file that can be read, or on a second
 * call, or with errno EDOM when a number of the service in it (serviceId, eventId, numberOfSampleSlots, maxSubscribers) is not
 * this library's: S-CORE would end the reader, or give it nothing, when its provider has another. A line on stderr names the
 * number and both values. S-CORE raises SIGABRT in here on a file it cannot use: a caller that wants an exit code of its own
 * catches it.
 */
int cl_score_init(const char *config_path);

/*
 * Offer the instance. NULL when it is refused, with errno:
 *   ENOENT  the configuration does not name it
 *   EBUSY   S-CORE refuses it; as a rule it is already offered
 *   EACCES  S-CORE refuses it, and files of this service belong to another user
 *   ENOSPC  shared memory has no room (asked on Linux only)
 *   EAGAIN  a guard file of S-CORE stands that is held, or not this user's (README)
 *   EINTR   a signal came during the one wait there is: 1.5 s at most, and only while a guard file stands
 */
cl_score_tx *cl_score_tx_open(const char *instance);

/*
 * Publish len bytes at buf (buf may be NULL when len is 0), stamped stamp_ns. 0, or -1 when len is above
 * CL_SCORE_BYTES or no slot is free. With no reader it is 0 too.
 */
int cl_score_send(cl_score_tx *tx, const unsigned char *buf, size_t len, uint64_t stamp_ns);

/* Stop offering, and free tx (NULL is taken). */
void cl_score_tx_close(cl_score_tx *tx);

/* A reader of the instance: NULL when the configuration does not name it. It does not wait for a provider. */
cl_score_rx *cl_score_rx_open(const char *instance);

/*
 * Take the oldest datagram waiting: 1 with its bytes in buf and its length in *len, 0 when there is none (or no
 * provider), -1 when it does not fit in size, or on an error of the subscription, which the next calls open again. A
 * provider that is there and cannot be read (S-CORE refuses the subscription, or a guard file stands for over 1 s) is -1 too,
 * once a look, so at most once in CL_SCORE_FIND_NS. A guard file that was left is removed on the way, without a wait. A
 * sample stamped more than CL_LATE_NS before now_ns is dropped and counted as late (cl_late.h), and one whose len is
 * above CL_SCORE_BYTES, or that another layout wrote, as bad; the first of another layout is a line on stderr too. A datagram
 * of length 0 is handed out. At most the newest 3 samples wait between two calls: older ones are skipped, uncounted.
 */
int cl_score_take(cl_score_rx *rx, uint64_t now_ns, unsigned char *buf, size_t size, size_t *len);

/* The samples dropped so far, by reason; either pointer may be NULL. */
void cl_score_rx_counts(const cl_score_rx *rx, uint64_t *late, uint64_t *bad);

/* End the subscription, and free rx (NULL is taken). */
void cl_score_rx_close(cl_score_rx *rx);

#ifdef __cplusplus
}
#endif

#endif /* CL_SCORE_H */
