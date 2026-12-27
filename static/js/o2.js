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
  const tbArg = (ns) => { const [v, u] = unit3(ns, [[1e9, 's'], [1e6, 'ms'], [1e3, 'us'], [1, 'ns']]); return `${v}${u}`; };
  const vdArg = (mv) => { const [v, u] = unit3(mv, [[1000, 'V'], [1, 'mV']]); return `${v}${u}`; };
  // show the device's present setting in a select (adding it when it is not one of the 1-2-5 choices)
  const setSel = (sel, value, fmt) => {
    if (value == null || document.activeElement === sel) return;
    if (![...sel.options].some((o) => +o.value === value)) { const o = document.createElement('option'); o.value = value; o.textContent = fmt(value); const nx = [...sel.options].find((x) => +x.value > value); sel.insertBefore(o, nx || null); }
    sel.value = String(value);
  };
  const FUNCS = [['DCV', 'V⎓'], ['ACV', 'V~'], ['RES', 'Ω'], ['CONT', '•))'], ['DIODE', '→|'], ['CAP', 'F'], ['DCA', 'A⎓'], ['ACA', 'A~'], ['DCMA', 'mA⎓'], ['ACMA', 'mA~'], ['TEMP', '°C'], ['TEMPF', '°F'], ['AUTO', 'Auto']];
  const WAVES = ['sine', 'square', 'sawtooth', 'half-sine', 'full-wave', 'stair+', 'stair-', 'exp-rise', 'exp-fall', 'dc', 'multi-audio', 'sinker-pulse', 'lorentz', 'triangle', 'noise', 'arb'];
  let st = {}, live = false, lastScope = null, dmmKey = null, lastReading = null, stats = null;

  // static controls
  $('selTb').innerHTML = TB_NS.map((ns) => `<option value="${ns}">${fmtTb(ns)}</option>`).join('');
  ['selV1', 'selV2'].forEach((id) => ($(id).innerHTML = VD_MV.map((mv) => `<option value="${mv}">${fmtVd(mv)}</option>`).join('')));
  $('dmmFuncs').innerHTML = FUNCS.map(([f, l]) => `<button data-func="${f}" title="${f}">${l}</button>`).join('');
  $('genWave').innerHTML = WAVES.map((w, k) => `<option value="${k}">${w}</option>`).join('');

  const dmmChart = new BJ.ChartBox($('cDmm'), {
    id: 'dmm', history: 'dmm', source: () => H.dmm,
    series: [{ label: 'DMM', stroke: '#82d39a', scale: 'y', col: 1 }], scales: { y: { unit: '', label: 'DMM' } }, axes: [{ scale: 'y', unit: '' }],
    yChoices: [{ key: 'y', label: 'DMM', scale: 'y', series: 1, color: '#82d39a' }],
    markerText: (m) => `${BJ.sig(m.values.value, 5)} ${m.values.unit || ''}`,
  });
  const parseVdivV = (lbl) => { const m = /^(\d+(?:\.\d+)?)\s*(M|MV|V)$/i.exec(String(lbl || '').trim()); return m ? (/^m/i.test(m[2]) ? +m[1] / 1000 : +m[1]) : null; };
  const scopeChart = new BJ.ChartBox($('cScope'), {
    id: 'scope', time: false, frame: () => scopeFrame(),
    series: [{ label: 'CH1', stroke: '#f0d04a', scale: 'v1' }, { label: 'CH2', stroke: '#5fb2f0', scale: 'v2' }],
    scales: { v1: { unit: 'V', label: 'CH1', color: '#f0d04a' }, v2: { unit: 'V', label: 'CH2', color: '#5fb2f0' } },
    axes: [{ scale: 'v1', unit: 'V', color: '#c9b04a' }, { scale: 'v2', unit: 'V', side: 1, color: '#5f9fd0' }],
    yChoices: [{ key: 'ch1', label: 'CH1', scale: 'v1', series: 1, color: '#f0d04a' }, { key: 'ch2', label: 'CH2', scale: 'v2', series: 2, color: '#5fb2f0' }],
    deviceY: (k) => { const s = (lastScope && lastScope.settings) || {}; const v = parseVdivV(k === 'v1' ? s.ch1_vdiv : s.ch2_vdiv); return v ? { vdiv: v } : null; },
    markerText: (m) => `t ${BJ.tfmtScope(m.t)} CH1 ${BJ.sig(m.values.ch1_v, 4)} V`,
  });
  // trigger level line on the scope (drawn with the markers)
  const origDraw = scopeChart.drawMarks.bind(scopeChart);
  scopeChart.drawMarks = (u) => {
    origDraw(u);
    const lv = trigVolts(); if (lv == null) return;
    const y = u.valToPos(lv, (st.scope_state || {}).trigSrc === 2 ? 'v2' : 'v1', true); const { left, width } = u.bbox; const c = u.ctx;
    c.save(); c.strokeStyle = '#e3a03a'; c.setLineDash([2, 3]); c.lineWidth = devicePixelRatio;
    c.beginPath(); c.moveTo(left, y); c.lineTo(left + width, y); c.stroke();
    c.fillStyle = '#e3a03a'; c.font = `${10 * devicePixelRatio}px Geist Mono`; c.fillText(`T ${BJ.sig(lv, 3)} V`, left + width - 70 * devicePixelRatio, y - 3); c.restore();
  };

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
        if (key !== dmmKey) { H.dmm.length = 0; stats = null; dmmKey = key; }
        H.dmm.push(row);
      }
      lastReading = st.dmm?.at;
      dmmChart.render();
    }
    if (d.scope) onScope({ scope: d.scope });
    $('o2Ctl').checked = !!d.o2_control; gate();
  });

  const rel = document.createElement('button');
  rel.className = 'icon'; rel.dataset.lk = 'release'; rel.title = 'Release the port so Open2C23T can use it'; rel.textContent = '⏏'; rel.hidden = true;
  document.querySelector('#pO2 .ph .grow').after(rel);

  BJ.on('o2', ({ o2: d, replay }) => {
    if (!d) return;
    BJ.S.o2 = d; st = d.status || {}; live = !!d.connected;
    BJ.renderLink('o2', d, $('o2Link'));
    const lk = d.link || {};
    rel.hidden = !(live && lk.mode === 'direct');
    const sim = st.app && st.app.simulated;
    $('o2Badge').textContent = live ? `${sim ? 'EMULATOR ' : ''}${st.port || ''}${st.firmware ? ' · ' + st.firmware.version : ''} · ${lk.mode === 'bridge' ? 'via app' : 'direct'}` : (lk.mode === 'bridge' ? 'app bridge' : 'not connected');
    $('o2Badge').className = 'badge ' + (live ? (sim ? 'emu' : 'ok') : '');
    const mode = live ? String(st.mode || '').toUpperCase() : '';
    document.body.dataset.o2mode = mode;
    document.querySelectorAll('#modeRow .mode').forEach((b) => b.classList.toggle('on', mode === b.dataset.mode.toUpperCase()));
    // DMM
    const m = st.dmm || {};
    const fresh = live && m.value !== undefined && (m.age_ms || 0) < 3000 && mode === 'DMM';
    $('mVal').textContent = !live ? '—' : m.overload ? 'OL' : m.value !== undefined && m.value !== null ? BJ.sig(m.value, 5) : '—';
    $('mVal').style.opacity = fresh ? 1 : 0.35;
    $('mUnit').textContent = live ? m.unit || '' : '';
    $('mFn').textContent = live ? `${m.function || '—'}${fresh ? '' : ' (stale)'}` : '—';
    const ds = st.dmm_state || {};
    $('mFlags').innerHTML = [ds.hold ? '<span class="flag">HOLD</span>' : '', ds.rel ? `<span class="flag">REL ${BJ.sig(ds.ref, 4)}</span>` : ''].filter(Boolean).join(' ') || (live ? 'auto range' : '');
    $('mHold').classList.toggle('on', !!ds.hold); $('mRel').classList.toggle('on', !!ds.rel);
    document.querySelectorAll('#dmmFuncs [data-func]').forEach((b) => b.classList.toggle('on', b.dataset.func === m.function));
    if (!replay && fresh && d.at && (!m.at || m.at !== lastReading)) {
      lastReading = m.at;
      const key = `${m.function}|${m.unit}`;
      if (key !== dmmKey) { dmmKey = key; H.dmm.length = 0; stats = null; }
      const last = H.dmm[H.dmm.length - 1];
      if (!last || last[0] !== d.at) {
        H.dmm.push([d.at, m.overload ? null : m.value, m.unit, m.function]); if (H.dmm.length > 1800) H.dmm.shift();
        if (!m.overload && typeof m.value === 'number') { stats = stats || { n: 0, sum: 0, min: Infinity, max: -Infinity }; stats.n++; stats.sum += m.value; stats.min = Math.min(stats.min, m.value); stats.max = Math.max(stats.max, m.value); }
      }
    }
    $('mStats').textContent = stats ? `min ${BJ.sig(stats.min, 4)} · avg ${BJ.sig(stats.sum / stats.n, 4)} · max ${BJ.sig(stats.max, 4)} (${stats.n})` : '';
    // scope state → controls
    const ss = st.scope_state;
    if (ss) {
      const lb = st.scope || {};
      setSel($('selTb'), parseTbNs(lb.timebase), fmtTb); setSel($('selV1'), vdMv(lb.ch1_vdiv), fmtVd); setSel($('selV2'), vdMv(lb.ch2_vdiv), fmtVd);
      $('en1').checked = !!ss.en1; $('en2').checked = !!ss.en2;
      document.querySelectorAll('[data-coup]').forEach((b) => b.classList.toggle('on', Number(!!ss['coup' + b.dataset.coup]) === +b.dataset.dc));
      document.querySelectorAll('[data-edge]').forEach((b) => b.classList.toggle('on', +b.dataset.edge === ss.trigEdge));
      if (document.activeElement !== $('trMode')) $('trMode').value = ss.trigMode;
      if (document.activeElement !== $('trSrc')) $('trSrc').value = ss.trigSrc;
      if (document.activeElement !== $('trLevel')) $('trLevel').value = ss.trigLevel;
      const tv = trigVolts(); $('trLevelV').textContent = tv == null ? '—' : `${BJ.sig(tv, 3)} V (${ss.trigLevel})`;
      $('scTb').textContent = fmtTb(parseTbNs(lb.timebase)); $('scV1').textContent = fmtVd(vdMv(lb.ch1_vdiv));
      $('scRun').textContent = ss.running ? 'Stop' : 'Run';
    }
    // generator
    const g = st.gen;
    if (g) {
      if (document.activeElement !== $('genWave')) $('genWave').value = g.wave;
      if (document.activeElement !== $('genFreq')) $('genFreq').value = g.freq_hz;
      if (document.activeElement !== $('genAmp')) $('genAmp').value = g.amp_v;
      $('genRo').textContent = `${g.running ? 'RUN' : 'stopped'} · ${g.wave_name} · ${BJ.sig(g.freq_hz, 6)} Hz · ${g.amp_v} V`;
    }
    $('capBtn').disabled = !live || mode !== 'SCOPE';
    if (mode !== 'SCOPE') $('scInfo').textContent = live ? `scope idle (device in ${mode})` : '—';
    if (mode !== 'SCOPE') { if (lastScope) { lastScope = null; scopeChart.render(); } renderMeas(); }
    gate();
    $('tO2').textContent = !live ? (lk.held_by ? 'held' : 'offline') : mode === 'DMM' ? `${BJ.sig(m.value, 5)} ${m.unit || ''}` : mode === 'SCOPE' && st.scope ? `${BJ.sig(st.scope.ch1_vpp_v, 3)} Vpp` : mode;
    $('tO2Sub').textContent = live ? `${mode} · ${m.function || ''}${st.scope ? ' · ' + st.scope.ch1_freq_hz + ' Hz' : ''}` : (lk.mode || '');
  });

  function onScope({ scope: sc }) {
    if (!sc || !live || String(st.mode).toUpperCase() !== 'SCOPE') return;
    if (!sc.ok) { lastScope = null; scopeChart.render(); renderMeas(); $('scInfo').textContent = `${sc.error}: ${sc.message}`; return; }
    lastScope = sc;
    const s = sc.settings || {};
    $('scInfo').textContent = `TB ${s.timebase} · CH1 ${s.ch1_vdiv}/div` + (s.ch2_enabled ? ` · CH2 ${s.ch2_vdiv}/div` : '') + (s.running === false ? ' · STOP' : '');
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
  function mblock(name, b, compact) {
    const color = name === 'ch1' ? 'var(--c-ch1)' : 'var(--c-ch2)';
    const vd = b && parseVdivV(b.vdiv);
    const hdr = `<b>${name.toUpperCase()}</b><span>${vd ? (vd < 1 ? `${Math.round(vd * 1000)} mV` : `${vd} V`) + '/div' : ''}${b && b.coupling ? ' · ' + BJ.esc(b.coupling) : ''}</span>`;
    if (!b || !b.enabled) return `<div class="mblk off" style="--c:${color}"><header>${hdr}<em>off</em></header>${compact ? '' : ROWS.map(([l]) => `<div class="mr"><span class="ml">${l}</span><span class="mv">—</span><span class="mu"></span><span class="ms"></span></div>`).join('')}</div>`;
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
      if (x.v == null && (k === 'rise' || k === 'fall') && c[k + '_unresolved']) why = ' title="edges are faster than the sample interval: not resolvable"';
      else if (x.v == null && ['freq', 'period', 'duty_pos', 'duty_neg'].includes(k)) why = ' title="needs at least two full cycles in the frame"';
      else if (x.src === 'fw' && x.alt != null) why = ` title="from the firmware ($SCOPE); computed from the waveform: ${eng(x.alt, u).join(' ')}"`;
      return `<div class="mr"${why}><span class="ml">${l}</span><span class="mv">${n}</span><span class="mu">${uu}</span><span class="ms ${x.src}">${x.src}</span></div>`;
    }).join('');
    return `<div class="mblk" style="--c:${color}"><header>${hdr}</header>${rows}<footer>calc: ${c.n || 0} samples${c.cycles ? ` · ${c.cycles} cycle${c.cycles > 1 ? 's' : ''}` : ''}${fw.vpp != null || fw.freq != null ? ' · fw: $SCOPE' : ''}</footer></div>`;
  }
  let lastMeas = null;
  function renderMeas() {
    const m = (lastScope && lastScope.ok && lastScope.measure) || null;
    const off = !live || (st.mode || '').toUpperCase() !== 'SCOPE';
    const mm = off ? null : m;
    $('measPanel').innerHTML = ['ch1', 'ch2'].map((n) => mblock(n, mm && mm[n], false)).join('') + (off ? '<p class="hint">Scope idle: readouts appear in scope mode.</p>' : '');
    $('measCompact').innerHTML = ['ch1', 'ch2'].map((n) => mblock(n, mm && mm[n], true)).join('');
    if (!$('measPop').hidden) $('measPop').innerHTML = $('measPanel').innerHTML;
    lastMeas = mm;
  }
  $('measCompact').addEventListener('click', (e) => { if (e.target.closest('[data-mexp]')) { const p = $('measPop'); p.hidden = !p.hidden; if (!p.hidden) p.innerHTML = $('measPanel').innerHTML; } });
  $('measPop').addEventListener('click', () => ($('measPop').hidden = true));
  BJ.scopeMeasure = () => lastMeas;

  // ---------------- control gate
  function gate() {
    const on = BJ.S.o2Control && live;
    document.body.classList.toggle('o2-ro', !on);
    document.querySelectorAll('#pO2 .col.side button, #pO2 .col.side select, #pO2 .col.side input, #modeRow .mode, .sc-quick .sc').forEach((el) => {
      if (el.id === 'mStatReset') return;
      el.disabled = !on;
    });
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
  document.querySelectorAll('#modeRow .mode').forEach((b) => (b.onclick = async () => { const r = await BJ.api('/api/o2/mode', { mode: b.dataset.mode }); msg(r, `mode → ${r.mode} (confirmed)`); }));
  $('capBtn').onclick = async () => { $('capBtn').disabled = true; const r = await BJ.api('/api/o2/capture', {}); $('capBtn').disabled = false; msg(r, r.ok ? `saved ${r.png.split('/').pop()} + .csv` : undefined); };
  const scope = async (body, ok) => { const r = await BJ.api('/api/o2/scope', body); msg(r, ok || `scope ${body.what} ✓`); return r; };
  document.addEventListener('click', (e) => {
    const b = e.target.closest('.sc'); if (!b || !b.closest('#pO2')) return;
    const what = b.dataset.sc;
    if (what === 'runstop') return scope({ what: (st.scope_state || {}).running ? 'stop' : 'run' });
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
  document.querySelectorAll('[data-func]').forEach((b) => (b.onclick = async () => { const r = await BJ.api('/api/o2/dmm', { what: 'func', value: b.dataset.func }); msg(r, `DMM → ${b.dataset.func}`); }));
  $('mHold').onclick = async () => msg(await BJ.api('/api/o2/dmm', { what: 'hold', value: 'toggle' }), 'hold toggled');
  $('mRel').onclick = async () => msg(await BJ.api('/api/o2/dmm', { what: 'rel', value: 'toggle' }), 'rel toggled');
  $('mStatReset').onclick = () => { stats = null; $('mStats').textContent = ''; };
  const gen = async (action, value) => { const b = { action }; if (value !== undefined) b.value = value; msg(await BJ.api('/api/o2/gen', b), `generator ${action} ✓`); };
  $('genRun').onclick = () => gen('run'); $('genStop').onclick = () => gen('stop');
  $('genWave').onchange = () => gen('wave', +$('genWave').value);
  $('genFreq').onchange = () => gen('freq', +$('genFreq').value);
  $('genAmp').onchange = () => gen('amp', +$('genAmp').value);
  $('genDuty').onchange = () => gen('duty', +$('genDuty').value);
  BJ.o2Charts = { dmmChart, scopeChart };
})();
