"""clcar_draw.py -- the ego car's shape, colours and light, drawn for clcar.py (sdv/cluster). It needs numpy; nothing
that runs in the cluster or in a test imports it.

THE CAR. A generic white saloon of our own, not a model or a picture of any maker's and with no maker's mark: a body
and a cabin given as a distance function (how far a point is from the car's skin), four wheels and two mirrors, a glass
roof, a rear pane, and a dark panel across the tail with two round lamps a side, each a ring and a point. No mesh,
texture or image is read. It stays symmetric, which clcar.py relies on.

THE PICTURE. A ray a sample (SS x SS a pixel) is followed from the camera to the skin. Its colour is the paint or the
material there under a lamp from above and behind, the light of the road round it and a plain studio's reflection; the
lamps glow a little past their edge. The high brake lamp is drawn unlit: the feed has no braking.
"""
import importlib
from typing import Any, Tuple

np: Any = importlib.import_module("numpy")

SS = 4
W, TOP = 0.955, 1.43                    # the body's half width and the roof's height, m
AXLES = (-1.40, 1.45)                   # m from the car's middle, the rear one first
TINT = (0.10, 0.62, 0.78)               # the road's light
LAMPS, LAMP_Y = (0.465, 0.695), 0.775   # the round lamps' middles: across, and over the road, m
KEY = (0.0, 0.8557, -0.5174)            # a unit vector, towards the lamp
HALF = {"manual": 130, "autopilot": 150}        # pixels kept either side of the middle


def _smax(a: Any, b: Any, k: float) -> Any:
    h = np.maximum(k - np.abs(a - b), 0) / k
    return np.maximum(a, b) + h * h * k * 0.25


def _smin(a: Any, b: Any, k: float) -> Any:
    return -_smax(-a, -b, k)


def _step(a: float, b: float, x: Any) -> Any:
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def _curve(at: Any, xs: Any, ys: Any) -> Any:
    """A smooth curve through the points that keeps their rises and falls (monotone cubics)."""
    xs, ys = np.asarray(xs, float), np.asarray(ys, float)
    h, d = np.diff(xs), np.diff(ys) / np.diff(xs)
    m = np.zeros(len(xs))
    for i in range(1, len(xs) - 1):
        if d[i - 1] * d[i] > 0:
            a, b = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (a + b) / (a / d[i - 1] + b / d[i])
    m[0], m[-1] = d[0], d[-1]
    i = np.clip(np.searchsorted(xs, at) - 1, 0, len(h) - 1)
    t = (at - xs[i]) / h[i]
    return ((1 + 2 * t) * (1 - t) ** 2 * ys[i] + t * (1 - t) ** 2 * h[i] * m[i] + t * t * (3 - 2 * t) * ys[i + 1] +
            t * t * (t - 1) * h[i] * m[i + 1])


Z = np.linspace(-2.6, 2.6, 1041)
WIDTH = _curve(Z, [-2.6, -2.35, -2.0, -1.4, -.6, .4, 1.4, 2.0, 2.6],
               np.array([.885, .915, .95, .985, .955, .95, .965, .93, .80]) / .985 * W)
DECK = _curve(Z, [-2.6, -2.36, -2.1, -1.6, -.6, .9, 1.5, 2.1, 2.6], [1.005, 1.02, .985, .98, .95, .955, .92, .83, .66])
ROOF = _curve(Z, [-2.6, -2.15, -1.7, -1.15, -.45, .15, .75, 1.35, 1.75, 2.6],
              [.70, .97, 1.13, TOP - .12, TOP - .015, TOP, TOP - .11, 1.08, .90, .3])
CABIN = _curve(Z, [-2.6, -2.2, -1.5, -.5, .4, 1.2, 1.8, 2.6], [.60, .66, .74, .78, .78, .74, .68, .55])


def _at(table: Any, z: Any) -> Any:
    return np.interp(z, Z, table)


