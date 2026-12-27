// Run against tests/testserver_up.sh with two guarded PTYs. Samples stay in this tab.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2] || 'http://127.0.0.1:8796';
const initial = await requireEmulators(base);
assert(!initial.session && !initial.sync.project && !initial.o2_control && initial.dps.status.output === 'STOP');
const browser = await puppeteer.launch({
  executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  headless: true, defaultViewport: { width: 1440, height: 900 },
  args: ['--use-fake-device-for-media-stream'],
});
try {
  const page = await browser.newPage();
  const errors = [], writes = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('request', r => { if (r.method() === 'POST') writes.push(new URL(r.url()).pathname); });
  async function prepare() {
    await page.waitForFunction(() => BJ.S.o2?.status.dmm && BJ.charts.dmm);
    // Leave the socket connected, but stop its DCV polls racing the synthetic readings.
    await page.evaluate(() => { ws.onmessage = null; });
    assert(await page.$eval('#continuity', el => el.hidden), 'No continuity trace in DCV');
  }
  await page.goto(base + '/?autocam=0', { waitUntil: 'networkidle0' });
  await prepare();
  const sample = await page.evaluate(() => {
    const meter = BJ.S.o2, now = Date.now() / 1000;
    BJ.hist.dmm.length = 0;
    function emit(secondsAgo, raw, unit, age_ms = 0) {
      const at = now - secondsAgo;
      const overload = raw === 'OPEN';
      const dmm = { function: 'DIODE', status: 'OK', at: new Date(at * 1000).toISOString(),
        age_ms, raw, unit, overload, value: overload ? null : Number(raw) };
      const o2 = { ...meter, at: at + age_ms / 1000, status: { ...meter.status, mode: 'DMM', dmm } };
      BJ.emit('o2', { o2 });
      return { badge: $('continuity').querySelector('strong').textContent, y: [...BJ.charts.dmm.u.data[1]] };
    }
    const open = emit(30, 'OPEN', 'V');
    const closed = emit(20, '0.0', 'Ω');
    const zeroVolts = emit(12, '0.0', 'V');
    const released = emit(5, 'OPEN', 'V');
    emit(5, 'OPEN', 'V', 5000);
    return { open, closed, zeroVolts, released, fn: $('mFn').textContent, o2: BJ.S.o2, rows: BJ.hist.dmm };
  });
  assert.equal(sample.open.badge, 'Open');
  assert.deepEqual(sample.closed, { badge: 'Closed', y: [null, 0] });
  assert.deepEqual(sample.zeroVolts, { badge: '—', y: [null, null, 0] });
  assert.deepEqual(sample.released, { badge: 'Open', y: [null, null, 0, null] });
  assert.match(sample.fn, /last received/);
  assert.equal(sample.rows.length, 4, 'A stale repeat is not another sample');
  console.log('PASS open → 0 Ω → 0 V → open, distinct Y units and stale repeat');

  async function checkTrace(width, view) {
    await page.setViewport({ width, height: 900 });
    await page.evaluate(mode => BJ.setView(mode), view);
    await page.waitForSelector('#continuity', { visible: true });
    await page.waitForFunction(() => {
      const c = $('continuity').querySelector('canvas');
      const chart = BJ.charts.dmm;
      return $('continuity').querySelector('strong').textContent === 'Last open' &&
        Math.abs(chart.u.root.getBoundingClientRect().height - chart.plotEl.clientHeight) <= 1 &&
        c.width === Math.round(c.clientWidth * devicePixelRatio) && c.height === Math.round(c.clientHeight * devicePixelRatio);
    }, { timeout: 3000 });
    const trace = await page.evaluate(() => {
      const box = $('continuity'), c = box.querySelector('canvas'), chart = BJ.charts.dmm;
      const rect = box.getBoundingClientRect(), parent = $('dmmBlk').getBoundingClientRect();
      const plot = chart.u.root.getBoundingClientRect(), cursors = chart.cs.getBoundingClientRect();
      // Test the painted closed segment, away from the labels and transition dots.
      const x = Math.round(chart.u.valToPos(BJ.hist.dmm[1][0] + 3, 'x', true));
      const pixels = c.getContext('2d').getImageData(x, 0, 1, c.height).data;
      const green = pixels.some((v, i) => i % 4 === 1 && v > pixels[i - 1] + 30 && pixels[i + 2] > 180);
      return { badge: box.querySelector('strong').textContent, note: box.querySelector('span').textContent,
        stats: $('mStats').textContent, y: chart.u.data[1], green,
        clear: !cursors.height || plot.bottom <= cursors.top + 1,
        fits: rect.left >= 0 && rect.right <= innerWidth &&
          rect.top >= parent.top && rect.bottom <= parent.bottom && box.scrollWidth <= box.clientWidth + 1 };
    });
    if (process.argv[3]) await (await page.$('#dmmBlk')).screenshot({ path: process.argv[3] + '/continuity-' + view + '-' + width + '.png' });
    assert.equal(trace.badge, 'Last open');
    assert.match(trace.note, /Last closed · 0 Ω · \d\d:\d\d:\d\d/);
    assert.match(trace.stats, /^(?:min 0 · avg 0 · max 0 \(1\))?$/, 'No unrelated DCV stats after replay');
    assert.deepEqual(trace.y, [null, null, 0, null]);
    assert(trace.green && trace.fits && trace.clear, view + ' at ' + width + 'px ' + JSON.stringify(trace));
  }
  await checkTrace(1440, 'all');

  // With a contact at the left edge and resistance readings after it, the
  // same plot and cursor controls must stay put as the contact leaves view.
  const zoom = await page.evaluate(async () => {
    BJ.setView('o2');
    const chart = BJ.charts.dmm, t = BJ.hist.dmm.at(-1)[0];
    BJ.hist.dmm.push([t + 1, 24, 'kΩ', 'RES'], [t + 3, 165, 'kΩ', 'RES']);
    const frames = [];
    for (const start of [t - 1, t + 1, t - 40]) {
      chart.setXRange(start, start === t - 40 ? t - 35 : t + 4);
      await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      const plot = chart.plotEl.getBoundingClientRect();
      frames.push({ y: plot.y, height: plot.height, cursor: chart.cs.getBoundingClientRect().y,
        visible: !$('continuity').hidden, note: $('continuity').querySelector('span').textContent });
    }
    BJ.hist.dmm.splice(-2);
    chart.resetView();
    return frames;
  });
  assert(zoom.every(frame => frame.visible && frame.y === zoom[0].y && frame.height === zoom[0].height && frame.cursor === zoom[0].cursor), JSON.stringify(zoom));
  assert.match(zoom[0].note, /Last closed/);
  for (const frame of zoom.slice(1)) assert.match(frame.note, /No continuity/);
  console.log('PASS zoom and pan preserve the continuity track, plot height and cursor controls');

  // Input and a live frame can arrive before uPlot has committed the last
  // requested scale. No animation-frame waits between these increments.
  const rapid = await page.evaluate(() => {
    function exercise(chart) {
      chart.resetView();
      const slider = chart.vs.querySelector('[data-zoom=x]');
      const positions = [];
      for (let i = 0; i < 4; i++) {
        slider.stepUp();
        slider.dispatchEvent(new Event('input', { bubbles: true }));
        chart.render();
        positions.push(slider.valueAsNumber);
      }
      chart.vs.querySelector('[data-c=xin]').click();
      positions.push(slider.valueAsNumber);
      chart.vs.querySelector('[data-c=xout]').click();
      positions.push(slider.valueAsNumber);
      chart.resetView();
      positions.push(slider.valueAsNumber);
      return positions;
    }
    const dmm = exercise(BJ.charts.dmm), prev = BJ.S.o2;
    const settings = { timebase: '200U', ch1_enabled: true, ch1_vdiv: '500M', ch2_enabled: false };
    BJ.emit('o2', { o2: { ...prev, status: { ...prev.status, mode: 'SCOPE', scope: settings, scope_state: null } } });
    BJ.emit('scope', { scope: { ok: true, settings, channels: { ch1: { t: [0, 0.0012, 0.0024], v: [0, 1, 0] } } } });
    const scope = exercise(BJ.charts.scope);
    BJ.emit('o2', { o2: prev });
    return [dmm, scope];
  });
  for (const positions of rapid) assert.deepEqual(positions, [2, 3, 4, 5, 10, 5, 1]);
  console.log('PASS DMM and scope preserve rapid X slider and button changes before repaint');

  // Front-panel changes arrive as polls even while remote control is off.
  await page.evaluate(() => BJ.setView('o2'));
  const gen = { running: true, wave: 1, wave_name: 'square', freq_hz: 731, amp_v: 1.7, duty_pct: 37 };
  for (const mode of ['DMM', 'SCOPE', 'GEN', 'DMM', 'GEN']) {
    const o2 = { ...sample.o2, status: { ...sample.o2.status, mode, gen } };
    const panel = await page.evaluate(o2 => {
      BJ.emit('o2', { o2 });
      const visible = selector => document.querySelector(selector).getClientRects().length > 0;
      const modes = ['dmm', 'scope', 'gen'];
      return {
        view: BJ.view.mode,
        blocks: modes.filter(m => visible('#' + m + 'Blk')),
        controls: modes.filter(m => visible('.ctl-' + m)),
        writable: BJ.S.o2Control || !!document.querySelector('#modeRow .mode:enabled, #mHold:enabled, #selTb:enabled, #genRun:enabled'),
        rows: BJ.hist.dmm,
      };
    }, o2);
    const active = [mode.toLowerCase()];
    assert.deepEqual(panel, { view: 'o2', blocks: active, controls: active, writable: false, rows: sample.rows }, mode);
  }
  const readback = await page.$eval('#genBlk', el => el.innerText);
  for (const field of [/\brun(?:ning)?\b/i, /square/i, /731\s*Hz/i, /1\.70*\s*V/i, /37\s*%/]) assert.match(readback, field);
  assert.equal(await page.$eval('#genDuty', el => el.value), '37');
  assert.equal(await page.$eval('#genPath', el => el.getAttribute('d').split('L')[1]), '148,100');
  const external = await page.evaluate(() => {
    const prev = BJ.S.o2;
    BJ.setView('dps');
    BJ.emit('o2', { o2: prev });
    const same = BJ.view.mode;
    const scope = { running: true, timebase: '200U', ch1_vdiv: '500M', ch1_enabled: true };
    BJ.emit('o2', { o2: { ...prev, status: { ...prev.status, mode: 'SCOPE', scope, scope_state: null } } });
    const changed = BJ.view.mode, timebase = $('selTb').value, visible = !$('genAlert').hidden;
    BJ.emit('o2', { o2: { ...prev, status: { ...prev.status, mode: null } } });
    const waiting = !$('o2Waiting').hidden && !$('genBlk').offsetWidth && !$('scopeBlk').offsetWidth && !$('dmmBlk').offsetWidth;
    BJ.emit('o2', { o2: prev });
    return { same, changed, timebase, visible, waiting };
  });
  assert.deepEqual(external, { same: 'dps', changed: 'o2', timebase: '200000', visible: true, waiting: true });
  const offline = await page.evaluate(() => {
    BJ.emit('disconnect');
    return { text: $('genBlk').textContent, values: ['genFreq', 'genAmp', 'genDuty'].map(id => $(id).value) };
  });
  assert.doesNotMatch(offline.text, /\brun(?:ning)?\b|square|731|1\.7|37\s*%/i);
  assert.deepEqual(offline.values, ['', '', '']);
  assert.deepEqual(writes, []);
  console.log('PASS read-only mode follows polls, preserves DMM history, and clears generator data on disconnect');

  await page.reload({ waitUntil: 'networkidle0' });
  await prepare();
  await page.evaluate(state => BJ.emit('state', state), { ...initial, o2: sample.o2, history: { dps: [], dmm: sample.rows } });
  for (const width of [1440, 1081, 390, 320]) await checkTrace(width, 'o2');
  console.log('PASS stale release and earlier touch visible after history replay, desktop to mobile');
  const replay = await page.evaluate(() => {
    const chart = BJ.charts.dmm, t = Date.now() / 1000 - 18;
    const samples = [
      [0, 24.07, 'kΩ', 'RES'], [1, 165.9, 'kΩ', 'RES'], [2, 0, 'MΩ', 'RES'],
      [3, null, 'MΩ', 'RES'], [4, 0.125, 'MΩ', 'RES'], [5, null, 'MΩ', 'RES'],
      [6, 1.5, 'V', 'DCV'], [7, 500, 'mV', 'DCV'], [8, 1000, 'Ω', 'RES'], [9, null, 'MΩ', 'RES'],
    ].map(([i, v, unit, fn]) => [t + i, v, unit, fn, v === null, 'OK']);
    BJ.hist.dmm.splice(0, BJ.hist.dmm.length, ...samples.slice(0, 4));
    chart.render();
    const afterLift = [...chart.u.data[1]], start = chart.u.scales.x.max;
    BJ.hist.dmm.push(...samples.slice(4));
    chart.render();
    return { afterLift, start, base: chart.dmmUnit, ohms: chart.u.data[1], volts: chart.u.data[chart.u.series.findIndex(s => s.scale === 'V')],
      raw: BJ.hist.dmm[0].slice(1, 3), spark: BJ.dmmSpark(samples).map(r => r[1]) };
  });
  assert.equal(replay.base, 'Ω');
  assert.deepEqual(replay.afterLift, [24070, 165900, 0, null]);
  assert.deepEqual(replay.ohms, [24070, 165900, 0, null, 125000, null, null, null, 1000, null]);
  assert.deepEqual(replay.volts, [null, null, null, null, null, null, 1.5, 0.5, null, null]);
  assert.deepEqual(replay.raw, [24.07, 'kΩ']);
  assert.deepEqual(replay.spark, replay.ohms);
  await page.waitForFunction(start => BJ.charts.dmm.u.scales.x.max > start + 0.25, { timeout: 3000 }, replay.start);
  assert(await page.evaluate(() => BJ.charts.dmm.u.data[1][0] === 24070 && !BJ.charts.dmm.hold));
  console.log('PASS moving timeline retains Ω, kΩ and MΩ through OPEN and voltage changes, with original raw units');
  await page.emulateTimezone('America/New_York');
  const times = await page.evaluate(() => {
    const at = '2026-12-27T05:07:03.125Z', ts = Date.parse(at) / 1000;
    BJ.S.session = { id: 'clock-test', counts: { events: 0, notes: 0 } };
    BJ.emit('event', { type: 'event', event: { t: at, ts, t_rel: 85, type: 'note', text: 'timing', source: 'ui', seq: 1 } });
    const row = $('timeline').firstElementChild;
    const ticks = id => {
      const u = BJ.charts[id].u;
      return u.axes[0].values(u, [ts, ts + 5]);
    };
    return { timestamp: row.querySelector('.tt').textContent, tooltip: row.querySelector('.tt').title,
      remove: row.querySelector('.remove-entry').getAttribute('aria-label'), dps: ticks('dps'), meter: ticks('dmm'),
      summer: BJ.localTime('2026-07-10T17:30:45.100Z', 1) };
  });
  assert.equal(times.timestamp, '00:07:03');
  assert.deepEqual(times.dps, ['00:07:03', '00:07:08']);
  assert.deepEqual(times.meter, times.dps);
  assert.equal(times.summer, '13:30:45.1');
  assert.match(times.tooltip, /0:01:25 elapsed/);
  assert.equal(times.remove, 'Remove note at 00:07:03');
  console.log('PASS journal and time axes use local hours, minutes and seconds, including midnight and daylight time');
  const after = await requireEmulators(base);
  assert(!after.session && !after.o2_control && !after.camera_tabs && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
  console.log('PASS no POSTs, camera, instrument control, sessions or page errors');
} finally {
  await browser.close();
}
