// laptop.js: the laptop page (/). The prototype's two panels, single views, fullscreen and local music, drawn
// from DS.view(). The music is made and played on this laptop only; nothing here reaches the vehicle.
'use strict'
const $ = id => document.getElementById(id)
document.body.classList.toggle('demo', DS.demo)
const scale = DS.scale
const fmt = n => Math.floor(n / 60) + ':' + String(Math.floor(n % 60)).padStart(2, '0')

const link = $('toCluster')
link.href = (location.protocol === 'file:' ? 'cluster.html' : 'cluster') + (DS.demo ? '?demo' : '')

function point(i, r) { const a = (147 + i * 24.6) * Math.PI / 180; return [220 + r * Math.cos(a), 186 + r * Math.sin(a)] }
const arc = r => 'M' + point(0, r) + ' A' + r + ' ' + r + ' 0 1 1 ' + point(10, r)
let svg = '<path d="' + arc(171) + '" stroke="#263e4d" stroke-width="10" fill="none"/><path id="bar" d="' + arc(171) + '" pathLength="100" stroke="#7ce6ce" stroke-width="10" stroke-linecap="round" fill="none" stroke-dasharray="0 100"/>'
for (let i = 0; i <= 50; i++) {
  const [x, y] = point(i / 5, 158), [a, b] = point(i / 5, i % 5 ? 153 : 145), [p, q] = point(i / 5, 130)
  svg += '<path d="M' + x + ' ' + y + ' L' + a + ' ' + b + '" stroke="#8ba9ba" stroke-width="2"/>'
  if (i % 5 === 0) svg += '<text x="' + p + '" y="' + (q + 6) + '" fill="#cadbe4" text-anchor="middle" font-size="17">' + (i / 5) * scale / 10 + '</text>'
}
$('gauge').innerHTML = svg

const set = DS.set
function paint(v) {
  const x = v.values
  const status = $('status')
  status.className = v.demo ? '' : v.quality === 'lost' || v.status === 'nodata' ? 'lost' : v.kind === 'replay' || v.kind === 'sim' || v.kind === 'snapshot' ? 'replay' : 'live'
  set(status, v.demo ? '● ' + DS.KIND.demo : v.status === 'nodata' ? '● 無新資料' : v.snapshot && v.quality !== 'lost' ? '● ' + DS.KIND.snapshot + ' · ' + v.snapshot : '● ' + DS.QUALITY[v.quality] + (v.kind ? ' · ' + DS.KIND[v.kind] : ''))
  set($('hint'), (v.takeoverOld ? DS.OLD + ' · ' : '') + (v.demo ? '展示模式 · 數值為模擬，音訊在本機播放'
    : v.quality === 'lost' ? '資料中斷，已清空讀值。請檢查網路與車端資料來源。'
      : v.status === 'nodata' ? '服務在線，但沒有最新資料，已清空讀值。'
        : ({sim: '模擬回放（非車端）', replay: '回放資料（非車端）', snapshot: '快照（非即時、非車端） · ' + v.snapshot, vehicle: '車端訊號（Orin）', unlabelled: '未標示來源'}[v.kind] || '來源未知') + (v.stale.length ? ' · 部分讀值過期，已清空' : '')) + ' · 速度刻度上限 ' + scale + ' km/h')
  set($('speed'), DS.fmt('speed_kmh', x.speed_kmh))
  const gear = $('gear')
  set(gear, x.gear || '—'); gear.classList.toggle('rev', x.gear === 'R')
  const mode = $('mode'), hazard = $('hazard')
  mode.className = x.mode === 'takeover' ? 'takeover' : ''
  set(mode, DS.fmt('mode', x.mode))
  hazard.className = x.hazard || ''
  set(hazard, DS.fmt('hazard', x.hazard))
  set($('bat'), DS.fmt('battery_pct', x.battery_pct))
  set($('steer'), DS.fmt('steering_deg', x.steering_deg))
  set($('target'), '目標 ' + DS.fmt('steering_target_deg', x.steering_target_deg))
  set($('temp'), DS.fmt('orin_c', x.orin_c))
  for (const [id, k] of [['bat', 'battery_pct'], ['steer', 'steering_deg'], ['temp', 'orin_c'], ['speed', 'speed_kmh']]) $(id).classList.toggle('stale', v.stale.includes(k))
  const es = x.estop, box = $('estop')
  box.className = 'estop ' + (es || 'unknown')
  set($('estopText'), es ? DS.fmt('estop', es) : '急停狀態未知')
  set($('estopSrc'), es ? '來源 ' + (v.origin.estop || v.source || '—') : '無有效狀態，不代表安全')
  const has = typeof x.speed_kmh === 'number'
  $('dial').classList.toggle('nodata', !has)
  $('bar').setAttribute('stroke-dasharray', (has ? Math.min(100, 100 * x.speed_kmh / scale) : 0) + ' 100')
  for (const b of DS.BOARDS) { const el = $('b-' + b); el.className = v.beats[b]; set(el.querySelector('em'), DS.BEAT[v.beats[b]]) }
}

