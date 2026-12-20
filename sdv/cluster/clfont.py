"""clfont.py -- the cluster renderer v2's glyph atlases: Inter's outlines into sdv/cluster/cl_font_inter.h
(sdv/cluster).

    python3 -B sdv/cluster/clfont.py write sdv/cluster/cl_font_inter.h   the header, from fonts/inter-outlines.txt
    python3 -B sdv/cluster/clfont.py check FILE                          0 when FILE is what write writes now, else 1
    python3 -B sdv/cluster/clfont.py extract ZIP OUT                     the outlines file, from Inter's release archive

THE SOURCE. Inter 4.1 (SIL Open Font License 1.1, fonts/OFL-Inter.txt beside the outlines), from the project's release
archive Inter-4.1.zip (sha256 ZIP_SHA256 below), its static extras/ttf/Inter-Light.ttf, Inter-Regular.ttf,
Inter-Medium.ttf and Inter-SemiBold.ttf. `extract` reads those four files out of the archive (refused unless the
archive's sha256 is ZIP_SHA256), parses each one's TrueType tables (head, hhea, maxp, cmap, loca, glyf, hmtx) and
writes, for every character the renderer writes (FONTS below), the glyph's advance and its contours in font units,
composite glyphs flattened into their components. Only the outlines file is committed: the archive and the TTF files
stay outside the tree. Inter declares no Reserved Font Name, so the converted outlines and the atlases may keep its
name.

THE ATLASES. `write` rasterises each character of each font at its pixel size (the size of the em), with integer
arithmetic only: the outline is scaled into 1/64 pixel, each quadratic curve cut into CURVE_STEPS lines, and each
pixel's coverage taken from SUBROWS rows of exact horizontal spans under the non-zero winding rule, then quantised to
4 bits. Each glyph is stored run-length coded (one byte a run of 1..16 pixels: the run less one in the high nibble, the
coverage in the low), with its advance in 1/64 pixel, its box's top-left corner relative to the pen on the baseline,
and its box's size. The renderer decodes the runs once at start (cl_r2_static.c). A character the C source writes is
one byte: ASCII as itself, and five others by the codes in SPECIAL.

Standard library only. Nothing here reads the network: `extract` reads a file the operator downloaded.
"""
import hashlib
import struct
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
OUTLINES = HERE / "fonts" / "inter-outlines.txt"
ZIP_SHA256 = "9883fdd4a49d4fb66bd8177ba6625ef9a64aa45899767dde3d36aa425756b11e"
TTF = {"light": "extras/ttf/Inter-Light.ttf", "regular": "extras/ttf/Inter-Regular.ttf",
       "medium": "extras/ttf/Inter-Medium.ttf", "semibold": "extras/ttf/Inter-SemiBold.ttf"}
CURVE_STEPS = 8         # lines a quadratic curve is cut into
SUBROWS = 4             # sample rows a pixel row
SUB = 64                # sub-pixel units a pixel

# The five characters beyond ASCII, as the one-byte codes the C source writes them by.
SPECIAL = {"\x01": "\u00b0", "\x02": "\u00b7", "\x03": "\u2014", "\x04": "\u2013", "\x05": "\u00b2"}

DIGITS = "0123456789"
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
ASCII = "".join(chr(c) for c in range(32, 127))
CAPS = "".join(chr(c) for c in range(32, 96))

