"""The map converter: a Lanelet2 file to the QM feed's pack QCM1 (sdv/mappack/lanelet_pack.py).

What is tested, and how:

- A made-up junction map is written here as XML (a lane that splits into a left, a right, a straight and a U-turn lane; a bend
  with no choice; two lanes that share a divider way; a crosswalk that must be left out; an exit lane after the left turn
  and after the straight). The converter's pack is decoded with clmap and compared with an independent small reading of the
  same XML done in this file with ElementTree: the lane count and ids, each lane's end points (the midpoints of the bounds'
  end nodes), the turn of each lane (from the bounds' own first and last segments), the successors (from shared node ids, not
  from positions), the lane length, the lines and their kinds.
- Every refusal the converter names has a case: pin, xml-size, xml (not well-formed, DOCTYPE, entity, external entity, a bad
  number), lanelet (missing way, duplicate id, missing role), bounds, geometry, id (above u32, and u32's own top value is
  taken), size (a pack past 512 KiB), no-lanes, credit, projection. A wrong pin is refused before any parsing.
- The --osm form: buildings (height only where a `height` tag has one; a building far from the lanes left out), street names
  (a lane's own tag first, else the nearest named highway; a turn lane takes the street it enters), the credit and the ODbL
  note written beside the pack, and a name cut at a character.
- Forms a real map has: a bound way drawn against the direction of travel and a divider two opposite lanes share, a short coarse
  U-turn whose inner bound starts and ends at one spot, the road out of a junction, a road that meets another with no connecting
  lane, made-up latitude and longitude near 0, 0.
- The command line, run in this process and once as a subprocess.
- The two real maps, only when their paths are given in the environment (names below); they are never copied into the
  tree and their paths are never written in any file of it. They are read here independently and compared with the converter.

Nothing here is a result: every value is made-up geometry or a design value. What this does NOT show: any real map's content,
the sender (which is another file), any drawing, and any timing.

Python standard library and pytest only.
"""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
MAPPACK = REPO / "sdv" / "mappack"
CLUSTER = REPO / "sdv" / "cluster"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _p in (CLUSTER, MAPPACK):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import clmap as cm  # noqa: E402
import lanelet_pack as lp  # noqa: E402

sys.dont_write_bytecode = _saved

ENV_TOWN = "SDV_CLQ2_REAL_MAP_TOWN"      # path of the first real Lanelet2 file
ENV_DUS = "SDV_CLQ2_REAL_MAP_DUS"        # path of the second
ENV_DUS_OSM = "SDV_CLQ2_REAL_OSM_DUS"    # the OpenStreetMap extract of the second
# stored routes: {"town"|"dus": {route: {"lanes": [id, ...], "bends": {id: 1 left | 2 right | 3 U-turn}}}}, every bend of the route
ENV_ROUTES = "SDV_CLQ2_REAL_ROUTES"
CREDIT = "(c) Made-up test map"


# --- a made-up map, written as Lanelet2 XML ---------------------------------------------------------------------------------

def latlon(x, y):
    """Metres east and north of 51 N, 6 E to degrees, by the WGS84 radii there."""
    e2, a = 0.00669437999014, 6378137.0
    w = math.sqrt(1.0 - e2 * math.sin(math.radians(51.0)) ** 2)
    return 51.0 + math.degrees(y * w ** 3 / (a * (1.0 - e2))), 6.0 + math.degrees(x * w / (a * math.cos(math.radians(51.0))))


class Builder:
    def __init__(self):
        self.nodes = {}      # (x cm, y cm) -> id
        self.coords = {}
        self.ways = {}       # id -> (node ids, tags)
        self.rels = []       # (id, [(role, way id)], tags)
        self.next = 1

    def node(self, x, y):
        key = (round(x * 100), round(y * 100))
        if key not in self.nodes:
            self.nodes[key] = self.next
            self.coords[self.next] = (x, y)
            self.next += 1
        return self.nodes[key]

    def way(self, pts, tags=None):
        wid = self.next
        self.next += 1
        self.ways[wid] = ([self.node(*p) for p in pts], dict(tags or {}))
        return wid

    def lanelet(self, rid, centre, h0, h1, width=3.5, tags=None, left=None, right=None, subtype="road"):
        n = len(centre)
        left_pts, right_pts = [], []
        for i, (cx, cy) in enumerate(centre):
            if i == 0:
                h = h0
            elif i == n - 1:
                h = h1
            else:
                a = math.atan2(cy - centre[i - 1][1], cx - centre[i - 1][0])
                b = math.atan2(centre[i + 1][1] - cy, centre[i + 1][0] - cx)
                h = math.atan2(math.sin(a) + math.sin(b), math.cos(a) + math.cos(b))
            nx, ny = -math.sin(h), math.cos(h)
            left_pts.append((cx + width / 2 * nx, cy + width / 2 * ny))
            right_pts.append((cx - width / 2 * nx, cy - width / 2 * ny))
        lw = left if left is not None else self.way(left_pts)
        rw = right if right is not None else self.way(right_pts)
        t = {"type": "lanelet", "subtype": subtype}
        t.update(tags or {})
        self.rels.append((rid, [("left", lw), ("right", rw)], t))
        return lw, rw

    def xml(self):
        out = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6" generator="made-up">']
        for nid, (x, y) in sorted(self.coords.items()):
            lat, lon = y / 111320.0, x / 111320.0       # made up, near 0, 0: a local projector's map has these
            out.append('<node id="%d" lat="%.9f" lon="%.9f"><tag k="local_x" v="%.3f"/><tag k="local_y" v="%.3f"/></node>'
                       % (nid, lat, lon, x, y))
        for wid, (nds, tags) in sorted(self.ways.items()):
            out.append('<way id="%d">' % wid + "".join('<nd ref="%d"/>' % n for n in nds)
                       + "".join('<tag k="%s" v="%s"/>' % kv for kv in tags.items()) + "</way>")
        for rid, members, tags in self.rels:
            out.append('<relation id="%d">' % rid + "".join('<member type="way" ref="%d" role="%s"/>' % (w, r) for r, w in members)
                       + "".join('<tag k="%s" v="%s"/>' % kv for kv in tags.items()) + "</relation>")
        out.append("</osm>")
        return "\n".join(out) + "\n"


