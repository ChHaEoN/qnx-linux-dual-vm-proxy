"""clcar.py -- the cluster renderer v2's ego car: clcar_draw.py's pictures, packed into sdv/cluster/cl_car_ego.h
(sdv/cluster).

    python3 -B sdv/cluster/clcar.py write sdv/cluster/cl_car_ego.h   the header; it needs numpy
    python3 -B sdv/cluster/clcar.py check FILE                       0 when FILE's stamp holds, else 1; no numpy

THE PICTURES. One a camera of the renderer's layouts (CAMERAS, the same numbers as cl_r2_layout.h's CAM_M_* and
CAM_A_*, which tests/test_sdv_cluster_r2.py holds together). The car and its light are symmetric, so only the left half
is kept: the picture's right edge is the camera's centre column. Each pixel is a colour out of one palette of at most
256 (median cut over both pictures) and an opacity of ALPHA_STEPS steps; both planes are run-length coded: a byte n
below 128 is followed by n + 1 bytes as they are, a byte n from 128 by one byte to be written n - 125 times. The
renderer decodes them once at start (cl_r2_static.c).

THE STAMP. The drawing's last bits may differ between hosts, so a test does not draw it again: the header carries a
hash of the two programs that made it and one of itself, and check computes both anew.
"""
import hashlib
import re
import sys
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

HERE = Path(__file__).resolve().parent
ALPHA_STEPS = 64        # the opacity's steps
PALETTE = 256
REAR_Z = -2.38          # the tail, m from the car's middle: cl_r2_layout.h's EGO_REAR_MM

# The cameras: focal length (pixels), height and distance behind the car's middle (m), the pitch's sine and cosine in
# 1/16384.
CAMERAS = (
    ("manual", 880, 5.5, 11.0, 3266, 16055),
    ("autopilot", 1150, 6.6, 13.0, 3686, 15964),
)
Pixel = Tuple[int, int, int, int]


