// Measure rendered controls in an isolated, read-only emulator tab.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2];
assert(base, 'Usage: node tests/e2e_control_sizes.mjs http://127.0.0.1:PORT');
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
  await page.waitForFunction(() => BJ.S.o2?.connected && BJ.charts.scope && BJ.charts.dmm && BJ.S.ckDef);
  const failures = await page.evaluate(async state => {
    ws.onmessage = null;
    const problems = new Set();
    const targets = 'button, select, input, label:has(input[type=checkbox]), .pill, .badge, .count, .chip-mini, .src, .untested, .timeline .ty, #continuity strong, #genOutput, .vstrip .mini';
    async function measure(view, required, root = document) {
      await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      if (!root.querySelector(required)?.offsetWidth) throw new Error(view + ' missing ' + required);
      for (const el of root.querySelectorAll(targets)) {
        if (!el.getClientRects().length || el.closest('#compSrc')) continue;
        const { width, height } = el.getBoundingClientRect();
        // Measurement rows may expand. Icon buttons can be wider than their glyph.
        const smallIcon = el.matches('.icon, .tools button, #calDel, .axis-zoom button, .st, .colors button, input[type=checkbox]') && width < 34;
        const validHeight = el.matches('.mrow') ? height >= 34 : height === 34;
        if (validHeight && !smallIcon) continue;
        const name = el.id ? '#' + el.id : el.getAttribute('aria-label') || el.title || el.textContent.trim().slice(0, 35);
        problems.add(view + ' ' + el.localName + ' ' + name + ' ' + width + '×' + height);
      }
    }
    for (const [mode, control] of [['SCOPE', '#selTb'], ['DMM', '#mHold'], ['GEN', '#genFreq']]) {
      const o2 = { ...state.o2, status: { ...state.o2.status, mode } };
      BJ.emit('state', { ...state, o2 });
      BJ.setView('all');
      await measure('all/' + mode, '#' + mode.toLowerCase() + 'Blk');
      BJ.setView('o2');
      await measure(mode, control);
      if (mode === 'SCOPE') {
        BJ.emit('chart_cursor', { chart: 'scope', cursor: {mode:'xy'} });
        BJ.charts.scope.renderStrips();
        await measure('cursors', '#cScope [data-ci=x1]');
      }
    }
    for (const [view, control] of [['dps', '#inBright'], ['comp', '#compMain'], ['cam', '#camRes']]) {
      BJ.setView(view);
      await measure(view, control);
    }
    BJ.cam.calPanel.open('grid');
    const fields = { grid: '#cpCols', ruler: '#cpBand', two: '#cpLen', preset: '#cpPreset', check: '#cpTrue' };
    for (const [tab, field] of Object.entries(fields)) {
      document.querySelector('#calTabs [data-ct=' + tab + ']').click();
      await measure('calibration/' + tab, field, $('calPanel'));
    }
    BJ.cam.calPanel.close();
    BJ.camMenu.open(5, 5, [{o: {kind:'line', label:'test', points:[[0,0],[1,1]]}}]);
    await measure('overlay menu', '.colors button', document.querySelector('.ctxmenu'));
    document.dispatchEvent(new KeyboardEvent('keydown', { key:'Escape' }));
    BJ.setView('all');
    for (const kind of ['dps', 'o2']) {
      BJ.emit(kind, { [kind]: { connected: false, error: 'not_connected', link: state.link[kind] } });
      $(kind + 'Badge').click();
      await measure(kind + ' link', '[data-lk=connect]', $(kind + 'Link'));
      $(kind + 'Link').hidePopover();
    }
    BJ.setDrawer(true, 'tl');
    BJ.S.session = { id: 'size-test', counts: { events: 0 } };
    BJ.emit('event', { event: { type: 'note', text: 'Sample', t: new Date().toISOString(), source: 'ui', seq: 1 } });
    await measure('timeline', '.remove-entry', $('drawer'));
    BJ.setDrawer(true, 'ck');
    $('ckBody').querySelector('[data-open]').click();
    for (const section of $('ckBody').querySelectorAll('details')) section.open = true;
    await measure('checklist', 'input[data-done]', $('drawer'));
    BJ.S.session = null;
    BJ.setDrawer(true, 'sy');
    BJ.emit('sync', { info: { project: null } });
    await measure('sync', '#syInc input', $('drawer'));
    BJ.setDrawer(false);
    for (const id of ['onDlg', 'txtDlg', 'screenPreview']) {
      $(id).showModal();
      await measure(id, 'button', $(id));
      $(id).close();
    }
    return [...problems];
  }, initial);
  assert.deepEqual(failures, []);
  // Reserve the desktop window actions too. A hidden release button or a
  // wrapped status label must not move another control after a disconnect.
  await page.evaluate(() => {
    BJ.setView('all');
    document.querySelectorAll('[data-popout]').forEach(button => button.hidden = false);
  });
  for (const width of [1440, 1251, 1100, 1081, 820, 390, 320]) {
    await page.setViewport({ width, height: width === 1100 ? 700 : 900 });
    const result = await page.evaluate(async state => {
      const ids = ['dpsBadge', 'dpsOut', 'dpsMode', 'dpsProt', 'onBtn', 'offBtn', 'o2Badge', 'modeRow', 'o2Ctl', 'screenBtn'];
      const boxes = () => ids.map(id => {
        const { x, y, width, height } = $(id).getBoundingClientRect();
        return [x, y, width, height];
      });
      const settle = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      for (const kind of ['dps', 'o2']) BJ.emit(kind, { [kind]: state[kind], replay: true });
      await settle();
      const before = boxes();
      const accessible = innerWidth <= 1080 || $('offBtn').getBoundingClientRect().bottom <= $('pDps').getBoundingClientRect().bottom;
      for (const kind of ['dps', 'o2']) {
        BJ.emit(kind, { [kind]: { connected: false, error: 'not_connected', link: state.link[kind] } });
      }
      await settle();
      const readable = ['o2Badge','dpsBadge'].every(id => $(id).scrollWidth <= $(id).clientWidth);
      return { before, after: boxes(), accessible, readable };
    }, initial);
    assert(result.accessible && result.readable, 'Output Off or connection badge clipped at ' + width);
    assert.deepEqual(result.after, result.before, 'Controls moved on disconnect at ' + width);
  }
  const after = await requireEmulators(base);
  assert(!after.session && !after.sync.project && !after.o2_control && !after.camera_tabs && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
  console.log('PASS 34px controls across views, instrument modes, calibration, links, journal and dialogs');
  console.log('PASS offline header stability at seven widths and desktop Output Off access');
} finally {
  await browser.close();
}
