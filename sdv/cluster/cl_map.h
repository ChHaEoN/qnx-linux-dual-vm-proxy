/*
 * cl_map.h -- the QM feed's static map pack QCM1, portable: cl_map_open and the typed reads by index (sdv/cluster; the
 * layout is also in QM-FEED.md).
 *
 * One file per map, at most CL_MAP_MAX_BYTES, little-endian, parts in this order with no gap:
 *
 *   head, 64 bytes   0 magic QCM1; 4 u8 version 1, 5..7 zero; 8 u32 map id, not 0; 12 u32 file length; 16 u32 FNV-1a 32
 *                    of every byte after the head; then u32 counts: 20 lines, 24 points, 28 lanes, 32 successors,
 *                    36 buildings, 40 text bytes; 44 u32 credit length (the credit opens the text), 1 up; 48..63 zero
 *   lines, 8 bytes   u32 first point, u16 count (2 up), u8 kind (1 edge, 2 divider, 3 solid, 4 dashed, 5 inside a
 *                    junction, not drawn), u8 zero
 *   buildings, 8     u32 first point, u16 count (3 up), u16 height [dm], 0 = not known
 *   lanes, 32        u32 lanelet id (rising); u32 first centre point; u16 count (2 up); u8 turn (0 none, 1 left, 2 right,
 *                    3 U-turn); u8 limit [km/h] (0 none, 250 down); u32 length [cm]; u32 name offset (into the text);
 *                    u8 name length (0 none), 3 zero; u32 first successor; u16 successor count; u16 zero
 *   successors, 4    u32 lane index
 *   points, 8        i32 x, i32 y [cm], map frame
 *   text             UTF-8: the credit, then the street names
 *
 * cl_map_open checks the whole file once and refuses it whole otherwise: every length, count, offset, first+count and
 * index against the file, the hash and the reserved bytes. After it the reads below take an index below the count and
 * check nothing. Not checked: the coordinates (any int32: subtract in 64 bits), the lengths in cm, and the text (the credit and
 * the names may not be valid UTF-8, and a name has up to 255 bytes, more than the feed's street). The caller owns the bytes and keeps them while the cl_map is in use. The credit is never empty and a
 * reader that draws the pack draws it. A pack made from OpenStreetMap data carries "(c) OpenStreetMap contributors" (ODbL; the
 * licence text stays with the file); a pack made from a CARLA map carries that map's credit.
 *
 * Plain C99, integers only: no float, allocation, clock or file access. The Python reference is clmap.py, held to this by
 * tests/test_sdv_cluster_map.py through tests/fixtures/cluster/qcm1-vectors.txt.
 */
#ifndef CL_MAP_H
#define CL_MAP_H

#include <stddef.h>
#include <stdint.h>

#define CL_MAP_MAGIC "QCM1"
#define CL_MAP_VERSION 1
#define CL_MAP_HEAD_BYTES 64
#define CL_MAP_MAX_BYTES 524288
#define CL_MAP_LINE_BYTES 8
#define CL_MAP_BUILDING_BYTES 8
#define CL_MAP_LANE_BYTES 32
#define CL_MAP_SUCC_BYTES 4
#define CL_MAP_POINT_BYTES 8
#define CL_MAP_LIMIT_MAX 250

#define CL_MAP_KIND_EDGE 1
#define CL_MAP_KIND_DIVIDER 2
#define CL_MAP_KIND_SOLID 3
#define CL_MAP_KIND_DASHED 4
#define CL_MAP_KIND_JUNCTION 5

/* cl_map_open's results: CL_MAP_OK, or the first refusal, in the order checked. */
#define CL_MAP_OK 0
#define CL_MAP_REFUSE_SIZE 1		/* under 64 bytes or over CL_MAP_MAX_BYTES */
#define CL_MAP_REFUSE_MAGIC 2
#define CL_MAP_REFUSE_VERSION 3
#define CL_MAP_REFUSE_RESERVED 4	/* a non-zero byte in 5..7 or 48..63 */
#define CL_MAP_REFUSE_MAP_ID 5		/* map id 0 */
#define CL_MAP_REFUSE_LENGTH 6		/* the file length field is not the length given */
#define CL_MAP_REFUSE_PARTS 7		/* the counts' parts do not fill the file exactly */
#define CL_MAP_REFUSE_HASH 8
#define CL_MAP_REFUSE_CREDIT 9		/* credit length 0 or past the text */
#define CL_MAP_REFUSE_LINE 10
#define CL_MAP_REFUSE_BUILDING 11
#define CL_MAP_REFUSE_LANE 12
#define CL_MAP_REFUSE_SUCC 13
#define CL_MAP_REFUSE_COUNT 14

typedef struct cl_map {
	const unsigned char *bytes;
	size_t len;
	uint32_t map_id;
	uint32_t n_lines;
	uint32_t n_points;
	uint32_t n_lanes;
	uint32_t n_succ;
	uint32_t n_buildings;
	uint32_t text_bytes;
	uint32_t credit_len;
	size_t off_lines;
	size_t off_buildings;
	size_t off_lanes;
	size_t off_succ;
	size_t off_points;
	size_t off_text;
} cl_map;

typedef struct cl_map_line {
	uint32_t first_point;
	uint16_t count;
	uint8_t kind;
} cl_map_line;

typedef struct cl_map_building {
	uint32_t first_point;
	uint16_t count;
	uint16_t height_dm;
} cl_map_building;

typedef struct cl_map_lane {
	uint32_t id;
	uint32_t first_point;
	uint16_t count;
	uint8_t turn;
	uint8_t limit_kmh;
	uint32_t length_cm;
	uint32_t name_off;
	uint8_t name_len;
	uint32_t first_succ;
	uint16_t succ_count;
} cl_map_lane;

/* Check len bytes at bytes and fill *out; or return the first refusal and leave *out as it was. bytes may be NULL for len 0. */
int cl_map_open(const unsigned char *bytes, size_t len, cl_map *out);

/* The typed reads, each at an index below its count (unchecked after cl_map_open). */
void cl_map_line_at(const cl_map *m, uint32_t i, cl_map_line *out);
void cl_map_building_at(const cl_map *m, uint32_t i, cl_map_building *out);
void cl_map_lane_at(const cl_map *m, uint32_t i, cl_map_lane *out);
uint32_t cl_map_succ_at(const cl_map *m, uint32_t i);
void cl_map_point_at(const cl_map *m, uint32_t i, int32_t *x_cm, int32_t *y_cm);

/* The credit, and a lane's street name: a pointer into the file and its length. */
const unsigned char *cl_map_credit(const cl_map *m, uint32_t *len);
const unsigned char *cl_map_name(const cl_map *m, const cl_map_lane *lane);

#endif /* CL_MAP_H */