def picture(camera: Tuple[str, int, float, float, int, int]) -> Tuple[int, List[List[Pixel]]]:
    """One camera's left half, trimmed: its top under the horizon, and its pixels (red, green, blue, opacity)."""
    import clcar_draw
    rgb, alpha, y0 = clcar_draw.draw(*camera)
    w = alpha.shape[1] // 2
    rows = []
    for y in range(alpha.shape[0]):
        row: List[Pixel] = []
        for x in range(w):
            q = int(alpha[y, x] * (ALPHA_STEPS - 1) + 0.5)
            r, g, b = (int(rgb[k, y, x] * 255 + 0.5) for k in range(3))
            row.append((r, g, b, q * 255 // (ALPHA_STEPS - 1)) if q else (0, 0, 0, 0))
        rows.append(row)
    kept = [y for y, row in enumerate(rows) if any(p[3] for p in row)]
    left = min(x for y in kept for x in range(w) if rows[y][x][3])
    return y0 + kept[0], [row[left:] for row in rows[kept[0]:kept[-1] + 1]]


def palette(colours: Dict[Tuple[int, int, int], int]) -> List[Tuple[int, int, int]]:
    """At most PALETTE colours for these (with their counts): the median cut of the widest box, in integers."""
    boxes = [sorted(colours)]
    while len(boxes) < PALETTE:
        best, width, axis = -1, 0, 0
        for i, b in enumerate(boxes):
            for ax in range(3):
                w = max(c[ax] for c in b) - min(c[ax] for c in b)
                if w > width:
                    best, width, axis = i, w, ax
        if best < 0:
            break
        b = sorted(boxes[best], key=lambda c: (c[axis], c))
        mid = (b[0][axis] + b[-1][axis]) // 2
        cut = next(i for i, c in enumerate(b) if c[axis] > mid)
        boxes[best:best + 1] = [b[:cut], b[cut:]]
    out = []
    for b in boxes:
        n = sum(colours[c] for c in b)
        out.append(tuple((2 * sum(c[ax] * colours[c] for c in b) + n) // (2 * n) for ax in range(3)))
    return sorted(set(out))         # type: ignore[arg-type]


def pack(data: Sequence[int]) -> List[int]:
    """Run-length coding: n < 128: n + 1 bytes as they are; n >= 128: the next byte n - 125 times (3..130)."""
    out: List[int] = []
    plain: List[int] = []

    def flush() -> None:
        while plain:
            out.append(min(len(plain), 128) - 1)
            out.extend(plain[:128])
            del plain[:128]

    i = 0
    while i < len(data):
        n = 1
        while i + n < len(data) and data[i + n] == data[i] and n < 130:
            n += 1
        if n >= 3:
            flush()
            out += [n + 125, data[i]]
        else:
            plain.extend(data[i:i + n])
        i += n
    flush()
    return out


def text() -> str:
    pics = []
    colours: Dict[Tuple[int, int, int], int] = {}
    for camera in CAMERAS:
        y0, px = picture(camera)
        pics.append((camera[0], y0, px))
        for row in px:
            for r, g, b, a in row:
                if a:
                    colours[(r, g, b)] = colours.get((r, g, b), 0) + 1
    pal = palette(colours)
    near: Dict[Tuple[int, int, int], int] = {}
    for c in colours:
        near[c] = min(range(len(pal)), key=lambda i: (sum((pal[i][k] - c[k]) * (pal[i][k] - c[k]) for k in range(3)),
                                                      i))
    out = ["/*",
           " * cl_car_ego.h -- the cluster renderer v2's ego car, as two small pictures (sdv/cluster).",
           " *",
           " * GENERATED by sdv/cluster/clcar.py from clcar_draw.py's shape: do not edit. Rewrite it with",
           " * `python3 -B sdv/cluster/clcar.py write sdv/cluster/cl_car_ego.h` (numpy is needed). The stamp is of the",
           " * two programs and of this file without it; tests/test_sdv_cluster_r2.py fails while either differs.",
           " *",
           " * STAMP",
           " *",
           " * A picture a camera (cl_r2_layout.h's CAM_M_*, CAM_A_*): the left half of a symmetric car, w x h pixels,",
           " * its right edge on the camera's centre column, its top y0 below the camera's horizon. Two planes, each",
           " * run-length coded (n < 128: n + 1 bytes as they are; n >= 128: the next byte n - 125 times): the colour,",
           " * an index into cl_car_pal, and the opacity, 0..255. Included by cl_r2_static.c and scene/scene_car.cpp.",
           " */",
           "#ifndef CL_CAR_EGO_H",
           "#define CL_CAR_EGO_H",
           "",
           "#include <stdint.h>",
           "",
           "#define CL_CAR_PICTURES %d\t/* 0: the manual layout's camera, 1: the autopilot's */" % len(pics),
           "",
           "typedef struct cl_car_picture {",
           "\tint16_t w, h, y0;",
           "\tuint32_t colour, alpha, end;\t/* the planes' places in cl_car_data: [colour, alpha), [alpha, end) */",
           "} cl_car_picture;",
           ""]
    data: List[int] = []
    rows = []
    for name, y0, px in pics:
        at = len(data)
        data += pack([near[q[:3]] if q[3] else 0 for row in px for q in row])
        mid = len(data)
        data += pack([q[3] for row in px for q in row])
        rows.append("\t{ %d, %d, %d, %d, %d, %d },\t/* %s */" % (len(px[0]), len(px), y0, at, mid, len(data), name))
    out += ["static const cl_car_picture cl_car_pictures[CL_CAR_PICTURES] = {"] + rows + ["};", ""]
    out.append("static const uint32_t cl_car_pal[%d] = {" % len(pal))
    for i in range(0, len(pal), 10):
        out.append("\t" + ", ".join("0xFF%02X%02X%02Xu" % c for c in pal[i:i + 10]) + ",")
    out += ["};", "", "static const uint8_t cl_car_data[%d] = {" % len(data)]
    for i in range(0, len(data), 24):
        out.append("\t" + ", ".join(str(v) for v in data[i:i + 24]) + ",")
    out += ["};", "", "#endif /* CL_CAR_EGO_H */"]
    return _stamped("\n".join(out) + "\n")


def _stamped(body: str) -> str:
    """The header with its stamp: the two programs' hash and that of the header without a stamp."""
    body = re.sub(r"^ \* STAMP.*$", " * STAMP", body, count=1, flags=re.M)
    src = b"".join((HERE / n).read_bytes().replace(b"\r\n", b"\n") for n in ("clcar.py", "clcar_draw.py"))
    return body.replace(" * STAMP", " * STAMP %s %s" % (hashlib.sha256(src).hexdigest()[:32],
                                                       hashlib.sha256(body.encode("ascii")).hexdigest()[:32]), 1)


def main(argv: Sequence[str]) -> int:
    if len(argv) == 2 and argv[0] == "write":
        Path(argv[1]).write_bytes(text().encode("ascii"))
        return 0
    if len(argv) == 2 and argv[0] == "check":
        try:
            have = Path(argv[1]).read_text(encoding="ascii")
        except (OSError, UnicodeDecodeError):
            return 1
        return 0 if " * STAMP " in have and _stamped(have) == have else 1
    print("usage: clcar.py write OUT | check FILE", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
