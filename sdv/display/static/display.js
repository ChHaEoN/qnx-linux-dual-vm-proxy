// display.js: shared by the laptop page (/) and the cluster preview (/cluster).
// Formal mode reads GET /telemetry and keeps each value only while it is fresh: a value the server gave with age a is
// dropped (1500 - a) ms after the request was sent, less one render tick so no value outlives its 1.5 s, counted on
// this page's monotonic clock (performance.now) and on its wall clock (Date.now), whichever ends first (the first may
// stop while the host is suspended). A 2 s watchdog clears everything when no answer arrives. Demo mode (?demo, or a
// page opened from a file) runs the seeded drive of replay.py over wall-clock time instead, so two pages compute the
// same values for a given moment. The formal mode never falls back to the demo. The page sends nothing but that GET;
// every value reaches the page through textContent.
// One value has no such end: a takeover (the driver is asked to take over now). It stays, over a lost connection too,
// until an answer brings another mode (README.md, The driving mode).
'use strict'
const DS = (() => {
  const MAX_AGE_MS = 1500, BEAT_MAX_AGE_MS = 3000, WATCHDOG_MS = 2000, POLL_MS = 180, TIMEOUT_MS = 800, WINDOW = 25, TICK_MS = 100
  // telemetry.py's table (tests/test_sdv_display_pages.py keeps the two equal)
  const NUMBERS = {speed_kmh: [0, 300], battery_pct: [0, 100], steering_deg: [-90, 90], steering_target_deg: [-90, 90], orin_c: [-40, 150]}
  const ENUMS = {mode: ['manual', 'autonomous', 'takeover'], gear: ['P', 'R', 'N', 'D'], estop: ['engaged', 'released'], hazard: ['on', 'off']}
  const FIELDS = ['speed_kmh', 'gear', 'mode', 'estop', 'hazard', 'battery_pct', 'steering_deg', 'steering_target_deg', 'orin_c']
  const BOARDS = ['orin', 'pi5', 'pi4', 'cluster']
  // telemetry._printable's categories; lengths in code points, as Python counts them
  const V1_MODE_MAX = 24, TEXT_MAX = 64, CONTROL = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u
  const cps = s => [...s].length
  const params = new URLSearchParams(location.search)
  const demo = location.protocol === 'file:' || params.has('demo')
  const seed = (() => { const s = params.has('seed') ? Number(params.get('seed')) : NaN; return Number.isInteger(s) && s >= 0 && s < 2 ** 32 ? s : 1 })()

  // the laptop dial's end in km/h: ?scale=, one of these; anything else is the default, for road speeds
  const SCALES = [10, 20, 50, 60, 100, 120, 200], SCALE = 100
  const scale = (() => { const s = Number(params.get('scale')); return SCALES.includes(s) ? s : SCALE })()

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

  // the takeover on the page, if there is one: what every clearing keeps
  const standing = () => st.held.mode && st.held.mode.stands ? {mode: st.held.mode} : {}
  const over = (h, now, wall) => h.until <= now || h.wall <= wall

  function clear() { st.held = standing(); st.beats = {}; st.source = null; st.inputVersion = null; st.invalid = [] }

  // one answer of the server's form (or the demo's), received for a request sent at t0 (monotonic) and w0 (wall)
  function accept(b, t0, w0) {
    const ver = b.input_version === 1 ? 1 : 2, ages = obj(b.age_ms), origins = obj(b.origin), held = {}, beats = {}
    for (const k of FIELDS) {
      const a = ages[k], stands = k === 'mode' && ver === 2 && b[k] === 'takeover'
      if (!(k in b) || !valid(k, b[k], ver) || typeof a !== 'number' || !(a >= 0 && (a < MAX_AGE_MS || stands))) continue
      held[k] = {v: b[k], until: t0 + MAX_AGE_MS - a - TICK_MS, wall: w0 + MAX_AGE_MS - a - TICK_MS, origin: text(origins[k]), stands}
    }
    if (!held.mode) Object.assign(held, standing())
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
    const v = {estop: 'released', hazard: 'off', battery_pct: r2(82 - 0.02 * u), orin_c: r2(47 + 3 * Math.sin(TAU * u / 60 + p2))}
    let boards = BOARDS.slice()
    if (u < 10) Object.assign(v, {gear: 'P', mode: 'manual', speed_kmh: 0, steering_deg: 0, steering_target_deg: 0})
    else if (u < 55) Object.assign(v, {gear: 'D', mode: u < 50 ? 'autonomous' : 'takeover', speed_kmh: r2(6 + 3 * Math.sin(TAU * u / 20 + p0)),
      steering_deg: r2(12 * Math.sin(TAU * u / 9 + p1)), steering_target_deg: r2(12 * Math.sin(TAU * (u + 0.4) / 9 + p1))})
    else if (u < 65) Object.assign(v, {gear: 'D', mode: 'manual', estop: 'engaged', hazard: 'on', speed_kmh: r2(Math.max(0, 6 * (1 - (u - 55) / 4))),
      steering_deg: 0, steering_target_deg: 0})
    else if (u < 75) Object.assign(v, {gear: 'R', mode: 'manual', speed_kmh: 2, steering_deg: -8, steering_target_deg: -8})
    else {
      const steer = r2(10 * Math.sin(TAU * u / 7 + p1))
      Object.assign(v, {gear: 'D', mode: 'manual', speed_kmh: r2(4 + 2 * Math.sin(TAU * u / 15 + p2)), steering_deg: steer, steering_target_deg: steer})
      if (u >= 110) { delete v.battery_pct; boards = ['orin', 'pi5'] }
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
    const now = performance.now(), wall = Date.now()
    for (const k of Object.keys(st.held)) if (over(st.held[k], now, wall)) { if (!st.held[k].stands) delete st.held[k]; if (!st.stale.includes(k)) st.stale.push(k) }
    for (const k of Object.keys(st.beats)) if (over(st.beats[k], now, wall)) st.beats[k] = {s: 'late', until: Infinity, wall: Infinity}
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

  // With the board not heard nothing is known of its cluster, so one of the two is named, never both. With the board heard, a
  // cluster whose sign is old posts no picture; one of which nobody has said anything is not known, and not said to be gone.
  const clusterState = b => b.pi4 !== 'ok' ? 'unknown' : b.cluster === 'late' ? 'gone' : b.cluster

  function view() {
    const values = {}, origin = {}, beats = {}
    for (const k of Object.keys(st.held)) { values[k] = st.held[k].v; origin[k] = st.held[k].origin }
    for (const k of BOARDS) beats[k] = st.beats[k] ? st.beats[k].s : 'unknown'
    beats.cluster = clusterState(beats)
    // the Orin's egress marks its records with the prefix orin: (sdv/cpp/display); anything not that, demo or replay is
    // unlabelled
    // a snapshot's values are old ones written again (sdv/cloud/twin_display.py): its time is the one in the source
    const snap = demo || st.inputVersion === null ? null : snapshot(st.source)
    const kind = snap ? 'snapshot' : demo ? 'demo' : st.inputVersion === null ? null : st.source === null ? 'unlabelled'
      : st.source.startsWith('replay:seed=') ? 'sim' : st.source.startsWith('replay:') ? 'replay'
        : st.source.startsWith('orin:') ? 'vehicle' : 'unlabelled'
    // a takeover past its age: shown, and said to be the last state heard, not a current one
    const old = Boolean(st.held.mode && st.held.mode.stands && over(st.held.mode, performance.now(), Date.now()))
    return {demo, takeoverOld: old, status: st.status, quality: quality(), source: st.source, kind, snapshot: snap, inputVersion: st.inputVersion, values, origin, beats,
      stale: st.stale.filter(k => !(k in values)).concat(old ? ['mode'] : []), invalid: st.invalid.slice()}
  }

  // which snapshot a source names, in words with its UTC minute, or null when it names none; a time that is none is said so
  const SNAPSHOTS = {'replay:twin-snapshot=': '雲端分身', 'replay:local-run=': '本機執行'}
  function snapshot(source) {
    const prefix = Object.keys(SNAPSHOTS).find(p => source !== null && source.startsWith(p))
    if (!prefix) return null
    const t = /^(\d{4})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3])([0-5]\d)Z(?:\/car=([23]))?$/.exec(source.slice(prefix.length))
    return SNAPSHOTS[prefix] + ' ' + (t ? t[1] + '-' + t[2] + '-' + t[3] + ' ' + t[4] + ':' + t[5] + ' UTC' + (t[6] ? ' · 車 ' + t[6] : '') : '時間不明')
  }

  const MODE = {manual: '手動', autonomous: '駕駛輔助', takeover: '請立即接手'}
  const ESTOP = {engaged: '急停中', released: '急停 未觸發'}
  const HAZARD = {on: '警示燈 開', off: '警示燈 關'}
  const OLD = '接手請求仍未解除（資料已過期）'
  const BEAT = {ok: '正常', late: '逾時', unknown: '未知', gone: '無畫面'}
  const QUALITY = {good: '連線良好', poor: '連線不穩', bad: '連線不良', lost: '資料中斷', connecting: '連線中'}
  const KIND = {demo: 'DEMO 模擬資料', sim: '模擬回放', replay: '回放資料', snapshot: '快照（非即時）', vehicle: '車端訊號（Orin）', unlabelled: '未標示來源'}
  function fmt(k, v) {
    if (k === 'hazard') return own(HAZARD, v) ? HAZARD[v] : '警示燈 —'
    if (v === undefined || v === null) return '—'
    // up to the next tenth: never below the speed received (UN R39, 5.4); the 1e-6 is a sum's rounding, not a speed
    if (k === 'speed_kmh') return (Math.ceil(v * 10 - 1e-6) / 10).toFixed(1)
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

  return {start, view, fmt, set, drive, demo, seed, scale, FIELDS, BOARDS, NUMBERS, ENUMS, MAX_AGE_MS, BEAT_MAX_AGE_MS, WATCHDOG_MS,
    BEAT, QUALITY, KIND, MODE, OLD}
})()
