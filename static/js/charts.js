/* ChartBox: uPlot + toolbar (window, Y range, hold, markers, levels, export) + cursor strip (X1/X2/Y1/Y2 with handles,
   snap, editable readout, keyboard) + view strip (X zoom/position/mini-map, per-scale view range, Auto/Reset).
   Cursors and the view live in signal units (time / volts), never in screen pixels. The view is display-only:
   it never changes the instrument (the 2C23T's own timebase and V/div are in the side panel). */
'use strict';
BJ.marks = { markers: [], annotations: [], levels: [] };
BJ.charts = {};
BJ.on('chart_marks', (d) => { BJ.marks = { markers: d.markers || [], annotations: d.annotations || [], levels: d.levels || [] }; Object.values(BJ.charts).forEach((c) => c.redraw()); });
BJ.on('chart_view', (d) => { const c = BJ.charts[d.view.chart]; if (c) c.applyView(d.view); });
BJ.on('chart_cursor', (d) => { const c = BJ.charts[d.chart]; if (c && d.origin !== c.uid) c.applyCursor(d.cursor); });

const AXIS = { stroke: '#7d8796', grid: { stroke: '#1f252c', width: 1 }, ticks: { stroke: '#262c34', width: 1 }, font: '11px Geist Mono, monospace' };
const WINDOWS = { '10s': 10, '1m': 60, '5m': 300, '15m': 900, session: null };
const MARK_COLOR = '#ff6b8b', ANN_COLOR = 'rgba(227,160,58,0.13)', LEVEL_COLOR = '#b49cf2';
const CUR_COLOR = { x1: '#5eead4', x2: '#c4b5fd', y1: '#fde68a', y2: '#fdba74' };
const VDIV_STEPS = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50];

function tfmtScope(s) { const a = Math.abs(s); return a === 0 ? '0' : a < 1e-6 ? (s * 1e9).toFixed(0) + 'ns' : a < 1e-3 ? (s * 1e6).toFixed(a < 1e-5 ? 1 : 0) + 'µs' : a < 1 ? (s * 1e3).toFixed(a < 1e-2 ? 2 : 1) + 'ms' : s.toFixed(2) + 's'; }
BJ.tfmtScope = tfmtScope;
function niceStep(span, n = 10) { const raw = span / n; const p = Math.pow(10, Math.floor(Math.log10(raw))); const m = raw / p; return (m < 1.5 ? 1 : m < 3.5 ? 2 : m < 7.5 ? 5 : 10) * p; }
function clock(t) { return BJ.localTime(t, 1); }
const ZOOM_MAX = 50;
function zoomControls(axis, listId) {
  const label = axis.toUpperCase();
  return `<span class="axis-zoom" role="group" aria-label="${label} zoom">
    <b>${label}</b><button class="sbtn" data-c="${axis}out" aria-label="Zoom out ${label}" title="Zoom out ${label}">−</button>
    <input type="range" data-zoom="${axis}" min="1" max="${ZOOM_MAX}" step="1" value="1" list="${listId}" aria-label="${label} zoom" title="Zoom ${label} · marks every 5×">
    <button class="sbtn" data-c="${axis}in" aria-label="Zoom in ${label}" title="Zoom in ${label}">+</button>
    <output data-factor="${axis}">1×</output></span>`;
}
let uidN = 0;
let spacePanChart = null;
function releaseSpacePan() {
  const chart = spacePanChart;
  if (!chart) return;
  spacePanChart = null;
  chart.endPan?.();
  chart.u.over.style.cursor = '';
}
window.addEventListener('keyup', e => { if (e.key === ' ' || e.code === 'Space') releaseSpacePan(); });
window.addEventListener('blur', releaseSpacePan);
document.addEventListener('visibilitychange', () => { if (document.hidden) releaseSpacePan(); });

