// vehicle-view's page: polls GET /telemetry (the Display service's fresh fields) and GET /view.json (the version and the
// target speed) and shows each value, or "missing" when it is not there. It sends nothing but those two requests.
(function () {
  'use strict';
  var POLL_MS = 500;
  // feed v2's added values on /view.json: [key, unit, decimals]; null or absent reads missing, never 0
  var EXTRA = [['a_y', 'm/s2', 2], ['odometer_km', 'km', 0], ['trip_km', 'km', 1], ['range_km', 'km', 0], ['temp_c', 'C', 0],
               ['engage', '', null], ['takeover', '', 0], ['takeover_s', 's', 0]];
  function $(id) { return document.getElementById(id); }
  function show(id, text, live) {
    var el = $(id);
    el.textContent = text;
    el.className = live ? 'live' : 'missing';
  }
  function get(url, done) {
    var x = new XMLHttpRequest();
    x.open('GET', url);
    x.timeout = 2000;
    x.onload = function () {
      var doc = null;
      try { doc = JSON.parse(x.responseText); } catch (e) { doc = null; }
      done(x.status, doc);
    };
    x.onerror = x.ontimeout = function () { done(0, null); };
    x.send();
  }
  // the speed, up to the next tenth: never below the one received (UN R39, 5.4); the 1e-6 is a sum's rounding, not a speed
  function up(v) { return typeof v === 'number' ? Math.ceil(v * 10 - 1e-6) / 10 : v; }
  function num(v, unit, digits) { return typeof v === 'number' ? v.toFixed(digits) + ' ' + unit : null; }
  var refused = false;                 // /view.json's feed_refused: datagrams arrive from another address than the feeder's
  function tick() {
    get('/telemetry', function (status, t) {
      var ok = status === 200 && t !== null;
      var speed = ok ? num(up(t.speed_kmh), 'km/h', 1) : null;
      var steer = ok ? num(t.steering_deg, 'deg', 1) : null;
      var gear = ok && typeof t.gear === 'string' ? t.gear : null;
      show('speed', speed || 'missing', speed !== null);
      show('steer', steer || 'missing', steer !== null);
      show('gear', gear || 'missing', gear !== null);
      show('status', ok ? 'feed arriving' : refused ? 'feed from another address refused' : 'no feed', ok);
    });
    get('/view.json', function (status, v) {
      refused = status === 200 && v !== null && v.feed_refused === true;
      if (status !== 200 || v === null) {
        $('version').textContent = 'version unknown';
        show('target', 'missing', false);
        EXTRA.forEach(function (e) { show('x_' + e[0], 'missing', false); });
        return;
      }
      $('version').textContent = 'version ' + v.version;
      var ts = v.target_speed;
      var target = ts && ts.fresh ? num(ts.kmh, 'km/h', 1) : null;
      show('target', target || 'missing', target !== null);
      var x = v.extra || {};
      EXTRA.forEach(function (e) {
        var val = typeof x[e[0]] === 'number' || typeof x[e[0]] === 'string' ? x[e[0]] : null;
        show('x_' + e[0], val === null ? 'missing' : (typeof val === 'number' && e[2] !== null ? val.toFixed(e[2]) : val) + (e[1] ? ' ' + e[1] : ''), val !== null);
      });
    });
  }
  tick();
  setInterval(tick, POLL_MS);
}());
