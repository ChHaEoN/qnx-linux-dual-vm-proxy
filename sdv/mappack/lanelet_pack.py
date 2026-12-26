"""lanelet_pack.py -- a Lanelet2 map file to the QM feed's map pack QCM1.

    python3 lanelet_pack.py LANELET2_MAP.osm --sha256 HEX64 --out DIR [--osm EXTRACT.osm] [--credit TEXT]

The pack's format, its encoder and its refusals are `sdv/cluster/clmap.py`; this module only reads a
map and hands clmap the parts. Standard library only. The pack is written to `DIR/<map id in hex>.qcm` and is never put in git.

WHAT IS READ. A Lanelet2 `.osm` file (Autoware's form): nodes carrying `local_x` and `local_y` in metres (x east, y north), ways
that are lane bounds, and relations `type=lanelet`, `subtype=road` with one `left` and one `right` way. Only road lanelets
become lanes of the pack; crosswalks, walkways and everything else are left out. Coordinates are written in centimetres. A
way may be drawn either way round (one divider can serve two opposite lanes): as in Lanelet2, the roles decide, and both bounds
are taken in the direction that has the left one on the left.

WHAT IS MADE.
- The centre line of a lane is the midpoint of its two bounds, taken at equal fractions of each bound's length, then simplified
  to 5 cm (Douglas-Peucker); its two end points are exactly the midpoints of the bounds' end nodes.
- Successors: lane B follows lane A when B's two bounds start at the cm positions where A's two bounds end.
- A lane is a junction lane when a lane before it has two or more successors, or a lane after it has two or more lanes before
  it; but not when both its bounds are painted (solid or dashed), which is a road that meets another without a connecting lane.
  The road into a junction and the road out of it are not junction lanes.
- The turn of a lane is set only where a lane before it has two or more successors: the heading change over it is left or right
  from 45 degrees, a U-turn from 150. A bend with no choice gives no instruction. The change runs from the end of the lane
  before to the start of the lane after (its own end where there is none), each over at least 50 cm: the first and last chords
  of a short, coarsely drawn U-turn are far from the headings at its ends.
- Limit: the lanelet's `speed_limit` in km/h, 1..250; the averaged limit of a junction lane is left out, as is a value that
  is not a plain km/h number.
- Lines (the bound ways of the road lanelets, each once): a way whose lanelets are all junction lanes, or whose type is
  `virtual`, is kind 5 (inside a junction, not drawn); a `subtype` of solid or dashed (also the double forms) is kind 3 or 4;
  otherwise a way two or more lanelets use is a divider (2) and one that a single lanelet uses is an edge (1).
- `--osm EXTRACT`: an OpenStreetMap extract. The map's own latitude and longitude are not used: maps with a local projector
  carry made-up ones near 0, 0. The map frame must be the transverse Mercator plane centred on the extract's `<bounds>`, which is
  how the map is built from the same extract; it is refused when fewer than four in five of the lanes' middles are within
  5 m of a named street. From the extract come the buildings (closed ways tagged `building`, near the lanes; a height only from a
  `height` tag, in metres; multipolygon relations are not read) and the street names (a lane's own `name` tag first, else the
  named `highway` way nearest to its middle within 15 m; a lane that turns takes the name of the lane it leads into). Names
  are cut at 40 bytes at a character. The credit becomes "(c) OpenStreetMap contributors" (with the copyright sign) and an
  ODbL note is written beside the pack.
- The map id is the first four bytes of the file's sha256 as a little-endian u32 (0 becomes 1).

WHAT IT REFUSES (PackError.rule): `pin` (the file is not the pinned sha256, or the pin is not 64 hex digits), `xml-size`, `xml`
(not well-formed, or any DOCTYPE or entity declaration: no external entity is ever read), `lanelet` (a road lanelet that is
malformed, its bounds missing, or a duplicate id), `bounds` (the two bounds enclose nothing: no left and right), `geometry` (a coordinate
missing, not finite or outside the wire's range, a zero-length lane, a part over 65535 points), `id` (a lanelet id above u32),
`size` (the pack would pass 512 KiB), `no-lanes`, `credit` (no `--osm` and no `--credit`), `projection`.

Untrusted input: expat is used directly with the DOCTYPE and entity handlers refusing, and the file is size-capped before it
is read. Every value is a map value; there is no measured figure here.

The credit "(c) OpenStreetMap contributors" and the ODbL note follow sdv/cluster/QM-FEED.md.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import re
import sys
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from xml.parsers import expat

_CLUSTER = Path(__file__).resolve().parent.parent / "cluster"
if str(_CLUSTER) not in sys.path:
    sys.path.insert(0, str(_CLUSTER))
_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
import clmap  # noqa: E402

sys.dont_write_bytecode = _saved

MAX_XML_BYTES = 128 * 1024 * 1024
TOLERANCE_CM = 5.0
TURN_MIN_DEG = 45.0
UTURN_MIN_DEG = 150.0
HEADING_BASE_CM = 50.0
NAME_MAX_BYTES = 40
NAME_RADIUS_CM = 1500.0
BUILDING_MARGIN_CM = 10000.0
ON_STREET_CM = 500.0
ON_STREET_SHARE = 0.8
COORD_MAX_CM = 2_000_000_000
U16_MAX = 65535
U32_MAX = 0xFFFFFFFF
OSM_CREDIT = "\u00a9 OpenStreetMap contributors"
ODBL_NOTE = (
    "This pack contains data derived from OpenStreetMap: " + OSM_CREDIT + ".\n"
    "OpenStreetMap data is available under the Open Database Licence (ODbL) 1.0.\n"
    "Licence text and attribution rules: https://www.openstreetmap.org/copyright\n"
)
_SKIP_HIGHWAYS = {"footway", "path", "steps", "cycleway", "pedestrian", "corridor", "bridleway", "track"}
_LIMIT_RE = re.compile(r"^\s*(\d{1,3})(?:\.\d+)?\s*(?:km/h)?\s*$")
_HEIGHT_RE = re.compile(r"^\s*(\d{1,4}(?:\.\d+)?)\s*(?:m)?\s*$")

Point = Tuple[float, float]


class PackError(Exception):
    """A refusal; `rule` is one of the names in the module docstring."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__("%s: %s" % (rule, message))
        self.rule = rule


