// Replay USB loss and port release in a single read-only emulator tab.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2];
assert(base, 'Usage: node tests/e2e_disconnected.mjs http://127.0.0.1:PORT');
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
    BJ.setView('o2');
    const check = (ok, message) => { if (!ok) throw new Error(message); };
    const settle = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    const meter = BJ.S.o2;
    const live = (mode, fields) => ({ ...meter, status: { ...meter.status, mode, ...fields } });
    const panel = mode => {
      const visible = ['scope', 'dmm', 'gen'].filter(m => $(m + 'Blk').offsetWidth);
      check($('o2Waiting').hidden && visible.join() === mode, 'Expected ' + mode + ', saw ' + visible);
    };
    function offline(mode, label) {
      panel(mode);
      check($('o2Badge').textContent.includes(label), 'Unexpected badge: ' + $('o2Badge').textContent);
      const enabled = document.querySelector('#pO2 :is(.ctl-dmm, .ctl-scope, .ctl-gen, .channel-device) :is(input, button, select):enabled:not(#mStatReset), ' +
        '.sc-quick .sc:enabled, #capBtn:enabled, #genQuickStop:enabled, #o2Ctl:enabled');
      check(!enabled && !BJ.S.o2Control && !$('o2Ctl').checked, 'Offline control enabled: ' + enabled?.outerHTML);
      check(BJ.charts[mode].u.root.offsetWidth, 'Hidden ' + mode + ' plot');
    }

    const { scope, dmm } = BJ.charts;
    const settings = { running: true, ch1_enabled: true, ch2_enabled: false, timebase: '200U', ch1_vdiv: '500M' };
    const o2 = live('SCOPE', { scope: settings, scope_state: null });
    BJ.emit('state', { ...state, o2, o2_control: true });
    const t = Array.from({ length: 121 }, (_, i) => i * 0.00002);
    const v = t.map((_, i) => Math.sin(i / 3));
    BJ.emit('scope', { scope: { ok: true, settings, channels: { ch1: { t, v } } } });
    scope.setZoom('x', 3);
    await settle();
    const range = () => [scope.u.scales.x.min, scope.u.scales.x.max].join();
    const geometry = () => ['modeRow','scopeBlk','cScope','measPanel','selTb','selV1','selV2','capBtn'].map(id => {
      const r = $(id).getBoundingClientRect();
      return [r.x,r.y,r.width,r.height].join();
    }).join('|');
    const before = range(), positions = geometry();
    check(!$('selTb').disabled && Math.abs(scope.zoomFactor() - 3) < 1e-6, 'Live scope setup failed');
    // clear_scope can arrive ahead of the control reset and failed USB poll.
    BJ.emit('scope', { scope: { ok: false, error: 'no_scope' } });
    BJ.emit('state', { ...state, o2 });
    BJ.emit('o2', { o2: { connected: false, error: 'disconnected', link: meter.link } });
    await settle();
    offline('scope', 'Disconnected');
    check(geometry() === positions, 'Disconnect shifted controls');
    check(!$('o2Link').offsetWidth, 'Link options cover controls');
    $('o2Badge').click();
    check($('o2Link').offsetWidth && geometry() === positions, 'Connection options inaccessible or shifting layout');
    $('o2Badge').click();
    check(range() === before && scope.u.data[1].join() === v.join(), 'Lost scope waveform or zoom');
    scope.vs.querySelector('[data-c=xin]').click();
    await settle();
    check(range() !== before && scope.u.data[1].join() === v.join(), 'Offline zoom failed');

    const now = Date.now() / 1000;
    const rows = [1, 3, 2].map((v, i) => [now - 8 + i * 2, v, 'V', 'DCV', false, 'OK']);
    BJ.emit('state', { ...state, o2: live('DMM'), history: { dps: [], dmm: rows } });
    panel('dmm');
    const link = { ...meter.link, released: true };
    BJ.emit('state', { ...state, o2: { connected: false, error: 'released' }, link: { ...state.link, o2: link } });
    BJ.emit('o2', { o2: { connected: false, error: 'not_connected', link } });
    // A normal timer repaint after a minute must still show the old samples.
    const clock = Date.now;
    Date.now = () => clock() + 120000;
    try { dmm.render(); await settle(); } finally { Date.now = clock; }
    offline('dmm', 'Released');
    const x = dmm.u.scales.x;
    check(dmm.u.data[1].join() === '1,3,2' && x.min <= rows[0][0] && x.max >= rows[2][0], 'DMM history left the plot');
    document.querySelector('#modeRow [data-mode=scope]').click();
    await settle();
    offline('scope', 'Released');
    check(scope.u.data[1].join() === v.join(), 'Cross-mode review lost the last frame');
    BJ.emit('o2', { o2: live('GEN', { gen: { running: false, freq_hz: 731 } }) });
    panel('gen');
    check($('genHz').textContent === '731 Hz' && !/Disconnected|Released/.test($('o2Badge').textContent), 'Stale reconnect');
  }, initial);
  const after = await requireEmulators(base);
  assert(!after.session && !after.o2_control && !after.camera_tabs && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
  console.log('PASS disconnected scope zoom, released DMM history, disabled controls and live reconnect');
} finally {
  await browser.close();
}