class ChartBox {
  constructor(el, opts) {
    this.el = el; this.id = opts.id; this.markId = opts.markId || opts.id; this.o = opts; this.uid = `${opts.id}-${Date.now()}-${uidN++}`;
    this.time = opts.time !== false;
    this.windowKey = localStorage.getItem(`bj.win.${this.id}`) || (this.time ? '1m' : null);
    this.hold = false; this.xRange = null; this.yManual = {}; this.yView = {}; this.mode = null; this.hover = false; this.sessionRows = null;
    this.yZoom = 1; this.yPan = {}; this.panRanges = {};
    this.cur = { mode: 'off', x1: null, x2: null, y1: null, y2: null, ych: opts.yChoices ? opts.yChoices[0].key : null, snap: 'off', active: 'x1' };
    el.innerHTML = '';
    const tb = this.tb = document.createElement('div'); tb.className = 'ctool';
    tb.innerHTML = (this.time ? `<select data-c="win" title="Time window">${Object.keys(WINDOWS).map((k) => `<option value="${k}">${k}</option>`).join('')}</select>` : '')
      + `<button data-c="y" title="Y range: auto / manual">Y auto</button><span class="ylim" hidden></span>`
      + `<span class="grow"></span><span class="zbadge" hidden></span><span class="chart-actions">`
      + `<button data-c="mk" aria-label="Marker" title="Marker mode: click the chart to drop a marker (or hover + M)"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><circle cx="12" cy="12" r="7"/><path d="M12 1v6m0 10v6M1 12h6m10 0h6"/></svg> marker</button>`
      + `<button data-c="lv" aria-label="Level" title="Level mode: click to drop a horizontal level line"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path d="M1 12h22"/></svg> level</button>`
      + `<button data-c="hold" aria-label="Hold view" title="Hold the view (logging continues) — H"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path d="M5.5 3h3v18h-3zM15.5 3h3v18h-3z" fill="currentColor"/></svg></button>`
      + `<button data-c="reset" aria-label="Reset view" title="Reset view: full range, device scales (double-click the plot)"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path d="M2 3v8h8M2 11a10 10 0 1 1 2 7"/></svg></button>`
      + `<button data-c="exp" aria-label="Export visible window to PNG and CSV" title="Export the visible window to PNG + CSV into the session"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path d="M12 2v13m-6-6 6 6 6-6M2 16v5h20v-5"/></svg></button></span>`;
    el.appendChild(tb);
    const plot = this.plotEl = document.createElement('div'); plot.className = 'plot'; el.appendChild(plot);
    const cs = this.cs = document.createElement('div'); cs.className = 'cstrip full';
    const yc = opts.yChoices || [];
    cs.innerHTML = `<span class="lbl">Cursors</span>
      <span class="seg cmode">${['off', 'x', 'y', 'xy'].map((m) => `<button data-cm="${m}" title="${{ off: 'no cursors', x: 'time cursors X1/X2', y: 'value cursors Y1/Y2', xy: 'both' }[m]}">${m === 'off' ? 'Off' : m.toUpperCase()}</button>`).join('')}</span>
      ${yc.length > 1 ? `<span class="seg ych" title="Y cursors measure this ${this.id === 'scope' ? 'channel' : 'trace'}">${yc.map((c) => `<button data-ych="${c.key}" style="--c:${c.color || '#ccc'}">${c.label}</button>`).join('')}</span>` : ''}
      <span class="seg csnap" title="Snap while dragging">${['off', 'wave', 'grid'].map((m) => `<button data-snap="${m}">${m === 'off' ? 'free' : m === 'wave' ? 'snap wave' : 'snap grid'}</button>`).join('')}</span>
      <span class="cro">
        <label class="cx"><i style="background:${CUR_COLOR.x1}"></i>X1 <input data-ci="x1"></label><label class="cx"><i style="background:${CUR_COLOR.x2}"></i>X2 <input data-ci="x2"></label>
        <span class="cx">Δt <b data-co="dt">—</b></span><span class="cx">1/Δt <b data-co="f">—</b></span>
        <label class="cy"><i style="background:${CUR_COLOR.y1}"></i>Y1 <input data-ci="y1"></label><label class="cy"><i style="background:${CUR_COLOR.y2}"></i>Y2 <input data-ci="y2"></label>
        <span class="cy">ΔY <b data-co="dv">—</b></span>
      </span>
      <button class="sbtn" data-c="center" title="Bring the cursors back into view">Center</button>
      <button class="sbtn" data-c="clog" title="Write this readout into the session timeline">Log</button>`;
    el.appendChild(cs);
    const vs = this.vs = document.createElement('div'); vs.className = 'vstrip full';
    vs.innerHTML = `<span class="lbl" title="Display only: zooming here never changes the instrument">${this.time ? 'View <small>display</small>' : 'Zoom'}</span>
      <datalist id="${this.uid}-ticks">${Array.from({length: ZOOM_MAX / 5}, (_, i) => `<option value="${5 * (i + 1)}"></option>`).join('')}</datalist>
      ${zoomControls('x', this.uid + '-ticks')}${zoomControls('y', this.uid + '-ticks')}
      <span class="view-actions"><button class="sbtn" data-c="auto" title="Fit all traces vertically">Auto</button>
      <button class="sbtn" data-c="vreset" title="${this.o.deviceY ? 'Back to the device settings (full record, device V/div)' : 'Full range, auto Y'}">Reset</button></span>
      <span class="view-pos">${this.time ? '' : '<span class="lbl">Time</span>'}<span class="xr" data-co="xr">—</span>
      <input type="range" class="xpos" min="0" max="1000" value="1000" aria-label="X position" title="Position in the ${this.time ? 'logged history' : 'captured record'}">
      <canvas class="mini" width="320" height="44" title="Whole ${this.time ? 'history' : 'record'}. Click to move."></canvas></span>`;
    el.appendChild(vs);
    const dl = this.deltaEl = document.createElement('div'); dl.className = 'delta'; el.appendChild(dl);
    const ht = this.holdTag = document.createElement('div'); ht.className = 'hold-tag'; plot.appendChild(ht);
    if (this.time) tb.querySelector('[data-c=win]').value = this.windowKey;
    el.addEventListener('click', (e) => this.onTool(e));
    el.addEventListener('change', (e) => this.onChange(e));
    el.addEventListener('input', ({ target }) => {
      if (target.classList.contains('xpos')) this.onPos(target.value);
      if (target.dataset.zoom) this.setZoom(target.dataset.zoom, target.valueAsNumber);
    });
    el.addEventListener('keydown', (e) => { if (e.target.dataset.ci && e.key === 'Enter') { e.preventDefault(); this.onCursorInput(e.target); e.target.blur(); } });
    vs.querySelector('.mini').addEventListener('mousedown', (e) => this.onMini(e));
    this.build();
    new ResizeObserver(() => this.fit()).observe(plot);
    plot.addEventListener('mouseenter', () => { this.hover = true; BJ.activeChart = this; });
    plot.addEventListener('mouseleave', () => (this.hover = false));
    el.addEventListener('mousedown', () => (BJ.activeChart = this));
    if (!opts.mirror) BJ.charts[this.id] = this; else (BJ.mirrors = BJ.mirrors || []).push(this);
    if (this.time && !opts.mirror) BJ.on('session', ({ changed }) => {
      if (changed) {
        this.sessionRows = null;
        if (this.windowKey === 'session') { this.xRange = null; this.setHold(false); }
      }
      if (this.windowKey === 'session') this.loadSession();
    });
    this.renderStrips();
  }

  build() {
    const self = this;
    const scales = { x: { time: this.time, auto: false, range: (u, mn, mx) => [mn, mx] } };
    for (const k of Object.keys(this.o.scales || {})) scales[k] = { auto: true, range: (u, mn, mx) => self.yRange(k, mn, mx) };
    const tlab = (u, v) => {
      const step = v.length > 1 ? v[1] - v[0] : 1;
      const precision = step < 0.01 ? 3 : step < 0.1 ? 2 : step < 1 ? 1 : 0;
      return v.map(t => t == null ? '' : BJ.localTime(t, precision));
    };
    const axes = [{ ...AXIS, size: 26, ...(this.time ? { space: 86, values: tlab } : { values: (u, v) => v.map(tfmtScope) }) }];
    (this.o.axes || []).forEach((a, k) => axes.push({
      ...AXIS, stroke: a.color || AXIS.stroke, scale: a.scale, side: a.side ?? 3,
      size: (u, vals) => a.optional && !self.activeScales?.has(a.scale) ? 0 :
        14 + 7 * Math.max(3, ...(vals || ['']).map((x) => String(x).length)),
      ticks: a.optional ? { show: false } : AXIS.ticks, grid: k === 0 ? AXIS.grid : { show: false },
      values: (u, v) => v.map((x) => a.optional && !self.activeScales?.has(a.scale) ? '' :
        a.format ? a.format(self, x) : BJ.sig(x, 3) + (a.unit ? ' ' + a.unit : '')),
    }));
    const grid = this.o.divisions;
    if (grid) axes.forEach((axis, i) => {
      const count = i ? grid.y : grid.x;
      const labels = axis.values;
      // Reserve the vertical axis gutters independently of the current values.
      if (i) axis.size = 84;
      axis.grid = { show: false };
      axis.splits = (u, idx, min, max) => Array.from({ length: count + 1 }, (_, j) => {
        const value = min + (max - min) * j / count;
        return Math.abs(value) < (max - min) * 1e-12 ? 0 : value;
      });
      axis.values = (u, vals) => {
        // Keep every division when space is tight, only thin the labels.
        const pixels = (i ? u.bbox.height : u.bbox.width) / devicePixelRatio;
        const stride = [1, 2, 4, count].find(step => pixels * step / count >= (i ? 17 : 62)) || count;
        return labels(u, vals).map((v, j) => j % stride === 0 ? v : '');
      };
    });
    this.u = new uPlot({
      width: Math.max(100, this.plotEl.clientWidth), height: Math.max(60, this.plotEl.clientHeight),
      legend: { show: true, live: true }, scales, axes,
      cursor: { drag: { x: true, y: true, uni: 12, setScale: false } },
      series: [{ value: (u, v) => v == null ? '' : (this.time ? BJ.localTime(v) : tfmtScope(v)) },
        ...this.o.series.map((s) => ({ label: s.label, stroke: s.stroke, width: 1.4, scale: s.scale, points: s.points || { show: false }, value: (u, v) => v == null ? '—' : s.format ? s.format(self, v) : BJ.sig(v, 4) }))],
      hooks: {
        setSelect: [(u) => self.onSelect(u)],
        drawAxes: [(u) => self.o.drawGrid?.(u)],
        draw: [(u) => { self.o.drawReferences?.(u); self.drawMarks(u); self.drawCursors(u); }],
      },
    }, [[], ...this.o.series.map(() => [])], this.plotEl);
    const lg = this.u.root.querySelector('.u-legend'); if (lg) this.tb.insertBefore(lg, this.tb.querySelector('.grow'));
    const over = this.u.over;
    over.addEventListener('click', (e) => this.onClick(e));
    over.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    over.addEventListener('mousedown', (e) => this.onDown(e), true);
    over.addEventListener('mousemove', (e) => this.onHoverMove(e));
    over.addEventListener('dblclick', (e) => { e.preventDefault(); e.stopPropagation(); if (!this.panClick) this.resetView(); }, true);
  }