def _parts(p: Any) -> Tuple[Any, Any, Any, Any, Any]:
    """The distances to the body, the cabin, the wheels, the mirrors and the floor."""
    x, y, z = p
    ax = np.abs(x)
    side = -.10 * ((y - .66) / .42) ** 2 * np.where(y > .66, 1.15, .75) + .012 * np.exp(-((y - .74) / .035) ** 2)
    arch = sum(np.exp(-((z - c) / .42) ** 2) for c in AXLES) * np.exp(-((y - .62) / .22) ** 2) * .03
    b = _smax(ax - (_at(WIDTH, z) + side + arch), y - (_at(DECK, z) - .035 * (ax / .9) ** 2), .09)
    b = _smax(b, _tail(ax, y) - z, .05)
    b = _smax(b, z - (2.42 - .42 * (ax / .95) ** 2.4 - .3 * np.clip(y - .55, 0, 1)), .15)
    b = _smax(b, .24 - y, .06)
    w = np.full_like(x, 9)
    for c in AXLES:
        r = np.sqrt((y - .345) ** 2 + (z - c) ** 2)
        b = _smax(b, -np.maximum(r - .395, .60 - ax), .02)
        w = np.minimum(w, _smax(r - .345, np.abs(ax - (W - .145)) - .135, .04))
    g = _at(CABIN, z) - .42 * np.clip(y - .95, -.2, 1)
    c = _smax(ax - g, y - (_at(ROOF, z) - .06 * (ax / .6) ** 2), .12)
    c = np.maximum(np.maximum(c, np.abs(z + .12) - 2.0), .80 - y)
    m = (np.sqrt(((ax - 1.03) / .13) ** 2 + ((y - 1.0) / .075) ** 2 + ((z - .86) / .10) ** 2) - 1) * .075
    arm = np.maximum(np.maximum(np.abs(y - .955) - .018, np.abs(z - .86) - .04), np.abs(ax - .9) - .12)
    floor = np.maximum(np.maximum(ax - .78, np.abs(z) - 2.12), np.abs(y - .27) - .09)
    return b, c, w, np.minimum(m, arm), floor


def _tail(ax: Any, y: Any) -> Any:
    """Where the tail's skin is, m from the car's middle."""
    return (-2.40 + .20 * (ax / .95) ** 2.6 + .12 * np.clip(.62 - y, 0, 1) + .05 * np.exp(-((y - .72) / .07) ** 2) -
            .03 * _step(.9, 1.02, y))


def _dist(p: Any) -> Any:
    b, c, w, m, f = _parts(p)
    return np.minimum(np.minimum(_smin(b, c, .035), w), np.minimum(m, f))


def _unit(v: Any) -> Any:
    return v / np.maximum(np.sqrt((v * v).sum(0)), 1e-9)


def _rgb(r: float, g: float, b: float) -> Any:
    return np.array([r, g, b])[:, None]


def _studio(d: Any) -> Any:
    """What a reflection sees: a dark room, a long soft light over the car with a strip a side, the lit road."""
    x, y, z = d
    up = np.clip(y, 0, 1)
    box = _step(.50, .64, y) * (1 - _step(.90, .985, y)) * (1 - _step(.50, .62, np.abs(x))) * _step(-1.1, -.2, -z)
    strip = np.exp(-((np.abs(x) - .78) / .06) ** 2) * _step(.1, .35, y)
    col = np.stack([.018 + .05 * up, .07 + .12 * up, .095 + .15 * up]) + box * _rgb(1.25, 1.35, 1.40)
    col = col + strip * _rgb(.405, .765, .855) + np.exp(-(y / .10) ** 2) * _rgb(*TINT) * .55
    road = _step(0.0, -.25, y)
    return col * (1 - road) + road * _rgb(*TINT) * .42


