"""The cluster's street scene (sdv/cluster/scene): what is drawn, where, and how a lost feed looks, from pictures made on a PC with
no window.

What is tested, and how. The driver scene-offscreen is built from the tree by its Makefile and run on recordings written here with
clqm on the made-up sample map of clmap; it draws with Mesa's software rasteriser into a target of its own and prints what it drew.

- The live picture: each kind has the count the datagram gives and a box in the right part of the picture; leaving a kind out
  changes the pixels inside its box and none far from it, so the dump says what the picture shows. A person, a rider and a car are
  in proportion to each other.
- The lost looks: absent, no position, stale, and the parts missing. What each shows is told by the dump; a lost picture holds no
  lane, object, path, card or sign, and it is the same picture to the byte whatever the lost datagram had said.
- The feed's rules: every vector of tests/fixtures/cluster/qcq1-vectors.txt is drawn, and the look is the one clqm's step, the
  Python model, asks for. The picture moves with the car between two datagrams.
- The bounds: the largest lists and values the rules let through, packs that ask for more than the scene's fixed sizes, targets of
  other shapes, no allocation by the scene's own code in any frame.
- A build with the address and undefined-behaviour sanitizers takes damaged datagrams, and packs that are damaged.
- The shaders: GLSL ES 3.00, precisions said, no extension. The generated font is what its tool writes now.

Nothing here is a result: every value is a design value of sdv/cluster or made up here. Triangles and draw calls are counted.

What this does NOT show: the QNX build, the board's GPU or its driver, a window, any time a frame takes, and whether the picture is
good to look at.

The pictures need Linux, g++, make and the headers and libraries of EGL and OpenGL ES 3. Without them those tests skip with the
reason, and under SDV_SCENE_GL_REQUIRED=1 they fail instead. SDV_SCENE_GL_CFLAGS and SDV_SCENE_GL_LIBS say where the headers and
libraries are when they are not in the compiler's own places.
"""
import os
import random
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CLUSTER = REPO / "sdv" / "cluster"
SCENE = CLUSTER / "scene"
VECTORS = HERE / "fixtures" / "cluster" / "qcq1-vectors.txt"
REQUIRE_ENV = "SDV_SCENE_GL_REQUIRED"

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
for _p in (CLUSTER, SCENE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import clmap as cm  # noqa: E402
import clqm as cq  # noqa: E402
import scenefont  # noqa: E402

sys.dont_write_bytecode = _saved

W, H = 640, 360                     # a third of the design box a side
DESIGN = 1920 / W
MANUAL, AUTO = 0, 1000
POSE = dict(x=-4000, y=-90, heading=0, speed=800, yaw=0, age=0)
PATH = [(i * 200, 0) for i in range(30)]
CAR, TRUCK, BUS, MOTO, BIKE, OTHER = 1, 2, 3, 4, 5, 0
ARRIVE = 4
OBJECTS = [(BIKE, 900, -330, 0, 18, 6, 18), (CAR, 1500, 350, 18000, 45, 18, 15), (MOTO, 1900, -300, 0, 22, 8, 15),
           (CAR, 2300, 0, 0, 45, 18, 15), (TRUCK, 3600, 350, 18000, 85, 25, 33), (OTHER, 3000, -700, 0, 10, 10, 10)]
LOST_KINDS = {"ego", "notice", "stubs"}


def manual_at(ahead, left, up):
    """The manual camera by its numbers: 5.5 m up, 8.62 m behind the car's rear (1 m behind its origin), its axis down by a sine of
    3266/16384, the horizon at y 340."""
    s, c = 3266 / 16384, 16055 / 16384
    z, drop = 8.62 + 1 + ahead, 5.5 - up
    depth = z * c + drop * s
    return 1015 - 880 * left / depth, 340 + 880 * (s / c + (drop * c - z * s) / depth)


def datagram(seq=1, **over):
    """A live datagram on the sample map, every part in it."""
    kw = dict(simulated=True, map_id=cm.SAMPLE_MAP_ID, route_id=7, pose=dict(POSE), turn=(1, 400), remaining=(84000, 900, 0),
              arrival=1325, street="Müllerweg", limit=50, path=(0, PATH), objects=(0, OBJECTS))
    kw.update(over)
    return cq.encode(seq, **{k: v for k, v in kw.items() if v is not None})


# ---------------------------------------------------------------------------------------------------- the build and the driver

def without_gl(why):
    if os.environ.get(REQUIRE_ENV) == "1":
        pytest.fail("%s=1 and the scene cannot be drawn here: %s" % (REQUIRE_ENV, why))
    pytest.skip("the scene cannot be drawn here: " + why)


def gl_flags():
    return os.environ.get("SDV_SCENE_GL_CFLAGS", ""), os.environ.get("SDV_SCENE_GL_LIBS", "-lEGL -lGLESv2")


def make(out, *extra):
    cflags, libs = gl_flags()
    return subprocess.run(["make", "-j2", "-f", str(SCENE / "Makefile"), "scene-offscreen", "OUT=%s" % out, "GL_CFLAGS=" + cflags,
                           "GL_LIBS=" + libs, *extra], capture_output=True, text=True, check=False)


def environment():
    env = dict(os.environ)
    env.setdefault("LP_NUM_THREADS", "2")
    env.update(LIBGL_ALWAYS_SOFTWARE="1", ASAN_OPTIONS="detect_leaks=0:abort_on_error=0", UBSAN_OPTIONS="print_stacktrace=1")
    return env


@pytest.fixture(scope="module")
def gl(tmp_path_factory):
    """Where the headers, the libraries and a context are: a directory for the builds. Else the skip."""
    if not sys.platform.startswith("linux"):
        without_gl("it needs Linux")
    for tool in ("g++", "gcc", "make"):
        if shutil.which(tool) is None:
            without_gl("no " + tool)
    d = tmp_path_factory.mktemp("scene")
    probe = d / "probe.cpp"
    probe.write_text("#include <EGL/egl.h>\n#include <EGL/eglext.h>\n#include <GLES3/gl3.h>\n"
                     "int main() { glGetError(); return eglGetError() == EGL_SUCCESS ? 0 : 1; }\n", encoding="ascii")
    cflags, libs = gl_flags()
    r = subprocess.run(["g++", "-o", str(d / "probe"), str(probe), *cflags.split(), *libs.split()], capture_output=True, text=True,
                       check=False)
    if r.returncode != 0:
        without_gl("no headers or libraries of EGL and OpenGL ES 3: " + r.stderr.strip().splitlines()[0])
    return d


@pytest.fixture(scope="module")
def driver(gl):
    r = make(gl / "plain")
    assert r.returncode == 0, r.stderr
    exe = gl / "plain" / "scene-offscreen"
    rec = gl / "first.rec"
    rec.write_text("", encoding="ascii")
    r = subprocess.run([str(exe), "--rec", str(rec), "--size", "64x36", "--shot", "0", "0", "-"], capture_output=True, text=True,
                       env=environment(), check=False)
    if "no EGL context" in r.stderr:
        without_gl("Mesa gives no context of OpenGL ES 3.0 without a window")
    assert r.returncode == 0, r.stderr
    return exe


@pytest.fixture(scope="module")
def sanitized(gl, driver):
    flags = "-fsanitize=address,undefined -fno-sanitize-recover=undefined -g"
    probe = gl / "san.c"
    probe.write_text("int main(void) { return 0; }\n", encoding="ascii")
    if subprocess.run(["gcc", *flags.split(), "-o", str(gl / "san"), str(probe)], capture_output=True, check=False).returncode != 0:
        without_gl("gcc links no sanitizers")
    r = make(gl / "san-build", "EXTRA=" + flags)
    assert r.returncode == 0, r.stderr
    return gl / "san-build" / "scene-offscreen"


@pytest.fixture(scope="module")
def sample(gl):
    p = gl / "sample.qcm"
    p.write_bytes(cm.sample_pack())
    return p


class Shot:
    """One shot's dump: kind -> (count, x0, y0, x1, y1) in design pixels, and the numbers."""

    def __init__(self, lines):
        self.kinds, self.num = {}, {}
        for line in lines:
            key, _, rest = line.partition(" ")
            if key == "kind":
                name, *v = rest.split()
                self.kinds[name] = tuple(int(x) for x in v)
            elif key in ("look", "missing"):
                setattr(self, key, rest)
            else:
                self.num[key] = rest

    def count(self, kind):
        return self.kinds.get(kind, (0,))[0]

    def box(self, kind):
        return self.kinds[kind][1:]


def run(exe, tmp, frames, shots, *, pack=None, extras=None, hide=(), size=(W, H), rc=0):
    """Draw; returns (dumps, pictures): a picture is the bytes of its RGB rows, None where the shot's name is None."""
    rec = tmp / "in.rec"
    rec.write_text("".join("%d %s\n" % (t, b.hex()) for t, b in frames), encoding="ascii", newline="\n")
    cmd = [str(exe), "--rec", str(rec), "--size", "%dx%d" % size]
    if pack is not None:
        cmd += ["--pack", str(pack)]
    if extras is not None:
        (tmp / "in.extras").write_text(extras, encoding="ascii", newline="\n")
        cmd += ["--extras", str(tmp / "in.extras")]
    if hide:
        cmd += ["--hide", ",".join(hide)]
    for t, anim, name in shots:
        cmd += ["--shot", str(t), str(anim), "-" if name is None else str(tmp / name)]
    r = subprocess.run(cmd, capture_output=True, text=True, env=environment(), check=False)
    assert r.returncode == rc, r.stderr[-3000:] + r.stdout[-500:]
    dumps, cur = [], None
    for line in r.stdout.splitlines():
        if line.startswith("shot "):
            cur = []
        elif line == "end":
            dumps.append(Shot(cur))
            cur = None
        elif cur is not None:
            cur.append(line)
    pictures = []
    for _t, _anim, name in shots if rc == 0 else []:
        if name is None:
            pictures.append(None)
            continue
        raw = (tmp / (name + ".ppm")).read_bytes()
        head = b"P6\n%d %d\n255\n" % size
        assert raw.startswith(head) and len(raw) == len(head) + size[0] * size[1] * 3
        pictures.append(raw[len(head):])
    for d in dumps:
        assert d.num["gl-error"] == "0" and d.num["dropped"] == "0" and d.num["allocations"] == "0"
    return dumps, pictures


def differing(a, b, least=1):
    """The pixels (x, y) whose colour differs by least or more in a channel."""
    out = []
    for y in range(H):
        ra, rb = a[y * W * 3:(y + 1) * W * 3], b[y * W * 3:(y + 1) * W * 3]
        if ra != rb:
            out += [(x, y) for x in range(W) if any(abs(ra[3 * x + c] - rb[3 * x + c]) >= least for c in range(3))]
    return out


def mean_rgb(img, box):
    """The mean colour of a box in design pixels."""
    x0, y0, x1, y1 = (int(v / DESIGN) for v in box)
    n = (x1 - x0) * (y1 - y0)
    return [sum(img[(y * W + x) * 3 + c] for y in range(y0, y1) for x in range(x0, x1)) / n for c in range(3)]


# ------------------------------------------------------------------------------------------------------------ the live picture

@pytest.mark.parametrize("anim", [MANUAL, AUTO, 500])
def test_live_shows_each_kind_in_its_place(driver, sample, tmp_path, anim):
    (d,), _ = run(driver, tmp_path, [(100, datagram())], [(100, anim, None)], pack=sample)
    assert (d.look, d.missing) == ("live", "none")
    assert {k: d.count(k) for k in ("cars", "trucks", "two-wheelers", "others", "people", "path", "ego", "card", "limit", "credit")} == {
        "cars": 2, "trucks": 1, "two-wheelers": 2, "others": 1, "people": 2, "path": 1, "ego": 1, "card": 1, "limit": 1, "credit": 1}
    assert d.count("lanes") > 0 and d.count("road") > 0 and d.count("buildings") == 2
    assert d.count("brackets") == (0 if anim == MANUAL else d.count("brackets")) and (anim == MANUAL or d.count("brackets") >= 4)
    assert d.count("notice") == d.count("stubs") == 0
    middle = {MANUAL: 1015, AUTO: 960, 500: 987}[anim]
    ego, path, card, limit = (d.box(k) for k in ("ego", "path", "card", "limit"))
    assert abs((ego[0] + ego[2]) / 2 - middle) < 6 and ego[3] < 1016
    assert path[0] >= ego[0] and path[2] <= ego[2] + 2 and path[1] < ego[1]          # straight ahead, from the car to the distance
    assert card[1] >= 110 and card[3] < path[1] and abs((card[0] + card[2]) / 2 - middle) < 3
    assert limit[2] < ego[0] and limit[1] > card[3]
    for kind, box in d.kinds.items():
        if kind not in ("road", "lanes", "buildings"):
            assert 110 <= box[2] and box[4] <= 1016, kind                             # clear of the telltale row and the status bar


def test_left_is_left(driver, sample, tmp_path):
    for y, side in ((500, "left"), (-500, "right")):
        (d,), _ = run(driver, tmp_path, [(0, datagram(objects=(0, [(CAR, 2000, y, 0, 45, 18, 15)])))], [(0, MANUAL, None)], pack=sample)
        x0, _y0, x1, _y1 = d.box("cars")
        assert (x1 < 1015) if side == "left" else (x0 > 1015)


# How far a kind's light or shadow may reach out of its box, in design pixels. The path's and the buildings' boxes are exact.
HALO = {"cars": 110, "trucks": 90, "two-wheelers": 80, "others": 60, "ego": 90, "path": 60, "lanes": 12, "buildings": 12, "card": 20,
        "limit": 14, "credit": 24, "brackets": 6, "lights": 70, "people": 40}


def test_the_dump_says_what_the_picture_shows(driver, sample, tmp_path):
    extras = "light 22 -6 180 red\nperson 12 4.6 90 1.75\n"
    frames, shots = [(100, datagram())], [(100, AUTO, "all")]
    (d,), (full,) = run(driver, tmp_path, frames, shots, pack=sample, extras=extras)
    assert d.count("lights") == 1 and d.count("people") == 3
    (again,), (same,) = run(driver, tmp_path, frames, shots, pack=sample, extras=extras)
    assert same == full and again.kinds == d.kinds
    for kind, reach in HALO.items():
        (h,), (img,) = run(driver, tmp_path, frames, shots, pack=sample, extras=extras, hide=[kind])
        assert h.count(kind) in ((0,) if kind != "people" else (2,)), kind             # the riders stay on their machines
        x0, y0, x1, y1 = d.box(kind)
        moved = differing(full, img, least=3)
        if kind in ("cars", "trucks", "two-wheelers", "others", "people"):             # their brackets go with them
            reach = max(reach, 20)
        assert moved, kind
        out = [(x, y) for x, y in moved if not (x0 - reach <= x * DESIGN <= x1 + reach and y0 - reach <= y * DESIGN <= y1 + reach)]
        assert not out, (kind, out[:5])


def ego_asset(k):
    """sdv/cluster/cl_car_ego.h's picture k, read from its text: (its top under the horizon, rows of the left half's (r, g, b, opacity))."""
    text = (CLUSTER / "cl_car_ego.h").read_text(encoding="ascii")

    def table(name):
        return re.search(r"%s\[\w+\] = \{(.*?)\n\};" % name, text, re.S).group(1)
    row = r"\{ " + ", ".join([r"(\d+)"] * 6) + r" \}"
    w, h, y0, colour, alpha, end = [int(v) for v in re.findall(row, table("cl_car_pictures"))[k]]
    pal = [int(v, 16) for v in re.findall(r"0x([0-9A-F]{8})u", table("cl_car_pal"))]
    data = [int(v, 0) for v in re.findall(r"\b(?:0x[0-9A-Fa-f]+|\d+)\b", table("cl_car_data"))]

    def plane(i, stop):
        out = []
        while i < stop:
            c = data[i]
            out += data[i + 1:i + 2 + c] if c < 128 else [data[i + 1]] * (c - 125)
            i += c + 2 if c < 128 else 2
        assert len(out) == w * h
        return out
    px = [(pal[c] >> 16 & 255, pal[c] >> 8 & 255, pal[c] & 255, a) for c, a in zip(plane(colour, alpha), plane(alpha, end))]
    return y0, [px[y * w:(y + 1) * w] for y in range(h)]


CPU_SHOT = """#include <string.h>
#include "cl_r2.h"
int main(int c, char **a) {
	cl_view v; FILE *f; (void)c;
	memset(&v, 0, sizeof v);
	v.source = CL_V_SRC_PRIMARY; v.valid = 0x0FFF; v.gear = 1; v.card_age_s = -1;
	v.drive = a[1][0] == '1' ? CL_V_DRIVE_AUTO : 0;
	f = fopen(a[2], "wb");
	return !f || cl_r2_dump_ppm(f, &v, 0, a[1][0] == '1' ? CL_R2_ANIM_ONE : 0, 2, 1920, 1080) || fclose(f);
}
"""


@pytest.mark.parametrize("anim, cx, horizon", [(MANUAL, 1015, 340), (AUTO, 960, 330)])
def test_the_car_is_the_cpu_renderer_s_own_from_the_one_asset(driver, tmp_path, anim, cx, horizon):
    (tmp_path / "shot.c").write_text(CPU_SHOT, encoding="ascii")
    subprocess.run(["gcc", "-std=c99", "-O2", "-I", str(CLUSTER), "-o", str(tmp_path / "shot"), str(tmp_path / "shot.c"),
                    *[str(CLUSTER / f) for f in ("cl_r2.c", "cl_r2_static.c", "cl_render.c", "cl_feed.c", "cl_step.c")], "-lm"], check=True)
    subprocess.run([str(tmp_path / "shot"), "1" if anim else "0", str(tmp_path / "cpu.ppm")], check=True)
    cpu = (tmp_path / "cpu.ppm").read_bytes()[-1920 * 1080 * 3:]
    (d,), (gpu,) = run(driver, tmp_path, [], [(0, anim, "gpu")], size=(1920, 1080))
    y0, rows = ego_asset(1 if anim else 0)
    w, solid = len(rows[0]), 0
    assert d.box("ego") == (cx - w, horizon + y0, cx + w, horizon + y0 + len(rows))
    for y, row in enumerate(rows):
        for x, (r, g, b, a) in enumerate(row):
            for at in (cx - w + x, cx + w - 1 - x) if a == 255 else ():
                i = ((horizon + y0 + y) * 1920 + at) * 3
                assert tuple(gpu[i:i + 3]) == tuple(cpu[i:i + 3]) == (r, g, b), (at, y)
                solid += 1
    assert solid > w * len(rows)                    # the most of the car, both halves


def test_both_programs_read_the_one_asset_and_the_scene_has_no_car_of_its_own():
    users = [p.relative_to(CLUSTER).as_posix() for p in sorted(CLUSTER.rglob("*.[ch]*")) if p.suffix in (".c", ".cpp", ".h", ".hpp")
             and re.search(r'#include "(\.\./)?cl_car_ego\.h"', p.read_text(encoding="utf-8"))]
    assert users == ["cl_r2_static.c", "scene/scene_car.cpp"]
    assert len(list(CLUSTER.rglob("cl_car_ego.h"))) == 1
    assert "kMeshEgo" not in "".join(p.read_text(encoding="utf-8") for p in SCENE.glob("*.?pp"))


def test_people_riders_and_cars_are_in_proportion(driver, sample, tmp_path):
    def high(kind, objects=(), extras=None):
        (d,), _ = run(driver, tmp_path, [(0, datagram(objects=(0, list(objects)), path=None, route_id=None, turn=None, remaining=None,
                                                      arrival=None, street=None))], [(0, MANUAL, None)], pack=sample, extras=extras)
        x0, y0, x1, y1 = d.box(kind)
        return y1 - y0, x1 - x0

    person = high("people", extras="person 25 0 0 1.75\n")
    child = high("people", extras="person 25 0 0 1.10\n")
    cyclist, rider = (high("two-wheelers", [(c, 2500, 0, 0, n, 7, 17)]) for c, n in ((BIKE, 18), (MOTO, 22)))
    car, truck = (high("cars" if c == CAR else "trucks", [(c, 2500, 0, 0, n, w, h)]) for c, n, w, h in ((CAR, 45, 18, 15), (TRUCK, 90, 25, 34)))
    assert child[0] < person[0] < truck[0]
    assert 0.9 < cyclist[0] / person[0] < 1.5 and 0.8 < rider[0] / person[0] < 1.5
    assert person[1] < car[1] / 2 and cyclist[1] < car[1] and car[1] < truck[1]


def test_the_sent_size_is_drawn_within_limits_and_exactly_for_a_block(driver, sample, tmp_path):
    def box(cls, n, w, h, kind):
        (d,), _ = run(driver, tmp_path, [(0, datagram(objects=(0, [(cls, 2500, 0, 0, n, w, h)])))], [(0, MANUAL, None)], pack=sample)
        return d.box(kind)

    small, large = box(CAR, 36, 16, 14, "cars"), box(CAR, 52, 20, 18, "cars")
    assert large[2] - large[0] > small[2] - small[0] and large[3] - large[1] > small[3] - small[1]
    x0, y0, x1, y1 = box(OTHER, 20, 30, 12, "others")
    left, top = manual_at(24, 1.5, 1.2)                                                 # the block's near face, 24 m ahead
    right, bottom = manual_at(24, -1.5, 1.2)[0], manual_at(24, 0, 0)[1]
    assert abs((x1 - x0) - (right - left)) < 3 and abs(y1 - bottom) < 3 and y0 < top


# ------------------------------------------------------------------------------------------------------------ the lost looks

def test_absent_before_the_first_datagram(driver, sample, tmp_path):
    (d, e), (img, _) = run(driver, tmp_path, [(50, b"not a datagram")], [(10, MANUAL, "a"), (60, MANUAL, None)], pack=sample)
    assert d.look == e.look == "absent" and set(d.kinds) == set(e.kinds) == LOST_KINDS


def test_stale_comes_at_the_feeds_limit_and_keeps_nothing(driver, sample, tmp_path):
    one = datagram()
    other = datagram(pose=dict(POSE, x=20500, heading=4500), turn=(2, 900), street="Rechtsstraße", limit=30,
                     path=(0, [(0, 0), (500, 300), (900, 1200)]), objects=(0, [(BUS, 1200, 350, 0, 115, 25, 31)]), simulated=False)
    shots = [(100, MANUAL, "live"), (599, MANUAL, None), (600, MANUAL, "stale"), (4300, AUTO, "later"), (8000, AUTO, None)]
    dumps, (live, _, stale, later, _) = run(driver, tmp_path, [(100, one)], shots, pack=sample)
    assert [d.look for d in dumps] == ["live", "live", "stale", "stale", "stale"]
    for d in dumps[2:]:
        assert set(d.kinds) == LOST_KINDS and d.missing == "none"
    dumps2, (live2, _, stale2, later2, _) = run(driver, tmp_path, [(100, other)], shots, pack=sample)
    assert live2 != live and stale2 == stale and later2 == later
    # The lost look's lanes end by design, 18 m ahead of the car's middle, whatever the pack holds.
    assert abs(dumps[2].box("stubs")[1] - manual_at(18 + 1.38, 0, 0)[1]) < 3


def test_no_position_is_not_stale(driver, sample, tmp_path):
    blind = datagram(pose=None, limit=None, path=None, objects=None)
    (d, e), (img, _) = run(driver, tmp_path, [(100, blind)], [(120, MANUAL, "n"), (700, MANUAL, None)], pack=sample)
    assert d.look == "no-pose" and set(d.kinds) == LOST_KINDS and e.look == "stale"
    (_,), (absent,) = run(driver, tmp_path, [], [(0, MANUAL, "a")], pack=sample)
    notice = d.box("notice")
    changed = differing(img, absent)
    assert changed and all(notice[0] <= x * DESIGN <= notice[2] + 3 and notice[1] <= y * DESIGN <= notice[3] + 3 for x, y in changed)


def test_every_look_has_a_picture_of_its_own(driver, sample, tmp_path):
    frames = {"live": datagram(), "objects": datagram(objects=None), "path": datagram(path=None), "map": datagram(map_id=5),
              "no-pose": datagram(pose=None, limit=None, path=None, objects=None), "all": datagram(map_id=5, path=None, objects=None)}
    seen = {}
    for name, b in frames.items():
        (d,), (img,) = run(driver, tmp_path, [(0, b)], [(20, MANUAL, name)], pack=sample)
        seen[name] = img
        assert d.look == {"live": "live", "no-pose": "no-pose"}.get(name, "partial"), name
        want = {"objects": "objects", "path": "path", "map": "map", "all": "map objects path"}.get(name, "none")
        assert d.missing == want and (d.count("notice") == 1) == (name != "live")
        assert (d.count("cars") > 0) == (name in ("live", "path", "map"))
        assert (d.count("lanes") > 0) == (d.count("buildings") > 0) == (name in ("live", "objects", "path"))
        assert (d.count("path") > 0) == (name in ("live", "objects", "map"))
    (_,), (seen["stale"],) = run(driver, tmp_path, [(0, frames["live"])], [(900, MANUAL, "s")], pack=sample)
    assert len(set(seen.values())) == len(seen)


def test_an_empty_list_is_not_a_missing_one(driver, sample, tmp_path):
    (d,), _ = run(driver, tmp_path, [(0, datagram(objects=(0, [])))], [(0, MANUAL, None)], pack=sample)
    assert d.look == "live" and not {"cars", "trucks", "two-wheelers", "others"} & set(d.kinds)


def test_without_a_route_no_path_is_no_gap_until_the_car_drives_itself(driver, sample, tmp_path):
    b = datagram(path=None, route_id=None, turn=None, remaining=None, arrival=None, street=None)
    (d, e), _ = run(driver, tmp_path, [(0, b)], [(0, MANUAL, None), (10, AUTO, None)], pack=sample)
    assert d.look == "live" and d.count("card") == 0
    assert e.look == "partial" and e.missing == "path"


def test_no_pack_or_the_wrong_pack_draws_no_map(driver, sample, tmp_path):
    for pack, map_id in ((None, cm.SAMPLE_MAP_ID), (sample, cm.SAMPLE_MAP_ID + 1), (sample, None)):
        kw = dict(map_id=map_id) if map_id else dict(map_id=None, route_id=None, turn=None, remaining=None, arrival=None, street=None,
                                                     limit=None)
        (d,), _ = run(driver, tmp_path, [(0, datagram(**kw))], [(0, MANUAL, None)], pack=pack)
        assert d.missing == "map" and not {"lanes", "road", "buildings"} & set(d.kinds) and d.num["map-ranges"] == "0"


def test_the_scene_comes_back_with_the_feed(driver, sample, tmp_path):
    frames = [(0, datagram(1)), (3000, datagram(2))]
    dumps, (a, _, b) = run(driver, tmp_path, frames, [(0, MANUAL, "a"), (2000, MANUAL, None), (3000, MANUAL, "b")], pack=sample)
    assert [d.look for d in dumps] == ["live", "stale", "live"] and a == b


def test_the_picture_moves_between_datagrams(driver, sample, tmp_path):
    (a, b), _ = run(driver, tmp_path, [(0, datagram(objects=(0, [(CAR, 2300, 0, 0, 45, 18, 15)])))], [(0, MANUAL, None), (400, MANUAL, None)],
                    pack=sample)
    near, far = b.box("cars"), a.box("cars")                                            # 8 m/s for 0.4 s: 3.2 m nearer
    assert abs(near[3] - manual_at(23 - 2.25 - 3.2, 0, 0)[1]) < 4 and abs(far[3] - manual_at(23 - 2.25, 0, 0)[1]) < 4


# ------------------------------------------------------------------------------------------------------------ the feed's rules

def vectors():
    rows = [line.split("\t") for line in VECTORS.read_text(encoding="utf-8").splitlines()[1:] if line and line[0] != "#"]
    return [(r[0], bytes.fromhex(r[1])) for r in rows if len(r) >= 2 and re.fullmatch(r"([0-9a-f]{2})*", r[1])]


def expected(step, anim, last_seen):
    v = step.view
    if not step.qm_fresh:
        return ("absent" if not last_seen else "no-pose" if step.since_accepted() < cq.FRESH_MS else "stale"), "none"
    arrived = v.turn == ARRIVE and v.turn_dist < 100
    wants = bool(v.flags & cq.F_ROUTE) or anim > 0
    missing = [n for n, gone in (("map", not step.map_ok), ("objects", not v.has_objects), ("path", not v.has_path and wants and not arrived))
               if gone]
    return ("partial" if missing else "live"), (" ".join(missing) or "none")


def play(exe, tmp, blobs, pack, gap=2100):
    """Each datagram on its own: the clock runs on past the feed's restart rule between two. Compared with the Python step."""
    step = cq.Step()
    step.set_pack(cm.SAMPLE_MAP_ID)
    frames, shots, want = [], [], []
    for i, b in enumerate(blobs):
        t = 1000 + gap * i
        frames.append((t, b))
        step.step(t, b)
        step.tick(t + 10)
        anim = MANUAL if i % 2 else AUTO
        shots.append((t + 10, anim, None))
        want.append((*expected(step, anim, step.accepted > 0), str(step.accepted)))
    got = []
    dumps, _ = run(exe, tmp, frames, shots, pack=pack, size=(160, 90))
    for d in dumps:
        got.append((d.look, d.missing, d.num["accepted"]))
    return got, want, dumps


def test_every_vector_of_the_feed_is_drawn_as_the_step_says(driver, sample, tmp_path):
    vec = vectors()
    assert len(vec) > 200
    got, want, dumps = play(driver, tmp_path, [b for _, b in vec], sample)
    assert [(n, g) for (n, _), g, w in zip(vec, got, want) if g != w] == []
    assert len({g[0] for g in got}) >= 3 and int(dumps[-1].num["accepted"]) > 20


def full_list(edge):
    """Every list at its longest and every value at its largest or smallest."""
    far = 32767 * edge
    objs = [(i % 6, far if i % 2 else 400 * i, (-1) ** i * 60 * i, 35999 - i, 255, 255, 255) for i in range(32)]
    path = [(min(32767, 560 * i), (-1) ** i * 32767 * (i % 3) // 2) for i in range(60)]
    return dict(objects=(0, objs), path=(0, path), street="Ü" * 20, limit=250, turn=(3, 4294967295), remaining=(4294967295, 4294967295, 0),
                cut=True, pose=dict(x=10_000_000 * edge, y=-10_000_000, heading=35999, speed=32767 * edge, yaw=32767 * edge, age=0))


@pytest.mark.parametrize("edge", [1, -1])
def test_the_largest_datagrams_fit_the_fixed_sizes(driver, sample, tmp_path, edge):
    kw = full_list(edge)
    while True:                                                                         # 1200 bytes do not hold both lists whole
        try:
            b = datagram(**kw)
            break
        except cq.QmError:
            kw["objects"] = (0, kw["objects"][1][:-1])
    crowd = [(1 + i % 5, 600 + 160 * i, 350 * (i % 3 - 1), 0, 45, 18, 15) for i in range(32)]
    for body in (b, datagram(objects=(0, crowd), path=(0, PATH[:20]), cut=True)):
        extras = "".join("light %d 6 180 red\n" % (10 + i) for i in range(8)) + "".join("person %d -5 0 1.7\n" % (8 + i) for i in range(16))
        dumps, _ = run(driver, tmp_path, [(0, body)], [(0, AUTO, None), (200, MANUAL, None), (499, AUTO, None)], pack=sample, extras=extras)
        assert all(d.look in ("live", "partial") for d in dumps)
    assert dumps[0].count("cars") + dumps[0].count("trucks") + dumps[0].count("two-wheelers") >= 31
    assert dumps[0].count("people") >= 16 and dumps[0].count("lights") == 8


# ------------------------------------------------------------------------------------------------------------ packs and targets

def test_packs_past_the_fixed_sizes_are_refused_whole(driver, tmp_path):
    pts = [(i * 10, (i % 7) * 10) for i in range(40000)]
    lane = dict(id=1, first_point=0, count=2, turn=0, limit=0, length=10, succs=[])
    for name, kw in {"lines": dict(lines=[(0, 40000, cm.KIND_EDGE)] * 2, lanes=[lane]),
                     "lanes": dict(lanes=[dict(lane, id=i + 1, count=40000) for i in range(2)])}.items():
        p = tmp_path / (name + ".qcm")
        p.write_bytes(cm.encode(cm.SAMPLE_MAP_ID, "made up", points=pts, **kw))
        rec = tmp_path / "in.rec"
        rec.write_text("0 %s\n" % datagram().hex(), encoding="ascii")
        r = subprocess.run([str(driver), "--rec", str(rec), "--pack", str(p), "--size", "160x90", "--shot", "0", "0", "-"],
                           capture_output=True, text=True, env=environment(), check=False)
        assert r.returncode == 0 and "map-result 2\n" in r.stdout and "missing map\n" in r.stdout and "kind lanes" not in r.stdout, name


def test_a_pack_of_nothing_and_a_wide_one_are_drawn(driver, tmp_path):
    empty = tmp_path / "empty.qcm"
    empty.write_bytes(cm.encode(cm.SAMPLE_MAP_ID, "made up"))
    (d,), _ = run(driver, tmp_path, [(0, datagram())], [(0, MANUAL, None)], pack=empty)
    assert d.look == "live" and d.count("lanes") == 0 and d.count("cars") == 2
    wide = tmp_path / "wide.qcm"
    pts = [(-9_000_000, 0), (9_000_000, 0), (0, 9_000_000), (0, -9_000_000), (-6000, 175), (6000, 175)]
    wide.write_bytes(cm.encode(cm.SAMPLE_MAP_ID, "made up", points=pts, lines=[(0, 2, cm.KIND_EDGE), (2, 2, cm.KIND_DASHED), (4, 2, cm.KIND_EDGE)],
                               lanes=[dict(id=1, first_point=0, count=2, turn=0, limit=0, length=10, succs=[])]))
    (d,), _ = run(driver, tmp_path, [(0, datagram())], [(0, MANUAL, None)], pack=wide)
    assert d.look == "live" and d.count("lanes") >= 2


def test_the_design_box_stands_in_the_middle_of_any_target(driver, sample, tmp_path):
    (d, ), (img,) = run(driver, tmp_path, [(0, datagram())], [(0, MANUAL, "sq")], pack=sample, size=(300, 300))
    rows = [img[y * 900:(y + 1) * 900] for y in range(300)]
    dark = [y for y, r in enumerate(rows) if not any(r)]
    assert dark[:60] == list(range(60)) and dark[-60:] == list(range(240, 300)) and any(rows[150])
    (wide,), _ = run(driver, tmp_path, [(0, datagram())], [(0, MANUAL, None)], pack=sample)
    assert wide.kinds == d.kinds                                                        # the dump is in design pixels


def test_the_driver_refuses_what_it_cannot_do(driver, sample, tmp_path):
    rec = tmp_path / "r"
    rec.write_text("0 00\n", encoding="ascii")
    ok = [str(driver), "--rec", str(rec), "--size", "64x36"]
    for args, rc in (([], 2), (["--shot", "0", "0"], 2), (["--hide", "cats", "--shot", "0", "0", "-"], 2),
                     (["--size", "9x9", "--shot", "0", "0", "-"], 2), (["--size", "5000x100", "--shot", "0", "0", "-"], 2),
                     (["--shot", "9", "0", "-", "--shot", "8", "0", "-"], 2), (["--pack", str(rec), "--shot", "0", "0", "-"], 1),
                     (["--rec", str(tmp_path / "none"), "--shot", "0", "0", "-"], 1)):
        r = subprocess.run(ok + args, capture_output=True, text=True, env=environment(), check=False)
        assert r.returncode == rc and r.stderr, args


# ------------------------------------------------------------------------------------------------------------ the sanitizers

def test_damaged_datagrams_under_the_sanitizers(sanitized, sample, tmp_path):
    rnd = random.Random(20261219)
    blobs = [b for _, b in vectors()][::6]
    for i in range(70):
        b = bytearray(datagram(i + 1, street="Ünter den Linden " if i % 3 else None))
        for _ in range(rnd.choice((1, 1, 2, 5))):
            b[rnd.randrange(len(b))] = rnd.choice((0, 1, 0x7F, 0x80, 0xFF, rnd.randrange(256)))
        blobs.append(bytes(b[:rnd.randrange(len(b))]) if i % 9 == 0 else bytes(b))
    # Damage the rules cannot see: every value of the lists and the head's numbers, anywhere in its range.
    for i in range(60):
        big = [rnd.choice((-32768, -1, 0, 1, 32767, rnd.randrange(-32768, 32768))) for _ in range(124)]
        objs = [(rnd.randrange(6), big[2 * k], big[2 * k + 1], rnd.randrange(36000), *(rnd.choice((1, 255)) for _ in range(3))) for k in range(8)]
        blobs.append(datagram(i + 1, objects=(0, objs), path=(0, list(zip(big[0::2], big[1::2]))[:60]),
                              turn=(rnd.randrange(1, 5), rnd.randrange(2500)),
                              pose=dict(x=rnd.randrange(-10**7, 10**7), y=rnd.randrange(-10**7, 10**7), heading=rnd.randrange(36000),
                                        speed=rnd.choice((-32768, 32767, 800)), yaw=rnd.choice((-32768, 32767, 0)), age=rnd.randrange(400))))
    got, want, _ = play(sanitized, tmp_path, blobs, sample)
    assert got == want


def test_damaged_packs_under_the_sanitizers(sanitized, tmp_path):
    rnd = random.Random(7)
    rec = tmp_path / "in.rec"
    rec.write_text("0 %s\n" % datagram().hex(), encoding="ascii")
    good = cm.sample_pack()
    codes = []
    for i in range(16):
        b = bytearray(good)
        for _ in range(rnd.choice((1, 2))):
            at = rnd.randrange(cm.HEAD_BYTES, len(b) - 4)
            b[at:at + 4] = struct.pack("<I", rnd.choice((0, 1, 0x7FFFFFFF, 0xFFFFFFFF, rnd.randrange(2**32))))
        p = tmp_path / "bad.qcm"
        p.write_bytes(cm.rehash(bytes(b)) if i % 4 else bytes(b))
        r = subprocess.run([str(sanitized), "--rec", str(rec), "--pack", str(p), "--size", "64x36", "--shot", "0", "0", "-"], capture_output=True,
                           text=True, env=environment(), check=False)
        codes.append(r.returncode)
        assert r.returncode in (0, 1) and "runtime error" not in r.stderr and "AddressSanitizer" not in r.stderr, r.stderr[-2000:]
    assert 0 in codes and 1 in codes


# ------------------------------------------------------------------------------------------------------------ without a GPU

def test_the_shaders_ask_for_es_3_and_no_extension():
    text = (SCENE / "scene_shaders.hpp").read_text(encoding="utf-8")
    assert 'R"(#version 300 es\n' in text and text.count("#version") == 1
    for kind in ("precision highp float;", "precision highp int;", "precision mediump sampler2D;"):
        assert kind in text
    code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    for word in ("#extension", "gl_FragColor", "texture2D", "attribute ", "varying ", "discard", "GL_OES", "GL_EXT"):
        assert word not in code, word
    windows = {"scene_offscreen.cpp", "scene_screen.cpp", "scene_pc.cpp"}               # what owns a context; the rest is the core and the loop
    for src in SCENE.glob("*.cpp"):
        body = src.read_text(encoding="utf-8")
        if src.name not in windows:
            assert "EGL/" not in body and "gl2ext" not in body and "std::vector" not in body
            assert not re.search(r"\bthrow\b", re.sub(r"/\*.*?\*/", "", body, flags=re.S))


def test_the_font_is_what_its_tool_writes():
    if not any((d / "clfont.py").is_file() for d in (CLUSTER, Path(os.environ.get("SDV_CLFONT_DIR") or CLUSTER))):
        pytest.skip("clfont.py, the dials' font tool that the scene's reads outlines with, is not in this tree")
    assert (SCENE / "scene_font.hpp").read_text(encoding="ascii") == scenefont.text()


def test_the_makefile_builds_outside_the_tree():
    if shutil.which("make") is None or not sys.platform.startswith("linux"):
        pytest.skip("no make on this system")
    for out in ("", str(SCENE / "build"), str(REPO)):
        r = subprocess.run(["make", "-n", "-f", str(SCENE / "Makefile"), "scene-offscreen", "OUT=" + out], capture_output=True, text=True,
                           check=False)
        assert r.returncode != 0 and "OUT is" in r.stderr


def test_the_readme_lists_the_parts_and_says_what_it_does_not_show():
    text = (SCENE / "README.md").read_text(encoding="utf-8")
    for p in SCENE.iterdir():
        if p.name not in ("README.md", "__pycache__"):
            assert p.name in text, p.name
    assert text.lower().count("does not demonstrate") == 1
