"""scenefont.py -- the scene's glyph atlas data: Inter's outlines into sdv/cluster/scene/scene_font.hpp (sdv/cluster/scene;
the project's design notes).

    python3 -B sdv/cluster/scene/scenefont.py extract ZIP OUT     fonts/scene-outlines.txt, from Inter's release archive
    python3 -B sdv/cluster/scene/scenefont.py write OUT           the header, from fonts/scene-outlines.txt
    python3 -B sdv/cluster/scene/scenefont.py check FILE          0 when FILE is what write writes now, else 1

The outline reader, the rasteriser and the run-length code are clfont.py's (sdv/cluster, the renderer v2's font tool), imported
and not copied, so that the two draw the same letters. What is this module's own: the sizes the scene writes, and its characters,
which are Latin-1 and a few more, because a street's name comes from the feed. clfont.py is looked for beside this folder, and in
the folder SDV_CLFONT_DIR names; only these three commands need it, never a build.

Inter 4.1 is under the SIL Open Font License 1.1 (fonts/OFL-Inter.txt); it declares no Reserved Font Name. Standard library only,
and nothing here reads the network.
"""
import hashlib
import os
import struct
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Sequence

HERE = Path(__file__).resolve().parent
OUTLINES = HERE / "fonts" / "scene-outlines.txt"
DIGITS = "0123456789"
ASCII = "".join(chr(c) for c in range(32, 127))
LATIN = ASCII + "".join(chr(c) for c in range(0xA1, 0x100) if c != 0xAD) + "ŒœŠšŸŽž–—‘’“”„…"
CAPS = "".join(chr(c) for c in range(32, 96))

# The fonts: the C++ name, Inter's weight, the size in pixels, and the characters.
FONTS = (
    ("kFontDist", "medium", 44, DIGITS + "., <Arive"),
    ("kFontText", "regular", 24, LATIN),
    ("kFontSmall", "regular", 16, LATIN),
    ("kFontLabel", "medium", 18, CAPS + "\u00b7"),
)


def tool() -> Any:
    """clfont.py, from beside this folder or from SDV_CLFONT_DIR."""
    for d in (HERE.parent, Path(os.environ.get("SDV_CLFONT_DIR", "") or HERE.parent)):
        if (d / "clfont.py").is_file():
            sys.path.insert(0, str(d))
            import importlib

            return importlib.import_module("clfont")
    raise SystemExit("scenefont: clfont.py is not in sdv/cluster, and SDV_CLFONT_DIR names no folder with it")


def extract_text(zip_path: Path) -> str:
    cf = tool()
    if hashlib.sha256(zip_path.read_bytes()).hexdigest() != cf.ZIP_SHA256:
        raise SystemExit("scenefont: the archive is not Inter-4.1.zip (its sha256 differs)")
    lines = ["# Inter 4.1's outlines of the characters the scene writes, written by",
             "# `python3 -B sdv/cluster/scene/scenefont.py extract Inter-4.1.zip OUT` from Inter-4.1.zip (sha256",
             "# %s)." % cf.ZIP_SHA256,
             "# Inter is licensed under the SIL Open Font License 1.1, whose text is OFL-Inter.txt beside this file; this file",
             "# is a Modified Version of the Font Software under it (outlines converted, composites flattened, a subset of the",
             "# glyphs), and Inter declares no Reserved Font Name. The form is clfont.py's outlines file."]
    with zipfile.ZipFile(str(zip_path)) as z:
        for weight in sorted({f[1] for f in FONTS}):
            t = cf._tables(z.read(cf.TTF[weight]))
            upem = struct.unpack(">H", t["head"][18:20])[0]
            asc, desc = struct.unpack(">hh", t["hhea"][4:8])
            nmetrics = struct.unpack(">H", t["hhea"][34:36])[0]
            cmap = cf._cmap(t["cmap"])
            lines.append("font %s upem %d asc %d desc %d" % (weight, upem, asc, desc))
            for u in sorted({ord(c) for _n, w, _px, cs in FONTS if w == weight for c in cs}):
                gid = cmap[u]
                m = min(gid, nmetrics - 1)
                adv = struct.unpack(">H", t["hmtx"][4 * m:4 * m + 2])[0]
                lines.append("g %s U+%04X adv %d" % (weight, u, adv))
                for c in cf._glyph(t, gid):
                    lines.append("c " + " ".join("%d,%d,%d" % pt for pt in c))
    return "\n".join(lines) + "\n"


