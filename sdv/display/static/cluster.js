// cluster.js: the cluster preview (/cluster), a fixed 800x480 landscape screen on the laptop, an early layout preview
// for the QNX cluster (the car's own screen is drawn by QNX on the Pi 4, with no browser). Speed, gear, mode, hazard
// lights, e-stop with its source, battery, the measured wheel angle with its target, the Orin's temperature and the three
// boards' signs of life with the Pi 4's cluster's; one button switches to a diagnostic view. No scrolling, no remote font, no entertainment
// control.
'use strict'
const $ = id => document.getElementById(id)
document.body.classList.toggle('demo', DS.demo)
const set = DS.set
const LABEL = {speed_kmh: '速度', gear: '檔位', mode: '模式', estop: '急停', hazard: '警示燈', battery_pct: '電池', steering_deg: '前輪角 實測',
  steering_target_deg: '前輪角 目標', orin_c: 'Orin 溫度'}
let diag = false

const rows = {}
for (const k of DS.FIELDS) {
  const tr = document.createElement('tr'), name = document.createElement('td'), state = document.createElement('td'), src = document.createElement('td')
  name.textContent = LABEL[k]; tr.append(name, state, src); $('diagRows').append(tr); rows[k] = {state, src}
}

function paint(v) {
  const x = v.values
  const link = $('link')
  link.className = 'chip ' + (v.demo ? 'good' : v.status === 'nodata' ? 'nodata' : v.quality)
  set(link, v.demo ? '本機模擬' : v.status === 'nodata' ? '無新資料' : DS.QUALITY[v.quality])
  const src = $('src')
  src.className = 'chip ' + (v.kind || '')
  set(src, v.kind ? DS.KIND[v.kind] : '來源未知')
  const mode = $('mode')
  mode.className = 'chip ' + (Object.keys(DS.MODE).includes(x.mode) ? x.mode : '')
  set(mode, DS.fmt('mode', x.mode))
  const hazard = $('hazard')
  hazard.className = 'chip ' + (x.hazard || '')
  set(hazard, DS.fmt('hazard', x.hazard))
  const gear = $('gear')
  set(gear, x.gear || '—'); gear.classList.toggle('rev', x.gear === 'R')
  set($('speed'), DS.fmt('speed_kmh', x.speed_kmh))
  set($('bat'), DS.fmt('battery_pct', x.battery_pct))
  set($('steer'), DS.fmt('steering_deg', x.steering_deg))
  set($('target'), '目標 ' + DS.fmt('steering_target_deg', x.steering_target_deg))
  set($('temp'), DS.fmt('orin_c', x.orin_c))
  for (const [id, k] of [['bat', 'battery_pct'], ['steer', 'steering_deg'], ['temp', 'orin_c'], ['speed', 'speed_kmh']]) $(id).classList.toggle('stale', v.stale.includes(k))
  const es = x.estop
  $('estop').className = 'estop ' + (es || 'unknown')
  set($('estopText'), es === 'engaged' ? '急停中' : es === 'released' ? '未觸發' : '狀態未知')
  set($('estopSrc'), es ? '來源 ' + (v.origin.estop || v.source || '—') : '無有效狀態，不代表安全')
  for (const b of DS.BOARDS) { const el = $('b-' + b); el.className = 'beat ' + v.beats[b]; set(el.querySelector('span'), DS.BEAT[v.beats[b]]) }
  set($('note'), v.takeoverOld ? DS.OLD : v.quality === 'lost' ? '資料中斷，讀值已清空' : v.status === 'nodata' ? '沒有最新資料，讀值已清空' : v.stale.length ? '部分讀值過期，已清空' : v.invalid.length ? '部分讀值無效，未顯示' : v.snapshot || '')
  for (const k of DS.FIELDS) {
    const r = rows[k], st = k in x && !v.stale.includes(k) ? 'fresh' : v.invalid.includes(k) ? 'invalid' : v.stale.includes(k) ? 'stale' : 'absent'
    r.state.className = st
    set(r.state, {fresh: '最新', stale: '過期', invalid: '數值無效', absent: '未提供'}[st])
    set(r.src, k in x ? (v.origin[k] || v.source || '—') : '—')
  }
  set($('diagMeta'), '資料格式 ' + (v.inputVersion ? 'v' + v.inputVersion : '—') + '　·　來源 ' + (v.source || '—') + '　·　' + (v.demo ? '本機模擬' : DS.QUALITY[v.quality]))
}

$('diag').onclick = () => {
  diag = !diag
  $('mainView').hidden = diag; $('diagView').hidden = !diag
  set($('diag'), diag ? '返回' : '診斷')
}
DS.start(paint)