def _skin(p: Any, n: Any) -> Tuple[Any, Any, Any, Any]:
    """The colour, the gloss (1 is the paint's), the lamps' light and how far each point is lit by it."""
    x, y, z = p
    ax, k = np.abs(x), np.argmin(np.stack(_parts(p)), 0)
    col, gloss = np.repeat(_rgb(.80, .88, .90), ax.size, 1), np.ones(ax.size)

    def paint(where: Any, c: Any, g: float) -> None:
        col[:, where] = c
        gloss[where] = g

    # the cabin: its panes, the gaps round them, the heater's lines and the high brake lamp
    edge = _at(CABIN, z) - .42 * np.clip(y - .95, -.2, 1) - ax              # in from the cabin's side
    half = len(Z) // 2
    brow = np.interp(TOP - .085, np.maximum.accumulate(ROOF[:half]) + np.arange(half) * 1e-7, Z[:half])
    pillar = (np.abs(z + .28 - .1 * (y - 1)) < .045) | (z < -1.30 + .5 * (y - 1.0)) | (z > 1.15 - .9 * (y - 1.0))
    sides = (edge < .05) & (np.abs(n[0]) > .62) & (y > .99) & (y < _at(ROOF, z) - .075) & ~pillar
    rear = (z < brow) & (z > -2.2) & (edge > .085) & (n[1] > .1)
    roof = (z > brow + .10) & (z < .62) & (edge > .10) & (n[1] > .6)
    paint((k == 1) & (sides | rear | roof | ((z > .74) & (edge > .07) & (n[1] > .1))), _rgb(.003, .018, .025), .62)
    paint((k == 1) & (((np.abs(edge - .078) < .012) & (z < brow) & (z > -2.2)) |
                      ((np.abs(z - brow - .05) < .016) & (edge > .07) & (n[1] > .6))), _rgb(.02, .03, .035), .3)
    col[:, (k == 1) & rear & (np.abs(((y * 22) % 1) - .5) < .05) & (edge > .13)] += _rgb(.012, .022, .026)
    col[:, (k == 1) & rear & (ax < .15) & (np.abs(y - (TOP - .128)) < .007)] = _rgb(.16, .02, .035)
    # the body: the sill, the diffuser and its fins, the plate's place (blank), the joints, the handles
    body, back = k == 0, (k == 0) & (z < -2.02) & (n[2] < -.35)
    paint(body & (y < .345), _rgb(.025, .045, .055), .35)
    paint(back & (y < .455) & (ax < .74), _rgb(.018, .034, .042), .35)
    col[:, back & (y < .40) & (ax < .55) & (np.abs(((ax / .155) % 1) - .5) < .10)] = _rgb(.10, .16, .18)
    plate = back & (ax < .262) & (np.abs(y - .575) < .058)
    paint(plate, _rgb(.62, .68, .70), .25)
    col[:, back & ~plate & (ax < .285) & (np.abs(y - .575) < .078)] *= .38
    lid = back & (((np.abs(y - .495) < .006) & (ax < .70)) |
                  ((np.abs(ax - .70 - .10 * (y - .5)) < .006) & (y > .495) & (y < .70)))
    col[:, lid] *= .22
    gloss[lid] = .3
    col[:, body & (n[1] > .6) & (np.abs(ax - .73) < .007) & (z < -1.75)] *= .30
    flank = body & (np.abs(n[0]) > .5) & (y > .40) & (y < .93)
    col[:, flank & ((np.abs(z + .30) < .008) | (np.abs(z - .78) < .008) |
                    (np.abs(z + 1.02 - .35 * (y - .6)) < .008))] *= .25
    col[:, flank & (np.abs(y - .80) < .012) & ((np.abs(z + .12) < .10) | (np.abs(z + .86) < .10))] *= .45
    # the tail's panel and its lamps, round as the cameras see them whatever the tail's curve
    panel = body & (z < -1.86) & ((n[2] < -.2) | (np.abs(n[0]) > .4)) & \
        (np.abs(y - LAMP_Y) < .098 - .026 * _step(.82, .95, ax))
    paint(panel, _rgb(.006, .012, .016), .55)
    lit = np.zeros(ax.size)
    for c in LAMPS:
        r = np.sqrt((ax - c) ** 2 + (y - LAMP_Y + .203 * (z - _tail(np.float64(c), np.float64(LAMP_Y)))) ** 2)
        lit = np.maximum(lit, np.maximum(np.exp(-((r - .066) / .0135) ** 2), np.exp(-(r / .021) ** 2) * .95) * panel)
    emit = lit * _rgb(1.35, .216, .3645)
    emit[:, back & (np.abs(y - .475) < .012) & (ax > .56) & (ax < .80)] = _rgb(.38, .03, .06)      # two reflectors
    # the wheels, the mirrors and the floor
    c = np.where(z < 0, AXLES[0], AXLES[1])
    rim = (k == 2) & (np.sqrt((y - .345) ** 2 + (z - c) ** 2) < .255) & (np.abs(n[0]) > .5)
    spoke = np.abs(((np.arctan2(y - .345, z - c) / (2 * np.pi) * 10) % 1) - .5) < .20
    paint(k == 2, _rgb(.016, .019, .022), .18)
    col[:, rim] = _rgb(.05, .065, .07)
    col[:, rim & spoke] = _rgb(.42, .50, .53)
    paint((k == 3) & (n[2] < -.75), _rgb(.02, .10, .13), 1.3)
    paint(k == 4, _rgb(.010, .016, .020), .1)
    return col, gloss, emit, lit


