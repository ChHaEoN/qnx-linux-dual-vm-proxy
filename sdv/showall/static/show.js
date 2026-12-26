"use strict";
// The page asks for /status.json and draws it; it sends nothing. One status decides every tile's live or missing.
const FLOW = [["drive", "CAN replay"], ["signals", "Databroker"], ["cluster", "Cluster"], ["cockpit", "Cockpit"], ["display", "Display"],
  ["app", "Hazard app"], ["telemetry", "Connector and broker"], ["twin", "Twin"], ["setting", "Setting to the cockpit"]];
const PATHS = [["Vehicle.Speed", "Speed", "km/h", 1], ["Vehicle.Acceleration.Longitudinal", "Acceleration", "m/s²", 2],
  ["Vehicle.Chassis.Axle.Row1.SteeringAngle", "Steering angle", "°", 1], ["Vehicle.AngularVelocity.Yaw", "Yaw rate", "°/s", 2],
  ["Vehicle.Powertrain.Transmission.CurrentGear", "Gear", "", 0]];
const GEARS = { 1: "N", 2: "R", 4: "P", 8: "D" };
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const old = s => typeof s !== "number" ? "" : s < 1 ? "under 1 s old" : `${Math.round(s)} s old`;
const onoff = v => v === true ? "on" : v === false ? "off" : "–";
const num = (v, d) => Number.isFinite(v) ? v.toFixed(d) : "–";
let built = false, street = false;

function list(rows) {
  const dl = el("dl");
  for (const [k, v] of rows) { dl.append(el("dt", "", k), el("dd", "", v)); }
  return dl;
}
function frame(body, src, w, h) {
  const f = el("iframe"); f.src = src; f.width = w; f.height = h; f.tabIndex = -1; body.replaceChildren(f);
  const fit = () => { const s = Math.min(body.clientWidth / w, body.clientHeight / h); f.style.transform = `scale(${s})`; f.style.left = `${(body.clientWidth - w * s) / 2}px`; f.style.top = `${(body.clientHeight - h * s) / 2}px`; };
  fit(); addEventListener("resize", fit); return f;
}
function build(s) {
  const grid = document.getElementById("grid"), left = el("div"); left.id = "left"; const right = el("div"); right.id = "right"; grid.append(left, right);
  for (const t of s.tiles) {
    const sec = el("section"); sec.id = "t-" + t.id;
    const h = el("h2"); h.append(el("span", "", t.title), el("span", "state"));
    sec.append(h, el("p", "what", t.what), el("div", "body"), el("p", "note"), el("p", "missing", "Not here: " + t.missing));
    (["drive", "signals", "app"].includes(t.id) ? left : ["cockpit", "setting", "twin"].includes(t.id) ? right : grid).append(sec);
  }
  const flow = document.getElementById("flow");
  FLOW.forEach(([id, name], i) => { if (i) flow.append(el("span", "", i > 2 && i < 6 ? "·" : "→")); const b = el("b", "", name); b.id = "f-" + id; flow.append(b); });
  const view = el("canvas"); view.setAttribute("role", "img"); view.setAttribute("aria-label", "the instrument cluster's newest frame"); body("cluster").append(view);
  const load = src => new Promise(done => { const i = new Image(); i.onload = () => done(i); i.onerror = () => done(null); i.src = src + "?" + Date.now(); });
  const next = async () => {          // the street below, the cluster's own picture above it
    const [below, top] = await Promise.all([street ? load("/street.png") : null, load("/cluster.png")]);
    if (top) {
      if (view.width !== top.naturalWidth) { view.width = top.naturalWidth; view.height = top.naturalHeight; }
      const g = view.getContext("2d"); g.fillStyle = "#000"; g.fillRect(0, 0, view.width, view.height);
      if (below) g.drawImage(below, 0, 0, view.width, view.height);
      g.drawImage(top, 0, 0);
    }
    setTimeout(next, 60);
  };
  next();
  frame(body("display"), `http://127.0.0.1:${s.display_port}/?scale=100`, 1366, 768);          // the drive passes the page's own 10 km/h
  built = true;
}
const body = id => document.querySelector(`#t-${id} .body`);

