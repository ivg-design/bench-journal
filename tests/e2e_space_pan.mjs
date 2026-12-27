// Browser-only pan gestures against both guarded PTY emulators.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2];
assert(base, 'Usage: node tests/e2e_space_pan.mjs http://127.0.0.1:PORT');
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
  await page.setRequestInterception(true);
  page.on('request', r => {
    if (r.method() === 'GET') return r.continue();
    writes.push(r.method() + ' ' + r.url());
    return r.abort();
  });
  await page.evaluateOnNewDocument(() => { WebSocket.prototype.send = () => {}; });
  await page.goto(base + '/?autocam=0', { waitUntil: 'networkidle0' });
  await page.waitForFunction(() => BJ.S.o2?.connected && BJ.charts.scope && BJ.charts.dmm);
  await page.evaluate(async state => {
    ws.onmessage = null;
    const settle = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    const check = (ok, message) => { if (!ok) throw new Error(message); };
    const close = (a, b, label) => check(Math.abs(a - b) < 1e-6, label + ' expected ' + b + ', got ' + a);
    const space = (type, target = document.body) => target.dispatchEvent(new KeyboardEvent(type,
      { bubbles: true, cancelable: true, key: ' ', code: 'Space' }));
    const meter = BJ.S.o2;
    const now = Date.now() / 1000;
    const times = Array.from({ length: 61 }, (_, i) => now - 60 + i);
    const history = {
      dmm: times.map((t, i) => [t, i, 'V', 'DCV', false, 'OK']),
      dps: times.map((t, i) => [t, i / 3, i / 12, i * i / 36]),
    };
    for (const id of ['scope', 'dmm', 'dps']) {
      BJ.setView(id === 'dps' ? 'dps' : 'o2');
      const chart = BJ.charts[id], u = chart.u;
      const settings = { running: true, ch1_enabled: true, ch2_enabled: true, timebase: '1S', ch1_vdiv: '1V', ch2_vdiv: '2V' };
      const mode = id === 'scope' ? 'SCOPE' : 'DMM';
      BJ.emit('state', { ...state, history, o2: { ...meter, status: { ...meter.status, mode, scope: settings, scope_state: null } } });
      if (id === 'scope') {
        const t = times.map((_, i) => i / 5);
        BJ.emit('scope', { scope: { ok: true, settings, channels: {
          ch1: { t, v: t.map(Math.sin) }, ch2: { t, v: t.map(Math.cos) },
        } } });
      }
      const device = id === 'dps' ? 'dps' : 'o2';
      BJ.emit(device, { [device]: { connected: false, error: 'disconnected', link: state[device].link } });
      chart.resetView();
      await settle();
      const over = u.over;
      const keys = id === 'scope' ? ['v1', 'v2'] : id === 'dps' ? ['V', 'A'] : ['y'];
      const bounds = () => Object.fromEntries(['x', ...keys].map(k => [k, [u.scales[k].min, u.scales[k].max]]));
      over.parentElement.closest('.plot').dispatchEvent(new MouseEvent('mouseenter'));
      for (const control of [chart.vs.querySelector('input'), chart.tb.querySelector('button')]) {
        control.focus();
        check(space('keydown', control) && over.style.cursor !== 'grab', id + ' stole focused Space');
        space('keyup', control);
        control.blur();
      }
      for (const factor of [1, 4]) {
        chart.setZoom('x', factor);
        chart.setZoom('y', factor);
        await settle();
        const before = bounds(), r = over.getBoundingClientRect();
        check(r.width && r.height, id + ' plot hidden');
        const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
        const dx = Math.round(r.width / 8), dy = Math.round(r.height / 6);
        const mouse = (type, a = 0, b = 0, shiftKey = false) => over.dispatchEvent(new MouseEvent(type, {
          clientX: x + a, clientY: y + b, bubbles: true, cancelable: true, button: 0, shiftKey,
          buttons: type === 'mousemove' || type === 'mousedown' ? 1 : 0,
        }));
        chart.mode = 'mk';
        chart.cur.mode = 'x';
        const cursor = chart.cur.x1 = u.posToVal(x - r.left, 'x');
        check(!space('keydown') && over.style.cursor === 'grab', id + ' Space scroll or cursor');
        mouse('mousedown');
        check(over.style.cursor === 'grabbing', id + ' drag cursor');
        mouse('mousemove', dx, dy);
        await settle();
        const after = bounds();
        for (const [k, [lo, hi]] of Object.entries(before)) {
          const shift = k === 'x' ? -dx / r.width : dy / r.height;
          close(after[k][0], lo + shift * (hi - lo), id + ' ' + k + ' pan');
          close(after[k][1] - after[k][0], hi - lo, id + ' ' + k + ' span');
        }
        if (factor === 1) space('keyup');
        else window.dispatchEvent(new Event('blur'));
        mouse('mousemove', -dx, -dy);
        mouse('mouseup');
        mouse('click');
        await settle();
        check(!over.style.cursor && !chart.endPan && chart.cur.x1 === cursor &&
          JSON.stringify(bounds()) === JSON.stringify(after), id + ' stuck drag or edited cursor');
        chart.mode = null;
        chart.cur.mode = 'off';
        if (id === 'scope' && factor === 1) {
          const [first, last] = chart.fullX(), division = (last - first) / chart.o.divisions.x;
          space('keydown'); mouse('mousedown'); mouse('mousemove', r.width * 2); await settle();
          close(bounds().x[1], first + division, 'one division visible at left');
          mouse('mousemove', -r.width * 2); mouse('mouseup'); space('keyup'); await settle();
          close(bounds().x[0], last - division, 'one division visible at right');
        }
        if (id === 'scope' && factor === 4) {
          space('keydown'); mouse('mousedown'); mouse('mousemove', r.width * 2, -dy);
          mouse('mouseup'); check(over.style.cursor === 'grab', 'mouseup lost Space');
          space('keyup'); await settle();
          close(bounds().x[0], chart.fullX()[0], 'scope left boundary');
          const oldY = bounds().v1[0];
          mouse('mousedown', 0, 0, true); mouse('mousemove', -dx, dy, true); mouse('mouseup');
          await settle();
          check(bounds().x[0] > chart.fullX()[0], 'Shift pan failed');
          close(bounds().v1[0], oldY, 'Shift pan moved Y');
        }
        chart.resetView();
        await settle();
        check(!chart.xRange && !Object.keys(chart.yPan).length && !Object.keys(chart.panRanges).length, 'reset failed');
      }
      chart.plotEl.dispatchEvent(new MouseEvent('mouseleave'));
    }
  }, initial);
  const after = await requireEmulators(base);
  assert(!after.session && !after.o2_control && !after.camera_tabs && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
  console.log('PASS scope, DMM and DPS offline Space pan, 1× and zoomed, cursor and shortcut handling, zero writes');
} finally {
  await browser.close();
}