def _light(p: Any, n: Any, view: Any) -> Any:
    col, gloss, emit, lit = _skin(p, n)
    near = np.ones(lit.size)
    for h, w in ((.04, 1.6), (.10, 1.0), (.22, .6)):
        near -= w * np.maximum(h - _dist(p + n * h), 0) / h * .28
    near = np.clip(near, .08, 1) * (.35 + .65 * _step(.0, .5, p[1]))
    key, sun, t = _rgb(*KEY), np.ones(lit.size), np.full(lit.size, .03)
    for _ in range(22):
        q = _dist(p + n * .01 + key * t)
        sun = np.minimum(sun, np.clip(9 * q / t, 0, 1))
        t = t + np.clip(q, .03, .25)
    up = np.clip(n[1], 0, 1)
    soft = np.stack([.12 + .19 * up, .16 + .22 * up, .18 + .23 * up])
    soft = soft + np.clip(-n[1] * .5 + .35, 0, 1) * _rgb(*TINT) * .34
    out = col * (soft * near + np.clip((n * key).sum(0), 0, 1) * sun * _rgb(.496, .508, .508))
    nv = np.clip(-(n * view).sum(0), 0, 1)
    out = out + _studio(_unit(view + 2 * nv * n)) * (.122 + 1.52 * (1 - nv) ** 5) * gloss * np.clip(near * 1.15, 0, 1)
    out = out + np.clip((n * _unit(key - view)).sum(0), 0, 1) ** 140 * .75 * gloss * sun
    out = out + (1 - nv) ** 3 * .20 * (gloss > .9) * _rgb(.25, .85, .95)
    return np.where(lit > .2, emit + out * .15, out + emit), emit * (emit[0] > .5)


def _blur(a: Any, s: float) -> Any:
    r = int(4 * s + .5)
    k = np.exp(-.5 * (np.arange(-r, r + 1) / s) ** 2)
    for _ in range(2):
        a = np.apply_along_axis(np.convolve, 1, np.pad(a, ((0, 0), (r, r))), k / k.sum(), "valid").T
    return a


def draw(name: str, f: int, h: float, d: float, st: int, ct: int) -> Tuple[Any, Any, int]:
    """One camera's picture: the colour (3, rows, columns; 0..1, not multiplied by the opacity), the opacity, and the
    rows its top is below the camera's horizon. The middle column's left edge is the camera's centre."""
    s, c = st / 16384.0, ct / 16384.0
    cy = f * s / c

    def row(y: float, z: float) -> float:
        return cy - f * ((y - h) * c + (z + d) * s) / ((z + d) * c - (y - h) * s)

    y0, y1, w = int(row(1.5, 1.2)) - 14, int(row(0.0, -2.5)) + 10, HALF[name]
    sx, sy = np.meshgrid((np.arange(-w * SS, w * SS) + .5) / SS, y0 + (np.arange((y1 - y0) * SS) + .5) / SS)
    a, b = sx.ravel() / f, (cy - sy.ravel()) / f
    ray = _unit(np.stack([a, b * c - s, c + b * s]))
    eye, t, hit, live = _rgb(0.0, h, -d), np.full(a.size, 6.0), np.zeros(a.size, bool), np.arange(a.size)
    for _ in range(150):
        q = _dist(eye + ray[:, live] * t[live])
        hit[live[q < .0006]] = True
        t[live] += np.where(q < .0006, 0, q * .62)
        live = live[(q >= .0006) & (t[live] < 17)]
        if live.size == 0:
            break
    on = np.flatnonzero(hit)
    p, n = eye + ray[:, on] * t[on], np.zeros((3, on.size))
    for corner in ((1, -1, -1), (-1, -1, 1), (-1, 1, -1), (1, 1, 1)):
        n += _rgb(*corner) * _dist(p + _rgb(*corner) * .0025)
    col, emit = _light(p, _unit(n), ray[:, on])

    def pixels(v: Any) -> Any:
        full = np.zeros(a.size)
        full[on] = v
        return full.reshape(y1 - y0, SS, 2 * w, SS).mean((1, 3))

    cover, lamp = pixels(1.0), [pixels(v) for v in emit]
    glow = np.stack([sum(_blur(v, r) * k for r, k in ((1.3, .45), (4.0, .45), (11.0, .55))) for v in lamp])
    rgb = np.stack([pixels(v) for v in col]) + glow
    alpha = cover + (1 - cover) * np.clip(glow.max(0), 0, 1)
    rgb = np.clip(rgb / np.maximum(alpha, 1e-3), 0, None)
    rgb = np.where(rgb < .8, rgb, .8 + .2 * (rgb - .8) / (rgb - .5))        # a soft shoulder, as film has
    return np.clip(rgb ** .8, 0, 1), alpha, y0