# The fonts: the C name, Inter's weight, the size in pixels, the tracking (thousandths of the em, added to every
# advance) and the characters (one-byte codes).
FONTS = (
    ("F_D132", "light", 132, -20, DIGITS + "\x03"),
    ("F_D76", "light", 76, 0, DIGITS + "PRND\x03"),
    ("F_G54", "regular", 54, 0, "PRND\x03"),
    ("F_V42", "light", 42, 0, DIGITS + "+-./LRPND \x01\x03\x04"),
    ("F_H40", "semibold", 40, -15, LETTERS + " !.-'"),
    ("F_G30", "medium", 30, 0, "PRND\x03"),
    ("F_B24", "semibold", 24, 0, LETTERS + DIGITS + " !.,-'\x03"),
    ("F_T22", "medium", 22, 0, ASCII + "\x01\x02\x03\x04\x05"),
    ("F_L22", "semibold", 22, 130, "ABCDEFGHIJKLMNOPQRSTUVWXYZ "),
    ("F_L18", "semibold", 18, 120, CAPS + "\x02\x03"),
    ("F_T17", "medium", 17, 0, ASCII + "\x01\x02\x03\x04\x05"),
    ("F_L16", "semibold", 16, 120, CAPS),
    ("F_L14", "semibold", 14, 120, CAPS),
)

Point = Tuple[int, int, int]            # x, y (font units, y up), on-curve 1 or 0
Glyph = Tuple[int, List[List[Point]]]   # advance (font units), contours


def charsets() -> Dict[str, set]:
    """Each font's characters, as the one-byte codes the C source writes."""
    return {name: set(chars) for name, _w, _px, _track, chars in FONTS}


def unicode_of(code: str) -> int:
    return ord(SPECIAL.get(code, code))


# ============================================================ extract: the TrueType tables

def _tables(data: bytes) -> Dict[str, bytes]:
    num = struct.unpack(">H", data[4:6])[0]
    out = {}
    for i in range(num):
        tag, _sum, off, length = struct.unpack(">4sIII", data[12 + 16 * i:28 + 16 * i])
        out[tag.decode("ascii")] = data[off:off + length]
    return out


