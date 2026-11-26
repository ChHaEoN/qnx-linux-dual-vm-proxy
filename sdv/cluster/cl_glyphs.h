/*
 * cl_glyphs.h -- the cluster's bitmap letters (sdv/cluster; the project's local design notes, not in this tree).
 *
 * The few letters the cluster writes: P R N D for the gear, km/h under the speed, NO DATA, and SIM. Each is 7 rows of
 * 5 cells, '#' lit and '.' dark, drawn for this project, cell by cell, here in the source: no font file and no bitmap
 * font from any source is copied or converted, so no font licence is involved. cl_render.c draws each lit cell as a
 * filled square of the text's cell size and advances 6 cells a letter; a space advances as a letter and draws
 * nothing. Included by cl_render.c only.
 */
#ifndef CL_GLYPHS_H
#define CL_GLYPHS_H

#define CL_GLYPH_W 5
#define CL_GLYPH_H 7

static const struct cl_glyph {
	char ch;
	const char *rows[CL_GLYPH_H];
} cl_glyphs[] = {
	{ 'A', {
		".###.",
		"#...#",
		"#...#",
		"#####",
		"#...#",
		"#...#",
		"#...#",
	} },
	{ 'D', {
		"###..",
		"#..#.",
		"#...#",
		"#...#",
		"#...#",
		"#..#.",
		"###..",
	} },
	{ 'I', {
		".###.",
		"..#..",
		"..#..",
		"..#..",
		"..#..",
		"..#..",
		".###.",
	} },
	{ 'M', {
		"#...#",
		"##.##",
		"#.#.#",
		"#.#.#",
		"#...#",
		"#...#",
		"#...#",
	} },
	{ 'N', {
		"#...#",
		"##..#",
		"#.#.#",
		"#..##",
		"#...#",
		"#...#",
		"#...#",
	} },
	{ 'O', {
		".###.",
		"#...#",
		"#...#",
		"#...#",
		"#...#",
		"#...#",
		".###.",
	} },
	{ 'P', {
		"####.",
		"#...#",
		"#...#",
		"####.",
		"#....",
		"#....",
		"#....",
	} },
	{ 'R', {
		"####.",
		"#...#",
		"#...#",
		"####.",
		"#.#..",
		"#..#.",
		"#...#",
	} },
	{ 'S', {
		".####",
		"#....",
		"#....",
		".###.",
		"....#",
		"....#",
		"####.",
	} },
	{ 'T', {
		"#####",
		"..#..",
		"..#..",
		"..#..",
		"..#..",
		"..#..",
		"..#..",
	} },
	{ 'h', {
		"#....",
		"#....",
		"#.##.",
		"##..#",
		"#...#",
		"#...#",
		"#...#",
	} },
	{ 'k', {
		"#....",
		"#....",
		"#..#.",
		"#.#..",
		"##...",
		"#.#..",
		"#..#.",
	} },
	{ 'm', {
		".....",
		".....",
		"##.#.",
		"#.#.#",
		"#.#.#",
		"#...#",
		"#...#",
	} },
	{ '/', {
		"....#",
		"....#",
		"...#.",
		"..#..",
		".#...",
		"#....",
		"#....",
	} },
};

#endif /* CL_GLYPHS_H */
