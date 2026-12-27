/* Composite view: one 1920×1080 canvas with a main instrument and up to three PiP tiles (drag, resize, snap to corners,
   opacity) plus a header strip. Snapshots and recordings capture exactly this canvas. Layout + presets live in the server
   (/api/view/layout, /api/view/preset/*) so every window and benchctl agree. */
'use strict';
(function () {
  const W = 1920, HH = 1080, HEAD = 52;
  const cv = $('compCanvas'), g = cv.getContext('2d');
  const NAMES = { scope: '2C23T scope', cam: 'Microscope', dps: 'DPS-150', dmm: '2C23T DMM' };
  const COL = { bg: '#0b0d10', panel: '#12151a', panel2: '#171b21', line: '#2c333d', tx: '#e2e6ec', mut: '#8b94a1', dim: '#5a6370', acc: '#e3a03a', v: '#e8b55a', i: '#5cc2d6', p: '#b49cf2', dmm: '#82d39a', ch1: '#f0d04a', ch2: '#5fb2f0', red: '#e5484d' };
  let layout = { main: 'scope', pips: [], label: '' }, presets = {}, defPreset = null;
  let running = false, target = 30, reduced = false, lastT = 0, fpsS = [], costS = [], sel = null, rec = null, needCharts = true;
  let frameRequest, starting = null;

  // ---------------- offscreen mirror charts (crisp at composite size, same data/markers/cursors as the live charts)
  const srcBox = $('compSrc');
  const mirrors = {};
  function mirror(key) {
    if (mirrors[key]) return mirrors[key];
    const live = BJ.charts[key]; if (!live) return null;
    const el = document.createElement('div'); el.className = 'chartbox compsrc'; srcBox.appendChild(el);
    mirrors[key] = new BJ.ChartBox(el, { ...live.o, id: 'comp-' + key, markId: key, mirror: true });
    return mirrors[key];
  }
  function sizeMirror(key, w, h) {
    const m = mirror(key); if (!m) return null;
    const dpr = devicePixelRatio || 1; const cw = Math.round(w / dpr), ch = Math.round(h / dpr);
    if (m.el.style.width !== cw + 'px' || m.el.style.height !== ch + 'px') { m.el.style.width = cw + 'px'; m.el.style.height = ch + 'px'; m.fit(); }
    return m;
  }
  setInterval(() => { if (running) Object.values(mirrors).forEach((m) => m.render()); }, 250);

  // ---------------- geometry
  const MEAS_W = 0.21;   // the scope main view keeps its measurement column free of tiles
  function pipRect(p) {
    const w = p.w * W, h = w * 9 / 16, m = 0.016 * W;
    if (p.x != null && p.y != null) {
      return [Math.max(0, Math.min(W - w, p.x * W)), Math.max(HEAD, Math.min(HH - h, HEAD + p.y * (HH - HEAD))), w, h];
    }
    const right = layout.main === 'scope' ? W * (1 - MEAS_W) : W;
    const x = p.corner && p.corner[1] === 'l' ? m : right - w - m;
    const y = p.corner && p.corner[0] === 't' ? HEAD + m : HH - h - m;
    return [x, y, w, h];
  }

  // ---------------- drawing
  function rr(x, y, w, h, r) { g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }
  const mono = (px, wgt = 500) => `${wgt} ${px}px "Geist Mono", ui-monospace, monospace`;
  const sans = (px, wgt = 600) => `${wgt} ${px}px Geist, -apple-system, sans-serif`;
  function fmtEng(x, unit) {
    if (x == null || !isFinite(x)) return ['—', ''];
    const P = [[1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n']];
    if (x === 0) return ['0', unit];
    const [f, p] = P.find(([f]) => Math.abs(x) >= f * 0.9995) || P[P.length - 1]; const m = x / f;
    return [m.toFixed(Math.abs(m) >= 100 ? 1 : Math.abs(m) >= 10 ? 2 : 3), p + unit];
  }
  function sparkline(rows, col, x, y, w, h, color) {
    const pts = rows.filter((r) => r[col] != null); if (pts.length < 2) return;
    const vs = pts.map((r) => r[col]); const mn = Math.min(...vs), mx = Math.max(...vs); const t0 = pts[0][0], t1 = pts[pts.length - 1][0] || t0 + 1;
    g.strokeStyle = color; g.lineWidth = 2; g.beginPath();
    let pen = false;
    rows.forEach(r => { if (r[col] == null) { pen = false; return; } const px = x + ((r[0] - t0) / (t1 - t0 || 1)) * w, py = y + h - ((r[col] - mn) / ((mx - mn) || 1)) * h; pen ? g.lineTo(px, py) : g.moveTo(px, py); pen = true; });
    g.stroke();
  }
  function drawChart(key, x, y, w, h) {
    g.fillStyle = COL.panel; g.fillRect(x, y, w, h);
    const m = sizeMirror(key, w, h); if (!m || !m.u) return;
    if (needCharts) { m.render(); }
    const c = m.u.ctx.canvas; if (c.width && c.height) g.drawImage(c, x, y, w, h);
  }
  function measCol(x, y, w, h, meas, compact) {
    const blocks = ['ch1', 'ch2'];
    const rows = compact ? [['Vpp', 'vpp', 'V'], ['Freq', 'freq', 'Hz']] : [['Vpp', 'vpp', 'V'], ['Vrms', 'vrms', 'V'], ['Vavg', 'vavg', 'V'], ['Vmax', 'vmax', 'V'], ['Vmin', 'vmin', 'V'], ['Freq', 'freq', 'Hz'], ['Period', 'period', 's'], ['Duty +', 'duty_pos', '%'], ['Rise', 'rise', 's']];
    const fs = compact ? Math.max(13, h / 7) : Math.min(22, h / 22); const lh = fs * 1.45;
    let cy = y + (compact ? 4 : 10);
    for (const n of blocks) {
      const b = meas && meas[n]; const color = n === 'ch1' ? COL.ch1 : COL.ch2;
      g.fillStyle = color; g.fillRect(x, cy, 3, (compact ? 1 : rows.length + 1.2) * lh);
      g.font = sans(fs, 700); g.fillText(n.toUpperCase(), x + 10, cy + fs);
      g.fillStyle = COL.mut; g.font = mono(fs * 0.8);
      g.fillText(b && b.enabled ? `${b.vdiv || ''}/div ${b.coupling || ''}` : 'off', x + 10 + fs * 2.6, cy + fs);
      if (compact) {
        let cx = x + w * 0.42;
        for (const [l, k, u] of rows) { const v = b && b.enabled ? (b.fw?.[k] ?? b.calc?.[k]) : null; const [n2, uu] = fmtEng(v, u); g.fillStyle = COL.mut; g.font = sans(fs * 0.8, 500); g.fillText(l, cx, cy + fs); g.fillStyle = COL.tx; g.font = mono(fs); g.textAlign = 'right'; g.fillText(n2, cx + fs * 5.8, cy + fs); g.textAlign = 'left'; g.fillStyle = COL.mut; g.font = mono(fs * 0.75); g.fillText(uu, cx + fs * 6.0, cy + fs); cx += w * 0.29; }
        cy += lh; continue;
      }
      cy += lh * 1.75;
      for (const [l, k, u] of rows) {
        const v = b && b.enabled ? (k === 'vpp' && b.fw.vpp != null ? b.fw.vpp : k === 'freq' && b.fw.freq != null ? b.fw.freq : b.calc && b.calc[k]) : null;
        const [n2, uu] = u === '%' ? [v == null ? '—' : v.toFixed(1), v == null ? '' : '%'] : fmtEng(v, u);
        g.fillStyle = COL.mut; g.font = sans(fs * 0.85, 500); g.fillText(l, x + 12, cy);
        g.fillStyle = COL.tx; g.font = mono(fs, 500); g.textAlign = 'right'; g.fillText(n2, x + w - fs * 2.4, cy); g.textAlign = 'left';
        g.fillStyle = COL.mut; g.font = mono(fs * 0.75); g.fillText(uu, x + w - fs * 2.2, cy);
        cy += lh;
      }
      cy += lh * 0.5;
    }
  }
  function dpsCard(x, y, w, h, big) {
    const d = BJ.S.dps || {}; const st = d.status || {}; const live = d.connected;
    g.fillStyle = COL.panel; g.fillRect(x, y, w, h);
    const fs = (big ? h / 5.2 : h / 4.2); const pad = w * 0.04;
    g.fillStyle = COL.mut; g.font = sans(Math.max(12, fs * 0.32), 650); g.fillText('DPS-150' + (live ? (st.emulator ? ' · emulator' : '') : ' · offline'), x + pad, y + fs * 0.45);
    const on = st.output === 'RUN';
    const pill = live ? (on ? 'OUTPUT ON' : 'output off') : '—';
    g.font = mono(Math.max(11, fs * 0.28), 700); const pw = g.measureText(pill).width + 16;
    g.fillStyle = on ? '#4b1d1f' : COL.panel2; rr(x + w - pad - pw, y + fs * 0.15, pw, fs * 0.42, 4); g.fill();
    g.fillStyle = on ? '#ff8d8f' : COL.mut; g.fillText(pill, x + w - pad - pw + 8, y + fs * 0.45);
    const prot = live && st.protection && st.protection !== 'OK';
    g.fillStyle = prot ? '#ff8d8f' : COL.mut; g.font = mono(Math.max(11, fs * 0.28), 600); g.fillText(live ? `${st.mode || ''} · ${prot ? '⚠ ' + st.protection : 'prot OK'} · set ${BJ.fmt(st.vset, 2)} V / ${BJ.fmt(st.iset, 3)} A` : '', x + pad, y + fs * 0.92);
    const cols = [['V', st.vout, 3, COL.v], ['A', st.iout, 4, COL.i], ['W', st.pout, 3, COL.p]];
    const cw = (w - 2 * pad) / 3;
    const vfs = Math.min(fs * 0.9, cw / 4.4);   // 6 digits + unit fit the column
    cols.forEach(([u, v, dgt, c], k) => {
      const t = live ? BJ.fmt(v, dgt) : '—'; g.fillStyle = c; g.font = mono(vfs, 500); g.fillText(t, x + pad + k * cw, y + fs * 2.0);
      const tw = g.measureText(t).width; g.fillStyle = COL.mut; g.font = mono(vfs * 0.4); g.fillText(u, x + pad + k * cw + tw + 4, y + fs * 2.0);
    });
    const rows = (BJ.hist.dps || []).filter((r) => r[0] > Date.now() / 1000 - 120);
    const sy = y + fs * 2.4, sh = h - fs * 2.4 - pad;
    if (sh > 20) { sparkline(rows, 1, x + pad, sy, w - 2 * pad, sh, COL.v); sparkline(rows, 2, x + pad, sy, w - 2 * pad, sh, COL.i); }
  }
  function dmmCard(x, y, w, h, big) {
    const o = BJ.S.o2 || {}; const st = o.status || {}; const m = st.dmm || {}; const live = o.connected;
    const fresh = live && String(st.mode).toUpperCase() === 'DMM' && (m.age_ms || 0) < 3000;
    g.fillStyle = COL.panel; g.fillRect(x, y, w, h);
    const fs = big ? h / 3.2 : h / 3.4; const pad = w * 0.04;
    g.fillStyle = COL.mut; g.font = sans(Math.max(12, fs * 0.22), 650); g.fillText(`2C23T DMM · ${m.function || '—'}${fresh ? '' : ' · stale'}`, x + pad, y + fs * 0.32);
    g.save(); g.fillStyle = COL.dmm; g.globalAlpha *= fresh ? 1 : 0.4; g.font = mono(fs, 500);
    const val = !live ? '—' : m.overload ? 'OL' : m.value != null ? BJ.sig(m.value, 5) : '—'; g.fillText(val, x + pad, y + fs * 1.25);
    const vw = g.measureText(val).width; g.fillStyle = COL.mut; g.font = mono(fs * 0.36); g.fillText(m.unit || '', x + pad + vw + 10, y + fs * 1.25); g.restore();
    const ds = st.dmm_state || {}; g.font = mono(Math.max(11, fs * 0.18), 700); g.fillStyle = COL.acc; g.fillText([ds.hold ? 'HOLD' : '', ds.rel ? 'REL' : ''].join(' '), x + w - pad - fs * 1.2, y + fs * 0.32);
    const rows = BJ.dmmSpark((BJ.hist.dmm || []).filter(r => r[0] > Date.now() / 1000 - 120));
    const sy = y + fs * 1.45, sh = h - fs * 1.45 - pad; if (sh > 16) sparkline(rows, 1, x + pad, sy, w - 2 * pad, sh, COL.dmm);
  }
  function drawSource(src, x, y, w, h, isMain) {
    g.save(); g.beginPath(); g.rect(x, y, w, h); g.clip();
    if (src === 'cam') BJ.cam.drawInto(g, x, y, w, h);
    else if (src === 'dps') { if (isMain) { const top = h * 0.24; dpsCard(x, y, w, top, true); drawChart('dps', x, y + top, w, h - top); } else dpsCard(x, y, w, h, false); }
    else if (src === 'dmm') { if (isMain) { const top = h * 0.26; dmmCard(x, y, w, top, true); drawChart('dmm', x, y + top, w, h - top); } else dmmCard(x, y, w, h, false); }
    else if (src === 'scope') {
      const meas = BJ.scopeMeasure ? BJ.scopeMeasure() : null;
      if (isMain) { const mw = w * MEAS_W; drawChart('scope', x, y, w - mw, h); g.fillStyle = COL.panel; g.fillRect(x + w - mw, y, mw, h); measCol(x + w - mw + 8, y, mw - 16, h, meas, false); }
      else { const mh = h * 0.24; drawChart('scope', x, y, w, h - mh); g.fillStyle = COL.panel; g.fillRect(x, y + h - mh, w, mh); measCol(x + 6, y + h - mh, w - 12, mh, meas, true); }
      if (BJ.scopeInReview?.()) {
        g.fillStyle = '#302515'; g.fillRect(x + 6, y + 6, 148, 25);
        g.fillStyle = '#ffcf82'; g.font = sans(13, 650); g.fillText('Offline · last frame', x + 14, y + 24);
      }
    }
    g.restore();
  }
  function header() {
    g.fillStyle = '#0e1115'; g.fillRect(0, 0, W, HEAD);
    g.fillStyle = COL.line; g.fillRect(0, HEAD - 1, W, 1);
    const s = BJ.S.session; let x = 22;
    if (rec) { g.fillStyle = COL.red; g.beginPath(); g.arc(x + 7, HEAD / 2, 7, 0, 7); g.fill(); g.font = mono(18, 700); g.fillText('REC ' + BJ.hms((performance.now() - rec.t0) / 1000).slice(2), x + 22, HEAD / 2 + 6); x += 150; }
    const logo = $('wordmark');
    if (logo?.complete && logo.naturalWidth) g.drawImage(logo, x, (HEAD - 18) / 2, 18 * 1941.64 / 222, 18);
    else { g.fillStyle = COL.tx; g.font = sans(20, 650); g.fillText('Bench Journal', x, HEAD / 2 + 7); }
    x += 180;
    g.fillStyle = COL.mut; g.font = sans(18, 500); g.fillText(s ? `${s.name}  ·  ${BJ.hms(Date.now() / 1000 - s.started_ts)}` : 'no session', x, HEAD / 2 + 7);
    if (layout.label) { g.font = sans(19, 650); g.fillStyle = COL.acc; g.textAlign = 'center'; g.fillText(layout.label, W / 2 + 120, HEAD / 2 + 7); g.textAlign = 'left'; }
    g.fillStyle = COL.mut; g.font = mono(18); g.textAlign = 'right'; g.fillText(new Date().toLocaleString([], { hour12: false }), W - 22, HEAD / 2 + 6); g.textAlign = 'left';
  }
  function render() {
    g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = 1;
    g.fillStyle = COL.bg; g.fillRect(0, 0, W, HH);
    drawSource(layout.main, 0, HEAD, W, HH - HEAD, true);
    for (const p of layout.pips) {
      const [x, y, w, h] = pipRect(p);
      if ((p.opacity ?? 1) === 1) { g.save(); g.shadowColor = 'rgba(0,0,0,0.6)'; g.shadowBlur = 24; g.fillStyle = COL.bg; rr(x, y, w, h, 10); g.fill(); g.restore(); }
      g.save(); rr(x, y, w, h, 10); g.clip(); g.globalAlpha = p.opacity ?? 1; drawSource(p.src, x, y, w, h, false); g.restore();
      g.save(); g.strokeStyle = sel === p.src ? COL.acc : COL.line; g.lineWidth = sel === p.src ? 3 : 1.5; rr(x, y, w, h, 10); g.stroke(); g.restore();
      if (p.src === 'cam' || p.src === 'scope') { g.fillStyle = 'rgba(11,13,16,0.78)'; g.font = sans(14, 650); const lw = g.measureText(NAMES[p.src]).width + 16; rr(x + 8, y + 8, lw, 22, 5); g.fill(); g.fillStyle = COL.mut; g.fillText(NAMES[p.src], x + 16, y + 24); }
    }
    header();
    needCharts = false;
  }

  // ---------------- loop + fps
  function loop(t) {
    if (!running) return;
    const period = 1000 / target, dt = t - lastT;
    if (dt >= period - 2) {
      // Keep the phase of the frame clock instead of restarting it at every frame: after a late callback the next
      // frame may follow sooner. With irregular browser callbacks the rate then stays near the target (on average
      // never above it) instead of losing a frame after every late one. Far behind (a hidden tab, a stall): start over.
      lastT = dt > 4 * period ? t : lastT + period * Math.max(1, Math.floor((dt + 2) / period));
      const c0 = performance.now(); render(); const cost = performance.now() - c0;
      fpsS.push(t); while (fpsS.length && fpsS[0] < t - 1000) fpsS.shift();
      costS.push(cost); if (costS.length > 60) costS.shift();
      const avg = costS.reduce((a, b) => a + b, 0) / costS.length;
      if (!reduced && costS.length >= 30 && avg > 26) { reduced = true; target = 15; }
      else if (reduced && costS.length >= 60 && avg < 12) { reduced = false; target = 30; }
    }
    frameRequest = requestAnimationFrame(loop);
  }
  function start() { if (running) return; running = true; needCharts = true; lastT = 0; frameRequest = requestAnimationFrame(loop); }
  function stop() { if (rec || starting) return; running = false; cancelAnimationFrame(frameRequest); }
  setInterval(() => {
    const fps = fpsS.length; $('compFps').textContent = running ? `${fps} fps${reduced ? ' (reduced)' : ''}` : 'paused';
    $('compFps').className = 'badge ' + (running ? (reduced ? 'real' : 'ok') : '');
    if (running) BJ.send({ type: 'comp_stats', fps, target, reduced, w: W, h: HH, recording: !!rec, mode: document.body.classList.contains('mode-comp') ? 'visible' : 'offscreen' });
  }, 1000);
  BJ.on('layout', ({ focus }) => { if (document.body.classList.contains('mode-comp')) { start(); fitStage(); } else stop(); });

  // ---------------- stage sizing + tile frames (drag / resize / snap)
  const stage = $('compStage'), frame = $('compFrame');
  let dragging = false;
  function fitStage() {
    const r = stage.getBoundingClientRect(); if (!r.width) return;
    const s = Math.min(r.width / W, r.height / HH); const w = W * s, h = HH * s;
    Object.assign(frame.style, { width: w + 'px', height: h + 'px', left: (r.width - w) / 2 + 'px', top: (r.height - h) / 2 + 'px' });
    renderFrames();
  }
  new ResizeObserver(fitStage).observe(stage);
  function renderFrames() {
    frame.querySelectorAll('.pipframe').forEach((e) => e.remove());
    const s = frame.clientWidth / W;
    for (const p of layout.pips) {
      const [x, y, w, h] = pipRect(p);
      const d = document.createElement('div'); d.className = 'pipframe' + (sel === p.src ? ' sel' : ''); d.dataset.src = p.src;
      Object.assign(d.style, { left: x * s + 'px', top: y * s + 'px', width: w * s + 'px', height: h * s + 'px' });
      d.innerHTML = '<span class="rz" title="resize"></span>';
      frame.appendChild(d);
    }
    renderTileCtl();
  }
  // WebKit can start a native canvas selection even with pointer capture.
  // Keep selection suppression local so labels and journal text remain editable.
  stage.addEventListener('selectstart', e => e.preventDefault());
  stage.addEventListener('dragstart', e => e.preventDefault());
  frame.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || !e.isPrimary || dragging) return;
    e.preventDefault();
    const f = e.target.closest('.pipframe');
    dragging = !!f;
    // preventDefault also suppresses blur. Commit edits with the drag, in one layout update.
    $('compLabel').blur();
    const selection = window.getSelection();
    if (selection?.containsNode(frame, true)) selection.removeAllRanges();
    if (!f) { sel = null; renderFrames(); return; }
    clearTimeout(pt);
    const dragLayout = layout;
    const p = layout.pips.find((q) => q.src === f.dataset.src); sel = p.src; f.classList.add('sel');
    const [x0, y0, w0] = pipRect(p);
    const start = frame.getBoundingClientRect();
    const sx = (e.clientX - start.left) * W / start.width, sy = (e.clientY - start.top) * W / start.width;
    const resize = e.target.classList.contains('rz');
    // fitStage rebuilds the tiles. Capture on their stable parent and use its current bounds.
    frame.setPointerCapture(e.pointerId);
    const mv = (ev) => {
      if (ev.pointerId !== e.pointerId || layout !== dragLayout) return;
      const r = frame.getBoundingClientRect(), s = r.width / W;
      if (!s) return;
      const dx = (ev.clientX - r.left) / s - sx, dy = (ev.clientY - r.top) / s - sy;
      if (resize) p.w = Math.max(0.1, Math.min(0.6, (w0 + dx) / W));
      else { delete p.corner; p.x = (x0 + dx) / W; p.y = (y0 + dy - HEAD) / (HH - HEAD); }
      const [nx, ny, nw, nh] = pipRect(p);
      if (p.x != null) { p.x = nx / W; p.y = (ny - HEAD) / (HH - HEAD); }
      const tile = frame.querySelector(`.pipframe[data-src="${p.src}"]`);
      Object.assign(tile.style, { left: nx * s + 'px', top: ny * s + 'px', width: nw * s + 'px', height: nh * s + 'px' });
    };
    const up = (ev) => {
      if (ev.pointerId !== e.pointerId) return;
      dragging = false;
      frame.removeEventListener('lostpointercapture', up);
      frame.removeEventListener('pointermove', mv); frame.removeEventListener('pointerup', up); frame.removeEventListener('pointercancel', up);
      if (layout !== dragLayout) return;  // a newer server layout superseded this gesture
      if (!resize && p.x != null) {  // snap to the nearest corner when close to it
        const [x, y, w, h] = pipRect(p); const m = 0.05 * W;
        const l = x < m, r = x + w > W - m, t = y < HEAD + m, b = y + h > HH - m;
        if ((l || r) && (t || b)) { p.corner = (t ? 't' : 'b') + (l ? 'l' : 'r'); delete p.x; delete p.y; }
      }
      renderFrames(); pushLayout();
    };
    frame.addEventListener('lostpointercapture', up);
    frame.addEventListener('pointermove', mv); frame.addEventListener('pointerup', up); frame.addEventListener('pointercancel', up);
  });
  function renderTileCtl() {
    const p = layout.pips.find((q) => q.src === sel); const el = $('compTileCtl');
    if (!p) { el.innerHTML = ''; return; }
    el.innerHTML = `<b>${NAMES[p.src]}</b> <span class="seg">${['tl', 'tr', 'bl', 'br'].map((c) => `<button data-corner="${c}" class="${p.corner === c ? 'on' : ''}">${{ tl: '↖', tr: '↗', bl: '↙', br: '↘' }[c]}</button>`).join('')}</span>
      <label class="num">opacity <input type="range" id="compOp" min="0.2" max="1" step="0.05" value="${p.opacity ?? 1}"></label><button class="btn sm" id="compRm">Remove</button>`;
  }
  $('compTileCtl').addEventListener('click', (e) => {
    const p = layout.pips.find((q) => q.src === sel); if (!p) return;
    const c = e.target.closest('[data-corner]'); if (c) { p.corner = c.dataset.corner; delete p.x; delete p.y; pushLayout(); }
    if (e.target.id === 'compRm') { layout.pips = layout.pips.filter((q) => q !== p); sel = null; pushLayout(); }
  });
  $('compTileCtl').addEventListener('input', (e) => { if (e.target.id === 'compOp') { const p = layout.pips.find((q) => q.src === sel); p.opacity = parseFloat(e.target.value); pushLayoutSoon(); } });
  let pt; function pushLayoutSoon() { clearTimeout(pt); pt = setTimeout(pushLayout, 300); }
  async function pushLayout() {
    const r = await BJ.api('/api/view/layout', { main: layout.main, pips: layout.pips, label: layout.label });
    if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true);
  }

  // ---------------- toolbar
  function renderToolbar() {
    $('compMain').value = layout.main;
    const used = new Set([layout.main, ...layout.pips.map((p) => p.src)]);
    $('compAdd').innerHTML = '<option value="">+ PiP…</option>' + Object.keys(NAMES).filter((k) => !used.has(k)).map((k) => `<option value="${k}">${NAMES[k]}</option>`).join('');
    const previous = $('compPreset').value;
    $('compPreset').innerHTML = Object.keys(presets).map((n) => `<option ${n === defPreset ? 'data-def' : ''}>${BJ.esc(n)}</option>`).join('');
    if (Object.hasOwn(presets, previous)) $('compPreset').value = previous;
    $('compPresetDef').title = `default for recording: ${defPreset || 'none'}`;
    if (document.activeElement !== $('compLabel')) $('compLabel').value = layout.label || '';
  }
  $('compMain').onchange = () => { const m = $('compMain').value; layout.pips = layout.pips.filter((p) => p.src !== m); layout.main = m; pushLayout(); };
  $('compAdd').onchange = () => { const s = $('compAdd').value; if (!s) return; const used = layout.pips.map((p) => p.corner); const c = ['br', 'tr', 'bl', 'tl'].find((x) => !used.includes(x)) || 'br'; layout.pips.push({ src: s, corner: c, w: 0.28, opacity: 1 }); sel = s; pushLayout(); };
  $('compLabel').onchange = () => { layout.label = $('compLabel').value; if (!dragging) pushLayout(); };
  $('compPresetUse').onclick = async () => { const r = await BJ.api('/api/view/preset/use', { name: $('compPreset').value }); if (!r.ok) BJ.toast(r.message, true); };
  $('compPresetSave').onclick = async () => { const n = await BJ.ask('Save this layout as preset', ''); if (n) { const r = await BJ.api('/api/view/preset/save', { name: n }); BJ.toast(r.ok ? `Preset "${n}" saved` : r.message, !r.ok); } };
  $('compPresetDef').onclick = async () => { const n = $('compPreset').value; const r = await BJ.api('/api/view/preset/default', { name: n }); BJ.toast(r.ok ? `"${n}" is the recording default` : r.message, !r.ok); };
  BJ.on('view_layout', (d) => { layout = d.layout; needCharts = true; renderToolbar(); renderFrames(); });
  BJ.on('view_presets', (d) => { presets = d.presets; defPreset = d.default; renderToolbar(); });
  BJ.on('open', async () => {
    const d = await BJ.api('/api/view/layout', undefined, 'GET');
    if (!d.ok) return BJ.toast(d.message, true);
    layout = d.current; presets = d.presets; defPreset = d.default; needCharts = true; renderToolbar(); renderFrames();
  });

  // ---------------- snapshot + record
  const toBlob = (c) => new Promise((res) => c.toBlob(res, 'image/png'));
  async function snapshot(reqId, label) {
    let r;
    try {
      needCharts = true; render();
      const fd = new FormData();
      fd.append('meta', JSON.stringify({ layout, w: W, h: HH, req: reqId, label }));
      const withCam = [layout.main, ...layout.pips.map((p) => p.src)].includes('cam') && BJ.cam.live();
      const [image, camera] = await Promise.all([toBlob(cv), withCam ? BJ.cam.cleanPNG() : null]);
      if (!image || (withCam && !camera)) throw new Error('Could not encode snapshot');
      fd.append('composite', image, 'composite.png');
      if (camera) fd.append('cam', camera, 'microscope.png');
      r = await fetch('/api/upload/composite', { method: 'POST', headers: { 'X-Bench-UI': '1' }, body: fd }).then((x) => x.json());
    } catch (e) { r = { ok: false, error: 'snapshot', message: e.message }; }
    if (r.ok) BJ.toast(`Composite saved: ${r.file.split('/').pop()}`); else BJ.toast(`${r.error}: ${r.message}`, true);
    return r;
  }
  function pickMime() { const c = ['video/mp4;codecs=avc1.640028', 'video/mp4;codecs=avc1', 'video/mp4', 'video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']; return c.find((m) => window.MediaRecorder && MediaRecorder.isTypeSupported(m)) || ''; }
  const recFailure = (e) => ({ ok: false, error: 'recording_failed', message: e.message || String(e) });
  async function openRecording(clean) {
    const stream = cv.captureStream(30);
    let cleanId, r;
    try {
      const mime = pickMime();
      const mr = new MediaRecorder(stream, mime ? { mimeType: mime, videoBitsPerSecond: 10e6 } : undefined);
      if (clean) {
        const camera = await BJ.cam.recStart();
        if (!camera.ok) return camera;
        cleanId = camera.rec;
      }
      r = await BJ.api('/api/rec/start', { mime: mr.mimeType || mime, kind: 'composite', layout, device: 'composite' });
      if (!r.ok) return r;
      const info = { mr, rec: r.rec, seq: 0, chain: Promise.resolve(), t0: performance.now() };
      info.closed = new Promise((resolve) => { info.resolve = resolve; });
      BJ.queueRecordingChunks(mr, info, recFailure);
      mr.onerror = (e) => { info.failure = recFailure(e.error || 'Media recorder failed'); };
      mr.onstop = async () => {
        const seconds = (performance.now() - info.t0) / 1000;
        $('compRec').disabled = true;
        stream.getTracks().forEach((t) => t.stop());
        const camera = cleanId ? BJ.cam.recStop(cleanId) : null;
        await info.chain;
        const saved = await BJ.api('/api/rec/stop', { rec: info.rec, seconds });
        const raw = await camera;
        const result = info.failure || (raw && !raw.ok ? raw : saved);
        rec = null;
        $('compRec').disabled = false; $('compRec').textContent = 'Record'; $('compRec').classList.remove('rec');
        if (!document.body.classList.contains('mode-comp')) stop();
        BJ.toast(result.ok ? `Composite recording saved: ${saved.file.split('/').pop()} (${seconds.toFixed(0)} s)` : `${result.error}: ${result.message}`, !result.ok);
        info.resolve(result);
      };
      start();
      mr.start(2000);
      rec = info;
      $('compRec').textContent = 'Stop'; $('compRec').classList.add('rec');
      return { ok: true, file: r.file, mime: mr.mimeType || mime };
    } finally {
      if (!rec) {
        stream.getTracks().forEach((t) => t.stop());
        if (cleanId) await BJ.cam.recStop(cleanId);
        if (r?.ok) await BJ.api('/api/rec/stop', { rec: r.rec });
      }
    }
  }
  async function recStart(clean) {
    if (rec || starting) return { ok: false, error: 'busy', message: 'already recording' };
    $('compRec').disabled = true;
    starting = openRecording(clean).catch(recFailure);
    try { return await starting; }
    finally {
      $('compRec').disabled = false; starting = null;
      if (!document.body.classList.contains('mode-comp')) stop();
    }
  }
  async function recStop() {
    if (starting) {
      const result = await starting;
      if (!result.ok) return result;
    }
    if (!rec) return { ok: false, error: 'not_recording', message: 'no composite recording' };
    if (rec.mr.state !== 'inactive') rec.mr.stop();
    return rec.closed;
  }
  $('compSnap').onclick = () => snapshot();
  $('compRec').onclick = async () => {
    const result = await (rec ? recStop() : recStart($('compClean').checked));
    if (!result.ok) BJ.toast(`${result.error}: ${result.message}`, true);
  };
  BJ.on('comp_request', async (d) => {
    if (d.action === 'snapshot') { const r = await snapshot(d.id, d.label); if (!r.ok) BJ.api('/api/view/composite/ack', { req: d.id, ...r }); return; }
    const r = d.action === 'record_start' ? await recStart(d.clean_video) : await recStop();
    BJ.api('/api/view/composite/ack', { req: d.id, ...r });
  });
  // right-click over the microscope inside the composite: the same overlay menu (delete / edit / lock / …)
  frame.addEventListener('contextmenu', (e) => {
    e.preventDefault();
    if (!BJ.cam.live() || (e.target.closest('.pipframe')?.dataset.src || layout.main) !== 'cam') return;
    const li = BJ.cam.lastInto && BJ.cam.lastInto(); if (!li) return;
    const r = frame.getBoundingClientRect(); const k = W / r.width;
    const x = (e.clientX - r.left) * k, y = (e.clientY - r.top) * k;
    if (x < li.rx || x > li.rx + li.rw || y < li.ry || y > li.ry + li.rh) return;
    const toS = (p) => { const q = li.m.transformPoint(new DOMPoint(p[0] * li.w, p[1] * li.h)); return [q.x, q.y]; };
    const dpr = devicePixelRatio || 1;
    BJ.camMenu.open(e.clientX, e.clientY, BJ.camMenu.hits(x, y, toS, (9 * k) / dpr));
  });
  BJ.comp = { render, snapshot, recStart, recStop, recording: () => !!(rec || starting), layout: () => layout, fps: () => fpsS.length, target: () => target, start, running: () => running };
})();