  fit() { if (this.u) this.u.setSize({ width: Math.max(100, this.plotEl.clientWidth), height: Math.max(60, this.plotEl.clientHeight) }); }

  yRange(k, mn, mx) {
    const [lo, hi] = this.baseY(k, mn, mx);
    if (this.yZoom === 1 && !this.yPan[k]) return [lo, hi];
    // Zoom both scope channels about their own zero markers. For a pointer
    // gesture retain the requested window as a fraction of the unzoomed span.
    const mid = (lo + hi) / 2 + this.yOffset(k) * (hi - lo);
    const half = (hi - lo) / (2 * this.yZoom);
    return [mid - half, mid + half];
  }
  yOffset(k) {
    if (this.yPan[k] != null) return this.yPan[k];
    if (this.yManual[k] || !this.o.deviceY) return 0;
    const off = this.yView[k]?.off ?? this.o.deviceY(k)?.off ?? 0;
    return off * (1 - 1 / this.yZoom) / this.o.divisions.y;
  }
  shiftY(fraction) {
    for (const k of Object.keys(this.o.scales)) this.yPan[k] = this.yOffset(k) + fraction;
  }
  baseY(k, mn, mx) {
    if (this.yManual[k]) return this.yManual[k];
    // The DMM's main scale can change units when browsing older samples.
    const pinned = this.panRanges[k === 'y' && this.dmmUnit || k];
    if (pinned) return pinned;
    const dev = this.o.deviceY && this.o.deviceY(k);
    if (dev) {
      const { vdiv, off = 0 } = this.yView[k] || dev;
      const half = this.o.divisions.y / 2;
      return [(-half - off) * vdiv, (half - off) * vdiv];
    }
    if (mn == null || mx == null || !isFinite(mn) || !isFinite(mx)) return [0, 1];
    if (this.o.scales[k] && this.o.scales[k].zero) mn = Math.min(0, mn);
    if (mn === mx) { const d = Math.abs(mn) * 0.1 || 1; return [mn - d, mx + d]; }
    const pad = (mx - mn) * 0.08;
    return [mn - (this.o.scales[k].zero && mn >= 0 ? 0 : pad), mx + pad];
  }
  // Freeze the time origin on link loss, without holding the chart data.
  // Session browsing, zoom, manual Hold and cursor edits remain independent.
  setConnected(connected) {
    if (connected) this.disconnectedAt = null;
    else this.disconnectedAt ??= Date.now() / 1000;
  }
  timeEnd() {
    return this.hold && this._heldAt ? this._heldAt : this.disconnectedAt ?? Date.now() / 1000;
  }
  fullX() {
    const d = this.u.data[0];
    if (!this.time) return d.length ? [d[0], d[d.length - 1]] : null;
    const nowS = this.timeEnd();
    const first = d.length ? d[0] : nowS - 60;
    return [this.windowKey === 'session' && BJ.S.session ? BJ.S.session.started_ts : Math.min(first, nowS - (WINDOWS[this.windowKey] || 60)), nowS];
  }
  defaultX() {
    if (!this.time) return this.fullX();
    const nowS = this.timeEnd();
    const w = WINDOWS[this.windowKey];
    return [w ? nowS - w : (BJ.S.session ? BJ.S.session.started_ts : nowS - 900), nowS];
  }

  setWindow(k) { this.windowKey = k; localStorage.setItem(`bj.win.${this.id}`, k); this.xRange = null; this.sessionRows = null; if (k === 'session') this.loadSession(); this.render(); }
  async loadSession() {
    const request = this.historyRequest = Symbol();
    if (!BJ.S.session || !this.o.history) { this.sessionRows = null; return; }
    const r = await BJ.api(`/api/history?chart=${this.o.history}&t0=${BJ.S.session.started_ts}${this.o.fullHistory ? '&full=1' : ''}`, undefined, 'GET');
    if (request !== this.historyRequest || this.windowKey !== 'session') return;
    if (!r.ok) { BJ.toast(`History: ${r.message}`, true); return; }
    this.sessionRows = r.rows || []; this.render();
  }
  render() {
    if (!this.u) return;
    const src = this.o.mirror && BJ.charts[this.markId];
    if (src) {
      for (const k of ['xRange', 'yManual', 'yView', 'yZoom', 'yPan', 'panRanges', 'windowKey', 'sessionRows', 'cur', 'hold', '_held', '_heldAt', 'disconnectedAt']) this[k] = src[k];
      src.u.series.forEach(({ show }, i) => {
        if (i && this.u.series[i].show !== show) this.u.setSeries(i, { show });
      });
    }
    this.holdTag.textContent = this.hold ? 'HOLD' : '';
    if (this.time) {
      if (this.hold && this._held) this.u.setData(this._held, false);
      else {
        let rows = this.o.source();
        if (this.windowKey === 'session' && this.sessionRows) {
          // Keep new rows when they age out of the live ring. CSV timestamps
          // are truncated to milliseconds, live sample times can be finer.
          const last = this.sessionRows.at(-1)?.[0] ?? BJ.S.session?.started_ts ?? 0;
          const lastMs = Math.floor(last * 1000);
          if (!src) for (const row of rows) if (Math.floor(row[0] * 1000) > lastMs) this.sessionRows.push(row);
          // Match the history endpoint's bounded display resolution for long sessions.
          if (!this.o.fullHistory && this.sessionRows.length > 8000) this.sessionRows = this.sessionRows.filter((_, i) => i % 2 === 0 || i === this.sessionRows.length - 1);
          rows = this.sessionRows;
        }
        if (this.o.prepareRows) rows = this.o.prepareRows(rows, this);
        const data = this.o.plotData ? this.o.plotData(rows, this) :
          [rows.map((r) => r[0]), ...this.o.series.map((s, k) => rows.map((r) => r[s.col ?? k + 1]))];
        this.u.setData(data, false);
        if (this.hold) this._held = data;
      }
    } else {
      if (!(this.hold && this._held)) this._held = this.o.frame();
      const d = this._held;
      if (!d || !d[0].length) { this.u.setData([[], ...this.o.series.map(() => [])]); this.renderStrips(); return; }
      this.u.setData(d, false);
    }
    const [x0, x1] = this.xRange || this.defaultX() || [0, 1];
    this.u.setScale('x', { min: x0, max: x1 });
    if (this.o.drawTrace && !src) this.o.drawTrace(this, x0, x1);
    this.renderDelta(); this.renderStrips();
  }
  redraw() { if (this.u) { this.u.redraw(false, false); this.renderDelta(); this.renderStrips(); } }
  // uPlot commits setScale asynchronously. Read the requested range so
  // rapid input never snaps the slider back to the previous frame.
  zoomFactor() {
    if (!this.xRange) return 1;
    const f = this.defaultX();
    return f ? (f[1] - f[0]) / Math.max(1e-12, this.xRange[1] - this.xRange[0]) : 1;
  }

