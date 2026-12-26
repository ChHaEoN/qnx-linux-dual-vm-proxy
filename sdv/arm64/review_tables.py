#!/usr/bin/env python3
"""review_tables.py -- the proof behind a REVIEWED entry of arm64.py for a binary with OpenSSL linked in: every word the A72
scan flags in it lies inside a constant table, and each table is rebuilt here from its definition and found byte for byte.

    python3 sdv/arm64/review_tables.py BINARY --image overspeed-warning --path app/bin/sdv-overspeed-warning

It prints the entry to put in arm64.py's REVIEWED, its words grouped by the table that holds them. Exit 0: every flagged word
is in a table, and an entry REVIEWED already holds for these bytes is the same; 1: a flagged word is in no table, or that entry
differs; 2: the file cannot be read as an arm64 ELF, or nothing in it is flagged. A new build of the binary has another
sha256 and needs a new entry: run this on it. Standard library only; it reads the one file.

The tables: the P-256 multiples of the generator as ecp_nistz256 stores them, and the SHA-256 and SHA-512 round constants.

Does not demonstrate: that control never reaches a table (a static scan reads what the bytes are).
"""
from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import a64scan as a64  # noqa: E402

P = 2**256 - 2**224 + 2**192 + 2**96 - 1
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
Point = Tuple[int, int]
Table = Tuple[int, int, str]


def add(a: Point, b: Point) -> Point:
    """a + b on P-256 (a = b allowed, no point at infinity)."""
    slope = (3 * a[0] * a[0] - 3) * pow(2 * a[1], -1, P) if a == b else (b[1] - a[1]) * pow(b[0] - a[0], -1, P)
    x = (slope * slope - a[0] - b[0]) % P
    return x, (slope * (a[0] - x) - a[1]) % P


def p256_table() -> bytes:
    """37 subtables: subtable i holds j * 2^(7i) * G, j = 1 to 64, affine, each coordinate times 2^256 mod p, little-endian;
    byte b of all 64 points together, for b = 0 to 63."""
    out, base = [], G
    for _i in range(37):
        rows, q = [], base
        for _j in range(64):
            rows.append(b"".join((c * 2**256 % P).to_bytes(32, "little") for c in q))
            q = add(q, base)
        out.append(b"".join(bytes(r[b] for r in rows) for b in range(64)))
        for _k in range(7):
            base = add(base, base)
    return b"".join(out)


def round_constants(count: int, bits: int) -> bytes:
    """The first `bits` bits of the fractional parts of the cube roots of the first `count` primes, little-endian words."""
    primes: List[int] = []
    n = 2
    while len(primes) < count:
        if all(n % q for q in primes):
            primes.append(n)
        n += 1
    out = b""
    for q in primes:
        lo, hi = 0, 1 << (bits + 4)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if mid**3 <= q << (3 * bits) else (lo, mid - 1)
        out += struct.pack("<I" if bits == 32 else "<Q", lo % (1 << bits))
    return out


def definitions() -> List[Tuple[bytes, str]]:
    return [(p256_table(), "P-256 precomputed multiples of the generator: 37 subtables of 64 affine points in Montgomery form, each "
                           "subtable's bytes transposed with a 64-byte stride"),
            (round_constants(64, 32), "SHA-256 round constants K[0..63], 32-bit little-endian words"),
            (round_constants(80, 64), "SHA-512 round constants K[0..79], 64-bit little-endian words")]


def tables_in(data: bytes) -> List[Table]:
    """Where the tables stand whole in the executable sections: [address, end, what]."""
    out = []
    for addr, off, size in a64.exec_sections(data):
        section = data[off:off + size]
        for table, what in definitions():
            at = section.find(table)
            while at >= 0:
                out.append((addr + at, addr + at + len(table), what))
                at = section.find(table, at + 1)
    return sorted(out)


def review(data: bytes) -> Tuple[List[Tuple[Table, List[str]]], List[str]]:
    """([a table, the flagged words in it] for each table that holds one, the flagged words in no table)."""
    words = a64.flagged_words(a64.scan_elf(data))
    held = [(t, [w for w in words if t[0] <= int(w.split()[0], 16) < t[1]]) for t in tables_in(data)]
    placed = {w for _t, ws in held for w in ws}
    return [(t, ws) for t, ws in held if ws], [w for w in words if w not in placed]


def entry_text(sha: str, path: str, image: str, held: Sequence[Tuple[Table, List[str]]]) -> str:
    out = ['    "%s": {' % sha, '        "path": "%s",' % path, '        "image": "%s",' % image, '        "tables": (']
    for (lo, hi, what), _ws in held:
        head, tail = (what[:88], what[88:])
        if tail:
            cut = head.rfind(" ") + 1
            out += ['            (0x%X, 0x%X, "%s"' % (lo, hi, what[:cut]), '                                 "%s"),' % what[cut:]]
        else:
            out.append('            (0x%X, 0x%X, "%s"),' % (lo, hi, what))
    out += ["        ),", '        "words": (']
    for (lo, _hi, what), ws in held:
        out.append("            # in the table at 0x%X: %s" % (lo, what.split(":")[0].split(",")[0]))
        out += ["            " + " ".join('"%s",' % w for w in ws[i:i + 5]) for i in range(0, len(ws), 5)]
    return "\n".join(out + ["        ),", "    },"])


def main(argv: Optional[Sequence[str]] = None, listed: Optional[Dict[str, Dict[str, Any]]] = None) -> int:
    p = argparse.ArgumentParser(prog="review_tables.py", description="prove that every word the A72 scan flags lies in a constant table")
    p.add_argument("binary")
    p.add_argument("--image", required=True)
    p.add_argument("--path", required=True, help="the file's path in the image, with no leading /")
    a = p.parse_args(argv)
    try:
        data = Path(a.binary).read_bytes()
        held, loose = review(data)
    except (OSError, a64.ScanError, struct.error) as exc:
        print("review_tables.py: refused: %s" % exc, file=sys.stderr)
        return 2
    if not held and not loose:
        print("review_tables.py: refused: the scan flags no word in this file", file=sys.stderr)
        return 2
    if loose:
        print("review_tables.py: %d flagged word(s) in no table, so no entry: %s" % (len(loose), loose[:10]), file=sys.stderr)
        return 1
    sha = hashlib.sha256(data).hexdigest()
    print(entry_text(sha, a.path, a.image, held))
    if listed is None:
        import arm64
        listed = arm64.REVIEWED
    old = listed.get(sha)
    want = {"path": a.path, "image": a.image, "tables": tuple(t for t, _ws in held), "words": tuple(w for _t, ws in held for w in ws)}
    if old is not None and old != want:
        print("review_tables.py: REVIEWED holds another entry for these bytes", file=sys.stderr)
        return 1
    print("review_tables.py: every flagged word (%d) is in a table; REVIEWED %s"
          % (len(want["words"]), "holds this entry" if old else "has no entry yet"), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
