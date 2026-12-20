// display.js: shared by the laptop page (/) and the cluster preview (/cluster).
// Formal mode reads GET /telemetry and keeps each value only while it is fresh: a value the server gave with age a is
// dropped (1500 - a) ms after the request was sent, less one render tick so no value outlives its 1.5 s, counted on
// this page's monotonic clock (performance.now) and on its wall clock (Date.now), whichever ends first (the first may
// stop while the host is suspended). A 2 s watchdog clears everything when no answer arrives. Demo mode (?demo, or a
// page opened from a file) runs the seeded drive of replay.py over wall-clock time instead, so two pages compute the
// same values for a given moment. The formal mode never falls back to the demo. The page sends nothing but that GET;
// every value reaches the page through textContent.
'use strict'
const DS = (() => {
  const MAX_AGE_MS = 1500, BEAT_MAX_AGE_MS = 3000, WATCHDOG_MS = 2000, POLL_MS = 180, TIMEOUT_MS = 800, WINDOW = 25, TICK_MS = 100
  // telemetry.py's table (tests/test_sdv_display_pages.py keeps the two equal)
  const NUMBERS = {speed_kmh: [0, 300], battery_pct: [0, 100], steering_deg: [-90, 90], steering_target_deg: [-90, 90], orin_c: [-40, 150]}
  const ENUMS = {mode: ['manual', 'autonomous'], gear: ['P', 'R', 'N', 'D'], estop: ['engaged', 'released']}
  const FIELDS = ['speed_kmh', 'gear', 'mode', 'estop', 'battery_pct', 'steering_deg', 'steering_target_deg', 'orin_c']
  const BOARDS = ['orin', 'pi5', 'pi4']
  // telemetry._printable's categories; lengths in code points, as Python counts them
  const V1_MODE_MAX = 24, TEXT_MAX = 64, CONTROL = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u
  const cps = s => [...s].length
  const params = new URLSearchParams(location.search)
  const demo = location.protocol === 'file:' || params.has('demo')
  const seed = (() => { const s = params.has('seed') ? Number(params.get('seed')) : NaN; return Number.isInteger(s) && s >= 0 && s < 2 ** 32 ? s : 1 })()

  const st = {held: {}, beats: {}, source: null, inputVersion: null, stale: [], invalid: [], status: demo ? 'demo' : 'connecting',
    lastOk: 0, lastOkWall: 0, results: []}

  const obj = x => (x && typeof x === 'object' && !Array.isArray(x)) ? x : {}
  const names = x => Array.isArray(x) ? x.filter(n => typeof n === 'string' && cps(n) <= TEXT_MAX).slice(0, 16) : []
  const text = x => (typeof x === 'string' && x.length > 0 && cps(x) <= TEXT_MAX && !CONTROL.test(x)) ? x : null
  const own = (table, k) => Object.prototype.hasOwnProperty.call(table, k)

  function valid(k, v, ver) {
    if (k in NUMBERS) return typeof v === 'number' && Number.isFinite(v) && v >= NUMBERS[k][0] && v <= NUMBERS[k][1]
    if (k === 'mode' && ver === 1) return typeof v === 'string' && v.trim() !== '' && cps(v) <= V1_MODE_MAX && !CONTROL.test(v)
    if (k in ENUMS) return ENUMS[k].includes(v)
    return false
  }

  function clear() { st.held = {}; st.beats = {}; st.source = null; st.inputVersion = null; st.invalid = [] }

  // one answer of the server's form (or the demo's), received for a request sent at t0 (monotonic) and w0 (wall)
  function accept(b, t0, w0) {
    const ver = b.input_version === 1 ? 1 : 2, ages = obj(b.age_ms), origins = obj(b.origin), held = {}, beats = {}
    for (const k of FIELDS) {
      const a = ages[k]
      if (!(k in b) || !valid(k, b[k], ver) || typeof a !== 'number' || !(a >= 0 && a < MAX_AGE_MS)) continue
      held[k] = {v: b[k], until: t0 + MAX_AGE_MS - a - TICK_MS, wall: w0 + MAX_AGE_MS - a - TICK_MS, origin: text(origins[k])}
    }
    const hb = obj(b.heartbeat), hba = obj(b.heartbeat_age_ms)
    for (const k of BOARDS) {
      const a = hba[k]
      if (hb[k] === 'ok' && typeof a === 'number' && a >= 0 && a < BEAT_MAX_AGE_MS) {
        beats[k] = {s: 'ok', until: t0 + BEAT_MAX_AGE_MS - a - TICK_MS, wall: w0 + BEAT_MAX_AGE_MS - a - TICK_MS}
      } else if (hb[k] === 'ok' || hb[k] === 'late') beats[k] = {s: 'late', until: Infinity, wall: Infinity}
    }
    st.held = held; st.beats = beats; st.source = text(b.source); st.inputVersion = ver
    st.stale = names(b.stale); st.invalid = names(b.invalid)
  }

  function note(ok) { st.results.push(ok); if (st.results.length > WINDOW) st.results.shift() }

  async function poll() {
    const t0 = performance.now(), w0 = Date.now(), ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), TIMEOUT_MS)
    let ok = false
    try {
      const r = await fetch('/telemetry', {cache: 'no-store', credentials: 'omit', signal: ctl.signal})
      const b = obj(await r.json())
      if (r.status === 200) { accept(b, t0, w0); st.status = 'live'; ok = true }
      else if (r.status === 503) { clear(); st.stale = names(b.stale); st.status = 'nodata'; ok = true }
      else { clear(); st.status = 'error' }
    } catch (e) { st.status = 'error' }
    clearTimeout(timer)
    if (ok) { st.lastOk = performance.now(); st.lastOkWall = Date.now() }
    note(ok)
    setTimeout(poll, POLL_MS)
  }

  // the seeded drive: replay.py's drive(), line for line
  function mulberry32(a) {
    return () => {
      a |= 0; a = a + 0x6D2B79F5 | 0
      let t = Math.imul(a ^ a >>> 15, 1 | a)
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t
      return ((t ^ t >>> 14) >>> 0) / 4294967296
    }
  }
  const r2 = x => Math.floor(x * 100 + 0.5) / 100
  const TAU = 2 * Math.PI, LOOP_S = 120
  function drive(sd, t) {
    const rng = mulberry32(sd), p0 = rng() * TAU, p1 = rng() * TAU, p2 = rng() * TAU, u = ((t % LOOP_S) + LOOP_S) % LOOP_S
    const v = {estop: 'released', battery_pct: r2(82 - 0.02 * u), orin_c: r2(47 + 3 * Math.sin(TAU * u / 60 + p2))}
    let boards = BOARDS.slice()
    if (u < 10) Object.assign(v, {gear: 'P', mode: 'manual', speed_kmh: 0, steering_deg: 0, steering_target_deg: 0})
    else if (u < 55) Object.assign(v, {gear: 'D', mode: 'autonomous', speed_kmh: r2(6 + 3 * Math.sin(TAU * u / 20 + p0)),
      steering_deg: r2(12 * Math.sin(TAU * u / 9 + p1)), steering_target_deg: r2(12 * Math.sin(TAU * (u + 0.4) / 9 + p1))})
    else if (u < 65) Object.assign(v, {gear: 'D', mode: 'manual', estop: 'engaged', speed_kmh: r2(Math.max(0, 6 * (1 - (u - 55) / 4))),
      steering_deg: 0, steering_target_deg: 0})
    else if (u < 75) Object.assign(v, {gear: 'R', mode: 'manual', speed_kmh: 2, steering_deg: -8, steering_target_deg: -8})
    else {
      const steer = r2(10 * Math.sin(TAU * u / 7 + p1))
      Object.assign(v, {gear: 'D', mode: 'manual', speed_kmh: r2(4 + 2 * Math.sin(TAU * u / 15 + p2)), steering_deg: steer, steering_target_deg: steer})
      if (u >= 110) { delete v.battery_pct; boards = boards.filter(b => b !== 'pi4') }
    }
    return {values: v, boards}
  }
  function demoTick() {
    const d = drive(seed, Date.now() / 1000), ages = {}, origin = {}, hb = {}, hba = {}
    for (const k of Object.keys(d.values)) { ages[k] = 0; origin[k] = 'demo:seed=' + seed }
    for (const k of d.boards) { hb[k] = 'ok'; hba[k] = 0 }
    accept(Object.assign({input_version: 2, source: 'demo:seed=' + seed, age_ms: ages, origin, heartbeat: hb, heartbeat_age_ms: hba,
      stale: [], invalid: []}, d.values), performance.now(), Date.now())
    st.lastOk = performance.now(); st.lastOkWall = Date.now(); note(true)
  }

  function expire() {
    const now = performance.now(), wall = Date.now(), over = h => h.until <= now || h.wall <= wall
    for (const k of Object.keys(st.held)) if (over(st.held[k])) { delete st.held[k]; if (!st.stale.includes(k)) st.stale.push(k) }
    for (const k of Object.keys(st.beats)) if (over(st.beats[k])) st.beats[k] = {s: 'late', until: Infinity, wall: Infinity}
    if (!demo && (now - st.lastOk > WATCHDOG_MS - TICK_MS || wall - st.lastOkWall > WATCHDOG_MS - TICK_MS)) {
      clear(); st.stale = []; st.status = 'lost'
    }
  }

  function quality() {
    if (st.status === 'lost' || st.status === 'connecting') return st.status
    const n = st.results.length, ok = st.results.filter(Boolean).length
    if (n === 0) return 'connecting'
    if (ok / n >= 0.9 && st.results[n - 1]) return 'good'   // never good right after a failed answer
    return ok / n >= 0.5 ? 'poor' : 'bad'
  }

  function view() {
    const values = {}, origin = {}, beats = {}
    for (const k of Object.keys(st.held)) { values[k] = st.held[k].v; origin[k] = st.held[k].origin }
    for (const k of BOARDS) beats[k] = st.beats[k] ? st.beats[k].s : 'unknown'
    // no source is labelled the vehicle's until the Orin's egress names its prefix: anything not demo
    // or replay is unlabelled
    const kind = demo ? 'demo' : st.inputVersion === null ? null : st.source === null ? 'unlabelled'
      : st.source.startsWith('replay:seed=') ? 'sim' : st.source.startsWith('replay:') ? 'replay' : 'unlabelled'
    return {demo, status: st.status, quality: quality(), source: st.source, kind, inputVersion: st.inputVersion, values, origin, beats,
      stale: st.stale.filter(k => !(k in values)), invalid: st.invalid.slice()}
  }

  const MODE = {manual: '手動', autonomous: '自動駕駛'}
  const ESTOP = {engaged: '急停中', released: '急停 未觸發'}
  const BEAT = {ok: '正常', late: '逾時', unknown: '未知'}
  const QUALITY = {good: '連線良好', poor: '連線不穩', bad: '連線不良', lost: '資料中斷', connecting: '連線中'}
  const KIND = {demo: 'DEMO 模擬資料', sim: '模擬回放', replay: '回放資料', unlabelled: '未標示來源'}
  function fmt(k, v) {
    if (v === undefined || v === null) return '—'
    if (k === 'speed_kmh') return v.toFixed(1)
    if (k === 'battery_pct') return v.toFixed(0) + ' %'
    if (k === 'steering_deg' || k === 'steering_target_deg') return (v > 0 ? '左 ' : v < 0 ? '右 ' : '') + Math.abs(v).toFixed(1) + '°'
    if (k === 'orin_c') return v.toFixed(0) + ' °C'
    if (k === 'mode') return own(MODE, v) ? MODE[v] : String(v)
    if (k === 'estop') return own(ESTOP, v) ? ESTOP[v] : '—'
    return String(v)
  }
  const set = (el, s) => { if (el.textContent !== s) el.textContent = s }

  function start(render) {
    st.lastOk = performance.now(); st.lastOkWall = Date.now()   // the watchdog counts from the start, not from never
    if (demo) { demoTick(); setInterval(demoTick, TICK_MS) } else poll()
    setInterval(() => { expire(); render(view()) }, TICK_MS)
    render(view())
  }

  return {start, view, fmt, set, drive, demo, seed, FIELDS, BOARDS, NUMBERS, ENUMS, MAX_AGE_MS, BEAT_MAX_AGE_MS, WATCHDOG_MS,
    BEAT, QUALITY, KIND, MODE}
})()