def text() -> str:
    cf = tool()
    metrics, glyphs = cf.read_outlines(OUTLINES.read_text(encoding="ascii"))
    rows: Dict[str, List[str]] = {"font": [], "glyph": []}
    data: List[int] = []
    for _name, weight, px, chars in FONTS:
        upem, asc, desc = metrics[weight]
        first = len(rows["glyph"])
        for ch in sorted(set(chars)):
            adv, contours = glyphs[(weight, ord(ch))]
            x0, y0, w, h, cov = cf.rasterise(contours, px, upem)
            rows["glyph"].append("\t{ %d, %d, %d, %d, %d, %d, %d },"
                                 % (ord(ch), cf._scale(adv, px * cf.SUB, upem), x0, y0, w, h, len(data)))
            data.extend(cf.rle(cov))
        rows["font"].append("\t{ %d, %d, %d, %d, %d }," % (px, cf._scale(asc, px, upem), cf._scale(desc, px, upem), first,
                                                        len(rows["glyph"]) - first))
    out = ["/*",
           " * scene_font.hpp -- the scene's glyphs (sdv/cluster/scene).",
           " *",
           " * GENERATED by sdv/cluster/scene/scenefont.py from fonts/scene-outlines.txt: do not edit. Rewrite it with",
           " * `python3 -B sdv/cluster/scene/scenefont.py write sdv/cluster/scene/scene_font.hpp`.",
           " *",
           " * Inter 4.1, SIL Open Font License 1.1 (fonts/OFL-Inter.txt): each font's characters rasterised at its size in",
           " * pixels, 4-bit coverage run-length coded in kFontRle (a byte a run: the run less one in the high nibble, the",
           " * coverage in the low). A glyph's adv64 is its advance in 1/64 pixel; (x0, y0) is its box's top-left corner from",
           " * the pen on the baseline, y down; w x h its box; rle the offset of its first run; code its Unicode code point,",
           " * rising within a font. Included by scene_ui.cpp only.",
           " */",
           "#ifndef SDV_SCENE_FONT_HPP",
           "#define SDV_SCENE_FONT_HPP",
           "",
           "#include <cstdint>",
           "",
           "namespace sdv::scene {",
           ""]
    for i, (name, weight, px, _chars) in enumerate(FONTS):
        out.append("constexpr int %s = %d;\t/* Inter %s, %d px */" % (name, i, weight.capitalize(), px))
    out += ["constexpr int kFonts = %d;" % len(FONTS),
            "constexpr int kFontGlyphs = %d;" % len(rows["glyph"]),
            "",
            "struct FontInfo {", "\tuint16_t px;", "\tint16_t ascent, descent;", "\tuint16_t first, count;", "};", "",
            "struct FontGlyph {", "\tuint16_t code;", "\tint16_t adv64, x0, y0;", "\tuint16_t w, h;", "\tuint32_t rle;", "};", "",
            "constexpr FontInfo kFontInfo[kFonts] = {"] + rows["font"] + ["};", "",
            "constexpr FontGlyph kFontGlyph[kFontGlyphs] = {"] + rows["glyph"] + ["};", "",
            "constexpr uint32_t kFontRleBytes = %d;" % len(data),
            "constexpr uint8_t kFontRle[kFontRleBytes] = {"]
    out += ["\t" + ",".join(str(v) for v in data[i:i + 32]) + "," for i in range(0, len(data), 32)]
    out += ["};", "", "}  // namespace sdv::scene", "", "#endif  // SDV_SCENE_FONT_HPP"]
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
    print("usage: scenefont.py extract ZIP OUT | write OUT | check FILE", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
