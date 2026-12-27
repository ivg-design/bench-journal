/* 2C23T panel: DMM, scope, generator. Every write is behind "control" (off at every server start). */
'use strict';
(function () {
  const H = BJ.hist;
  // Timebase and V/div. The device names its own settings in $SCOPE (1M, 500U; 1V, 500M) and they are changed with step
  // commands only. Picking a value here asks the server to step the device to it. The choices are plain 1-2-5 values,
  // not a list of what the device offers: a value it lacks is refused where the stepping stops.
  const ladder = (lo, hi) => { const out = []; for (let d = 1; d <= hi; d *= 10) for (const m of [1, 2, 5]) if (m * d >= lo && m * d <= hi) out.push(m * d); return out; };
  const TB_NS = ladder(10, 50e9), VD_MV = ladder(5, 20000);
  const parseTbNs = (lbl) => { const m = /^(\d+(?:\.\d+)?)\s*([NUMS])S?$/i.exec(String(lbl || '').trim()); return m ? +m[1] * { N: 1, U: 1e3, M: 1e6, S: 1e9 }[m[2].toUpperCase()] : null; };
  const unit3 = (x, units) => { for (const [k, u] of units) if (x >= k) return [x / k, u]; return [x, units[units.length - 1][1]]; };
  const fmtTb = (ns) => { if (ns == null) return '—'; const [v, u] = unit3(ns, [[1e9, 's'], [1e6, 'ms'], [1e3, 'µs'], [1, 'ns']]); return `${v} ${u}`; };
  const fmtVd = (mv) => { if (mv == null) return '—'; const [v, u] = unit3(mv, [[1000, 'V'], [1, 'mV']]); return `${v} ${u}`; };
  const fmtVDiv = mv => fmtVd(mv) + '/div';
  const tbArg = (ns) => { const [v, u] = unit3(ns, [[1e9, 's'], [1e6, 'ms'], [1e3, 'us'], [1, 'ns']]); return `${v}${u}`; };
  const vdArg = (mv) => { const [v, u] = unit3(mv, [[1000, 'V'], [1, 'mV']]); return `${v}${u}`; };
  // show the device's present setting in a select (adding it when it is not one of the 1-2-5 choices)
  const setSel = (sel, value, fmt) => {
    if (document.activeElement === sel) return;
    if (value == null) { sel.selectedIndex = -1; return; }
    if (![...sel.options].some((o) => +o.value === value)) { const o = document.createElement('option'); o.value = value; o.textContent = fmt(value); const nx = [...sel.options].find((x) => +x.value > value); sel.insertBefore(o, nx || null); }
    sel.value = String(value);
  };
  const FUNCS = [['DCV', 'V⎓'], ['ACV', 'V~'], ['RES', 'Ω'], ['CONT', '•))'], ['DIODE', '→|'], ['CAP', 'F'], ['DCA', 'A⎓'], ['ACA', 'A~'], ['DCMA', 'mA⎓'], ['ACMA', 'mA~'], ['TEMP', '°C'], ['TEMPF', '°F'], ['AUTO', 'Auto']];
  const WAVES = ['sine', 'square', 'sawtooth', 'half-sine', 'full-wave', 'stair+', 'stair-', 'exp-rise', 'exp-fall', 'dc', 'multi-audio', 'sinker-pulse', 'lorentz', 'triangle', 'noise', 'arb'];
  let st = {}, live = false, lastScope = null, dmmKey = null, lastReading = null, stats = null;

  // Keep channel inputs mounted across frames. Only the device controls
  // participate in the hardware write gate. Scale and position are local.
  const channelPanels = [1, 2].map(ch => {
    const k = 'v' + ch;
    const panel = document.createElement('section');
    panel.className = 'mblk';
    panel.style.setProperty('--c', 'var(--c-ch' + ch + ')');
    panel.setAttribute('aria-label', 'Channel ' + ch);
    panel.innerHTML = `
      <header class="channel-device">
        <label><input type="checkbox" id="en${ch}" disabled>CH${ch}</label>
        <span class="device-caption">Device</span>
        <span class="device-scale" title="Device volts per division">
          <button class="btn sm sc" data-sc="vdiv" data-ch="${ch}" data-v="-" aria-label="Decrease channel ${ch} volts per division" disabled>−</button>
          <select id="selV${ch}" aria-label="Channel ${ch} volts per division" disabled></select>
          <button class="btn sm sc" data-sc="vdiv" data-ch="${ch}" data-v="+" aria-label="Increase channel ${ch} volts per division" disabled>+</button>
        </span>
        <span class="seg" role="group" aria-label="CH${ch} coupling">
          <button data-coup="${ch}" data-dc="0" disabled>AC</button><button data-coup="${ch}" data-dc="1" disabled>DC</button>
        </span>
      </header>
      <div class="yvc">
        <span class="channel-scale">
          <span>Display</span>
          <button class="sbtn" disabled data-vk="${k}" data-vd="1" aria-label="Zoom out CH${ch}" title="Increase display volts per division">−</button>
          <output class="mono" aria-label="CH${ch} display scale">—</output>
          <button class="sbtn" disabled data-vk="${k}" data-vd="-1" aria-label="Zoom in CH${ch}" title="Decrease display volts per division">+</button>
        </span>
        <label class="channel-zero">Zero
          <input type="range" min="-4" max="4" step="0.01" value="0" disabled data-yoff="${k}" aria-label="CH${ch} zero position" title="Vertical position in divisions, display only">
          <output class="zero-value">—</output>
        </label>
      </div>
      <div class="channel-readings"></div>`;
    $('measPanel').appendChild(panel);
    const zero = panel.querySelector('[data-yoff]');
    zero.oninput = () => scopeChart.onYoff(zero);
    const buttons = panel.querySelectorAll('[data-vd]');
    buttons.forEach(b => { b.onclick = () => scopeChart.stepVdiv(k, +b.dataset.vd); });
    return { k, panel, zero, buttons, position: panel.querySelector('.zero-value'),
      scale: panel.querySelector('.mono'), readings: panel.querySelector('.channel-readings') };
  });

  function renderChannels(chart) {
    for (const {k, scale, zero, position, buttons} of channelPanels) {
      const device = chart.o.deviceY(k);
      zero.disabled = !device;
      buttons.forEach(b => { b.disabled = !device; });
      if (!device) { scale.textContent = position.textContent = '—'; continue; }
      const {perDiv, off: offset} = chart.channelView(k);
      const unit = perDiv < 0.001 ? 'µV' : perDiv < 1 ? 'mV' : 'V';
      const value = perDiv * (unit === 'µV' ? 1e6 : unit === 'mV' ? 1000 : 1);
      scale.textContent = `${BJ.sig(value, 3)} ${unit}/div`;
      // A manually fitted range can put zero beyond the edge of the plot.
      const limited = Math.min(4, Math.max(-4, offset));
      if (Math.abs(zero.valueAsNumber - limited) > 0.005) zero.value = limited;
      position.textContent = Math.abs(offset) > 4.005 ? (offset > 0 ? '↑ off' : '↓ off') :
        `${offset >= 0.005 ? '+' : ''}${Math.abs(offset) < 0.005 ? '0.00' : offset.toFixed(2)} div`;
      zero.setAttribute('aria-valuetext', position.textContent);
    }
  }

  // static controls
  $('selTb').innerHTML = TB_NS.map((ns) => `<option value="${ns}">${fmtTb(ns)}</option>`).join('');
  ['selV1', 'selV2'].forEach((id) => ($(id).innerHTML = VD_MV.map((mv) => `<option value="${mv}">${fmtVDiv(mv)}</option>`).join('')));
  $('dmmFuncs').innerHTML = FUNCS.map(([f, l]) => `<button data-func="${f}" title="${f}">${l}</button>`).join('');
  $('genWave').innerHTML = WAVES.map((w, k) => `<option value="${k}">${w}</option>`).join('');

  // The combined mode sends ohms on contact and volts on release. Keep the
  // transitions on their own time-aligned track, separate from numeric Y.
  const continuity = document.createElement('div');
  continuity.id = 'continuity'; continuity.hidden = true;
  continuity.innerHTML = '<div><b>Continuity</b><strong></strong><span></span></div><canvas aria-label="Open and closed probe history"></canvas>';
  const contactMode = fn => fn === 'CONT' || fn === 'DIODE';
  function contactState([, value, unit, fn, overload, status]) {
    if (!contactMode(fn) || (status && status !== 'OK')) return null;
    if (overload) return 'Open';
    // Only classify low resistance. A diode voltage, even 0 V during
    // release, isn't independent evidence that the tips made contact.
    if (unit === 'Ω' && Number.isFinite(value) && value >= 0 && value < 50) return 'Closed';
    return null;
  }
  // Keep raw samples in the journal. Only the graph uses common units,
  // so changing range cannot discard earlier points or mix volts and ohms.
  const dimensions = [
    ['Ω', '#e5b15d', { 'MΩ': 1e6, 'kΩ': 1e3, 'Ω': 1 }],
    ['V', '#63c1fa', { V: 1, mV: 1e-3 }],
    ['A', '#bc97ed', { A: 1, mA: 1e-3, 'µA': 1e-6 }],
    ['F', '#62d6cc', { F: 1, mF: 1e-3, 'µF': 1e-6, nF: 1e-9, pF: 1e-12 }],
    ['°C', '#ed9d82', { '°C': 1 }], ['°F', '#f08aae', { '°F': 1 }],
  ];
  const units = new Map();
  for (const [base, , prefixes] of dimensions) {
    for (const [unit, factor] of Object.entries(prefixes)) units.set(unit, { base, factor, prefixes });
  }
  const dimension = r => units.get(r[2])?.base || r[2] || '';
  function chartValue(row) {
    const [, v, unit, , overload, status] = row;
    if (overload || !Number.isFinite(v) || (status && status !== 'OK')) return null;
    return v * (units.get(unit)?.factor ?? 1);
  }
  function formatDmm(base, value) {
    const prefixes = units.get(base)?.prefixes;
    if (prefixes && value) {
      for (const [unit, factor] of Object.entries(prefixes)) {
        if (Math.abs(value) >= factor) return BJ.sig(value / factor, 4) + ' ' + unit;
      }
    }
    return (BJ.sig(value, 4) + ' ' + base).trim();
  }
  BJ.dmmSpark = rows => {
    if (!rows.length) return [];
    const base = dimension(rows.at(-1));
    return rows.map(r => [r[0], dimension(r) === base ? chartValue(r) : null]);
  };
  const historyScales = new Map(dimensions.map(([base], i) => [base, i + 2]));
  function meterData(rows, chart) {
    const [x0, x1] = chart.xRange || chart.defaultX();
    const last = rows.findLast(r => r[0] <= x1 && r[2]);
    const base = last ? dimension(last) : '';
    chart.dmmUnit = base;
    const events = chart.contacts = [];
    const active = chart.activeScales = new Set(['y']);
    const data = Array.from({ length: dimensions.length + 2 }, () => Array(rows.length).fill(null));
    let contact = false;
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i], t = row[0];
      data[0][i] = t;
      const state = contactState(row);
      if (!contactMode(row[3])) {
        if (contact) events.push({ t, state: null });
        contact = false;
      } else if (state && events.at(-1)?.state !== state) {
        events.push({ t, state, value: row[1] }); contact = true;
      }
      const value = chartValue(row);
      if (value === null) continue;
      const key = dimension(row);
      const index = key === base ? 1 : historyScales.get(key);
      if (!index) continue;
      data[index][i] = value;
      if (index > 1 && t >= x0 && t <= x1) active.add(key);
    }
    const legend = chart.tb.querySelectorAll('.u-legend .u-series');
    dimensions.forEach(([unit], i) => {
      if (legend[i + 2]) legend[i + 2].style.display = active.has(unit) ? '' : 'none';
    });
    return data;
  }
  function drawContacts(chart, x0, x1) {
    const events = chart.contacts || [];
    const last = events.findLast(e => e.state && e.t <= x1);
    // Visibility belongs to the loaded history. Panning or zooming across
    // the end of a continuity test must not move the plot under the pointer.
    continuity.hidden = !events.length;
    if (continuity.hidden) return;
    const inView = events.some((e, i) => e.state && e.t <= x1 && (events[i + 1]?.t ?? Infinity) > x0);
    const badge = continuity.querySelector('strong');
    const note = continuity.querySelector('span');
    const hit = events.findLast(e => e.state === 'Closed' && e.t <= x1);
    const clock = BJ.localTime;
    const m = live && st.mode === 'DMM' && st.dmm || {};
    const current = contactState([0, m.value, m.unit, m.function, m.overload, m.status]);
    const recent = Number.isFinite(m.age_ms) && m.age_ms >= 0 && m.age_ms < 3000;
    badge.textContent = chart.hold ? 'Held' : !inView || !current ? '—' : recent ? current : 'Last ' + current.toLowerCase();
    badge.classList.toggle('closed', inView && !chart.hold && recent && current === 'Closed');
    note.textContent = !inView ? 'No continuity readings in view' :
      hit ? `Last closed · ${BJ.sig(hit.value, 5)} Ω · ${clock(hit.t)}` : `Open · ${clock(last.t)}`;
    const canvas = continuity.querySelector('canvas');
    const w = canvas.clientWidth, h = canvas.clientHeight, ratio = devicePixelRatio;
    if (!w || !h) return;
    canvas.width = Math.round(w * ratio); canvas.height = Math.round(h * ratio);
    const ctx = canvas.getContext('2d');
    ctx.scale(ratio, ratio);
    const u = chart.u;
    // uPlot applies setScale asynchronously. Use the requested time range
    // so short pulses line up with their markers on the current frame.
    const x = t => (u.bbox.left + u.bbox.width * (t - x0) / (x1 - x0)) / ratio;
    const left = Math.max(44, u.bbox.left / ratio), right = u.bbox.left / ratio + u.bbox.width / ratio;
    const y = e => e.state === 'Closed' ? 9 : h - 9;
    ctx.font = '10px Geist Mono, monospace'; ctx.textBaseline = 'middle';
    for (const state of ['Open', 'Closed']) {
      const cy = y({ state });
      ctx.fillStyle = '#a5afbc'; ctx.fillText(state, 1, cy);
      ctx.fillStyle = '#303b44'; ctx.fillRect(left, cy, right - left, 1);
    }
    ctx.beginPath(); ctx.rect(left, 0, right - left, h); ctx.clip();
    ctx.lineWidth = 2;
    for (let i = 0; i < events.length; i++) {
      const e = events[i], next = events[i + 1];
      if (!e.state) continue;
      const a = x(e.t), b = next ? x(next.t) : right;
      if (a > right || b <= left) continue;
      const closed = e.state === 'Closed';
      if (closed) {
        ctx.fillStyle = 'rgba(95,207,138,0.2)';
        ctx.fillRect(a, 9, Math.max(2, b - a), h - 18);
      }
      ctx.strokeStyle = ctx.fillStyle = closed ? '#82d39a' : '#94a8be';
      ctx.beginPath(); ctx.moveTo(a, y(e)); ctx.lineTo(b, y(e));
      if (next?.state) ctx.lineTo(b, y(next));
      ctx.stroke();
      ctx.beginPath(); ctx.arc(a, y(e), 3, 0, Math.PI * 2); ctx.fill();
    }
  }
  const dmmChart = new BJ.ChartBox($('cDmm'), {
    id: 'dmm', history: 'dmm', source: () => H.dmm, fullHistory: true, plotData: meterData, drawTrace: drawContacts,
    series: [
      { label: 'DMM', stroke: '#82d39a', scale: 'y', points: { show: true, size: 5 }, format: (c, v) => formatDmm(c.dmmUnit, v) },
      ...dimensions.map(([unit, stroke]) => ({ label: unit, stroke, scale: unit, points: { show: true, size: 5 }, format: (c, v) => formatDmm(unit, v) })),
    ],
    scales: { y: { label: 'DMM' }, ...Object.fromEntries(dimensions.map(([unit]) => [unit, { unit }])) },
    axes: [
      { scale: 'y', format: (c, v) => formatDmm(c.dmmUnit, v) },
      ...dimensions.map(([unit, color]) => ({ scale: unit, side: 1, optional: true, color, format: (c, v) => formatDmm(unit, v) })),
    ],
    yChoices: [{ key: 'y', label: 'DMM', scale: 'y', series: 1, color: '#82d39a' }],
    markerText: (m) => `${BJ.sig(m.values.value, 5)} ${m.values.unit || ''}`,
  });
  dmmChart.plotEl.before(continuity);
  const parseVdivV = (lbl) => { const m = /^(\d+(?:\.\d+)?)\s*(M|MV|V)$/i.exec(String(lbl || '').trim()); return m ? (/^m/i.test(m[2]) ? +m[1] / 1000 : +m[1]) : null; };
  // OpenScope full plot defaults. The user-adjusted positions on the LCD
  // are absent from $SCOPE and $WAVE. Only move the view, never the samples.
  const divisions = { x: 12, y: 8 };
  const zeroShift = 28 / 190 * divisions.y;
  const scopeChart = new BJ.ChartBox($('cScope'), {
    id: 'scope', time: false, frame: scopeFrame, divisions, renderChannels, drawGrid: drawScopeGrid, drawReferences: drawScopeReferences,
    series: [{ label: 'CH1', stroke: '#f0d04a', scale: 'v1' }, { label: 'CH2', stroke: '#26d7e7', scale: 'v2' }],
    scales: { v1: { unit: 'V', label: 'CH1', color: '#f0d04a' }, v2: { unit: 'V', label: 'CH2', color: '#26d7e7' } },
    axes: [{ scale: 'v1', unit: 'V', color: '#c9b04a' }, { scale: 'v2', unit: 'V', side: 1, color: '#40c5d4' }],
    yChoices: [{ key: 'ch1', label: 'CH1', scale: 'v1', series: 1, color: '#f0d04a' }, { key: 'ch2', label: 'CH2', scale: 'v2', series: 2, color: '#26d7e7' }],
    deviceY: (k) => {
      const s = lastScope?.settings;
      const vdiv = parseVdivV(k === 'v1' ? s?.ch1_vdiv : s?.ch2_vdiv);
      return vdiv ? { vdiv, off: k === 'v1' ? zeroShift : -zeroShift } : null;
    },
    markerText: (m) => `t ${BJ.tfmtScope(m.t)} CH1 ${BJ.sig(m.values.ch1_v, 4)} V`,
  });

  function drawScopeGrid(u) {
    const { left, top, width: w, height: h } = u.bbox;
    const c = u.ctx, px = devicePixelRatio;
    if (w <= 0 || h <= 0) return;
    c.save(); c.translate(left, top);
    c.lineWidth = px;
    const line = (x, y, x2, y2) => { c.moveTo(x, y); c.lineTo(x2, y2); };
    c.strokeStyle = '#354351'; c.setLineDash([px, 3 * px]); c.beginPath();
    for (let i = 1; i < divisions.x; i++) {
      const x = w * i / divisions.x; if (i !== divisions.x / 2) line(x, 0, x, h);
    }
    for (let j = 1; j < divisions.y; j++) {
      const y = h * j / divisions.y; if (j !== divisions.y / 2) line(0, y, w, y);
    }
    c.stroke(); c.setLineDash([]); c.strokeStyle = '#61798c'; c.beginPath();
    line(0, h / 2, w, h / 2); line(w / 2, 0, w / 2, h);
    for (const [n, span, horizontal] of [[divisions.x, w, true], [divisions.y, h, false]]) {
      for (let i = 1; i < n * 5; i++) {
        if (i % 5 && span / (n * 5) < 3 * px) continue;
        const p = span * i / (n * 5), tick = (i % 5 ? 2 : 4) * px;
        if (horizontal) line(p, h / 2 - tick, p, h / 2 + tick);
        else line(w / 2 - tick, p, w / 2 + tick, p);
      }
    }
    c.stroke(); c.restore();
  }

  function drawScopeReferences(u) {
    const { left, top, width: w, height: h } = u.bbox;
    const c = u.ctx, px = devicePixelRatio;
    if (!u.data[0].length || w < 40 * px || h < 20 * px) return;
    c.save(); c.beginPath(); c.rect(left, top, w, h); c.clip();
    c.font = `600 ${11 * px}px Geist Mono, monospace`;
    c.textBaseline = 'middle';
    // Track the midpoint of the sample record even when zoomed/panned.
    const xs = u.data[0], mid = u.valToPos((xs[0] + xs.at(-1)) / 2, 'x', true);
    if (mid >= left && mid <= left + w) {
      c.fillStyle = '#dce6ef'; c.beginPath(); c.moveTo(mid - 6 * px, top);
      c.lineTo(mid, top + 7 * px); c.lineTo(mid + 6 * px, top); c.fill();
      c.fillText('mid', mid + 8 * px, top + 7 * px);
    }
    let lastY = -Infinity;
    for (const ch of [1, 2]) {
      if (!u.series[ch].show || !u.data[ch]?.some(Number.isFinite)) continue;
      const k = 'v' + ch;
      const y = u.valToPos(0, k, true);
      const color = scopeChart.o.scales[k].color;
      const lv = trigVolts();
      if (st.scope_state?.trigSrc === ch && st.scope_state.trigMode !== 3 && lv != null) {
        const ty = u.valToPos(lv, k, true);
        if (ty >= top && ty <= top + h) {
          c.strokeStyle = c.fillStyle = color;
          c.lineWidth = px; c.setLineDash([5 * px, 4 * px]);
          c.beginPath(); c.moveTo(left, ty); c.lineTo(left + w, ty); c.stroke();
          c.textAlign = 'right';
          c.fillText(`T ${st.scope_state.trigEdge ? '↓' : '↑'} ${BJ.sig(lv, 3)} V`, left + w - 5 * px, ty + (ty < top + 16 * px ? 10 : -10) * px);
        }
      }
      if (!(y >= top && y <= top + h)) continue;
      const x = left + (Math.abs(y - lastY) < 19 * px ? 27 : 2) * px;
      const cy = Math.max(top + 9 * px, Math.min(top + h - 9 * px, y));
      c.fillStyle = color; c.beginPath();
      c.moveTo(x, cy - 8 * px); c.lineTo(x + 15 * px, cy - 8 * px);
      c.lineTo(x + 22 * px, y); c.lineTo(x + 15 * px, cy + 8 * px);
      c.lineTo(x, cy + 8 * px); c.fill();
      c.textAlign = 'center'; c.fillStyle = '#091217'; c.fillText(String(ch), x + 8 * px, cy);
      lastY = y;
    }
    c.restore();
  }

  function scopeFrame() {
    const sc = lastScope; if (!sc || !sc.ok) return null;
    const s = sc.settings || {};
    const c1 = s.ch1_enabled !== false && sc.channels.ch1, c2 = s.ch2_enabled && sc.channels.ch2;
    const base = c1 || c2; if (!base) return null;
    const n = Math.min(base.t.length, c1 ? c1.v.length : Infinity, c2 ? c2.v.length : Infinity);
    return [base.t.slice(0, n), c1 ? c1.v.slice(0, n) : Array(n).fill(null), c2 ? c2.v.slice(0, n) : Array(n).fill(null)];
  }
  // V/div of the trigger source channel in mV, from the device's own label
  const vdMv = (lbl) => { const v = parseVdivV(lbl); return v == null ? null : Math.round(v * 1e6) / 1e3; };
  const trigMv = (ss) => { const lb = st.scope || {}; return vdMv(ss.trigSrc === 2 ? lb.ch2_vdiv : lb.ch1_vdiv); };
  function trigVolts() {
    const ss = st.scope_state; if (!ss) return null;
    const mv = trigMv(ss); if (!mv) return null;
    return ((ss.trigLevel - 128) * mv * 754 / 20000) / 1000;  // scope_math.rawToMv
  }

  BJ.on('state', (d) => {
    if (d.history) {
      H.dmm.length = 0;
      for (const row of d.history.dmm) {
        const key = `${row[3]}|${row[2]}`;
        if (key !== dmmKey) { stats = null; dmmKey = key; }
        H.dmm.push(row);
      }
      lastReading = st.dmm?.at;
      if (!stats) $('mStats').textContent = '';
      dmmChart.render();
    }
    if (d.scope) onScope({ scope: d.scope });
    if (reviewing && !activeMode && H.dmm.length) followMode('DMM');
    gate();
  });

  const rel = document.querySelector('#pO2 .ph [data-lk=release]');

  // Keep both charts mounted. Switching the instrument must not reset a
  // session window, cursor, marker or held DMM trace.
  const panels = [...document.querySelectorAll('#modeRow .mode')].map(button => ({
    button, name: button.dataset.mode.toUpperCase(), block: $(button.getAttribute('aria-controls')),
    controls: document.querySelector('#pO2 .ctl-' + button.dataset.mode),
  }));
  let activeMode, lastGoodScope = null, lastFrameTime = '', reviewing = false;
  const modeHelp = $('modeRow').title;
  function showReview() {
    // A no_scope event may precede the disconnect poll. Keep the last good
    // frame in this window only, separate from authoritative instrument state.
    if (lastGoodScope) {
      lastScope = lastGoodScope;
      $('scInfo').textContent = 'Last frame · ' + lastFrameTime;
      scopeChart.render();
      renderMeas();
    }
    $('mFlags').textContent = 'History only';
    $('mFn').textContent = 'Disconnected';
    $('mVal').textContent = '—';
    $('mUnit').textContent = '';
    $('genAlert').hidden = true;
    $('o2Msg').textContent = '';
    renderGen(null);
    dmmChart.render();
  }
  BJ.on('session', ({changed}) => {
    if (changed && !live) {
      lastScope = lastGoodScope = null;
      lastFrameTime = '';
      $('scInfo').textContent = 'No captured frame';
      scopeChart.setHold(false);
      renderMeas();
    }
  });
  function followMode(mode) {
    const previous = activeMode;
    activeMode = panels.find(p => p.name === mode)?.name || '';
    if (!activeMode) $('o2Waiting').textContent = live ? 'Waiting for the 2C23T to report its mode' : 'Connect the 2C23T to see its active mode';
    if (previous === activeMode) return;
    document.body.dataset.o2mode = activeMode;
    $('o2Waiting').hidden = !!activeMode;
    $('measPop').hidden = true;
    $('o2Msg').textContent = '';
    if (activeMode === 'SCOPE') $('capBtn').before($('o2Msg'));
    else document.querySelector('.o2-body .side').appendChild($('o2Msg'));
    for (const { name, button, block, controls } of panels) {
      const selected = name === activeMode;
      button.classList.toggle('on', selected);
      button.setAttribute('aria-pressed', String(selected));
      block.hidden = controls.hidden = !selected;
    }
    // Respect a saved layout on startup and never pull a recording or a
    // separate instrument window away from its source.
    if (!reviewing && previous && activeMode && !BJ.solo && !BJ.popped('o2') && !BJ.S.recording?.length &&
        ['dps', 'cam', 'comp'].includes(BJ.view.mode)) BJ.setView('o2');
    if (activeMode) $('pO2').scrollTop = 0;
    if (previous === 'GEN' || !activeMode) renderGen(null);
    if (activeMode === 'DMM') dmmChart.render();
  }

  // A normalized, three-period diagram of the selected shape. The device
  // does not report an offset or measured output levels in generator mode.
  function previewPath(shape, duty) {
    if (shape === 'dc') return 'M0 200H1200';
    if (shape === 'square' && !(duty > 0 && duty < 100)) return '';
    const points = [];
    for (let x = 0; x < 1200; x += 400) {
      switch (shape) {
        case 'square': points.push([x, 100], [x + duty * 4, 100], [x + duty * 4, 300], [x + 400, 300]); break;
        case 'triangle': points.push([x, 300], [x + 200, 100], [x + 400, 300]); break;
        case 'sawtooth': points.push([x, 300], [x + 400, 100]); break;
        case 'sine':
          for (let i = 0; i <= 100; i++) points.push([x + i * 4, 200 - 100 * Math.sin(i * Math.PI / 50)]);
          break;
        default: return '';
      }
    }
    return 'M' + points.join('L');
  }
  const duration = seconds => {
    const [v, unit] = unit3(seconds, [[1, 's'], [1e-3, 'ms'], [1e-6, 'µs'], [1e-9, 'ns']]);
    return BJ.sig(v, 5) + ' ' + unit;
  };
  let lastPreview;
  function renderGen(g) {
    for (const [id, value] of Object.entries({ genWave: g?.wave, genFreq: g?.freq_hz, genAmp: g?.amp_v, genDuty: g?.duty_pct })) {
      if (!g || document.activeElement !== $(id)) $(id).value = value ?? '';
    }
    const shape = g?.wave_name || WAVES[g?.wave];
    const running = g?.running;
    $('genOutput').classList.toggle('running', running === true);
    const output = running === true ? 'Output running' : running === false ? 'Output stopped' : 'Output unknown';
    if ($('genOutput').textContent !== output) $('genOutput').textContent = output;
    $('genStop').classList.toggle('off', running === true);
    $('genShape').textContent = shape ? shape[0].toUpperCase() + shape.slice(1) : 'Waiting for generator settings';
    const hz = g?.freq_hz, duty = g?.duty_pct;
    const periodic = hz > 0 && !['dc', 'noise'].includes(shape);
    $('genHz').textContent = hz > 0 ? hz + ' Hz' : '—';
    $('genVolts').textContent = Number.isFinite(g?.amp_v) ? g.amp_v + ' V' : '—';
    $('genPct').textContent = Number.isFinite(duty) ? duty + ' %' : '—';
    $('genPeriod').textContent = periodic ? duration(1 / hz) : '—';
    const key = [shape, hz, duty].join('|');
    if (key === lastPreview) return;
    lastPreview = key;
    const path = previewPath(shape, duty);
    $('genPath').setAttribute('d', path);
    $('genNoPreview').textContent = path || !g ? '' : shape === 'square' ? 'Waiting for duty cycle' : 'Preview unavailable for this waveform';
    $('genAxis').replaceChildren();
    if (path && periodic) {
      for (let i = 0; i <= 3; i++) {
        const tick = document.createElement('span');
        tick.textContent = i ? duration(i / hz) : '0 s';
        $('genAxis').append(tick);
      }
    }
  }

  BJ.on('o2', ({ o2: d, replay }) => {
    if (!d) return;
    BJ.S.o2 = d; st = d.status || {}; live = !!d.connected;
    BJ.renderLink('o2', d, $('o2Link'));
    const lk = d.link || BJ.S.link.o2 || {};
    rel.hidden = lk.mode === 'bridge';
    rel.disabled = !live;
    const mode = live ? String(st.mode || '').toUpperCase() : '';
    dmmChart.setConnected(live);
    const known = panels.some(p => p.name === mode);
    if (!live || (reviewing && activeMode && !known)) {
      if (!live) BJ.S.o2Control = false;
      const entering = !reviewing;
      reviewing = true;
      if (!activeMode) followMode(H.dmm.length ? 'DMM' : '');
      if (live) $('o2Badge').textContent = 'Waiting for mode · Review';
      if (entering) showReview();
      gate();
      return;
    }
    const reconnect = reviewing;
    reviewing = false;
    const sim = st.app && st.app.simulated;
    const via = lk.mode === 'bench' ? 'Bench PC · SSH' : `${sim ? 'EMULATOR ' : ''}${st.port || ''} · ${lk.mode === 'bridge' ? 'via app' : 'direct'}`;
    $('o2Badge').textContent = via + (st.firmware ? ' · ' + st.firmware.version : '');
    $('o2Badge').className = 'badge instrument-link ' + (sim ? 'emu' : 'ok');
    followMode(mode);
    if (reconnect && lastScope) {
      lastScope = null;
      $('scInfo').textContent = 'Waiting for a scope frame';
      scopeChart.render();
      renderMeas();
    }
    // DMM
    const m = st.dmm || {};
    const fresh = live && (Number.isFinite(m.value) || m.overload) &&
      Number.isFinite(m.age_ms) && m.age_ms >= 0 && m.age_ms < 3000 && mode === 'DMM';
    $('mVal').textContent = !live ? '—' : m.overload ? 'OL' : m.value !== undefined && m.value !== null ? BJ.sig(m.value, 5) : '—';
    $('mVal').style.opacity = fresh ? 1 : live && mode === 'DMM' ? 0.78 : 0.35;
    $('mUnit').textContent = live ? m.unit || '' : '';
    $('mFn').textContent = live && m.function ? `${m.function}${fresh ? '' : ' (last received)'}` : '—';
    const ds = st.dmm_state || {};
    const switchesKnown = typeof ds.hold === 'boolean' && typeof ds.rel === 'boolean';
    $('mFlags').innerHTML = !live || mode !== 'DMM' ? '' : !switchesKnown ? 'HOLD/REL unknown' :
      [ds.hold ? '<span class="flag">HOLD</span>' : '', ds.rel ? `<span class="flag">REL ${BJ.sig(ds.ref, 4)}</span>` : ''].filter(Boolean).join(' ') || 'auto range';
    $('mHold').classList.toggle('on', !!ds.hold); $('mRel').classList.toggle('on', !!ds.rel);
    document.querySelectorAll('#dmmFuncs [data-func]').forEach((b) => b.classList.toggle('on', b.dataset.func === m.function));
    if (!replay && live && mode === 'DMM' && d.at && m.function && Number.isFinite(m.age_ms) &&
        m.age_ms >= 0 && m.age_ms < 3000 && (!m.at || m.at !== lastReading)) {
      lastReading = m.at;
      const key = `${m.function}|${m.unit}`;
      if (key !== dmmKey) { dmmKey = key; stats = null; }
      const last = H.dmm[H.dmm.length - 1];
      if (!last || last[0] !== d.at) {
        H.dmm.push([d.at, m.overload ? null : m.value, m.unit, m.function, m.overload, m.status]); if (H.dmm.length > 1800) H.dmm.shift();
        if (fresh && !m.overload && typeof m.value === 'number') { stats = stats || { n: 0, sum: 0, min: Infinity, max: -Infinity }; stats.n++; stats.sum += m.value; stats.min = Math.min(stats.min, m.value); stats.max = Math.max(stats.max, m.value); }
        if (contactMode(m.function)) dmmChart.render();
      }
    }
    $('mStats').textContent = stats ? `min ${BJ.sig(stats.min, 4)} · avg ${BJ.sig(stats.sum / stats.n, 4)} · max ${BJ.sig(stats.max, 4)} (${stats.n})` : '';
    // scope state → controls
    const ss = st.scope_state;
    if (mode === 'SCOPE') {
      const lb = st.scope || {};
      setSel($('selTb'), parseTbNs(lb.timebase), fmtTb); setSel($('selV1'), vdMv(lb.ch1_vdiv), fmtVDiv); setSel($('selV2'), vdMv(lb.ch2_vdiv), fmtVDiv);
      for (const ch of [1, 2]) {
        const enabled = ss?.['en' + ch] ?? lb['ch' + ch + '_enabled'];
        $('en' + ch).indeterminate = enabled == null;
        $('en' + ch).checked = !!enabled;
      }
      document.querySelectorAll('[data-coup]').forEach((b) => b.classList.toggle('on', Number(ss?.['coup' + b.dataset.coup]) === +b.dataset.dc));
      document.querySelectorAll('[data-edge]').forEach((b) => b.classList.toggle('on', +b.dataset.edge === ss?.trigEdge));
      if (document.activeElement !== $('trMode')) $('trMode').value = ss?.trigMode ?? '';
      if (document.activeElement !== $('trSrc')) $('trSrc').value = ss?.trigSrc ?? '';
      if (document.activeElement !== $('trLevel')) $('trLevel').value = ss?.trigLevel ?? 128;
      const tv = trigVolts(); $('trLevelV').textContent = tv == null ? 'Unavailable over USB' : `${BJ.sig(tv, 3)} V (${ss.trigLevel})`;
      $('scTb').textContent = fmtTb(parseTbNs(lb.timebase)); $('scV1').textContent = fmtVd(vdMv(lb.ch1_vdiv));
      $('scRun').textContent = (ss?.running ?? lb.running) ? 'Stop' : 'Run';
    }
    // generator
    if (mode === 'GEN') renderGen(st.gen);
    $('genAlert').hidden = !live || mode === 'GEN' || st.gen?.running !== true;
    if (mode !== 'SCOPE') {
      $('scInfo').textContent = 'Waiting for a scope frame';
      if (lastScope) { lastScope = null; scopeChart.render(); renderMeas(); }
    }
    gate();
  });

  function onScope({ scope: sc }) {
    if (!sc || !live || String(st.mode).toUpperCase() !== 'SCOPE') return;
    if (!sc.ok) {
      $('scInfo').textContent = lastScope ? 'Last frame · ' + lastFrameTime : 'Waiting for a scope frame';
      return;
    }
    lastScope = lastGoodScope = sc;
    lastFrameTime = BJ.localTime(sc.at ?? Date.now() / 1000);
    const s = sc.settings || {};
    const labels = [`TB ${fmtTb(parseTbNs(s.timebase))}/div`];
    for (const ch of [1, 2]) if (s['ch' + ch + '_enabled']) labels.push(`CH${ch} ${fmtVd(vdMv(s['ch' + ch + '_vdiv']))}/div`);
    if (s.running != null) labels.push(s.running ? 'RUN' : 'STOP');
    if (s.running && s.age_ms > 3000) labels.push('Last frame ' + lastFrameTime);
    $('scInfo').textContent = labels.join(' · ');
    $('scInfo').title = 'Device settings. Numbered tags show channel zero at the default LCD positions. Mid marks the record midpoint. Custom device positions are unavailable over USB.';
    scopeChart.render();
    renderMeas();
  }
  BJ.on('scope', onScope);

  // measurements (computed from the frame, like Studio's readouts)
  BJ.measure = function (t, v) {
    const pts = v.map((x, k) => [t[k], x]).filter((p) => p[1] != null);
    if (pts.length < 4) return null;
    const ys = pts.map((p) => p[1]);
    const max = Math.max(...ys), min = Math.min(...ys), avg = ys.reduce((a, b) => a + b, 0) / ys.length;
    const rms = Math.sqrt(ys.reduce((a, b) => a + b * b, 0) / ys.length);
    const mid = (max + min) / 2, hyst = (max - min) * 0.1;
    const rises = []; let armed = false; let high = 0;
    for (let k = 1; k < pts.length; k++) {
      if (pts[k][1] < mid - hyst) armed = true;
      if (armed && pts[k - 1][1] < mid && pts[k][1] >= mid) { const f = (mid - pts[k - 1][1]) / (pts[k][1] - pts[k - 1][1]); rises.push(pts[k - 1][0] + f * (pts[k][0] - pts[k - 1][0])); armed = false; }
    }
    for (const p of pts) if (p[1] >= mid) high++;
    let freq = null, period = null;
    if (rises.length >= 2 && max - min > 1e-6) { period = (rises[rises.length - 1] - rises[0]) / (rises.length - 1); freq = 1 / period; }
    return { vpp: max - min, max, min, avg, rms, freq, period, duty: max - min > 1e-6 ? (high / pts.length) * 100 : null };
  };
  // ---------------- per-channel measurement subpanel (server-computed: server/scopemeas.py)
  const ENG = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n']];
  function eng(x, unit) {
    if (x == null || !isFinite(x)) return ['—', unit];
    if (x === 0) return ['0.000', unit];
    const a = Math.abs(x); const [f, p] = ENG.find(([f]) => a >= f * 0.9995) || ENG[ENG.length - 1];
    const m = x / f; const d = Math.abs(m) >= 100 ? 1 : Math.abs(m) >= 10 ? 2 : 3;
    return [m.toFixed(d), p + unit];
  }
  const ROWS = [['Vpp', 'vpp', 'V', 'fwvpp'], ['Vrms', 'vrms', 'V'], ['Vavg', 'vavg', 'V'], ['Vmax', 'vmax', 'V'], ['Vmin', 'vmin', 'V'],
    ['Freq', 'freq', 'Hz', 'fwfreq'], ['Period', 'period', 's'], ['Duty +', 'duty_pos', '%'], ['Duty −', 'duty_neg', '%'], ['Rise', 'rise', 's'], ['Fall', 'fall', 's']];
  function mblock(name, b, compact, readingsOnly = false) {
    const color = name === 'ch1' ? 'var(--c-ch1)' : 'var(--c-ch2)';
    const vd = b && parseVdivV(b.vdiv);
    const hdr = `<b>${name.toUpperCase()}</b><span>${vd ? (vd < 1 ? `${Math.round(vd * 1000)} mV` : `${vd} V`) + '/div' : ''}${b && b.coupling ? ' · ' + BJ.esc(b.coupling) : ''}</span>`;
    if (!b?.enabled) {
      const blank = ROWS.map(([l]) => `<div class="mr"><span class="ml">${l}</span><span class="mv">—</span><span class="mu"></span><span class="ms"></span></div>`).join('');
      if (readingsOnly) return blank + (b ? '<footer>Channel off</footer>' : '<footer>Waiting for measurements</footer>');
      return `<div class="mblk off" style="--c:${color}"><header>${hdr}<em>off</em></header>${compact ? '' : blank}</div>`;
    }
    const c = b.calc || {}; const fw = b.fw || {};
    const val = (key, unit, fwKey) => {
      if (fwKey === 'fwvpp' && fw.vpp != null) return { v: fw.vpp, src: 'fw', alt: c.vpp };
      if (fwKey === 'fwfreq' && fw.freq != null) return { v: fw.freq, src: 'fw', alt: c.freq };
      return { v: c[key], src: c[key] == null ? '' : 'calc' };
    };
    if (compact) {
      const p = [['Vpp', 'vpp', 'V', 'fwvpp'], ['Vrms', 'vrms', 'V'], ['Freq', 'freq', 'Hz', 'fwfreq']].map(([l, k, u, fk]) => { const x = val(k, u, fk); const [n, uu0] = eng(x.v, u); const uu = x.v == null ? '' : uu0; return `<span class="ml">${l}</span><span class="mv">${n}</span><span class="mu">${uu}</span>`; }).join('');
      return `<button class="mrow" data-mexp style="--c:${color}"><b>${name.toUpperCase()}</b>${p}<span class="chev">▸</span></button>`;
    }
    const rows = ROWS.map(([l, k, u, fk]) => {
      const x = val(k, u, fk);
      const [n, uu0] = u === '%' ? [x.v == null ? '—' : x.v.toFixed(1), '%'] : eng(x.v, u);
      const uu = x.v == null ? '' : uu0;
      let why = '';
      if (x.v == null && c.timing_unresolved && ['freq', 'period', 'duty_pos', 'duty_neg', 'rise', 'fall'].includes(k)) why = ' title="Timing unavailable. The visible waveform spans fewer than three ADC counts."';
      else if (x.v == null && (k === 'rise' || k === 'fall') && c[k + '_unresolved']) why = ' title="edges are faster than the sample interval: not resolvable"';
      else if (x.v == null && ['freq', 'period', 'duty_pos', 'duty_neg'].includes(k)) why = ' title="needs at least two full cycles in the frame"';
      else if (x.src === 'fw' && x.alt != null) why = ` title="from the firmware ($SCOPE); computed from the waveform: ${eng(x.alt, u).join(' ')}"`;
      return `<div class="mr"${why}><span class="ml">${l}</span><span class="mv">${n}</span><span class="mu">${uu}</span><span class="ms ${x.src}">${x.src}</span></div>`;
    }).join('');
    const footer = `<footer>${c.n || 0} samples${c.cycles ? ` · ${c.cycles} cycle${c.cycles > 1 ? 's' : ''}` : ''}${fw.vpp != null || fw.freq != null ? ' · FW from device' : ''}</footer>`;
    if (readingsOnly) return rows + footer;
    return `<div class="mblk" style="--c:${color}"><header>${hdr}</header>${rows}${footer}</div>`;
  }
  let lastMeas = null;
  function renderMeasPop() {
    // The compact popup contains readouts only, never a copy of device inputs.
    if (!$('measPop').hidden) $('measPop').innerHTML = ['ch1', 'ch2'].map(n => mblock(n, lastMeas?.[n], false)).join('');
  }
  function renderMeas() {
    lastMeas = (reviewing || (live && st.mode?.toUpperCase() === 'SCOPE')) && lastScope?.ok ? lastScope.measure || null : null;
    channelPanels.forEach(({panel, readings}, i) => {
      const name = 'ch' + (i + 1);
      const b = lastMeas?.[name];
      panel.classList.toggle('off', !b?.enabled);
      readings.innerHTML = mblock(name, b, false, true);
    });
    $('measCompact').innerHTML = ['ch1', 'ch2'].map(n => mblock(n, lastMeas?.[n], true)).join('');
    renderMeasPop();
  }
  $('measCompact').addEventListener('click', (e) => {
    if (!e.target.closest('[data-mexp]')) return;
    $('measPop').hidden = !$('measPop').hidden;
    renderMeasPop();
  });
  $('measPop').addEventListener('click', () => ($('measPop').hidden = true));
  BJ.scopeMeasure = () => lastMeas;
  BJ.scopeInReview = () => reviewing && !!lastScope;

  // ---------------- control gate
  let screenBusy = false, captureBusy = false;
  function gate() {
    const on = BJ.S.o2Control && live && !reviewing;
    $('o2Ctl').disabled = !live || reviewing;
    $('o2Ctl').checked = !!on;
    const direct = ['direct', 'bench'].includes((BJ.S.o2?.link || BJ.S.link.o2)?.mode);
    $('screenBtn').disabled = !direct || !on || screenBusy || captureBusy;
    $('screenBtn').title = !direct ? 'Requires the direct 2C23T driver' :
      !on ? 'Enable control to save a screenshot on the 2C23T' :
      'Save the LCD to the instrument and import it if available, keeping the port open';
    $('capBtn').disabled = reviewing || !live || activeMode !== 'SCOPE' || captureBusy || screenBusy;
    $('modeRow').title = reviewing ? 'Review recorded data without changing the instrument' : modeHelp;
    document.body.classList.toggle('o2-ro', !on);
    $('genQuickStop').disabled = !on || $('genAlert').hidden;
    $('genHint').hidden = !!on;
    document.querySelectorAll('#pO2 :is(.col.side, .channel-device) :is(button, select, input), #modeRow .mode, .sc-quick .sc').forEach((el) => {
      if (el.id === 'mStatReset') return;
      el.disabled = !on || !!el.closest('[hidden]');
    });
    if (reviewing) {
      for (const {button, name} of panels) {
        const available = name === 'SCOPE' ? !!lastGoodScope : name === 'DMM' && H.dmm.length > 0;
        button.disabled = !available || name === activeMode;
      }
    }
    if (on && !st.scope_state) {
      document.querySelectorAll('.channel-device [data-coup], .ctl-scope :is([data-sc=single], [data-sc=auto], [data-edge], #trMode, #trSrc, #trLevel)').forEach(el => { el.disabled = true; });
    }
    if (st.gen?.running !== false) $('genRun').disabled = true;
  }
  $('o2Ctl').onchange = async (e) => {
    const want = e.target.checked;
    if (want && !confirm('Enable 2C23T control? The controls will send commands to the instrument.')) { e.target.checked = false; return; }
    const r = await BJ.api('/api/o2/control', { enabled: want });
    if (!r.ok) msg(r);
    else if (!$('o2Ctl').disabled) BJ.S.o2Control = !!r.enabled;
    $('o2Ctl').checked = BJ.S.o2Control; gate();
  };
  const msg = (r, ok) => BJ.setMsg($('o2Msg'), r, ok);
  for (const {button, name} of panels) button.onclick = async () => {
    if (button.disabled) return;
    if (reviewing) {
      // On a long scope run, the most recent meter sample may be hours old.
      const last = H.dmm.at(-1)?.[0];
      if (name === 'DMM' && last && !dmmChart.xRange && last < dmmChart.defaultX()[0]) {
        dmmChart.disconnectedAt = last;
      }
      followMode(name);
      if (name === 'SCOPE') scopeChart.render();
      gate();
      return;
    }
    const r = await BJ.api('/api/o2/mode', { mode: button.dataset.mode });
    msg(r, `mode → ${r.mode} (confirmed)`);
  };
  $('capBtn').onclick = async () => {
    captureBusy = true; gate();
    try {
      const r = await BJ.api('/api/o2/capture', {});
      msg(r, r.ok ? `saved ${r.png.split('/').pop()} + .csv` : undefined);
    } finally { captureBusy = false; gate(); }
  };
  $('screenBtn').onclick = async () => {
    if ($('screenBtn').disabled) return;
    screenBusy = true; gate();
    $('screenBtn').textContent = 'Saving…';
    try {
      const r = await BJ.api('/api/o2/screen', {});
      const url = r.ok && r.png && BJ.fileUrl(r.png);
      if (url) {
        const dialog = $('screenPreview');
        dialog.querySelector('img').src = url;
        dialog.querySelector('form span').textContent = r.timestamp
          ? `${r.device_file} · Requested ${r.timestamp.slice(0, 10)} at ${BJ.localTime(r.timestamp, 3)}`
          : 'Saved in the Journal';
        dialog.showModal();
      } else BJ.toast(r.message || r.error, !r.ok);
    } finally {
      $('screenBtn').textContent = 'Save LCD';
      screenBusy = false; gate();
    }
  };
  const scope = async (body, ok) => { const r = await BJ.api('/api/o2/scope', body); msg(r, ok || `scope ${body.what} ✓`); return r; };
  document.addEventListener('click', (e) => {
    const b = e.target.closest('.sc'); if (!b || !b.closest('#pO2')) return;
    const what = b.dataset.sc;
    if (what === 'runstop') return scope({ what: (st.scope_state?.running ?? st.scope?.running) ? 'stop' : 'run' });
    const body = { what }; if (b.dataset.ch) body.ch = +b.dataset.ch; if (b.dataset.v) body.value = b.dataset.v;
    scope(body);
  });
  $('selTb').onchange = () => { scope({ what: 'tb', value: tbArg(+$('selTb').value) }); $('selTb').blur(); };
  $('selV1').onchange = () => { scope({ what: 'vdiv', ch: 1, value: vdArg(+$('selV1').value) }); $('selV1').blur(); };
  $('selV2').onchange = () => { scope({ what: 'vdiv', ch: 2, value: vdArg(+$('selV2').value) }); $('selV2').blur(); };
  $('en1').onchange = () => scope({ what: 'ch', ch: 1, value: $('en1').checked ? 1 : 0 });
  $('en2').onchange = () => scope({ what: 'ch', ch: 2, value: $('en2').checked ? 1 : 0 });
  document.querySelectorAll('[data-coup]').forEach((b) => (b.onclick = () => scope({ what: 'coup', ch: +b.dataset.coup, value: +b.dataset.dc })));
  document.querySelectorAll('[data-edge]').forEach((b) => (b.onclick = () => scope({ what: 'trig', edge: +b.dataset.edge })));
  $('trMode').onchange = () => scope({ what: 'trig', mode: +$('trMode').value });
  $('trSrc').onchange = () => scope({ what: 'trig', src: +$('trSrc').value });
  $('trLevel').onchange = () => scope({ what: 'trig', level: +$('trLevel').value });
  $('trLevel').oninput = () => { const ss = st.scope_state; if (ss) { const mv = trigMv(ss); if (mv) $('trLevelV').textContent = `${BJ.sig(((+$('trLevel').value - 128) * mv * 754 / 20000) / 1000, 3)} V`; } };
  document.querySelectorAll('[data-func]').forEach((b) => (b.onclick = async () => {
    const r = await BJ.api('/api/o2/dmm', { what: 'func', value: b.dataset.func });
    msg(r, r.requested_func === 'CONT' && r.func === 'DIODE'
      ? 'Continuity selected · meter reports DIODE' : `DMM → ${b.dataset.func}`);
  }));
  $('mHold').onclick = async () => msg(await BJ.api('/api/o2/dmm', { what: 'hold', value: 'toggle' }), 'hold toggled');
  $('mRel').onclick = async () => msg(await BJ.api('/api/o2/dmm', { what: 'rel', value: 'toggle' }), 'rel toggled');
  $('mStatReset').onclick = () => { stats = null; $('mStats').textContent = ''; };
  const gen = async (action, value) => {
    // A mode change can blur an input and dispatch its pending change.
    if (!live || !BJ.S.o2Control || (action !== 'stop' && activeMode !== 'GEN')) return;
    const b = { action };
    if (value !== undefined) b.value = value;
    msg(await BJ.api('/api/o2/gen', b), `generator ${action} ✓`);
  };
  $('genRun').onclick = () => gen('run'); $('genStop').onclick = $('genQuickStop').onclick = () => gen('stop');
  $('genWave').onchange = () => gen('wave', +$('genWave').value);
  $('genFreq').onchange = () => gen('freq', +$('genFreq').value);
  $('genAmp').onchange = () => gen('amp', +$('genAmp').value);
  $('genDuty').onchange = () => gen('duty', +$('genDuty').value);
  BJ.o2Charts = { dmmChart, scopeChart };
})();