# --- reading the XML -------------------------------------------------------------------------------------------------------

@dataclass
class Way:
    nds: List[int] = field(default_factory=list)
    tags: Dict[str, str] = field(default_factory=dict)


@dataclass
class Relation:
    members: List[Tuple[str, int, str]] = field(default_factory=list)
    tags: Dict[str, str] = field(default_factory=dict)


@dataclass
class Doc:
    # node id -> (lat, lon, local_x, local_y); a missing value is None
    nodes: Dict[int, Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]] = field(default_factory=dict)
    ways: Dict[int, Way] = field(default_factory=dict)
    relations: Dict[int, Relation] = field(default_factory=dict)
    dup_relations: List[int] = field(default_factory=list)
    bounds: Optional[Tuple[float, float, float, float]] = None      # minlat, minlon, maxlat, maxlon


def _float(s: Optional[str], limit: float = COORD_MAX_CM / 100.0) -> Optional[float]:
    if s is None:
        return None
    try:
        v = float(s)
    except ValueError:
        raise PackError("xml", "a coordinate is not a number") from None
    if not abs(v) <= limit:
        raise PackError("geometry", "a coordinate is not finite or out of range")
    return v


def read_osm(path: str, *, max_bytes: int = MAX_XML_BYTES, way_filter: Optional[Callable[[Dict[str, str]], bool]] = None,
             relations: bool = True) -> Doc:
    """Parse an .osm file with expat directly. DOCTYPE and entity declarations are refused; the size is capped first and again
    while reading. `way_filter` (on a way's tags) drops ways that are not wanted; `relations=False` drops relations."""
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise PackError("xml", "cannot read the file: %s" % e.__class__.__name__) from None
    if size > max_bytes:
        raise PackError("xml-size", "the file is over the cap")
    doc = Doc()
    cur: Dict[str, object] = {}

    def refuse(*_a: object) -> None:
        raise PackError("xml", "a DOCTYPE or entity declaration is refused")

    def start(name: str, attrs: Dict[str, str]) -> None:
        try:
            if name == "node":
                cur.clear()
                cur.update(kind="node", id=int(attrs["id"]), lat=_float(attrs.get("lat"), 90.0), lon=_float(attrs.get("lon"), 180.0),
                           x=None, y=None)
            elif name == "bounds":
                lat0, lon0, lat1, lon1 = (float(attrs[k]) for k in ("minlat", "minlon", "maxlat", "maxlon"))
                if not (-89.0 <= lat0 <= lat1 <= 89.0 and -180.0 <= lon0 <= lon1 <= 180.0):
                    raise PackError("geometry", "the bounds are out of range")
                doc.bounds = (lat0, lon0, lat1, lon1)
            elif name == "way":
                cur.clear()
                cur.update(kind="way", id=int(attrs["id"]), way=Way())
            elif name == "relation":
                cur.clear()
                cur.update(kind="rel", id=int(attrs["id"]), rel=Relation())
            elif name == "nd" and cur.get("kind") == "way":
                cur["way"].nds.append(int(attrs["ref"]))  # type: ignore[attr-defined]
            elif name == "member" and cur.get("kind") == "rel":
                cur["rel"].members.append((attrs.get("type", ""), int(attrs["ref"]), attrs.get("role", "")))  # type: ignore[attr-defined]
            elif name == "tag" and cur:
                k, v = attrs["k"], attrs["v"]
                kind = cur.get("kind")
                if kind == "node":
                    if k == "local_x":
                        cur["x"] = _float(v)
                    elif k == "local_y":
                        cur["y"] = _float(v)
                elif kind == "way":
                    cur["way"].tags[k] = v  # type: ignore[attr-defined]
                elif kind == "rel":
                    cur["rel"].tags[k] = v  # type: ignore[attr-defined]
        except (KeyError, ValueError):
            raise PackError("xml", "a required attribute is missing or malformed") from None

    def end(name: str) -> None:
        kind = cur.get("kind")
        if name == "node" and kind == "node":
            doc.nodes[int(cur["id"])] = (cur["lat"], cur["lon"], cur["x"], cur["y"])  # type: ignore[assignment, call-overload]
            cur.clear()
        elif name == "way" and kind == "way":
            w: Way = cur["way"]  # type: ignore[assignment]
            if way_filter is None or way_filter(w.tags):
                doc.ways[int(cur["id"])] = w  # type: ignore[call-overload]
            cur.clear()
        elif name == "relation" and kind == "rel":
            if relations:
                rid = int(cur["id"])  # type: ignore[call-overload]
                if rid in doc.relations:
                    doc.dup_relations.append(rid)
                doc.relations[rid] = cur["rel"]  # type: ignore[assignment]
            cur.clear()

    p = expat.ParserCreate()
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    p.StartElementHandler = start
    p.EndElementHandler = end
    read = 0
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                read += len(chunk)
                if read > max_bytes:
                    raise PackError("xml-size", "the file is over the cap")
                p.Parse(chunk, False)
            p.Parse(b"", True)
    except expat.ExpatError:
        raise PackError("xml", "the file is not well-formed XML") from None
    except OSError as e:
        raise PackError("xml", "cannot read the file: %s" % e.__class__.__name__) from None
    return doc


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- geometry --------------------------------------------------------------------------------------------------------------