def _cmap(table: bytes) -> Dict[int, int]:
    """The Unicode subtable's character -> glyph map (platform 3, encoding 10 format 12, else encoding 1 format 4)."""
    num = struct.unpack(">H", table[2:4])[0]
    subs = {}
    for i in range(num):
        plat, enc, off = struct.unpack(">HHI", table[4 + 8 * i:12 + 8 * i])
        subs[(plat, enc)] = off
    out: Dict[int, int] = {}
    if (3, 10) in subs:
        off = subs[(3, 10)]
        n = struct.unpack(">I", table[off + 12:off + 16])[0]
        for g in range(n):
            start, end, gid = struct.unpack(">III", table[off + 16 + 12 * g:off + 28 + 12 * g])
            for c in range(start, end + 1):
                out[c] = gid + c - start
        return out
    off = subs[(3, 1)]
    segx2 = struct.unpack(">H", table[off + 6:off + 8])[0]
    ends = off + 14
    starts = ends + segx2 + 2
    deltas = starts + segx2
    ranges = deltas + segx2
    for s in range(segx2 // 2):
        end, start = (struct.unpack(">H", table[p + 2 * s:p + 2 * s + 2])[0] for p in (ends, starts))
        delta = struct.unpack(">h", table[deltas + 2 * s:deltas + 2 * s + 2])[0]
        roff = struct.unpack(">H", table[ranges + 2 * s:ranges + 2 * s + 2])[0]
        for c in range(start, end + 1):
            if c == 0xFFFF:
                continue
            if roff == 0:
                gid = (c + delta) & 0xFFFF
            else:
                at = ranges + 2 * s + roff + 2 * (c - start)
                gid = struct.unpack(">H", table[at:at + 2])[0]
                gid = (gid + delta) & 0xFFFF if gid else 0
            out[c] = gid
    return out


def _f2dot14(v: int, scale: int) -> int:
    """v x scale / 16384, rounded half up."""
    return (2 * v * scale + 16384) // 32768


def _glyph(t: Dict[str, bytes], gid: int) -> List[List[Point]]:
    long_loca = struct.unpack(">h", t["head"][50:52])[0] == 1
    if long_loca:
        a, b = struct.unpack(">II", t["loca"][4 * gid:4 * gid + 8])
    else:
        a, b = (2 * v for v in struct.unpack(">HH", t["loca"][2 * gid:2 * gid + 4]))
    g = t["glyf"][a:b]
    if not g:
        return []
    n = struct.unpack(">h", g[0:2])[0]
    if n < 0:
        return _composite(t, g)
    ends = list(struct.unpack(">%dH" % n, g[10:10 + 2 * n]))
    ilen = struct.unpack(">H", g[10 + 2 * n:12 + 2 * n])[0]
    p = 12 + 2 * n + ilen
    count = ends[-1] + 1 if ends else 0
    flags: List[int] = []
    while len(flags) < count:
        f = g[p]
        p += 1
        flags.append(f)
        if f & 8:
            flags.extend([f] * g[p])
            p += 1
    coords = []
    for short, same in ((2, 16), (4, 32)):
        v, vals = 0, []
        for f in flags:
            if f & short:
                d = g[p]
                p += 1
                v += d if f & same else -d
            elif not f & same:
                v += struct.unpack(">h", g[p:p + 2])[0]
                p += 2
            vals.append(v)
        coords.append(vals)
    out, start = [], 0
    for e in ends:
        out.append([(coords[0][i], coords[1][i], flags[i] & 1) for i in range(start, e + 1)])
        start = e + 1
    return out


def _composite(t: Dict[str, bytes], g: bytes) -> List[List[Point]]:
    out: List[List[Point]] = []
    p = 10
    while True:
        flags, gid = struct.unpack(">HH", g[p:p + 4])
        p += 4
        if flags & 1:
            dx, dy = struct.unpack(">hh", g[p:p + 4])
            p += 4
        else:
            dx, dy = struct.unpack(">bb", g[p:p + 2])
            p += 2
        if not flags & 2:
            raise SystemExit("clfont: a composite glyph placed by points, which this converter does not take")
        xx = yy = 16384
        xy = yx = 0
        if flags & 8:
            xx = yy = struct.unpack(">h", g[p:p + 2])[0]
            p += 2
        elif flags & 0x40:
            xx, yy = struct.unpack(">hh", g[p:p + 4])
            p += 4
        elif flags & 0x80:
            xx, xy, yx, yy = struct.unpack(">hhhh", g[p:p + 8])
            p += 8
        for c in _glyph(t, gid):
            out.append([(_f2dot14(x, xx) + _f2dot14(y, yx) + dx, _f2dot14(x, xy) + _f2dot14(y, yy) + dy, on)
                        for x, y, on in c])
        if not flags & 0x20:
            return out


def extract_text(zip_path: Path) -> str:
    data = zip_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != ZIP_SHA256:
        raise SystemExit("clfont: the archive is not Inter-4.1.zip (its sha256 differs)")
    lines = ["# Inter 4.1's outlines of the characters the cluster renderer v2 writes, written by",
             "# `python3 -B sdv/cluster/clfont.py extract Inter-4.1.zip OUT` from Inter-4.1.zip (sha256",
             "# %s)," % ZIP_SHA256,
             "# its extras/ttf/Inter-Light.ttf, Inter-Regular.ttf, Inter-Medium.ttf and Inter-SemiBold.ttf. Inter is",
             "# licensed under the SIL Open Font License 1.1, whose text is OFL-Inter.txt beside this file; "
             "this file is",
             "# a Modified Version of the Font Software under it (outlines converted, composites flattened, a subset",
             "# of the glyphs), and Inter declares no Reserved Font Name.",
             "# font NAME upem U asc A desc D: Inter's weight; g NAME U+XXXX adv A: one glyph, its advance;",
             "# c x,y,on ...: one contour in font units, y up, on 1 for a point on the curve.",
             "#"]
    with zipfile.ZipFile(str(zip_path)) as z:
        for weight in sorted(TTF):
            t = _tables(z.read(TTF[weight]))
            upem = struct.unpack(">H", t["head"][18:20])[0]
            asc, desc = struct.unpack(">hh", t["hhea"][4:8])
            nmetrics = struct.unpack(">H", t["hhea"][34:36])[0]
            cmap = _cmap(t["cmap"])
            lines.append("font %s upem %d asc %d desc %d" % (weight, upem, asc, desc))
            chars = sorted({unicode_of(c) for _n, w, _px, _track, cs in FONTS if w == weight for c in cs})
            for u in chars:
                gid = cmap[u]
                m = min(gid, nmetrics - 1)
                adv = struct.unpack(">H", t["hmtx"][4 * m:4 * m + 2])[0]
                lines.append("g %s U+%04X adv %d" % (weight, u, adv))
                for c in _glyph(t, gid):
                    lines.append("c " + " ".join("%d,%d,%d" % pt for pt in c))
    return "\n".join(lines) + "\n"


# ============================================================ write: the atlases

def read_outlines(text: str) -> Tuple[Dict[str, Tuple[int, int, int]], Dict[Tuple[str, int], Glyph]]:
    fonts: Dict[str, Tuple[int, int, int]] = {}
    glyphs: Dict[Tuple[str, int], Glyph] = {}
    key = None
    for ln in text.split("\n"):
        w = ln.split()
        if not w or w[0] == "#":
            continue
        if w[0] == "font":
            fonts[w[1]] = (int(w[3]), int(w[5]), int(w[7]))
        elif w[0] == "g":
            key = (w[1], int(w[2][2:], 16))
            glyphs[key] = (int(w[4]), [])
        elif w[0] == "c" and key is not None:
            glyphs[key][1].append([tuple(int(v) for v in p.split(",")) for p in w[1:]])  # type: ignore[misc]
        else:
            raise SystemExit("clfont: the outlines file has a line it does not know")
    return fonts, glyphs


def _scale(v: int, num: int, den: int) -> int:
    """v x num / den rounded half up, in integers."""
    return (2 * v * num + den) // (2 * den)


def _flatten(contours: Sequence[Sequence[Point]], px: int, upem: int) -> List[Tuple[int, int, int, int]]:
    """The outline as closed polylines in 1/64 pixel (y down from the baseline): each quadratic curve cut into
    CURVE_STEPS lines, implied on-curve points between two off-curve ones taken at their midpoint. Coordinates are
    doubled before the midpoints, so every point stays an integer until the one rounding into 1/64 pixel."""
    num, steps2 = px * SUB, CURVE_STEPS * CURVE_STEPS
    lines: List[Tuple[int, int, int, int]] = []
    for c in contours:
        if len(c) < 2:
            continue
        pts = [(2 * x, 2 * y, on) for x, y, on in c]
        k = next((i for i, p in enumerate(pts) if p[2]), None)
        if k is None:
            first = ((pts[0][0] + pts[1][0]) // 2, (pts[0][1] + pts[1][1]) // 2, 1)
            pts = [first] + pts[1:] + [pts[0]]
        else:
            pts = pts[k:] + pts[:k]
        n = len(pts)
        # segments: (start, control or None, end), every point on or implied, in doubled font units
        segs: List[Tuple[Tuple[int, int], Optional[Tuple[int, int]], Tuple[int, int]]] = []
        cur = (pts[0][0], pts[0][1])
        ctrl: Optional[Tuple[int, int]] = None
        for i in range(1, n + 1):
            x, y, on = pts[i % n]
            if on:
                segs.append((cur, ctrl, (x, y)))
                cur, ctrl = (x, y), None
            elif ctrl is None:
                ctrl = (x, y)
            else:
                mid = ((ctrl[0] + x) // 2, (ctrl[1] + y) // 2)
                segs.append((cur, ctrl, mid))
                cur, ctrl = mid, (x, y)
        poly = []
        for a, ctl, b in segs:
            if ctl is None:
                poly.append((_scale(b[0], num, 2 * upem), -_scale(b[1], num, 2 * upem)))
                continue
            for i in range(1, CURVE_STEPS + 1):
                wa, wb, wc = (CURVE_STEPS - i) ** 2, 2 * i * (CURVE_STEPS - i), i * i
                x = wa * a[0] + wb * ctl[0] + wc * b[0]
                y = wa * a[1] + wb * ctl[1] + wc * b[1]
                poly.append((_scale(x, num, 2 * upem * steps2), -_scale(y, num, 2 * upem * steps2)))
        for i in range(len(poly)):
            x0, y0 = poly[i - 1]
            x1, y1 = poly[i]
            if y0 != y1:
                lines.append((x0, y0, x1, y1))
    return lines


def rasterise(contours: Sequence[Sequence[Point]], px: int, upem: int) -> Tuple[int, int, int, int, List[int]]:
    """(x0, y0, w, h, coverage 0..15 row by row) of the glyph's box in pixels, (x0, y0) its top-left corner relative to
    the pen on the baseline; an empty glyph is (0, 0, 0, 0, [])."""
    lines = _flatten(contours, px, upem)
    if not lines:
        return 0, 0, 0, 0, []
    xs = [v for ln in lines for v in (ln[0], ln[2])]
    ys = [v for ln in lines for v in (ln[1], ln[3])]
    x0, x1 = min(xs) // SUB, -(-max(xs) // SUB)
    y0, y1 = min(ys) // SUB, -(-max(ys) // SUB)
    w, h = x1 - x0, y1 - y0
    cov = [0] * (w * h)
    step = SUB // SUBROWS
    for row in range(h):
        acc = [0] * w
        for k in range(SUBROWS):
            ys_ = (y0 + row) * SUB + step // 2 + k * step
            cross = []
            for ax, ay, bx, by in lines:
                if (ay <= ys_ < by) or (by <= ys_ < ay):
                    x = ax + (ys_ - ay) * (bx - ax) // (by - ay)
                    cross.append((x, 1 if by > ay else -1))
            cross.sort()
            wind = 0
            for x, d in cross:
                before = wind
                wind += d
                if before == 0 and wind != 0:
                    span_start = x
                elif before != 0 and wind == 0:
                    _span(acc, span_start - x0 * SUB, x - x0 * SUB, w)
        base = row * w
        for i in range(w):
            cov[base + i] = (acc[i] * 15 + (SUB * SUBROWS) // 2) // (SUB * SUBROWS)
    return x0, y0, w, h, cov


def _span(acc: List[int], a: int, b: int, w: int) -> None:
    """Add the span [a, b) (1/64 pixel from the box's left edge) to each pixel's coverage."""
    a, b = max(a, 0), min(b, w * SUB)
    while a < b:
        i = a // SUB
        end = min(b, (i + 1) * SUB)
        acc[i] += end - a
        a = end


def rle(cov: Sequence[int]) -> List[int]:
    out, i = [], 0
    while i < len(cov):
        v, n = cov[i], 1
        while i + n < len(cov) and cov[i + n] == v and n < 16:
            n += 1
        out.append((n - 1) << 4 | v)
        i += n
    return out


def text() -> str:
    fonts_m, glyphs = read_outlines(OUTLINES.read_text(encoding="ascii"))
    font_rows: List[str] = []
    glyph_rows: List[str] = []
    data: List[int] = []
    for _name, weight, px, track, chars in FONTS:
        upem, asc, desc = fonts_m[weight]
        first = len(glyph_rows)
        for code in sorted(chars):
            adv, contours = glyphs[(weight, unicode_of(code))]
            x0, y0, w, h, cov = rasterise(contours, px, upem)
            glyph_rows.append("\t{ %d, %d, %d, %d, %d, %d, %d },"
                              % (ord(code), _scale(adv, px * SUB, upem) + _scale(track, px * SUB, 1000), x0, y0, w, h,
                                 len(data)))
            data.extend(rle(cov))
        font_rows.append("\t{ %d, %d, %d, %d, %d }," % (px, _scale(asc, px, upem), _scale(desc, px, upem), first,
                                                      len(glyph_rows) - first))
    out = ["/*",
           " * cl_font_inter.h -- the cluster renderer v2's glyph atlases (sdv/cluster).",
           " *",
           " * GENERATED by sdv/cluster/clfont.py from fonts/inter-outlines.txt: do not edit. Rewrite it with",
           " * `python3 -B sdv/cluster/clfont.py write sdv/cluster/cl_font_inter.h`;"
           " tests/test_sdv_cluster_r2.py fails",
           " * while it is stale.",
           " *",
           " * Inter 4.1, SIL Open Font License 1.1 (fonts/OFL-Inter.txt): each font's characters rasterised at its"
           " size",
           " * in pixels, 4-bit coverage run-length coded in cl_fi_rle (a byte a run: the run less one in the high"
           " nibble,",
           " * the coverage in the low). A glyph's adv64 is its advance in 1/64 pixel; (x0, y0) is its box's top-left",
           " * corner relative to the pen on the baseline, y down; w x h its box; rle the offset of its first run."
           " A",
           " * character is its one-byte code: ASCII, and 1..5 for the degree sign, the middle dot, the em dash, the"
           " en",
           " * dash and the superscript two. Included by cl_r2_static.c only.",
           " */",
           "#ifndef CL_FONT_INTER_H",
           "#define CL_FONT_INTER_H",
           "",
           "#include <stdint.h>",
           ""]
    for idx, (name, weight, px, _track, _chars) in enumerate(FONTS):
        out.append("#define CL_FI_%s %d\t/* Inter %s, %d px */" % (name, idx, weight.capitalize(), px))
    out += ["#define CL_FI_FONTS %d" % len(FONTS), "#define CL_FI_GLYPHS %d" % len(glyph_rows), "",
            "typedef struct cl_fi_font {",
            "\tuint16_t px;\t\t/* the em, in pixels */",
            "\tint16_t ascent;\t\t/* pixels above the baseline */",
            "\tint16_t descent;\t/* pixels below it, negative */",
            "\tuint16_t first;\t\t/* its first glyph in cl_fi_glyphs */",
            "\tuint16_t count;",
            "} cl_fi_font;",
            "",
            "typedef struct cl_fi_glyph {",
            "\tuint8_t code;",
            "\tint16_t adv64;",
            "\tint16_t x0, y0;",
            "\tuint16_t w, h;",
            "\tuint32_t rle;",
            "} cl_fi_glyph;",
            "",
            "static const cl_fi_font cl_fi_fonts[CL_FI_FONTS] = {"] + font_rows + ["};", "",
            "static const cl_fi_glyph cl_fi_glyphs[CL_FI_GLYPHS] = {"] + glyph_rows + ["};", ""]
    out.append("static const uint8_t cl_fi_rle[%d] = {" % len(data))
    for i in range(0, len(data), 24):
        out.append("\t" + ", ".join(str(v) for v in data[i:i + 24]) + ",")
    out += ["};", "", "#endif /* CL_FONT_INTER_H */"]
    return "\n".join(out) + "\n"


def main(argv: Sequence[str]) -> int:
    if len(argv) == 2 and argv[0] == "write":
        Path(argv[1]).write_text(text(), encoding="ascii", newline="\n")
        return 0
    if len(argv) == 2 and argv[0] == "check":
        try:
            return 0 if Path(argv[1]).read_text(encoding="ascii") == text() else 1
        except (OSError, UnicodeDecodeError):
            return 1
    if len(argv) == 3 and argv[0] == "extract":
        Path(argv[2]).write_text(extract_text(Path(argv[1])), encoding="ascii", newline="\n")
        return 0
    print("usage: clfont.py write OUT | check FILE | extract ZIP OUT", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