function trace(rows) {
  const W = 560, H = 230, L = 44, B = 24, ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const add = (tag, at, text) => { const e = document.createElementNS(ns, tag); for (const k in at) e.setAttribute(k, at[k]); if (text) e.textContent = text; svg.append(e); };
  const end = rows.length ? rows[rows.length - 1][0] : 0, span = 100000, kept = rows.filter(r => r[0] >= end - span);
  const top = Math.max(20, Math.ceil(Math.max(0, ...kept.map(r => r[1])) / 20) * 20);
  const x = t => L + (W - L - 6) * (1 - (end - t) / span), y = v => 8 + (H - B - 8) * (1 - v / top);
  for (const v of [0, top / 2, top]) { add("line", { class: "grid", x1: L, x2: W - 6, y1: y(v), y2: y(v) }); add("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, String(v)); }
  add("text", { x: L, y: H - 5 }, "km/h, as received"); add("text", { x: W - 6, y: H - 5, "text-anchor": "end" }, "last batch");
  for (let i = 1, from = -1; i <= kept.length; i++) {          // where a row had the hazard lights on
    if (from < 0 && kept[i - 1][2]) from = i - 1;
    if (from >= 0 && (i === kept.length || !kept[i][2])) { add("rect", { class: "hazard", x: x(kept[from][0]), width: Math.max(2, x(kept[i - 1][0]) - x(kept[from][0])), y: 8, height: H - B - 8 }); from = -1; }
  }
  if (kept.some(r => r[2])) add("text", { class: "on", x: (L + W) / 2, y: H - 5, "text-anchor": "middle" }, "hazard lights on");
  if (kept.length) add("polyline", { class: "trace", points: kept.map(r => `${x(r[0]).toFixed(1)},${y(r[1]).toFixed(1)}`).join(" ") });
  return svg;
}
// The newest change of what the parts say, in words: read from the status alone.
let before = null;
function news(s) {
  const now = { asked: s.app.asked, applied: s.app.result === "applied" ? s.app.running : undefined, lamp: s.tiles.some(t => t.id === "cockpit" && t.live) ? lampOf(s) : undefined,
    wish: s.setting.asked && `${s.setting.asked}|${s.setting.answer || ""}|${s.setting.cleared}` };
  const say = t => { document.getElementById("news").textContent = t; };
  if (before) {
    if (now.asked && now.asked !== before.asked) say(`The twin asks for app version ${now.asked}`);
    if (now.applied && now.applied !== before.applied) say(`Update applied: version ${now.applied} runs`);
    if (now.lamp !== before.lamp && now.lamp !== undefined && before.lamp !== undefined) say(now.lamp ? "Hazard lights on" : "Hazard lights off");
    if (now.wish && now.wish !== before.wish) say(`${s.setting.asked}, asked by the twin` + (s.setting.answer ? `: ${s.setting.answer}` + (s.setting.cleared ? ", wish cleared" : "") : ""));
  }
  before = { asked: now.asked || before?.asked, applied: now.applied || before?.applied, lamp: now.lamp, wish: now.wish };
}
const lampOf = s => { const p = s.cockpit.props["0x11400e03"]; return p ? Object.values(p.areas)[0] === 1 : undefined; };
function draw(s) {
  street = s.street;
  if (!built) build(s);
  for (const t of s.tiles) {
    const sec = document.getElementById("t-" + t.id);
    sec.classList.toggle("live", t.live); sec.querySelector(".state").textContent = t.waiting || (t.live ? "live" + (t.stamp ? ` · ${t.stamp} ${old(t.age)}` : "") : /^no consent/.test(t.why) ? t.why : "missing: " + t.why);
    sec.classList.toggle("waiting", Boolean(t.waiting)); sec.classList.toggle("paused", /^no consent/.test(t.why));
    const note = sec.querySelector(".note"); note.textContent = t.note; note.classList.toggle("on", t.note.includes(": on"));
    document.getElementById("f-" + t.id).classList.toggle("live", t.live);
  }
  news(s);
  const bar = el("div", "bar"), fill = el("i"); fill.style.width = `${(100 * s.play).toFixed(1)}%`; bar.append(fill);
  body("drive").replaceChildren(bar);
  body("signals").replaceChildren(list(PATHS.filter(p => p[0] in s.signals).map(([p, n, u, d]) => [n, `${num(s.signals[p], d)} ${u}`])));
  body("app").replaceChildren(list([["The twin asks for", s.app.asked ? "version " + s.app.asked : "–"], ["Running", s.app.running ? "version " + s.app.running : "–"],
    ["Last update", s.app.result || "–"]]));
  const p = s.cockpit.props, at = id => p[id] ? Object.values(p[id].areas)[0] : undefined, big = el("div", "big"), speed = el("span", "", num(at("0x11600208") * 3.6, 0));
  speed.append(el("small", "", " km/h")); const lamp = el("div", "lamp", "Hazard"); lamp.classList.toggle("on", lampOf(s) === true);
  const gear = el("span", "", GEARS[at("0x11400400")] || "–"); big.append(speed, gear, lamp);
  body("cockpit").replaceChildren(big, list([["Steering wheel", num(at("0x11600209"), 1) + " °"], ["Driver temperature", num(at("0x15600503"), 1) + " °C"],
    ["Distance unit", s.cockpit.distance || "–"], ["App version shown", s.cockpit.app.image_id || "–"], ["Update result shown", s.cockpit.app.result || "–"], ["Link to the vehicle", s.cockpit.app.cockpit_link || "–"]]));
  const w = s.twin, full = el("a", "", "Open the twin's full page"); full.href = "/twin"; full.target = "_blank"; full.rel = "noopener";
  body("twin").replaceChildren(list([["Vehicle", w.link || "–"], ["Speed", num(w.speed, 1) + " km/h"], ["Hazard lights", onoff(w.hazard)],
    ["Hazard last on in a batch", typeof w.hazard_seen_s === "number" ? `${Math.round(w.hazard_seen_s)} s ago` : "not yet"],
    ["App version asked for", w.asked || "–"], ["App version reported", w.running || "–"], ["Last update", w.result || "–"]]), full);
  const c = s.setting;
  body("setting").replaceChildren(c.asked ? list([["The twin asks for", c.asked], ["Arrived in the car", c.arrived ? "yes" : "not yet"], ["The car's answer", c.answer || "–"],
    ["The twin's wish", c.cleared ? "cleared" : "open"], ["In the cockpit now", c.now || "–"], ["Reported to the twin", c.reported || "–"]])
    : el("p", "what", "The twin has not asked for a setting in this run."));
  body("telemetry").replaceChildren(trace(s.telemetry));
}
async function tick() {
  try { draw(await (await fetch("/status.json")).json()); }
  catch (e) { document.querySelectorAll("section").forEach(x => { x.classList.remove("live"); x.querySelector(".state").textContent = "missing: the page's server does not answer"; }); }
  setTimeout(tick, 200);
}
tick();