def _cum(poly: Sequence[Point]) -> List[float]:
    out = [0.0]
    for a, b in zip(poly, poly[1:]):
        out.append(out[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    return out


def _at(poly: Sequence[Point], cum: Sequence[float], d: float) -> Point:
    if d <= 0.0 or cum[-1] == 0.0:
        return poly[0]
    if d >= cum[-1]:
        return poly[-1]
    i = bisect_right(cum, d) - 1
    seg = cum[i + 1] - cum[i]
    if seg == 0.0:
        return poly[i]
    f = (d - cum[i]) / seg
    return (poly[i][0] + f * (poly[i + 1][0] - poly[i][0]), poly[i][1] + f * (poly[i + 1][1] - poly[i][1]))


def _dist_seg(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = 0.0 if n == 0.0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def simplify(poly: Sequence[Point], tol: float = TOLERANCE_CM) -> List[Point]:
    """Douglas-Peucker without recursion; the first and last points are always kept."""
    n = len(poly)
    if n <= 2:
        return list(poly)
    keep = [False] * n
    keep[0] = keep[-1] = True
    todo = [(0, n - 1)]
    while todo:
        lo, hi = todo.pop()
        far, at = -1.0, -1
        for i in range(lo + 1, hi):
            d = _dist_seg(poly[i], poly[lo], poly[hi])
            if d > far:
                far, at = d, i
        if at >= 0 and far > tol:
            keep[at] = True
            todo.append((lo, at))
            todo.append((at, hi))
    return [p for p, k in zip(poly, keep) if k]


def centre_line(left: Sequence[Point], right: Sequence[Point]) -> List[Point]:
    """Midpoints of the bounds at equal fractions of their lengths; as many points as the longer bound has."""
    cl, cr = _cum(left), _cum(right)
    n = max(len(left), len(right))
    out: List[Point] = []
    for i in range(n):
        t = i / (n - 1)
        a, b = _at(left, cl, t * cl[-1]), _at(right, cr, t * cr[-1])
        out.append(((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0))
    return out


def _direction(poly: Sequence[Point], from_end: bool) -> float:
    """Heading [rad] of the line near its start, or near its end, over at least HEADING_BASE_CM where it has that much."""
    pts = list(reversed(poly)) if from_end else list(poly)
    ref = pts[0]
    far = pts[-1]
    for q in pts[1:]:
        if math.hypot(q[0] - ref[0], q[1] - ref[1]) >= HEADING_BASE_CM:
            far = q
            break
    if from_end:
        return math.atan2(ref[1] - far[1], ref[0] - far[0])
    return math.atan2(far[1] - ref[1], far[0] - ref[0])


def heading_change_deg(entry: float, leave: float) -> float:
    """Signed heading change [deg] between two headings [rad], left (counter-clockwise) positive, in (-180, 180]."""
    return -((-math.degrees(leave - entry) + 180.0) % 360.0 - 180.0)


def turn_of(change_deg: float) -> int:
    a = abs(change_deg)
    if a >= UTURN_MIN_DEG:
        return 3
    if a >= TURN_MIN_DEG:
        return 1 if change_deg > 0 else 2
    return 0


def _cm(p: Point) -> Tuple[int, int]:
    return round(p[0]), round(p[1])


def orient(left: List[Point], right: List[Point]) -> Tuple[List[Point], List[Point]]:
    """The two bounds in the lane's direction of travel, whichever way round the ways are drawn: first made to run the same way
    (their ends paired the nearer way), then turned so that the left one is on the left (left out and right back is clockwise)."""
    if (math.dist(left[0], right[0]) + math.dist(left[-1], right[-1])
            > math.dist(left[0], right[-1]) + math.dist(left[-1], right[0])):
        right = right[::-1]
    x0, y0 = left[0]
    ring = [(x - x0, y - y0) for x, y in left + right[::-1]]
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))
    if abs(area) < 1.0:
        raise PackError("bounds", "the two bounds of a lanelet enclose nothing: no left and right")
    return (left[::-1], right[::-1]) if area > 0.0 else (left, right)


# --- reading the lanelets --------------------------------------------------------------------------------------------------

@dataclass
class _Lane:
    id: int
    tags: Dict[str, str]
    left_way: int
    right_way: int
    centre: List[Point]
    start_key: Tuple[int, int, int, int]
    end_key: Tuple[int, int, int, int]
    painted: bool           # both bounds are tagged solid or dashed
    succs: List[int] = field(default_factory=list)
    preds: List[int] = field(default_factory=list)
    turn: int = 0
    junction: bool = False


def _paint(way: Way) -> int:
    """The line kind a way's own `subtype` gives, or 0."""
    sub = way.tags.get("subtype", "")
    return clmap.KIND_SOLID if sub.startswith("solid") else clmap.KIND_DASHED if sub.startswith("dashed") else 0


def _way_points(doc: Doc, way_id: int, what: str) -> List[Point]:
    w = doc.ways.get(way_id)
    if w is None or len(w.nds) < 2:
        raise PackError("lanelet", "%s way is missing or has fewer than two nodes" % what)
    out: List[Point] = []
    for nid in w.nds:
        n = doc.nodes.get(nid)
        if n is None or n[2] is None or n[3] is None:
            raise PackError("geometry", "a node of a bound has no local_x and local_y")
        out.append((n[2] * 100.0, n[3] * 100.0))
    return out


def _read_lanes(doc: Doc) -> List[_Lane]:
    roads = [(rid, r) for rid, r in doc.relations.items() if r.tags.get("type") == "lanelet" and r.tags.get("subtype") == "road"]
    if any(rid in doc.dup_relations for rid, _ in roads):
        raise PackError("lanelet", "two relations share one id")
    lanes: List[_Lane] = []
    for rid, rel in sorted(roads):
        if not 0 <= rid <= U32_MAX:
            raise PackError("id", "a lanelet id does not fit u32")
        left = [m for m in rel.members if m[0] == "way" and m[2] == "left"]
        right = [m for m in rel.members if m[0] == "way" and m[2] == "right"]
        if len(left) != 1 or len(right) != 1:
            raise PackError("lanelet", "a road lanelet must have exactly one left and one right way")
        lp, rp = _way_points(doc, left[0][1], "a left"), _way_points(doc, right[0][1], "a right")
        if _cum(lp)[-1] < 1.0 and _cum(rp)[-1] < 1.0:
            raise PackError("geometry", "a lane has no length")
        lp, rp = orient(lp, rp)
        c = centre_line(lp, rp)
        if _cum(c)[-1] < 1.0:
            raise PackError("geometry", "a lane has no length")
        painted = all(_paint(doc.ways[m[0][1]]) for m in (left, right))
        lanes.append(_Lane(rid, rel.tags, left[0][1], right[0][1], c, _cm(lp[0]) + _cm(rp[0]), _cm(lp[-1]) + _cm(rp[-1]), painted))
    if not lanes:
        raise PackError("no-lanes", "the map holds no road lanelet")
    return lanes


def _link(lanes: List[_Lane]) -> None:
    starts: Dict[Tuple[int, int, int, int], List[int]] = {}
    for j, ln in enumerate(lanes):
        starts.setdefault(ln.start_key, []).append(j)
    for i, ln in enumerate(lanes):
        ln.succs = [j for j in starts.get(ln.end_key, []) if j != i]
        for j in ln.succs:
            lanes[j].preds.append(i)
    for ln in lanes:
        choice = any(len(lanes[i].succs) >= 2 for i in ln.preds)
        ln.junction = not ln.painted and (choice or any(len(lanes[j].preds) >= 2 for j in ln.succs))
        if choice:
            leave = _direction(lanes[ln.succs[0]].centre, False) if ln.succs else _direction(ln.centre, True)
            ln.turn = turn_of(heading_change_deg(_direction(lanes[ln.preds[0]].centre, True), leave))


def _limit(lane: _Lane) -> int:
    if lane.junction:
        return 0
    m = _LIMIT_RE.match(lane.tags.get("speed_limit", ""))
    if not m:
        return 0
    v = int(m.group(1))
    return v if 1 <= v <= clmap.LIMIT_MAX else 0


def cut_name(name: str) -> str:
    """The name stripped, cut at NAME_MAX_BYTES of UTF-8 at a character boundary."""
    s = "".join(ch for ch in name.strip() if ch >= " " and ch != "\x7f")
    raw = s.encode("utf-8")
    if len(raw) <= NAME_MAX_BYTES:
        return s
    return raw[:NAME_MAX_BYTES].decode("utf-8", "ignore")


# --- the OpenStreetMap extract ---------------------------------------------------------------------------------------------

def projection(doc: Doc) -> Callable[[float, float], Point]:
    """latitude, longitude -> map frame [cm]: transverse Mercator (WGS84, scale 1) centred on the extract's bounds, to second
    order, which is far below a centimetre over an extract of a few kilometres."""
    if doc.bounds is None:
        raise PackError("projection", "the extract has no bounds element to centre the map frame on")
    lat0, lon0 = (doc.bounds[0] + doc.bounds[2]) / 2.0, (doc.bounds[1] + doc.bounds[3]) / 2.0
    e2 = 0.0066943799901413165

    def project(lat: float, lon: float) -> Point:
        phi, dlon = math.radians(lat), math.radians(lon - lon0)
        half = 1.0 - e2 * math.sin(math.radians(lat + lat0) / 2.0) ** 2
        east = 637813700.0 / math.sqrt(1.0 - e2 * math.sin(phi) ** 2) * math.cos(phi) * dlon
        north = 637813700.0 * (1.0 - e2) / half ** 1.5 * math.radians(lat - lat0)
        return east, north + east * math.sin(phi) * dlon / 2.0

    return project


def _osm_way_filter(tags: Dict[str, str]) -> bool:
    return ("building" in tags and tags["building"] != "no") or ("highway" in tags and "name" in tags)


def _ring(doc: Doc, w: Way, project: Callable[[float, float], Point]) -> Optional[List[Point]]:
    pts: List[Point] = []
    for nid in w.nds:
        n = doc.nodes.get(nid)
        if n is None or n[0] is None or n[1] is None:
            return None
        pts.append(project(n[0], n[1]))
    return pts


def _buildings(doc: Doc, project: Callable[[float, float], Point], box: Tuple[float, float, float, float]) -> List[Tuple[List[Tuple[int, int]], int]]:
    out: List[Tuple[List[Tuple[int, int]], int]] = []
    for wid in sorted(doc.ways):
        w = doc.ways[wid]
        if "building" not in w.tags or w.tags["building"] == "no" or len(w.nds) < 4 or w.nds[0] != w.nds[-1]:
            continue
        ring = _ring(doc, w, project)
        if ring is None:
            continue
        ring = ring[:-1]
        if len(ring) < 3 or len(ring) > U16_MAX:
            continue
        if not any(box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3] for p in ring):
            continue
        cmpts = [_cm(p) for p in ring]
        m = _HEIGHT_RE.match(w.tags.get("height", ""))
        h = round(float(m.group(1)) * 10) if m else 0
        out.append((cmpts, h if 1 <= h <= U16_MAX else 0))
    return out


def _streets(doc: Doc, project: Callable[[float, float], Point], box: Tuple[float, float, float, float]) -> List[Tuple[Point, Point, str]]:
    """The segments of the named streets that touch the box."""
    out: List[Tuple[Point, Point, str]] = []
    for wid in sorted(doc.ways):
        w = doc.ways[wid]
        name = w.tags.get("name")
        if not name or "highway" not in w.tags or w.tags["highway"] in _SKIP_HIGHWAYS:
            continue
        line = _ring(doc, w, project) or []
        out += [(a, b, name) for a, b in zip(line, line[1:])
                if max(a[0], b[0]) >= box[0] and min(a[0], b[0]) <= box[2] and max(a[1], b[1]) >= box[1] and min(a[1], b[1]) <= box[3]]
    return out


def _nearest(streets: Sequence[Tuple[Point, Point, str]], p: Point) -> Tuple[float, str]:
    """Distance [cm] to the nearest named street and its name (the first in way-id order on a tie)."""
    best = (math.inf, "")
    for a, b, name in streets:
        d = _dist_seg(p, a, b)
        if d < best[0]:
            best = (d, name)
    return best


# --- the conversion --------------------------------------------------------------------------------------------------------

@dataclass
class Result:
    pack: bytes
    map_id: int
    counts: Dict[str, int]
    notice: str = ""

    @property
    def file_name(self) -> str:
        return "%08x.qcm" % self.map_id


def map_id_of(digest: bytes) -> int:
    v = int.from_bytes(digest[:4], "little")
    return v if v else 1


def _line_kind(way: Way, users: List[_Lane]) -> int:
    if all(u.junction for u in users) or way.tags.get("type") == "virtual":
        return clmap.KIND_JUNCTION
    return _paint(way) or (clmap.KIND_DIVIDER if len(users) >= 2 else clmap.KIND_EDGE)


def _count_ok(n: int, what: str) -> int:
    if n > U16_MAX:
        raise PackError("geometry", "%s has more than 65535 points" % what)
    return n


def convert(path: str, *, sha256: str, osm: Optional[str] = None, credit: Optional[str] = None,
            max_xml_bytes: int = MAX_XML_BYTES) -> Result:
    """The pack of a pinned Lanelet2 file (and, with `osm`, an OpenStreetMap extract). Raises PackError."""
    pin = sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise PackError("pin", "the pinned sha256 is not 64 hex digits")
    if osm is None and not (credit and credit.strip()):
        raise PackError("credit", "without --osm a --credit is required: a pack's credit is never empty")
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise PackError("xml", "cannot read the file: %s" % e.__class__.__name__) from None
    if size > max_xml_bytes:
        raise PackError("xml-size", "the file is over the cap")
    actual = sha256_of(path)
    if actual != pin:
        raise PackError("pin", "the file is not the pinned map")
    doc = read_osm(path, max_bytes=max_xml_bytes)
    lanes = _read_lanes(doc)
    _link(lanes)

    # points: lane centre lines, then lines, then buildings, in one pool
    pool: List[Tuple[int, int]] = []

    def put(poly: Sequence[Point]) -> Tuple[int, int]:
        first = len(pool)
        pool.extend(_cm(p) for p in poly)
        return first, _count_ok(len(poly), "a line")

    lane_pts: List[Tuple[int, int]] = []
    lane_len: List[int] = []
    simple: List[List[Point]] = []
    for ln in lanes:
        s = simplify(ln.centre)
        simple.append(s)
        lane_pts.append(put(s))
        lane_len.append(round(_cum(ln.centre)[-1]))

    names: List[str] = [cut_name(ln.tags.get("name", "")) for ln in lanes]
    buildings: List[Tuple[List[Tuple[int, int]], int]] = []
    odbl = False
    if osm is not None:
        extra = read_osm(osm, max_bytes=max_xml_bytes, way_filter=_osm_way_filter, relations=False)
        project = projection(extra)
        xs = [p[0] for ln in lanes for p in ln.centre]
        ys = [p[1] for ln in lanes for p in ln.centre]
        box = (min(xs) - BUILDING_MARGIN_CM, min(ys) - BUILDING_MARGIN_CM, max(xs) + BUILDING_MARGIN_CM, max(ys) + BUILDING_MARGIN_CM)
        buildings = _buildings(extra, project, box)
        streets = _streets(extra, project, box)
        near: List[Tuple[float, str]] = []
        for pts in simple:
            c = _cum(pts)
            near.append(_nearest(streets, _at(pts, c, c[-1] / 2.0)))
        if sum(1 for d, _n in near if d <= ON_STREET_CM) < ON_STREET_SHARE * len(lanes):
            raise PackError("projection", "the lanes are not on the extract's streets: it is not the map's, or not its frame")
        street = [cut_name(n) if d <= NAME_RADIUS_CM else "" for d, n in near]
        for i, ln in enumerate(lanes):
            if not names[i] and ln.turn == 0:
                names[i] = street[i]
        for i, ln in enumerate(lanes):
            if not names[i] and ln.turn != 0:
                into = [names[j] for j in ln.succs if names[j]]
                names[i] = into[0] if into else street[i]
        odbl = True

    pack_credit = OSM_CREDIT if odbl else str(credit).strip()
    if odbl and credit and credit.strip():
        pack_credit += " | " + credit.strip()

    users: Dict[int, List[_Lane]] = {}
    for ln in lanes:
        users.setdefault(ln.left_way, []).append(ln)
        users.setdefault(ln.right_way, []).append(ln)
    lines: List[Tuple[int, int, int]] = []
    for wid in sorted(users):
        poly = simplify(_way_points(doc, wid, "a bound"))
        first, count = put(poly)
        lines.append((first, count, _line_kind(doc.ways[wid], users[wid])))
    blds: List[Tuple[int, int, int]] = []
    for ring, h in buildings:
        first = len(pool)
        pool.extend(ring)
        blds.append((first, len(ring), h))

    limits = [_limit(ln) for ln in lanes]
    lane_dicts: List[Dict[str, object]] = []
    for i, ln in enumerate(lanes):
        d: Dict[str, object] = dict(id=ln.id, first_point=lane_pts[i][0], count=lane_pts[i][1], turn=ln.turn, limit=limits[i],
                                    length=lane_len[i], succs=list(ln.succs))
        if names[i]:
            d["name"] = names[i]
        lane_dicts.append(d)
    map_id = map_id_of(bytes.fromhex(actual))
    try:
        pack = clmap.encode(map_id, pack_credit, lines=lines, buildings=blds, lanes=lane_dicts, points=pool)
    except clmap.MapError as e:
        if e.rule == "size":
            raise PackError("size", "the pack would pass %d bytes" % clmap.MAX_BYTES) from None
        raise PackError(e.rule or "lanelet", str(e)) from None
    counts = dict(lanes=len(lanes), lines=len(lines), buildings=len(blds), points=len(pool), successors=sum(len(ln.succs) for ln in lanes),
                  turns=sum(1 for ln in lanes if ln.turn), named=sum(1 for n in names if n),
                  junction_limits_left_out=sum(1 for ln in lanes if ln.junction and _LIMIT_RE.match(ln.tags.get("speed_limit", ""))),
                  bytes=len(pack))
    return Result(pack, map_id, counts, ODBL_NOTE if odbl else "")


def write_result(res: Result, out_dir: str) -> str:
    """Write the pack (and the ODbL note when there is one) into out_dir; returns the pack's file name. The note is in
    place before an OpenStreetMap pack is, and a pack without one leaves no older note beside it."""
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, res.file_name)
    tmp = target + ".tmp"
    with open(tmp, "wb") as f:
        f.write(res.pack)
    note = target + ".odbl.txt"
    if res.notice:
        with open(note + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write(res.notice)
        os.replace(note + ".tmp", note)
    os.replace(tmp, target)
    if not res.notice and os.path.exists(note):
        os.remove(note)
    return res.file_name


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Lanelet2 map to a QCM1 map pack.")
    ap.add_argument("lanelet", help="the Lanelet2 .osm file")
    ap.add_argument("--sha256", required=True, help="the pinned sha256 of that file (64 hex digits)")
    ap.add_argument("--out", required=True, help="directory the pack is written to")
    ap.add_argument("--osm", help="an OpenStreetMap extract: adds buildings, street names and the ODbL credit")
    ap.add_argument("--credit", help="credit text; required without --osm")
    args = ap.parse_args(argv)
    try:
        res = convert(args.lanelet, sha256=args.sha256, osm=args.osm, credit=args.credit)
    except PackError as e:
        print("refused: %s" % e, file=sys.stderr)
        return 2
    name = write_result(res, args.out)
    print("wrote %s: %s" % (name, " ".join("%s=%d" % kv for kv in res.counts.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