def arc(cx, cy, r, a0, a1, step):
    """Points of a circle arc, the centre (cx, cy), radius r, from angle a0 to a1 degrees in `step` degree steps."""
    n = int(round((a1 - a0) / step))
    return [(cx + r * math.cos(math.radians(a0 + i * (a1 - a0) / n)), cy + r * math.sin(math.radians(a0 + i * (a1 - a0) / n)))
            for i in range(n + 1)]


def junction_map():
    b = Builder()
    w100l, w100r = b.lanelet(100, [(-60, 0), (-30, 0), (0, 0)], 0, 0, tags={"speed_limit": "50"})
    b.ways[w100r][1].update({"type": "line_thin", "subtype": "solid"})
    # the lane beside it, same direction, sharing 100's left bound as its right bound
    b.lanelet(107, [(-60, 3.5), (-30, 3.5), (0, 3.5)], 0, 0, right=w100l)
    b.ways[b.rels[-1][1][0][1]][1].update({"type": "line_thin", "subtype": "dashed"})
    left_arc = arc(0, 8, 8, -90, 0, 15)
    b.lanelet(101, left_arc, 0, math.pi / 2, tags={"speed_limit": "30"})
    right_arc = [(x, -y) for x, y in left_arc]
    b.lanelet(102, right_arc, 0, -math.pi / 2, tags={"speed_limit": "30"})
    b.lanelet(103, [(0, 0), (15, 0), (30, 0)], 0, 0, tags={"speed_limit": "40"})
    u_arc = arc(0, 4, 4, -90, 90, 15)
    b.lanelet(104, u_arc, 0, math.pi, tags={"speed_limit": "30"})
    b.lanelet(105, [(8, 8), (8, 30), (8, 60)], math.pi / 2, math.pi / 2)
    b.lanelet(106, [(30, 0), (60, 0), (90, 0)], 0, 0, tags={"speed_limit": "50"})
    bend = arc(200, 40, 40, -90, -10, 10)
    b.lanelet(110, bend, 0, math.radians(80), tags={"speed_limit": "30 km/h"})
    ex, ey = bend[-1]
    d = math.radians(80)
    b.lanelet(111, [(ex, ey), (ex + 15 * math.cos(d), ey + 15 * math.sin(d)), (ex + 30 * math.cos(d), ey + 30 * math.sin(d))],
              d, d, tags={"speed_limit": "abc", "name": "Tag Street"})
    b.lanelet(120, [(300, 0), (300, 10)], math.pi / 2, math.pi / 2, subtype="crosswalk")
    return b


def write_map(tmp_path, text, name="map.osm"):
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    return str(p), hashlib.sha256(p.read_bytes()).hexdigest()


def convert_text(tmp_path, text, **kw):
    path, pin = write_map(tmp_path, text)
    return lp.convert(path, sha256=pin, credit=kw.pop("credit", CREDIT), **kw)