  onTool(e) {
    const b = e.target.closest('button'); if (!b || !this.el.contains(b)) return;
    if (b.dataset.cm) return this.setCursorMode(b.dataset.cm);
    if (b.dataset.ych) { this.cur.ych = b.dataset.ych; this.syncCursor(); this.redraw(); return; }
    if (b.dataset.snap) { this.cur.snap = b.dataset.snap; this.syncCursor(); return; }
    const c = b.dataset.c;
    if (c === 'hold') this.setHold(!this.hold);
    else if (c === 'reset' || c === 'vreset' || c === 'zreset') this.resetView();
    else if (c === 'mk' || c === 'lv') { this.mode = this.mode === c ? null : c; this.tb.querySelectorAll('[data-c=mk],[data-c=lv]').forEach((x) => x.classList.toggle('on', x.dataset.c === this.mode)); }
    else if (c === 'y') this.toggleY();
    else if (c === 'yauto') { this.yManual = {}; this.toggleY(false); this.render(); }
    else if (c === 'exp') this.exportView();
    else if (['xin', 'xout', 'yin', 'yout'].includes(c)) {
      const current = c[0] === 'x' ? this.zoomFactor() : this.yZoom;
      this.setZoom(c[0], c.endsWith('in') ? Math.min(ZOOM_MAX, current * 2) : current / 2);
    }
    else if (c === 'auto') this.autoY();
    else if (c === 'center') this.centerCursors();
    else if (c === 'clog') this.syncCursor(true);
  }
  onChange(e) {
    const t = e.target;
    if (t.dataset.c === 'win') this.setWindow(t.value);
    else if (t.dataset.lim) this.readY();
    else if (t.dataset.ci) this.onCursorInput(t);
  }
  setHold(h) { this.hold = h; this._heldAt = h ? (this.disconnectedAt ?? Date.now() / 1000) : null; if (!h) this._held = null; this.tb.querySelector('[data-c=hold]').classList.toggle('on', h); this.render(); }
  resetYZoom() { this.yZoom = 1; this.yPan = {}; this.panRanges = {}; }
  toggleY(force) {
    const span = this.tb.querySelector('.ylim'); const btn = this.tb.querySelector('[data-c=y]');
    const show = force ?? span.hidden;
    if (show) {
      const visible = Object.keys(this.o.scales).filter(k => !this.activeScales || this.activeScales.has(k));
      span.innerHTML = visible.map((k) => { const cur = this.u.scales[k] || {}; return `${BJ.esc(this.o.scales[k].label || this.o.scales[k].unit || k)} <input aria-label="${k} minimum" data-lim="${k}:0" type="number" step="any" value="${BJ.sig(cur.min, 4)}"><input aria-label="${k} maximum" data-lim="${k}:1" type="number" step="any" value="${BJ.sig(cur.max, 4)}">`; }).join(' ') + ` <button data-c="yauto">auto</button>`;
      span.hidden = false; btn.classList.add('on'); btn.textContent = 'Y manual'; this.readY();
    } else { span.hidden = true; btn.classList.remove('on'); btn.textContent = 'Y auto'; this.resetYZoom(); this.yManual = {}; this.render(); }
  }
  readY() {
    this.resetYZoom();
    const vals = {};
    this.tb.querySelectorAll('[data-lim]').forEach((i) => { const [k, j] = i.dataset.lim.split(':'); (vals[k] = vals[k] || [])[+j] = parseFloat(i.value); });
    for (const [k, v] of Object.entries(vals)) if (isFinite(v[0]) && isFinite(v[1]) && v[1] > v[0]) this.yManual[k] = v;
    this.render();
  }
  resetView() { this.resetYZoom(); this.xRange = null; this.yManual = {}; this.yView = {}; const s = this.tb.querySelector('.ylim'); if (s && !s.hidden) this.toggleY(false); this.render(); }
  autoY() {
    this.resetYZoom();
    for (const k of Object.keys(this.o.scales)) {
      const vals = []; this.o.series.forEach((s, j) => { if (s.scale === k && this.u.series[j + 1].show) this.u.data[j + 1].forEach((v) => v != null && vals.push(v)); });
      if (!vals.length) continue;
      let mn = Math.min(...vals), mx = Math.max(...vals); if (mn === mx) { mn -= 0.5; mx += 0.5; }
      const pad = (mx - mn) * 0.1; this.yManual[k] = [mn - pad, mx + pad];
    }
    this.render();
  }
  // Use the visible bounds so a pan or Auto fit survives the next channel edit.
  channelView(k) {
    const [lo, hi] = this.yRange(k);
    const perDiv = (hi - lo) / this.o.divisions.y;
    return { perDiv, vdiv: perDiv * this.yZoom, off: -(lo + hi) / (2 * perDiv) };
  }
  setChannelView(k, vdiv, off) {
    delete this.yPan[k];
    delete this.yManual[k];
    this.yView[k] = { vdiv, off };
    this.render();
  }
  stepVdiv(k, dir) {
    if (!this.o.deviceY(k)) return;
    const { vdiv, off } = this.channelView(k);
    const next = dir > 0 ? VDIV_STEPS.find(v => v > vdiv + 1e-12)
      : VDIV_STEPS.findLast(v => v < vdiv - 1e-12);
    if (next != null) this.setChannelView(k, next, off);
  }
  onYoff(inp) {
    const k = inp.dataset.yoff;
    if (this.o.deviceY(k)) this.setChannelView(k, this.channelView(k).vdiv, inp.valueAsNumber);
  }
  setZoom(axis, factor) {
    if (!Number.isFinite(factor)) return;
    factor = Math.max(1, factor);
    if (axis === 'x') {
      if (factor === 1) { this.xRange = null; this.render(); }
      else this.zoomX(this.zoomFactor() / factor);
    } else {
      this.yZoom = factor;
      if (factor === 1) this.resetYZoom();
      this.render();
    }
  }
  zoomX(f, center) {
    const range = this.xRange || this.defaultX(); if (!range) return;
    const [min, max] = range;
    const c = center ?? (min + max) / 2; const half = (max - min) / 2 * f;
    this.setXRange(c - half, c + half);
  }
  setXRange(a, b, free = false) {
    if (!Number.isFinite(a) || !Number.isFinite(b) || b <= a) return;
    const full = this.fullX();
    if (full && !this.time) {
      const span = Math.min(b - a, full[1] - full[0]);
      if (span >= (full[1] - full[0]) * 0.999) {
        if (!free || a === full[0]) { this.xRange = null; this.render(); return; }
        // At full width, allow blank space but keep one captured division in view.
        const overlap = span / this.o.divisions.x;
        a = Math.max(full[0] + overlap - span, Math.min(a, full[1] - overlap));
      } else a = Math.max(full[0], Math.min(a, full[1] - span));
      b = a + span;
    }
    this.xRange = [a, b]; this.render();
  }
  onPos(val) {
    const full = this.fullX(); const s = this.u.scales.x; if (!full || s.min == null) return;
    const span = s.max - s.min; const c = full[0] + span / 2 + (full[1] - full[0] - span) * (val / 1000);
    this.setXRange(c - span / 2, c + span / 2);
  }
  onMini(e) {
    const cnv = e.currentTarget;
    const move = (ev) => {
      const r = cnv.getBoundingClientRect(); const fr = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
      const full = this.fullX(); const s = this.u.scales.x; if (!full) return;
      const span = s.max - s.min; if (span >= (full[1] - full[0]) * 0.999) return;
      const c = full[0] + fr * (full[1] - full[0]); this.setXRange(c - span / 2, c + span / 2);
    };
    move(e); const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); };
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up);
  }
  renderStrips() {
    if (!this.u) return;
    const range = this.xRange || this.defaultX();
    const s = range ? { min: range[0], max: range[1] } : this.u.scales.x;
    const full = this.fullX();
    const zf = this.zoomFactor();
    const zb = this.tb.querySelector('.zbadge');
    for (const [axis, value] of [['x', zf], ['y', this.yZoom]]) {
      const input = this.vs.querySelector('[data-zoom=' + axis + ']');
      const text = BJ.sig(value, 3) + '×';
      if (input.valueAsNumber !== Math.round(value)) input.value = value;
      input.setAttribute('aria-valuetext', text);
      this.vs.querySelector('[data-factor=' + axis + ']').textContent = text;
      this.vs.querySelector('[data-c=' + axis + 'out]').disabled = value <= 1.00001;
      this.vs.querySelector('[data-c=' + axis + 'in]').disabled = value >= ZOOM_MAX - 1e-5;
    }
    const zoomed = this.xRange || this.yZoom !== 1 || Object.values(this.yPan).some(Boolean) || Object.keys(this.yManual).length > 0 || Object.keys(this.yView).length > 0;
    zb.hidden = !zoomed;
    const html = zoomed ? `${zf > 1.05 ? `zoomed ${zf < 10 ? zf.toFixed(1) : Math.round(zf)}×` : 'view changed'} <button data-c="zreset">Reset</button>` : '';
    if (zb.dataset.h !== html) { zb.innerHTML = html; zb.dataset.h = html; }
    const xr = this.vs.querySelector('[data-co=xr]');
    if (s.min != null) xr.textContent = this.time ? `${clock(s.min)} … ${clock(s.max)}` : `${tfmtScope(s.min)} … ${tfmtScope(s.max)}`;
    const pos = this.vs.querySelector('.xpos');
    if (full && s.min != null && document.activeElement !== pos) { const span = s.max - s.min; const room = full[1] - full[0] - span; pos.value = room > 0 ? Math.round(1000 * (s.min - full[0]) / room) : 1000; pos.disabled = room <= 0; }
    if (!this.o.mirror) this.o.renderChannels?.(this);
    this.drawMini();
    this.cs.querySelectorAll('[data-cm]').forEach((b) => b.classList.toggle('on', b.dataset.cm === this.cur.mode));
    this.cs.querySelectorAll('[data-ych]').forEach((b) => b.classList.toggle('on', b.dataset.ych === this.cur.ych));
    this.cs.querySelectorAll('[data-snap]').forEach((b) => b.classList.toggle('on', b.dataset.snap === this.cur.snap));
    const m = this.cur.mode;
    this.cs.classList.toggle('mx', m === 'x' || m === 'xy'); this.cs.classList.toggle('my', m === 'y' || m === 'xy');
    for (const k of ['x1', 'x2', 'y1', 'y2']) {
      const inp = this.cs.querySelector(`[data-ci=${k}]`);
      if (document.activeElement !== inp) inp.value = this.fmtCursor(k, this.cur[k]);
      inp.closest('label').classList.toggle('act', this.cur.active === k && m !== 'off');
    }
    const r = this.readout();
    this.cs.querySelector('[data-co=dt]').textContent = r.dt == null ? '—' : this.time ? `${BJ.sig(r.dt, 4)} s` : tfmtScope(r.dt);
    this.cs.querySelector('[data-co=f]').textContent = r.freq == null ? '—' : `${BJ.sig(r.freq, 4)} Hz`;
    this.cs.querySelector('[data-co=dv]').textContent = r.dv == null ? '—' : `${BJ.sig(r.dv, 4)} ${this.yUnit()}`;
  }
  drawMini() {
    const cnv = this.vs.querySelector('.mini'); if (!cnv.offsetParent) return;
    const g = cnv.getContext('2d'); const W = cnv.width, Hh = cnv.height; g.clearRect(0, 0, W, Hh);
    const full = this.fullX(); const d = this.u.data; if (!full || !d[0].length) return;
    const xs = (t) => ((t - full[0]) / (full[1] - full[0])) * W;
    this.o.series.forEach((s, j) => {
      const ys = d[j + 1]; if (!ys || !this.u.series[j + 1].show) return;
      const vals = ys.filter((v) => v != null); if (!vals.length) return;
      const mn = Math.min(...vals), mx = Math.max(...vals);
      g.strokeStyle = s.stroke; g.globalAlpha = 0.85; g.lineWidth = 1; g.beginPath();
      const step = Math.max(1, Math.floor(d[0].length / W)); let first = true;
      for (let k = 0; k < d[0].length; k += step) { if (ys[k] == null) { first = true; continue; } const x = xs(d[0][k]), y = Hh - 3 - ((ys[k] - mn) / ((mx - mn) || 1)) * (Hh - 6); if (first) { g.moveTo(x, y); first = false; } else g.lineTo(x, y); }
      g.stroke();
    });
    const s = this.u.scales.x; g.globalAlpha = 1;
    const a = xs(s.min), b = xs(s.max);
    g.fillStyle = 'rgba(227,160,58,0.16)'; g.fillRect(a, 0, Math.max(2, b - a), Hh);
    g.strokeStyle = '#e3a03a'; g.lineWidth = 1.5; g.strokeRect(a + 0.5, 0.5, Math.max(2, b - a) - 1, Hh - 1);
  }
  applyView(v) {
    if (v.window && this.time) { this.tb.querySelector('[data-c=win]').value = v.window; this.setWindow(v.window); }
    if (v.hold !== undefined) this.setHold(!!v.hold);
    if (v.reset) this.resetView();
    if (v.auto) this.autoY();
    if (v.yrange || v.y) this.resetYZoom();
    if (v.y === 'auto') { this.yManual = {}; this.toggleY(false); }
    else if (Array.isArray(v.y)) { const k = this.scaleOf(v.ch || v.trace) || Object.keys(this.o.scales)[0]; this.yManual[k] = v.y.map(Number); }
    if (v.yrange) { const k = this.scaleOf(v.ch || v.trace) || Object.keys(this.o.scales)[0]; this.yManual[k] = v.yrange; }
    if (v.xrange) this.setXRange(v.xrange[0], v.xrange[1]); else this.render();
    BJ.toast(`${this.id.toUpperCase()} chart view changed`);
  }
  scaleOf(key) { if (key == null) return null; const c = (this.o.yChoices || []).find((x) => x.key === String(key) || x.key === 'ch' + key); return c ? c.scale : (this.o.scales[key] ? key : null); }
  async exportView() {
    const s = this.u.scales.x;
    const r = await BJ.api('/api/chart/export', { chart: this.id, t0: s.min, t1: s.max });
    if (r.ok) BJ.toast(`Chart saved: ${r.png.split('/').pop()} + .csv`); else BJ.toast(`${r.error}: ${r.message}`, true);
  }

  // ---------------- cursors
  yChoice() { return (this.o.yChoices || []).find((c) => c.key === this.cur.ych) || (this.o.yChoices || [])[0] || { scale: Object.keys(this.o.scales)[0], series: 1 }; }
  yUnit() { if (this.dmmUnit) return this.dmmUnit; const sc = this.o.scales[this.yChoice().scale] || {}; return sc.unit || ''; }
  fmtCursor(k, v) {
    if (v == null) return '';
    if (k[0] === 'x') return this.time ? clock(v) : `${Number((v * 1e3).toPrecision(5))} ms`;
    return `${BJ.sig(v, 5)} ${this.yUnit()}`.trim();
  }
  parseCursor(k, txt) {
    txt = String(txt).trim().replace(',', '.');
    if (k[0] === 'x') {
      if (this.time) {
        const m = /^(\d\d):(\d\d)(?::(\d\d(?:\.\d+)?))?$/.exec(txt);
        if (m) {
          if (+m[1] > 23 || +m[2] > 59 || +(m[3] || 0) >= 60) return null;
          const d = new Date((this.cur[k] ?? Date.now() / 1000) * 1000);
          d.setHours(+m[1], +m[2], 0, 0); return d.getTime() / 1000 + Number(m[3] || 0);
        }
        const rel = Number(txt); return txt && Number.isFinite(rel) ? Date.now() / 1000 - Math.abs(rel) : null;
      }
      const m = /^(-?[\d.eE+-]+)\s*(s|ms|us|µs|ns)?$/.exec(txt); if (!m) return null;
      const seconds = Number(m[1]) * { s: 1, ms: 1e-3, us: 1e-6, 'µs': 1e-6, ns: 1e-9 }[m[2] || 'ms'];
      return Number.isFinite(seconds) ? seconds : null;
    }
    const unit = this.yUnit();
    if (unit && txt.endsWith(unit)) txt = txt.slice(0, -unit.length).trim();
    const v = Number(txt); return txt && Number.isFinite(v) ? v : null;
  }
  onCursorInput(inp) {
    const k = inp.dataset.ci; const v = this.parseCursor(k, inp.value);
    if (v == null) { inp.classList.add('bad'); return; }
    inp.classList.remove('bad'); this.cur[k] = v; this.cur.active = k;
    if (this.cur.mode === 'off') this.cur.mode = k[0];
    else if ((k[0] === 'x' && this.cur.mode === 'y') || (k[0] === 'y' && this.cur.mode === 'x')) this.cur.mode = 'xy';
    this.syncCursor(); this.redraw();
  }
  setCursorMode(m) {
    this.cur.mode = m;
    const s = this.u.scales.x;
    if (m.includes('x') && (this.cur.x1 == null || this.cur.x2 == null) && s.min != null) { this.cur.x1 = s.min + (s.max - s.min) * 0.3; this.cur.x2 = s.min + (s.max - s.min) * 0.7; }
    const ys = this.u.scales[this.yChoice().scale];
    if (m.includes('y') && (this.cur.y1 == null || this.cur.y2 == null) && ys && ys.min != null) { this.cur.y1 = ys.min + (ys.max - ys.min) * 0.7; this.cur.y2 = ys.min + (ys.max - ys.min) * 0.3; }
    if (m !== 'off' && !this.visibleCursors().includes(this.cur.active)) this.cur.active = this.visibleCursors()[0];
    this.syncCursor(); this.redraw();
  }
  centerCursors() {
    const s = this.u.scales.x, ys = this.u.scales[this.yChoice().scale];
    if (this.cur.mode.includes('x')) { this.cur.x1 = s.min + (s.max - s.min) * 0.3; this.cur.x2 = s.min + (s.max - s.min) * 0.7; }
    if (this.cur.mode.includes('y') && ys) { this.cur.y1 = ys.min + (ys.max - ys.min) * 0.7; this.cur.y2 = ys.min + (ys.max - ys.min) * 0.3; }
    this.syncCursor(); this.redraw();
  }
  readout() {
    const c = this.cur; const r = {};
    if (c.mode.includes('x') && c.x1 != null && c.x2 != null) { r.dt = c.x2 - c.x1; r.freq = r.dt ? 1 / Math.abs(r.dt) : null; }
    if (c.mode.includes('y') && c.y1 != null && c.y2 != null) r.dv = c.y2 - c.y1;
    return r;
  }
  applyCursor(c) { Object.assign(this.cur, c); this.redraw(); }
  syncCursor(log) {
    clearTimeout(this._cs);
    const { mode, x1, x2, y1, y2, ych, snap, active } = this.cur;
    const send = () => BJ.api('/api/chart/cursor', { chart: this.id, mode, x1, x2, y1, y2, ych, snap, active, origin: this.uid, log: !!log }).then((r) => { if (log) BJ.toast(r.ok ? 'Cursor readout logged' : `${r.error}: ${r.message}`, !r.ok); });
    if (log) send(); else this._cs = setTimeout(send, 250);
    this.renderStrips();
  }
  visibleCursors() { const m = this.cur.mode; return [...(m.includes('x') ? ['x1', 'x2'] : []), ...(m.includes('y') ? ['y1', 'y2'] : [])]; }
  snapValue(k, v) {
    const snap = this.cur.snap; const u = this.u;
    if (snap === 'off') return v;
    if (snap === 'grid' && this.o.divisions) {
      const { min, max } = u.scales[k[0] === 'x' ? 'x' : this.yChoice().scale];
      const step = (max - min) / this.o.divisions[k[0]];
      return step > 0 ? min + Math.round((v - min) / step) * step : v;
    }
    if (k[0] === 'x') {
      if (snap === 'grid') { const st = niceStep(u.scales.x.max - u.scales.x.min); return Math.round(v / st) * st; }
      const xs = u.data[0]; if (!xs.length) return v; let best = 0; for (let j = 1; j < xs.length; j++) if (Math.abs(xs[j] - v) < Math.abs(xs[best] - v)) best = j; return xs[best];
    }
    const ys = u.scales[this.yChoice().scale];
    if (snap === 'grid') { const st = niceStep(ys.max - ys.min, 8); return Math.round(v / st) * st; }
    return v;
  }
  waveAt(t) {
    const ch = this.yChoice(); const xs = this.u.data[0], ys = this.u.data[ch.series]; if (!xs.length || !ys) return null;
    let best = 0; for (let j = 1; j < xs.length; j++) if (Math.abs(xs[j] - t) < Math.abs(xs[best] - t)) best = j; return ys[best];
  }
  hitCursor(x, y) {
    const u = this.u; const W = u.over.clientWidth;
    let best = null, bd = 9;
    for (const k of this.visibleCursors()) {
      const v = this.cur[k]; if (v == null) continue;
      if (k[0] === 'x') { const px = Math.max(0, Math.min(W, u.valToPos(v, 'x'))); const d = Math.abs(px - x) - (y < 20 ? 8 : 0); if (d < bd) { bd = d; best = k; } }
      else { const py = Math.max(0, Math.min(u.over.clientHeight, u.valToPos(v, this.yChoice().scale))); const d = Math.abs(py - y) - (x > W - 34 ? 8 : 0); if (d < bd) { bd = d; best = k; } }
    }
    return best;
  }
  onHoverMove(e) {
    if (this._drag || this.endPan || spacePanChart === this) return;
    const h = this.cur.mode !== 'off' && this.hitCursor(e.offsetX, e.offsetY);
    this.u.over.style.cursor = h ? (h[0] === 'x' ? 'ew-resize' : 'ns-resize') : '';
  }
  startPan(e, free) {
    e.preventDefault(); e.stopImmediatePropagation();
    this.panClick = true; // The browser can still deliver click after Space is released.
    const { over, scales } = this.u;
    const { min, max } = scales.x;
    const { width, height } = over.getBoundingClientRect();
    if (!(max > min && width && height)) return;
    const offsets = Object.keys(this.o.scales).map(k => [k, this.yOffset(k)]);
    const zoom = this.yZoom;
    over.style.cursor = 'grabbing';
    const move = ev => {
      if (!(ev.buttons & (e.button === 1 ? 4 : 1))) return end();
      const dx = (ev.clientX - e.clientX) * (max - min) / width;
      if (free) {
        const dy = (ev.clientY - e.clientY) / (height * zoom);
        for (const [k, offset] of offsets) {
          // Keep the original units per pixel as samples enter or leave the
          // time window. Undo the current zoom to recover the base range.
          const s = scales[k];
          const key = k === 'y' && this.dmmUnit || k;
          if (this.time && !this.panRanges[key] && !this.yManual[k] && s.max > s.min && (!this.activeScales || this.activeScales.has(k))) {
            const span = (s.max - s.min) * zoom;
            const mid = (s.min + s.max) / 2 - offset * span;
            this.panRanges[key] = [mid - span / 2, mid + span / 2];
          }
          this.yPan[k] = offset + dy;
        }
      }
      this.setXRange(min - dx, max - dx, free);
    };
    const end = this.endPan = () => {
      window.removeEventListener('mousemove', move);
      window.removeEventListener('mouseup', end);
      window.removeEventListener('blur', end);
      this.endPan = null;
      over.style.cursor = spacePanChart === this ? 'grab' : '';
    };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', end);
    window.addEventListener('blur', end);
  }
  onDown(e) {
    const u = this.u;
    this.endPan?.();
    this.panClick = false;
    if (spacePanChart === this && e.button === 0) return this.startPan(e, true);
    if (this.cur.mode !== 'off' && !e.shiftKey && !e.altKey && e.button === 0) {
      const h = this.hitCursor(e.offsetX, e.offsetY);
      if (h) {
        e.preventDefault(); e.stopPropagation();
        this.cur.active = h; this._drag = h;
        const r0 = u.over.getBoundingClientRect();
        const mv = (ev) => {
          const x = Math.max(0, Math.min(r0.width, ev.clientX - r0.left)), y = Math.max(0, Math.min(r0.height, ev.clientY - r0.top));
          if (h[0] === 'x') this.cur[h] = this.snapValue(h, u.posToVal(x, 'x'));
          else if (this.cur.snap === 'wave') { const w = this.waveAt(u.posToVal(x, 'x')); this.cur[h] = w == null ? u.posToVal(y, this.yChoice().scale) : w; }
          else this.cur[h] = this.snapValue(h, u.posToVal(y, this.yChoice().scale));
          this.redraw();
        };
        const up = () => { window.removeEventListener('mousemove', mv); window.removeEventListener('mouseup', up); this._drag = null; this.syncCursor(); };
        window.addEventListener('mousemove', mv); window.addEventListener('mouseup', up);
        return;
      }
    }
    if (e.shiftKey || e.altKey || e.button === 1) this.startPan(e, false);
  }
  onSelect(u) {
    const sel = u.select; if (sel.width < 4) return;
    const a = u.posToVal(sel.left, 'x'), b = u.posToVal(sel.left + sel.width, 'x');
    if (sel.height > 10 && sel.height < u.over.clientHeight - 4) {
      const height = u.over.clientHeight;
      this.shiftY((0.5 - (sel.top + sel.height / 2) / height) / this.yZoom);
      this.yZoom *= height / sel.height;
    }
    u.setSelect({ left: 0, width: 0, top: 0, height: 0 }, false);
    this.setXRange(a, b);
  }
  onWheel(e) {
    e.preventDefault();
    const u = this.u; const d = e.deltaY || e.deltaX; if (!d) return;
    const f = d > 0 ? 1.25 : 0.8;
    if (e.shiftKey) {
      const next = Math.max(1, this.yZoom / f);
      this.shiftY((0.5 - e.offsetY / u.over.clientHeight) * (1 / this.yZoom - 1 / next));
      this.setZoom('y', next);
    } else this.zoomX(f, u.posToVal(e.offsetX, 'x'));
  }
  onClick(e) {
    if (!this.mode || this.panClick || e.shiftKey || e.altKey) return;
    const u = this.u;
    if (this.mode === 'mk') this.addMarker(u.posToVal(e.offsetX, 'x'));
    else if (this.mode === 'lv') {
      const choice = this.yChoice();
      BJ.api('/api/chart/level', { chart: this.id, y: u.posToVal(e.offsetY, choice.scale), scale: choice.key });
    }
  }
  async addMarker(t, label) { const r = await BJ.api('/api/chart/marker', { chart: this.id, t, label }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); return r; }
  markerAtCursor() { const u = this.u; const left = u.cursor.left; if (left == null || left < 0) return false; this.addMarker(u.posToVal(left, 'x')); return true; }
  nudge(dir, coarse, vertical) {
    const k = this.cur.active; if (!k || this.cur[k] == null) return false;
    const u = this.u; const px = coarse ? 10 : 1;
    if (k[0] === 'x') { if (vertical) return false; const s = u.scales.x; this.cur[k] += dir * px * (s.max - s.min) / u.over.clientWidth; }
    else { if (!vertical) return false; const s = u.scales[this.yChoice().scale]; this.cur[k] += dir * px * (s.max - s.min) / u.over.clientHeight; }
    this.syncCursor(); this.redraw(); return true;
  }
  cycleCursor() { const vis = this.visibleCursors(); if (!vis.length) return false; const i = vis.indexOf(this.cur.active); this.cur.active = vis[(i + 1) % vis.length]; this.redraw(); return true; }

  // ---------------- drawing
  mine(coll) { return (BJ.marks[coll] || []).filter((m) => m.chart === this.markId); }
  drawMarks(u) {
    const ctx = u.ctx; const { left, top, width, height } = u.bbox; const dpr = devicePixelRatio;
    ctx.save(); ctx.beginPath(); ctx.rect(left, top, width, height); ctx.clip();
    for (const a of this.mine('annotations')) {
      const x0 = u.valToPos(a.t0, 'x', true), x1 = u.valToPos(a.t1, 'x', true);
      ctx.fillStyle = ANN_COLOR; ctx.fillRect(x0, top, Math.max(1, x1 - x0), height);
      if (a.label) { ctx.fillStyle = '#e3a03a'; ctx.font = `${11 * dpr}px Geist, sans-serif`; ctx.fillText(`${a.label}${a.author && a.author !== BJ.S.userName ? ' · ' + a.author : ''}`, x0 + 4 * dpr, top + 12 * dpr); }
    }
    for (const lv of this.mine('levels')) {
      const k = this.scaleOf(lv.scale) || Object.keys(this.o.scales)[0]; const y = u.valToPos(lv.y, k, true);
      ctx.strokeStyle = LEVEL_COLOR; ctx.setLineDash([5, 4]); ctx.lineWidth = dpr;
      ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(left + width, y); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = LEVEL_COLOR; ctx.font = `${10.5 * dpr}px Geist Mono, monospace`; ctx.fillText(`${BJ.sig(lv.y, 4)} ${lv.scale || ''}${lv.label ? ' ' + lv.label : ''}`, left + 4, y - 4);
    }
    let mi = 0;
    for (const m of this.mine('markers')) {
      const x = u.valToPos(m.t, 'x', true); if (x < left - 1 || x > left + width + 1) continue;
      const agent = m.author && m.author !== BJ.S.userName;
      ctx.strokeStyle = agent ? '#ff3b6b' : MARK_COLOR; ctx.lineWidth = 1.2 * dpr; ctx.setLineDash([3 * dpr, 3 * dpr]);
      ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, top + height); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = ctx.strokeStyle; ctx.font = `600 ${10.5 * dpr}px Geist Mono, monospace`;
      ctx.fillText(m.name + (m.label ? ' ' + m.label : '') + (agent ? ` · ${m.author}` : ''), x + 3 * dpr, top + (30 + 13 * (mi++ % 3)) * dpr);
    }
    ctx.restore();
  }
  drawCursors(u) {
    if (this.o.mirror && BJ.charts[this.markId]) { const src = BJ.charts[this.markId]; this.cur = src.cur; }
    if (this.cur.mode === 'off') return;
    const ctx = u.ctx; const { left, top, width, height } = u.bbox; const dpr = devicePixelRatio;
    ctx.save();
    const font = `700 ${10.5 * dpr}px Geist Mono, monospace`;
    for (const k of this.visibleCursors()) {
      const v = this.cur[k]; if (v == null) continue;
      const act = this.cur.active === k; const col = CUR_COLOR[k];
      ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = (act ? 1.8 : 1.1) * dpr; ctx.globalAlpha = act ? 1 : 0.85;
      const w = 30 * dpr, h = 16 * dpr;
      if (k[0] === 'x') {
        const x = u.valToPos(v, 'x', true); const off = x < left || x > left + width; const xx = Math.max(left + w / 2, Math.min(left + width - w / 2, x));
        if (!off) { ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, top + height); ctx.stroke(); }
        ctx.fillRect(xx - w / 2, top, w, h);
        if (act) { ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.2 * dpr; ctx.strokeRect(xx - w / 2, top, w, h); }
        ctx.fillStyle = '#0b0d10'; ctx.font = font; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText((off ? (x < left ? '◂' : '▸') : '') + k.toUpperCase(), xx, top + h / 2 + 0.5);
      } else {
        const y = u.valToPos(v, this.yChoice().scale, true); const off = y < top || y > top + height; const yy = Math.max(top + h / 2, Math.min(top + height - h / 2, y));
        if (!off) { ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(left + width, y); ctx.stroke(); }
        ctx.fillRect(left + width - w, yy - h / 2, w, h);
        if (act) { ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.2 * dpr; ctx.strokeRect(left + width - w, yy - h / 2, w, h); }
        ctx.fillStyle = '#0b0d10'; ctx.font = font; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText((off ? (y < top ? '▴' : '▾') : '') + k.toUpperCase(), left + width - w / 2, yy + 0.5);
      }
    }
    ctx.restore();
  }
  renderDelta() {
    const ms = this.mine('markers');
    if (ms.length < 2) { this.deltaEl.textContent = ms.length ? `${ms[0].name}: ${this.o.markerText(ms[0])}` : ''; return; }
    const [a, b] = ms.slice(-2);
    this.deltaEl.innerHTML = `${BJ.esc(a.name)}→${BJ.esc(b.name)} ` + BJ.deltaText(a, b);
  }
}
BJ.ChartBox = ChartBox;

