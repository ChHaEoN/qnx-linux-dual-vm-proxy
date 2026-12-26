/*
 * cl_sign.h -- the cluster's sign to the Orin (sdv/cluster): what qnx-cluster leaves for cl-sign, and the datagram cl-sign sends.
 *
 * THE COUNT. qnx-cluster --heartbeat counts each picture it has posted in one 32-bit word of shared memory, CL_SIGN_NAME, made as
 * cl_layer.h's words are (0600, never removed). It is trusted for nothing but "it changed": a word that stands still is a
 * cluster that has stopped, hangs, or was never started.
 *
 * THE DATAGRAM, QCH1, once every CL_SIGN_PERIOD_MS to the Orin's port CL_SIGN_PORT:
 *
 *   bytes    field
 *   0..3     magic, ASCII QCH1
 *   4        1: the count has moved since the last datagram, so a picture was posted; 0: it has not
 *   5..7     zero
 *
 * It holds no time, address or value. The receiver is sdv-display-egress (sdv/cpp/display/pi4.cpp), which only shows it. Another
 * layout needs another magic. The checks are input validation, not authentication.
 */
#ifndef CL_SIGN_H
#define CL_SIGN_H

#define CL_SIGN_NAME "/cl-picture-count"
#define CL_SIGN_MAGIC "QCH1"
#define CL_SIGN_BYTES 8
#define CL_SIGN_PORT 7196
#define CL_SIGN_PERIOD_MS 1000	/* design value: three of them are the limit of a heartbeat on the Display */

#endif /* CL_SIGN_H */