@pytest.fixture(scope="module")
def junction(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("junction")
    b = junction_map()
    text = b.xml()
    path, pin = write_map(tmp, text)
    return b, text, path, pin, lp.convert(path, sha256=pin, credit=CREDIT)


# --- an independent small reading of the XML ------------------------------------------------------------------------------

def read_independent(text):
    root = ET.fromstring(text)
    pos = {}
    for n in root.iter("node"):
        tg = {t.get("k"): t.get("v") for t in n.iter("tag")}
        pos[int(n.get("id"))] = (float(tg["local_x"]) * 100.0, float(tg["local_y"]) * 100.0)
    ways = {int(w.get("id")): ([int(n.get("ref")) for n in w.iter("nd")], {t.get("k"): t.get("v") for t in w.iter("tag")})
            for w in root.iter("way")}
    lanes = {}
    for r in root.iter("relation"):
        tg = {t.get("k"): t.get("v") for t in r.iter("tag")}
        if tg.get("type") != "lanelet" or tg.get("subtype") != "road":
            continue
        mem = {m.get("role"): int(m.get("ref")) for m in r.iter("member")}
        lanes[int(r.get("id"))] = (mem["left"], mem["right"], tg)
    return pos, ways, lanes


def seg_dir(a, b):
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def bound_change(pos, ways, left_way):
    nds = ways[left_way][0]
    d = seg_dir(pos[nds[-2]], pos[nds[-1]]) - seg_dir(pos[nds[0]], pos[nds[1]])
    while d > 180:
        d -= 360
    while d <= -180:
        d += 360
    return d


def category(d):
    a = abs(d)
    return 3 if a >= 150 else (0 if a < 45 else (1 if d > 0 else 2))


def poly_len(pts):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def independent_successors(ways, lanes, ids):
    out = {}
    for a in ids:
        la, ra = ways[lanes[a][0]][0], ways[lanes[a][1]][0]
        out[a] = [b for b in ids if b != a and ways[lanes[b][0]][0][0] == la[-1] and ways[lanes[b][1]][0][0] == ra[-1]]
    return out


def mid(p, q):
    return ((p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0)


# --- the made-up junction map -------------------------------------------------------------------------------------------------

def test_the_pack_is_valid_and_complete(junction):
    b, text, path, pin, res = junction
    assert cm.refuse_reasons(res.pack) == []
    p = cm.decode(res.pack)
    assert res.map_id == p.map_id == (int.from_bytes(bytes.fromhex(pin)[:4], "little") or 1)
    assert res.file_name == "%08x.qcm" % res.map_id
    pos, ways, lanes = read_independent(text)
    ids = sorted(lanes)
    assert ids == [100, 101, 102, 103, 104, 105, 106, 107, 110, 111]      # the crosswalk (120) is left out
    assert [ln.id for ln in p.lanes] == ids
    assert p.credit.decode("utf-8") == CREDIT
    assert len(res.pack) <= cm.MAX_BYTES


def test_lane_geometry_matches_an_independent_reading(junction):
    b, text, path, pin, res = junction
    p = cm.decode(res.pack)
    pos, ways, lanes = read_independent(text)
    for ln in p.lanes:
        left, right, tags = lanes[ln.id]
        lnds, rnds = ways[left][0], ways[right][0]
        pts = p.points[ln.first_point:ln.first_point + ln.count]
        first = mid(pos[lnds[0]], pos[rnds[0]])
        last = mid(pos[lnds[-1]], pos[rnds[-1]])
        assert pts[0] == (round(first[0]), round(first[1])), ln.id
        assert pts[-1] == (round(last[0]), round(last[1])), ln.id
        # the length is the centre line's; the bounds' mean length is within 2 percent of it
        mean = (poly_len([pos[n] for n in lnds]) + poly_len([pos[n] for n in rnds])) / 2.0
        assert abs(ln.length - mean) <= 0.02 * mean + 2, ln.id
        # no original centre point is farther than 5 cm (+ rounding) from the simplified line
        centre = lp.centre_line([pos[n] for n in lnds], [pos[n] for n in rnds])
        dev = max(min(lp._dist_seg(c, pts[i], pts[i + 1]) for i in range(len(pts) - 1)) for c in centre)
        assert dev <= 5.0 + 1.5, ln.id


def test_turns_follow_the_choice_and_the_bounds(junction):
    b, text, path, pin, res = junction
    p = cm.decode(res.pack)
    pos, ways, lanes = read_independent(text)
    succ = independent_successors(ways, lanes, sorted(lanes))
    expected = {}
    for outs in succ.values():
        if len(outs) >= 2:
            for o in outs:
                expected[o] = category(bound_change(pos, ways, lanes[o][0]))
    assert expected == {101: 1, 102: 2, 103: 0, 104: 3}
    for ln in p.lanes:
        assert ln.turn == expected.get(ln.id, 0), ln.id
    # the bend 110 -> 111 turns by about 80 degrees but offers no choice: no instruction
    assert abs(bound_change(pos, ways, lanes[110][0])) > 45
    assert {ln.id: ln.turn for ln in p.lanes}[110] == 0


def test_successors_follow_shared_bound_nodes(junction):
    b, text, path, pin, res = junction
    p = cm.decode(res.pack)
    pos, ways, lanes = read_independent(text)
    succ = independent_successors(ways, lanes, sorted(lanes))
    assert succ[100] == [101, 102, 103, 104]
    for ln in p.lanes:
        got = [p.lanes[s].id for s in p.succs[ln.first_succ:ln.first_succ + ln.succ_count]]
        assert got == succ[ln.id], ln.id
    assert succ[103] == [106] and succ[101] == [105] and succ[110] == [111] and succ[107] == []


def test_limits_junction_artefact_left_out(junction):
    b, text, path, pin, res = junction
    p = cm.decode(res.pack)
    lim = {ln.id: ln.limit for ln in p.lanes}
    assert lim == {100: 50, 101: 0, 102: 0, 103: 0, 104: 0, 105: 0, 106: 50, 107: 0, 110: 30, 111: 0}
    assert res.counts["junction_limits_left_out"] == 4


def test_lines_kinds_and_sharing(junction):
    b, text, path, pin, res = junction
    p = cm.decode(res.pack)
    pos, ways, lanes = read_independent(text)
    used = {}
    for lid, (lw, rw, _t) in lanes.items():
        for w in (lw, rw):
            used.setdefault(w, []).append(lid)
    assert len(p.lines) == len(used) == 19
    kinds = [k for _f, _c, k in p.lines]
    assert sorted(kinds) == [1] * 8 + [2] + [3] + [4] + [5] * 8
    # lines come in way-id order; each way's first and last node are its line's end points
    for (first, count, _k), wid in zip(p.lines, sorted(used)):
        nds = ways[wid][0]
        pts = p.points[first:first + count]
        assert pts[0] == tuple(round(v) for v in pos[nds[0]])
        assert pts[-1] == tuple(round(v) for v in pos[nds[-1]])
    shared = [w for w, u in used.items() if len(u) == 2]
    assert len(shared) == 1
    kind_of = dict(zip(sorted(used), kinds))
    assert kind_of[shared[0]] == 2


def test_dense_collinear_lane_is_simplified_to_two_points(tmp_path):
    b = Builder()
    b.lanelet(5, [(float(x), 0.0) for x in range(0, 101)], 0, 0)
    res = convert_text(tmp_path, b.xml())
    p = cm.decode(res.pack)
    assert p.lanes[0].count == 2
    assert p.lanes[0].length == 10000
    assert all(c == 2 for _f, c, _k in p.lines)


def test_conversion_is_deterministic_and_vectors_read_it(junction):
    b, text, path, pin, res = junction
    again = lp.convert(path, sha256=pin.upper(), credit=CREDIT)
    assert again.pack == res.pack
    assert cm.result_line(res.pack).startswith("ok\t")


# --- refusals -------------------------------------------------------------------------------------------------------------

def rule_of(tmp_path, text, **kw):
    with pytest.raises(lp.PackError) as e:
        convert_text(tmp_path, text, **kw)
    return e.value.rule


def small(**tags):
    b = Builder()
    b.lanelet(1, [(0, 0), (10, 0)], 0, 0, tags=tags)
    return b


def test_pin_mismatch_and_bad_pin(tmp_path):
    path, pin = write_map(tmp_path, small().xml())
    flipped = ("0" if pin[0] != "0" else "1") + pin[1:]
    for bad in (flipped, "abc", "", "z" * 64, pin + "0"):
        with pytest.raises(lp.PackError) as e:
            lp.convert(path, sha256=bad, credit=CREDIT)
        assert e.value.rule == "pin"
    # the pin is checked before the file is parsed
    path2, _pin2 = write_map(tmp_path, "<osm><node", name="bad.osm")
    with pytest.raises(lp.PackError) as e:
        lp.convert(path2, sha256=flipped, credit=CREDIT)
    assert e.value.rule == "pin"


def test_lanelet_id_above_u32(tmp_path):
    for rid, ok in ((0xFFFFFFFF, True), (0x100000000, False), (-1, False)):
        b = Builder()
        b.lanelet(rid, [(0, 0), (10, 0)], 0, 0)
        if ok:
            assert cm.decode(convert_text(tmp_path, b.xml()).pack).lanes[0].id == rid
        else:
            assert rule_of(tmp_path, b.xml()) == "id"


def _many_lanes(n):
    out = ['<osm version="0.6">']
    for i in range(n):
        x = i * 100.0
        for k, (px, py) in enumerate(((x, 1.75), (x + 50, 1.75), (x, -1.75), (x + 50, -1.75))):
            out.append('<node id="%d" lat="0" lon="0"><tag k="local_x" v="%.1f"/><tag k="local_y" v="%.2f"/></node>' % (4 * i + k + 1, px, py))
        out.append('<way id="%d"><nd ref="%d"/><nd ref="%d"/></way>' % (n * 4 + 2 * i + 1, 4 * i + 1, 4 * i + 2))
        out.append('<way id="%d"><nd ref="%d"/><nd ref="%d"/></way>' % (n * 4 + 2 * i + 2, 4 * i + 3, 4 * i + 4))
        out.append('<relation id="%d"><member type="way" ref="%d" role="left"/><member type="way" ref="%d" role="right"/>'
                   '<tag k="type" v="lanelet"/><tag k="subtype" v="road"/></relation>' % (i + 1, n * 4 + 2 * i + 1, n * 4 + 2 * i + 2))
    out.append("</osm>")
    return "\n".join(out)


def test_pack_above_the_cap(tmp_path):
    assert rule_of(tmp_path, _many_lanes(6000)) == "size"
    ok = convert_text(tmp_path, _many_lanes(1000))
    assert len(ok.pack) < cm.MAX_BYTES


def test_xml_refusals(tmp_path):
    good = small().xml()
    assert rule_of(tmp_path, good[:-30]) == "xml"
    assert rule_of(tmp_path, "") == "xml"
    assert rule_of(tmp_path, good.replace('<osm version="0.6" generator="made-up">', '<!DOCTYPE osm [<!ENTITY a "b">]><osm>', 1)) == "xml"
    assert rule_of(tmp_path, '<!DOCTYPE osm SYSTEM "http://203.0.113.1/x.dtd">\n' + good) == "xml"
    assert rule_of(tmp_path, '<!DOCTYPE osm [<!ENTITY x SYSTEM "file:///nonexistent">]>\n' + good) == "xml"
    laugh = '<!DOCTYPE osm [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>\n'
    assert rule_of(tmp_path, laugh + good) == "xml"
    assert rule_of(tmp_path, re.sub(r' lat="[^"]*"', ' lat="x"', good, count=1)) == "xml"
    assert rule_of(tmp_path, re.sub(r'<node id="\d+"', '<node', good, count=1)) == "xml"


def test_xml_size_cap(tmp_path):
    path, pin = write_map(tmp_path, small().xml())
    with pytest.raises(lp.PackError) as e:
        lp.convert(path, sha256=pin, credit=CREDIT, max_xml_bytes=100)
    assert e.value.rule == "xml-size"
    with pytest.raises(lp.PackError) as e:
        lp.read_osm(path, max_bytes=len(small().xml()) - 1)
    assert e.value.rule == "xml-size"
    assert lp.MAX_XML_BYTES <= 256 * 1024 * 1024


def test_lanelet_refusals(tmp_path):
    good = small().xml()
    rel = [ln for ln in good.splitlines() if ln.startswith("<relation")][0]
    assert rule_of(tmp_path, good.replace(rel, rel.replace('role="right"', 'role="left"'))) == "lanelet"
    assert rule_of(tmp_path, good.replace(rel, rel.replace('role="right"', 'role="rightx"'))) == "lanelet"
    assert rule_of(tmp_path, good.replace(rel, rel + "\n" + rel)) == "lanelet"
    assert rule_of(tmp_path, re.sub(r'ref="\d+" role="right"', 'ref="999" role="right"', good)) == "lanelet"
    assert rule_of(tmp_path, re.sub(r'(<way id="\d+"><nd ref="\d+"/>)<nd ref="\d+"/>', r'\1', good, count=1)) == "lanelet"


def test_bounds_that_enclose_nothing(tmp_path):
    b = Builder()
    w = b.way([(0, 0), (10, 0)])
    b.lanelet(1, [(0, 0), (10, 0)], 0, 0, left=w, right=w)
    assert rule_of(tmp_path, b.xml()) == "bounds"


def lanes_of(res):
    p = cm.decode(res.pack)
    return [(ln.id, p.points[ln.first_point:ln.first_point + ln.count], ln.turn, ln.length,
             [p.lanes[s].id for s in p.succs[ln.first_succ:ln.first_succ + ln.succ_count]]) for ln in p.lanes]


def test_bound_ways_drawn_either_way_round(tmp_path, junction):
    want = lanes_of(junction[4])
    for which in ((0,), (1,), (0, 1)):
        b = junction_map()
        for wid in {m[k][1] for _rid, m, _t in b.rels for k in which}:
            b.ways[wid][0].reverse()
        assert lanes_of(convert_text(tmp_path, b.xml())) == want, which


def test_a_divider_shared_by_two_opposite_lanes(tmp_path):
    b = Builder()
    mid_line = b.way([(0, 0), (10, 0), (20, 0)])
    b.lanelet(1, [], 0, 0, left=mid_line, right=b.way([(0, -3), (20, -3)]))       # east
    b.lanelet(2, [], 0, 0, left=mid_line, right=b.way([(20, 3), (0, 3)]))         # west
    res = convert_text(tmp_path, b.xml())
    assert [(i, pts) for i, pts, *_ in lanes_of(res)] == [(1, [(0, -150), (2000, -150)]), (2, [(2000, 150), (0, 150)])]
    assert sorted(k for _f, _c, k in cm.decode(res.pack).lines) == [1, 1, 2]


def test_a_coarse_u_turn_with_a_closed_inner_bound(tmp_path):
    b = Builder()
    b.lanelet(1, [], 0, 0, left=b.way([(0, 0), (20, 0)]), right=b.way([(0, -3), (20, -3)]))
    inner = b.way([(20, 0), (20.1, 0), (20, 0)])
    b.lanelet(2, [], 0, 0, left=inner, right=b.way([(20, -3), (22.6, -1.5), (22.6, 1.5), (20, 3)]))
    b.lanelet(3, [], 0, 0, left=b.way([(20, 0), (0, 0)]), right=b.way([(20, 3), (0, 3)]))
    b.lanelet(4, [], 0, 0, left=b.way([(20, 0), (40, 0)]), right=b.way([(20, -3), (40, -3)]))
    got = lanes_of(convert_text(tmp_path, b.xml()))
    assert [(i, turn, succ) for i, _p, turn, _l, succ in got] == [(1, 0, [2, 4]), (2, 3, [3]), (3, 0, []), (4, 0, [])]


def test_the_road_out_of_a_junction_is_not_a_junction_lane(tmp_path):
    def build(paint):
        b = Builder()
        b.lanelet(1, [(-20, 0), (0, 0)], 0, 0, tags={"speed_limit": "50"})
        b.lanelet(2, [(0, 0), (20, 0)], 0, 0, tags={"speed_limit": "40"})
        lw, rw = b.lanelet(3, arc(20, -20, 20, 180, 90, -15), math.pi / 2, 0, tags={"speed_limit": "40"})
        b.lanelet(4, [(20, 0), (60, 0)], 0, 0, tags={"speed_limit": "50"})
        for w in (lw, rw)[:paint]:
            b.ways[w][1].update({"type": "line_thin", "subtype": "solid"})
        p = cm.decode(convert_text(tmp_path, b.xml()).pack)
        return [ln.limit for ln in p.lanes], [k for _f, _c, k in p.lines]
    assert build(0) == ([50, 0, 0, 50], [1, 1, 5, 5, 5, 5, 1, 1])
    assert build(1) == ([50, 0, 0, 50], [1, 1, 5, 5, 5, 5, 1, 1])
    # both bounds painted: a road that meets another with no connecting lane keeps its limit and its lines
    assert build(2) == ([50, 0, 40, 50], [1, 1, 5, 5, 3, 3, 1, 1])


def test_geometry_refusals(tmp_path):
    good = small().xml()
    assert rule_of(tmp_path, good.replace('<tag k="local_x" v="0.000"/>', "", 1)) == "geometry"
    assert rule_of(tmp_path, good.replace('v="10.000"', 'v="nan"', 1)) == "geometry"
    assert rule_of(tmp_path, good.replace('v="10.000"', 'v="inf"', 1)) == "geometry"
    for far in ("30000000", "-30000000", "1e308"):
        assert rule_of(tmp_path, good.replace('v="10.000"', 'v="%s"' % far, 1)) == "geometry"
    flat = Builder()
    flat.lanelet(1, [(0, 0), (0, 0)], 0, 0)
    assert rule_of(tmp_path, flat.xml()) == "geometry"


def test_a_part_over_65535_points(tmp_path, monkeypatch):
    # a zigzag that simplification keeps whole; the limit is lowered so the case stays cheap (Douglas-Peucker on 65536 equal
    # zigzag points is quadratic), and the real limit is the wire's u16
    assert lp.U16_MAX == 65535
    monkeypatch.setattr(lp, "U16_MAX", 40)
    n = 60
    b = Builder()
    ys = [0.2 if i % 2 == 0 else -0.2 for i in range(n)]
    lw = b.way([(i * 0.5, 1.75 + ys[i]) for i in range(n)])
    rw = b.way([(i * 0.5, -1.75 + ys[i]) for i in range(n)])
    b.lanelet(1, [(0, 0), (1, 0)], 0, 0, left=lw, right=rw)
    assert rule_of(tmp_path, b.xml()) == "geometry"


def test_no_road_lanelet_and_no_credit(tmp_path):
    b = Builder()
    b.lanelet(1, [(0, 0), (10, 0)], 0, 0, subtype="crosswalk")
    assert rule_of(tmp_path, b.xml()) == "no-lanes"
    path, pin = write_map(tmp_path, small().xml())
    for c in (None, "", "   "):
        with pytest.raises(lp.PackError) as e:
            lp.convert(path, sha256=pin, credit=c)
        assert e.value.rule == "credit"


def test_limit_parsing(tmp_path):
    cases = {"50": 50, " 50 ": 50, "50 km/h": 50, "30.5": 30, "250": 250, "251": 0, "0": 0, "": 0, "40 mph": 0, "-30": 0, "1e2": 0}
    for text, want in cases.items():
        b = Builder()
        b.lanelet(1, [(0, 0), (10, 0)], 0, 0, tags={"speed_limit": text})
        assert cm.decode(convert_text(tmp_path, b.xml()).pack).lanes[0].limit == want, text


def test_virtual_way_is_not_drawn(tmp_path):
    b = Builder()
    lw, rw = b.lanelet(1, [(0, 0), (10, 0)], 0, 0)
    b.ways[lw][1]["type"] = "virtual"
    b.ways[rw][1].update({"type": "line_thin", "subtype": "solid_solid"})
    p = cm.decode(convert_text(tmp_path, b.xml()).pack)
    assert sorted(k for _f, _c, k in p.lines) == [3, 5]


# --- OpenStreetMap: buildings, names, credit ---------------------------------------------------------------------------------

EXTRACT_BOUNDS = '<bounds minlat="50.99" minlon="5.98" maxlat="51.01" maxlon="6.02"/>'


def osm_extract():
    nodes, ways = {}, []
    nid = [1000]

    def pt(x, y):
        key = (round(x * 100), round(y * 100))
        if key not in nodes:
            nid[0] += 1
            nodes[key] = (nid[0], x, y)
        return nodes[key][0]

    def way(wid, pts, tags):
        ways.append((wid, [pt(*p) for p in pts], tags))

    way(7001, [(2, 3), (10, 3), (10, 8), (2, 8), (2, 3)], {"building": "yes", "height": "12 m"})
    way(7002, [(-20, -10), (-12, -10), (-12, -4), (-20, -4), (-20, -10)], {"building": "house"})
    way(7003, [(5000, 5000), (5010, 5000), (5010, 5010), (5000, 5010), (5000, 5000)], {"building": "yes", "height": "5"})
    way(7004, [(30, 20), (36, 20), (36, 26), (30, 20)], {"building": "no"})
    way(7005, [(40, 20), (46, 20), (46, 26)], {"building": "yes"})                   # not closed
    way(7006, [(-40, 20), (-34, 20), (-34, 26), (-40, 26), (-40, 20)], {"building": "yes", "height": "99999"})
    way(7101, [(-100, 0), (100, 0)], {"highway": "residential", "name": "Sample Street"})
    way(7102, [(8, 0), (8, 60)], {"highway": "residential", "name": "M\u00fcllerweg"})
    way(7103, [(-100, 1.0), (100, 1.0)], {"highway": "footway", "name": "Footpath Not A Street"})
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6">', EXTRACT_BOUNDS]
    for _k, (i, x, y) in sorted(nodes.items(), key=lambda kv: kv[1][0]):
        lat, lon = latlon(x, y)
        out.append('<node id="%d" lat="%.9f" lon="%.9f"/>' % (i, lat, lon))
    for wid, nds, tags in ways:
        out.append('<way id="%d">' % wid + "".join('<nd ref="%d"/>' % n for n in nds)
                   + "".join('<tag k="%s" v="%s"/>' % kv for kv in tags.items()) + "</way>")
    out.append("</osm>")
    return "\n".join(out) + "\n"


@pytest.fixture(scope="module")
def with_osm(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("withosm")
    path, pin = write_map(tmp, junction_map().xml())
    extra = tmp / "extract.osm"
    extra.write_bytes(osm_extract().encode("utf-8"))
    res = lp.convert(path, sha256=pin, osm=str(extra))
    return tmp, path, pin, str(extra), res


def test_osm_buildings(with_osm):
    tmp, path, pin, extra, res = with_osm
    p = cm.decode(res.pack)
    assert cm.refuse_reasons(res.pack) == []
    # three buildings: the one with a height tag, the one without, and the one whose height does not fit the wire ("not known");
    # the far one, the `building=no` and the open ring stay out
    blds = [(p.points[first:first + count], h) for first, count, h in p.buildings]
    assert sorted(h for _r, h in blds) == [0, 0, 120]
    big = [r for r, h in blds if h == 120][0]
    assert len(big) == 4                       # the ring's closing node is not repeated
    xs = sorted({x for x, _y in big})
    ys = sorted({y for _x, y in big})
    for got, want in ((xs, [200, 1000]), (ys, [300, 800])):
        assert len(got) == 2 and all(abs(g - w) <= 2 for g, w in zip(got, want)), (got, want)


def test_osm_names(with_osm):
    tmp, path, pin, extra, res = with_osm
    p = cm.decode(res.pack)
    names = {ln.id: p.name(ln).decode("utf-8") for ln in p.lanes}
    assert names[100] == names[103] == names[106] == names[107] == "Sample Street"
    assert names[105] == "M\u00fcllerweg"
    assert names[101] == "M\u00fcllerweg"          # the turn lane carries the street it enters
    assert names[111] == "Tag Street"              # a lane's own tag wins over the extract
    assert names[110] == ""                        # nothing named within 15 m
    assert "Footpath" not in b"".join(p.name(ln) for ln in p.lanes).decode("utf-8")


def test_osm_credit_and_odbl_note(with_osm):
    tmp, path, pin, extra, res = with_osm
    p = cm.decode(res.pack)
    assert p.credit.decode("utf-8") == "\u00a9 OpenStreetMap contributors"
    assert "ODbL" in res.notice and "OpenStreetMap contributors" in res.notice
    out = tmp / "out"
    name = lp.write_result(res, str(out))
    assert (out / name).read_bytes() == res.pack
    assert "ODbL" in (out / (name + ".odbl.txt")).read_text(encoding="utf-8")
    with_credit = lp.convert(path, sha256=pin, osm=extra, credit="(c) extra")
    assert cm.decode(with_credit.pack).credit.decode("utf-8") == "\u00a9 OpenStreetMap contributors | (c) extra"


def test_a_rerun_without_osm_removes_the_older_note(with_osm, junction, tmp_path):
    osm, plain = with_osm[4], junction[4]
    assert osm.file_name == plain.file_name                    # the name comes from the Lanelet2 file alone
    lp.write_result(osm, str(tmp_path))
    lp.write_result(plain, str(tmp_path))
    assert os.listdir(tmp_path) == [plain.file_name] and (tmp_path / plain.file_name).read_bytes() == plain.pack


def test_a_note_that_cannot_be_written_leaves_the_older_pack(with_osm, junction, tmp_path):
    osm, plain = with_osm[4], junction[4]
    lp.write_result(plain, str(tmp_path))
    (tmp_path / (osm.file_name + ".odbl.txt")).mkdir()         # a directory in the note's place: its write fails
    with pytest.raises(OSError):
        lp.write_result(osm, str(tmp_path))
    assert (tmp_path / plain.file_name).read_bytes() == plain.pack


def test_no_note_without_osm(junction, tmp_path):
    res = junction[4]
    assert res.notice == ""
    lp.write_result(res, str(tmp_path / "o"))
    assert sorted(os.listdir(tmp_path / "o")) == [res.file_name]


def test_name_cut_at_a_character():
    assert lp.cut_name("  Main  ") == "Main"
    assert lp.cut_name("\u00e4" * 30) == "\u00e4" * 20                       # 60 bytes, cut to 40
    cut = lp.cut_name("a" + "\u00e4" * 30)
    assert cut == "a" + "\u00e4" * 19 and len(cut.encode("utf-8")) == 39       # the 40th byte would split a character
    assert lp.cut_name("a\x01b\x7fc") == "abc"
    assert lp.cut_name("\u2603" * 14) == "\u2603" * 13


def test_osm_projection_refusals(tmp_path):
    path, pin = write_map(tmp_path, junction_map().xml())
    good = osm_extract()

    def rule(text):
        extra = tmp_path / "e.osm"
        extra.write_bytes(text.encode("utf-8"))
        with pytest.raises(lp.PackError) as e:
            lp.convert(path, sha256=pin, osm=str(extra))
        return e.value.rule

    assert rule(good.replace(EXTRACT_BOUNDS, "")) == "projection"
    # an extract of another place, and the right one about 50 m off
    assert rule(good.replace(EXTRACT_BOUNDS, '<bounds minlat="0" minlon="0" maxlat="0.01" maxlon="0.01"/>')) == "projection"
    assert rule(good.replace('maxlat="51.01"', 'maxlat="51.011"')) == "projection"
    assert rule(good.replace('minlat="50.99"', 'minlat="nan"')) == "geometry"
    assert rule(re.sub(r' lat="[^"]*"', ' lat="1e308"', good, count=1)) == "geometry"
    assert rule(good.replace('maxlon="6.02"', "")) == "xml"
    assert rule('<!DOCTYPE osm [<!ENTITY a "b">]><osm/>') == "xml"


def test_projection_against_known_lengths():
    doc = lp.Doc(bounds=(50.0, 8.0, 52.0, 10.0))
    to_map = lp.projection(doc)
    assert to_map(51.0, 9.0) == (0.0, 0.0)
    # WGS84 at 51 N: one minute of latitude is 1854.36 m, one minute of longitude 1169.9 m (the usual series for a degree)
    phi = math.radians(51.0)
    per_lat = 111132.954 - 559.822 * math.cos(2 * phi) + 1.175 * math.cos(4 * phi)
    per_lon = 111412.84 * math.cos(phi) - 93.5 * math.cos(3 * phi) + 0.118 * math.cos(5 * phi)
    assert to_map(51.01, 9.0)[1] == pytest.approx(per_lat, abs=2) and to_map(51.01, 9.0)[0] == 0.0
    assert to_map(51.0, 9.01)[0] == pytest.approx(per_lon, abs=2)
    # a parallel bends north of the tangent: east^2 * tan(phi) / (2 N)
    assert to_map(51.0, 9.01)[1] == pytest.approx((per_lon / 100) ** 2 * math.tan(phi) / (2 * 6391000) * 100, abs=0.1)


# --- the command line -------------------------------------------------------------------------------------------------------

def test_cli_in_process(tmp_path, capsys):
    path, pin = write_map(tmp_path, junction_map().xml())
    out = tmp_path / "packs"
    assert lp.main([path, "--sha256", pin, "--out", str(out), "--credit", CREDIT]) == 0
    printed = capsys.readouterr().out
    assert "lanes=10" in printed and str(tmp_path) not in printed
    files = os.listdir(out)
    assert len(files) == 1 and files[0].endswith(".qcm")
    assert cm.refuse_reasons((out / files[0]).read_bytes()) == []
    assert lp.main([path, "--sha256", "0" * 64, "--out", str(out), "--credit", CREDIT]) == 2
    err = capsys.readouterr().err
    assert err.startswith("refused: pin") and str(tmp_path) not in err


def test_cli_subprocess(tmp_path):
    path, pin = write_map(tmp_path, small().xml())
    out = tmp_path / "o"
    exe = [sys.executable, "-B", str(MAPPACK / "lanelet_pack.py"), path, "--sha256", pin, "--out", str(out)]
    r = subprocess.run(exe + ["--credit", CREDIT], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert len(os.listdir(out)) == 1
    r = subprocess.run(exe, capture_output=True, text=True, timeout=120)
    assert r.returncode == 2 and r.stderr.startswith("refused: credit")


# --- the rules of the package -----------------------------------------------------------------------------------------------

def test_no_private_path_or_pack_in_the_files():
    forbidden = ["qnx" + "-private", "Users" + "\\", "App" + "Data", "/ho" + "me/", "/t" + "mp/"]
    for f in (MAPPACK / "lanelet_pack.py", MAPPACK / "README.md", Path(__file__)):
        text = f.read_text(encoding="utf-8")
        for bad in forbidden:
            assert bad not in text, (f.name, bad)
    assert not list(MAPPACK.glob("*.qcm")) and not list(REPO.glob("tests/**/*.qcm"))


def test_standard_library_only():
    import ast

    tree = ast.parse((MAPPACK / "lanelet_pack.py").read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split(".")[0])
    assert mods - set(sys.stdlib_module_names) == {"clmap"}


# --- the real maps, only when present ------------------------------------------------------------------------------------------

def _real(env):
    p = os.environ.get(env)
    if not p or not os.path.isfile(p):
        pytest.skip("%s is not set to a file on this PC" % env)
    return p


def _real_check(path, name, osm=None):
    pin = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    res = lp.convert(path, sha256=pin, osm=osm, credit=None if osm else "(c) real map under test")
    assert cm.refuse_reasons(res.pack) == []
    p = cm.decode(res.pack)
    pos, ways, lanes = read_independent(Path(path).read_text(encoding="utf-8"))
    ids = sorted(lanes)
    assert [ln.id for ln in p.lanes] == ids
    by_node = independent_successors(ways, lanes, ids)
    succ = {}
    for ln in p.lanes:
        left, right, _tags = lanes[ln.id]
        pts = p.points[ln.first_point:ln.first_point + ln.count]
        a = mid(pos[ways[left][0][0]], pos[ways[right][0][0]])
        z = mid(pos[ways[left][0][-1]], pos[ways[right][0][-1]])
        # both maps draw every bound in the direction of travel
        assert pts[0] == (round(a[0]), round(a[1])) and pts[-1] == (round(z[0]), round(z[1])), ln.id
        succ[ln.id] = [p.lanes[s].id for s in p.succs[ln.first_succ:ln.first_succ + ln.succ_count]]
        assert set(by_node[ln.id]) <= set(succ[ln.id]), ln.id
        for s in succ[ln.id]:                   # where the nodes are not shared, both bounds still meet
            for k in (0, 1):
                assert math.dist(pos[ways[lanes[ln.id][k]][0][-1]], pos[ways[lanes[s][k]][0][0]]) < 1.5, (ln.id, s)
    before = {o: a for a in ids for o in succ[a]}
    choice = {o for a in ids if len(succ[a]) >= 2 for o in succ[a]}

    def chord(points, end):                     # heading of the right bound over its first or last metre
        near = points[::-1] if end else points
        far = next((q for q in near if math.dist(q, near[0]) >= 100.0), near[-1])
        return seg_dir(far, near[0]) if end else seg_dir(near[0], far)

    right = {i: [pos[n] for n in ways[lanes[i][1]][0]] for i in ids}
    for ln in p.lanes:
        if ln.id not in choice or not succ[ln.id]:
            assert ln.id in choice or ln.turn == 0, ln.id
            continue
        d = chord(right[succ[ln.id][0]], False) - chord(right[before[ln.id]], True)
        d = (d + 180.0) % 360.0 - 180.0
        assert not 30 <= abs(d) <= 45, (ln.id, "a turn between 30 and 45 degrees: the 45 degree threshold is no longer safe")
        assert ln.turn == category(d), (ln.id, d)
    routes = os.environ.get(ENV_ROUTES)
    if routes:
        turn = {ln.id: ln.turn for ln in p.lanes}
        for rid, route in json.loads(Path(routes).read_text(encoding="utf-8"))[name].items():
            bends = {int(k): v for k, v in route["bends"].items()}
            for i in route["lanes"]:            # a bend is an instruction exactly where the car could have gone elsewhere
                assert turn[i] == (bends.get(i, 0) if i in choice else 0), (rid, i)
    return p, res


def test_real_map_town():
    p, res = _real_check(_real(ENV_TOWN), "town")
    assert len(p.lanes) > 0 and res.counts["bytes"] <= cm.MAX_BYTES


def test_real_map_dus_with_the_extract():
    path = _real(ENV_DUS)
    extract = os.environ.get(ENV_DUS_OSM)
    if extract and not os.path.isfile(extract):
        extract = None
    p, res = _real_check(path, "dus", osm=extract)
    if extract:
        assert p.credit.decode("utf-8").startswith("\u00a9 OpenStreetMap contributors")
        assert res.notice and len(p.buildings) > 0 and sum(1 for ln in p.lanes if ln.name_len) > len(p.lanes) // 2
    assert len(p.lanes) > 0