BJ.delta = function (a, b) {
  const dt = b.t - a.t; const out = { dt_s: dt };
  for (const k of ['vout', 'iout', 'pout', 'value', 'ch1_v', 'ch2_v']) if (typeof a.values[k] === 'number' && typeof b.values[k] === 'number') out['d_' + k] = b.values[k] - a.values[k];
  if (a.chart === 'scope' && dt) out.freq_hz = 1 / Math.abs(dt);
  return out;
};
BJ.deltaText = function (a, b) {
  const d = BJ.delta(a, b); const p = [];
  p.push(`Δt <b>${a.chart === 'scope' ? tfmtScope(d.dt_s) : BJ.sig(d.dt_s, 4) + ' s'}</b>`);
  if ('d_vout' in d) p.push(`ΔV <b>${BJ.sig(d.d_vout, 4)} V</b>`);
  if ('d_iout' in d) p.push(`ΔI <b>${BJ.sig(d.d_iout, 4)} A</b>`);
  if ('d_pout' in d) p.push(`ΔP <b>${BJ.sig(d.d_pout, 4)} W</b>`);
  if ('d_value' in d) p.push(`Δ <b>${BJ.sig(d.d_value, 4)} ${BJ.esc(a.values.unit || '')}</b>`);
  if ('d_ch1_v' in d) p.push(`ΔCH1 <b>${BJ.sig(d.d_ch1_v, 4)} V</b>`);
  if ('d_ch2_v' in d) p.push(`ΔCH2 <b>${BJ.sig(d.d_ch2_v, 4)} V</b>`);
  if ('freq_hz' in d) p.push(`1/Δt <b>${BJ.sig(d.freq_hz, 4)} Hz</b>`);
  return p.join(' · ');
};

