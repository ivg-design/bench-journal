// Run with the URL from tests/testserver_up.sh. Both PTYs stay in their initial state.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2];
assert(base, 'Usage: node tests/e2e_scope_layout.mjs http://127.0.0.1:PORT [screenshot-directory]');
const initial = await requireEmulators(base);
assert(!initial.session && !initial.sync.project && !initial.o2_control && initial.dps.status.output === 'STOP');
const browser = await puppeteer.launch({
  executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  headless: true, args: ['--use-fake-device-for-media-stream'],
});
try {
  const page = await browser.newPage();
  const errors = [], writes = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.setRequestInterception(true);
  page.on('request', r => {
    if (r.method() === 'GET') return r.continue();
    writes.push(r.method() + ' ' + r.url());
    return r.abort();
  });
  await page.goto(base + '/?autocam=0', { waitUntil: 'networkidle0' });
  await page.waitForFunction(() => BJ.S.o2?.connected && BJ.charts.scope);
  await page.evaluate(() => {
    ws.onmessage = null; // Keep polling frames from racing this tab's replay.
    BJ.setView('o2');
  });

  for (const [width, height] of [[1440, 1590], [1440, 900], [1100, 700], [900, 900], [820, 1180], [390, 844]]) {
    await page.setViewport({ width, height });
    await page.evaluate(async () => {
      const check = (ok, message) => {
        if (!ok) throw new Error(`${innerWidth}×${innerHeight} ${message}`);
      };
      const settle = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      const chart = BJ.charts.scope, meter = BJ.S.o2;
      const replay = long => {
        const settings = { running: true, ch1_enabled: true, ch2_enabled: true,
          timebase: long ? '500U' : '1S', ch1_vdiv: long ? '500M' : '1V', ch2_vdiv: long ? '100M' : '2V' };
        const t = Array.from({ length: 121 }, (_, i) => i * (long ? 0.00005 : 0.1));
        const channels = { ch1: { t, v: t.map((_, i) => Math.sin(i)) },
          ch2: { t, v: t.map((_, i) => 0.1 * Math.cos(i)) } };
        const measure = {};
        for (const ch of ['ch1', 'ch2']) {
          const calc = long ? { n: 121, cycles: 19, vavg: -0.0001234, vmin: -0.9987, vrms: 0.7071,
            period: 0.000314, duty_pos: 50.3, duty_neg: 49.7, rise: 0.000123, fall: 0.000125 } : { n: 121 };
          measure[ch] = { enabled: true, vdiv: settings[ch + '_vdiv'], coupling: 'DC', calc,
            fw: long ? { vpp: ch === 'ch1' ? 1.999 : 0.1999, freq: 3183 } : {} };
        }
        BJ.emit('o2', { o2: { ...meter, status: { ...meter.status, mode: 'SCOPE', scope: settings, scope_state: null } } });
        BJ.emit('scope', { scope: { ok: true, settings, channels, measure } });
      };
      document.activeElement.blur();
      document.getElementById('pO2').scrollTop = 0;
      chart.resetView();
      replay(false);
      await document.fonts.ready;
      await settle();

      const scope = document.querySelector('#pO2 #scopeBlk');
      const find = selector => {
        const matches = scope.querySelectorAll(selector);
        check(matches.length === 1, `${selector} matched ${matches.length} nodes`);
        return matches[0];
      };
      const blocks = [...scope.querySelectorAll('#measPanel .mblk')];
      check(blocks.length === 2 && !scope.querySelector('#cScope :is([data-vk], [data-yoff])'), 'channel control placement');
      const controls = { position: find('#cScope .xpos'), mini: find('#cScope .mini') };
      for (const key of ['xin', 'xout', 'yin', 'yout', 'auto', 'vreset']) controls[key] = find(`#cScope [data-c=${key}]`);
      for (const axis of ['x', 'y']) controls[axis] = find(`#cScope [data-zoom=${axis}]`);
      for (const [i, block] of blocks.entries()) {
        const key = 'v' + (i + 1);
        const device = block.querySelectorAll('.channel-device :is(input, button, select)');
        check(device.length === 6 && [...device].every(el => el.disabled), key + ' device controls not gated');
        for (const [j, el] of device.entries()) controls[key + ' device ' + j] = el;
        controls[key] = find(`[data-yoff=${key}]`);
        for (const dir of ['-1', '1']) controls[key + ':' + dir] = find(`[data-vk=${key}][data-vd="${dir}"]`);
        for (const name of [key, key + ':-1', key + ':1']) check(block.contains(controls[name]), name + ' in wrong channel');
        if (innerWidth >= 1100) check(controls[key].getBoundingClientRect().width >= 120, key + ' zero slider too short');
      }
      if (innerWidth >= 900) {
        for (const id of ['position', 'x', 'y']) check(controls[id].getBoundingClientRect().width >= 150, id + ' track too short');
      }
      const rect = el => el.getBoundingClientRect();
      const baseline = {};
      async function inspect(stage) {
        await settle();
        const boxes = { plot: rect(chart.u.root), cursors: rect(chart.cs), time: rect(find('#cScope [data-co=xr]')) };
        for (const [name, el] of Object.entries(controls)) {
          check(el.isConnected, stage + ' replaced ' + name);
          const r = boxes[name] = rect(el);
          const pos = [r.x, r.y, r.width, r.height].join();
          baseline[name] ??= pos;
          check(pos === baseline[name], `${stage} moved ${name} from ${baseline[name]} to ${pos}`);
        }
        for (const [i, block] of blocks.entries()) {
          check(block.isConnected, stage + ' replaced channel ' + (i + 1));
          boxes['V/div ' + i] = rect(block.querySelector('.yvc .mono'));
          boxes['first row ' + i] = rect(block.querySelector('.mr'));
        }
        const entries = Object.entries(boxes), bounds = rect(scope);
        for (const [i, [name, a]] of entries.entries()) {
          check(a.width && a.height && a.left >= Math.max(0, bounds.left) - 1 && a.right <= Math.min(innerWidth, bounds.right) + 1,
            `${stage} hidden or overflowing ${name} at ${a.left}…${a.right}`);
          for (const [other, b] of entries.slice(i + 1)) {
            // uPlot uses integer clientHeight, while 46vh can end on a fractional pixel.
            const tolerance = name === 'plot' && other === 'cursors' ? 0.5 : 0;
            check(a.right <= b.left || b.right <= a.left || a.bottom <= b.top + tolerance || b.bottom <= a.top,
              `${stage} ${name} overlaps ${other}`);
          }
        }
      }
      const readouts = () => blocks.map(b => b.querySelector('.yvc .mono').textContent);
      const time = () => find('#cScope [data-co=xr]').textContent;
      const readings = () => blocks.map(b => b.querySelector('.mr .mv').textContent);
      await inspect('short readings');
      const start = readouts(), shortTime = time(), shortValues = readings();
      controls.v1.focus({ preventScroll: true });
      replay(true);
      await inspect('long readings');
      check(document.activeElement === controls.v1, 'frame lost CH1 focus');
      check(time() !== shortTime && readings().every((v, i) => v !== shortValues[i]) &&
        readouts().every((v, i) => v !== start[i]), 'time or channel readouts did not update while focused');

      for (const [i, key] of ['v1', 'v2'].entries()) {
        const before = readouts(), other = controls[i ? 'v1' : 'v2'], unchanged = other.value;
        controls[key + ':-1'].click();
        await inspect(key + ' scale');
        check(readouts()[i] !== before[i] && readouts()[1 - i] === before[1 - i], key + ' scale independence');
        const slider = controls[key], offset = i ? -2.25 : 2.25;
        slider.focus({ preventScroll: true });
        slider.value = offset;
        slider.dispatchEvent(new Event('input', { bubbles: true }));
        replay(true);
        await inspect(key + ' zero');
        check(document.activeElement === slider && slider.valueAsNumber === offset && chart.yView[key]?.off === offset &&
          other.value === unchanged, key + ' zero lost focus or changed the other channel');
      }
      for (const axis of ['x', 'y']) {
        const slider = controls[axis], other = controls[axis === 'x' ? 'y' : 'x'], unchanged = other.value;
        controls[axis + 'in'].click();
        await inspect(axis + ' zoom in');
        check(slider.valueAsNumber === 2, axis + ' zoom in did not change value');
        slider.focus({ preventScroll: true });
        slider.value = 50;
        slider.dispatchEvent(new Event('input', { bubbles: true }));
        replay(true);
        await inspect(axis + ' 50×');
        check(document.activeElement === slider && slider.valueAsNumber === 50 && other.value === unchanged,
          axis + ' zoom lost focus or changed the other axis');
      }
      controls.vreset.click();
      chart.setZoom('x', 3.81);
      chart.setZoom('y', 9.77);
      await inspect('fractional X and Y');
      const oldScale = readouts()[0];
      controls['v1:-1'].click();
      await inspect('fractional CH1');
      check(readouts()[0] !== oldScale, 'fractional CH1 scale did not change');
      controls.vreset.click();
      controls.auto.click();
      const fitted = chart.channelView('v1').perDiv;
      controls.v1.value = '0.5';
      controls.v1.dispatchEvent(new Event('input', { bubbles: true }));
      check(Math.abs(chart.channelView('v1').perDiv - fitted) < 1e-9, 'zero slider lost fitted scale');
      chart.setZoom('y', 5);
      chart.shiftY(0.03);
      chart.render();
      const beforeStep = chart.channelView('v1').off;
      controls['v1:-1'].click();
      check(Math.abs(chart.channelView('v1').off - beforeStep) < 1e-9, 'scale lost panned position');
      controls.vreset.click();
      await inspect('reset');
      check(controls.x.value === '1' && controls.y.value === '1', 'reset failed');
      document.activeElement.blur();
      if (innerWidth < 1080) {
        controls.v2.scrollIntoView({ block: 'center' });
        await settle();
        check(rect(controls.v2).bottom <= innerHeight, 'CH2 cannot be reached by scrolling');
      }
    });
    if (process.argv[3]) await page.screenshot({path: process.argv[3] + `/scope-${width}-${height}.png`, fullPage: true});
    console.log(`PASS ${width}×${height} scope control positions, spacing, focus and independent channel and axis updates`);
  }
  const after = await requireEmulators(base);
  assert(!after.session && !after.o2_control && !after.camera_tabs && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
  console.log('PASS no writes, camera, instrument control, sessions or page errors');
} finally {
  await browser.close();
}