const tick = () => set(document.querySelector('time'), new Date().toLocaleTimeString('de-DE'))
tick(); setInterval(tick, 1000)
DS.start(paint)

const nav = document.querySelectorAll('nav button')
nav.forEach((b, i) => { b.onclick = () => { nav.forEach(n => n.classList.toggle('active', n === b)); $('cluster').hidden = i === 2; $('media').hidden = i === 1; $('panels').classList.toggle('single', i > 0) } })
$('full').onclick = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()
document.onfullscreenchange = () => set($('full'), document.fullscreenElement ? '退出全螢幕' : '全螢幕')

function song(seed) {
  const rate = 22050, n = rate * 24, u = new DataView(new ArrayBuffer(44 + n * 2))
  for (const [o, s] of [[0, 'RIFF'], [8, 'WAVEfmt '], [36, 'data']]) for (let i = 0; i < s.length; i++) u.setUint8(o + i, s.charCodeAt(i))
  for (const [o, v] of [[4, 36 + n * 2], [16, 16], [24, rate], [28, rate * 2], [40, n * 2]]) u.setUint32(o, v, true)
  for (const [o, v] of [[20, 1], [22, 1], [32, 2], [34, 16]]) u.setUint16(o, v, true)
  for (let i = 0; i < n; i++) {
    const t = i / rate, k = Math.floor(t * 2), x = t * 0.5 % 1, z = t % 0.5, f = 110 * 2 ** (([0, -4, 3, -2][Math.floor(k / 4) % 4] + seed * 2) / 12), a = 2 * Math.PI * f
    const sample = 0.27 * Math.sin(a * x * 2) * Math.sin(Math.PI * x) + 0.38 * Math.sin(a * z * [2, 3, 4, 5, 3, 2, 6, 4][(k + seed) % 8]) * Math.exp(-5 * z) * Math.min(z * 60, 1) * Math.min(1, (0.5 - z) * 45)
    u.setInt16(44 + 2 * i, sample * 26000, true)
  }
  return URL.createObjectURL(new Blob([u.buffer], {type: 'audio/wav'}))
}
const audio = new Audio(); audio.volume = 0.35
const list = ['Blue Hour', 'Autobahn', 'Night Shift'].map((title, i) => ({title, url: song(i)}))
let idx = 0
function load(i, start = true) {
  idx = (i + list.length) % list.length; audio.src = list[idx].url; set($('track'), list[idx].title)
  set($('artist'), (idx < 3 ? '原創合成音樂' : '本機音檔') + ' · ' + String(idx + 1).padStart(2, '0'))
  if (start) audio.play().catch(() => set($('artist'), '無法播放，請換一首'))
}
$('file').onchange = e => { const i = list.length; for (const f of e.target.files) list.push({title: f.name, url: URL.createObjectURL(f)}); if (list.length > i) load(i) }
$('prev').onclick = () => load(idx - 1); $('next').onclick = audio.onended = () => load(idx + 1); $('play').onclick = () => audio.paused ? audio.play() : audio.pause()
audio.onplay = () => set($('play'), 'Ⅱ'); audio.onpause = () => set($('play'), '▶')
audio.ontimeupdate = () => { if (audio.duration) { set($('elapsed'), fmt(audio.currentTime)); set($('total'), fmt(audio.duration)); $('seek').value = audio.currentTime / audio.duration * 1000 } }
$('seek').oninput = e => { if (audio.duration) audio.currentTime = audio.duration * e.target.value / 1000 }
$('vol').oninput = e => { audio.volume = e.target.value / 100 }
load(0, false)