BJ.keyHandlers.push((k, e) => {
  if (spacePanChart && k === 'Escape') { releaseSpacePan(); return true; }
  if (spacePanChart && k === ' ') { e.preventDefault(); return true; }
  const c = Object.values(BJ.charts).find((x) => x.hover) || (BJ.activeChart && BJ.activeChart.el.offsetParent ? BJ.activeChart : null);
  if (!c) return false;
  if (k === ' ' && c.hover && !c.o.mirror && !c._drag && !c.endPan && !e.defaultPrevented && !e.repeat &&
      !e.target.closest?.('button, a, summary, [role="button"], [role="checkbox"]')) {
    e.preventDefault();
    spacePanChart = c;
    c.u.over.style.cursor = 'grab';
    return true;
  }
  if (k === 'Tab' && c.cur.mode !== 'off') { e.preventDefault(); return c.cycleCursor(); }
  if (c.cur.mode !== 'off' && (k === 'ArrowLeft' || k === 'ArrowRight')) { e.preventDefault(); return c.nudge(k === 'ArrowRight' ? 1 : -1, e.shiftKey, false); }
  if (c.cur.mode !== 'off' && (k === 'ArrowUp' || k === 'ArrowDown')) { e.preventDefault(); return c.nudge(k === 'ArrowUp' ? 1 : -1, e.shiftKey, true); }
  if (!c.hover) return false;
  if (k === 'm' || k === 'M') return c.markerAtCursor();
  if (k === 'h' || k === 'H') { c.setHold(!c.hold); return true; }
  return false;
});
setInterval(() => Object.values(BJ.charts).forEach((c) => c.time && c.render()), 500);
