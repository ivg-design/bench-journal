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
      return $('continuity').querySelector('strong').textContent === 'Last open' &&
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
