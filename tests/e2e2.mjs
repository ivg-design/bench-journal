// Bench Journal v2 end-to-end test: headless Chrome (fake camera) against the test server, whose direct
// drivers are connected to the pty EMULATORS (tests/emus_up.sh). Aborts unless both links are on /dev/ttys* ptys.
// Usage: node tests/e2e2.mjs [baseURL] [shotsDir]
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { requireEmulators } from './require_emulators.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(HERE, 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
const BASE = process.argv[2] || 'http://127.0.0.1:8788';
const s0 = await requireEmulators(BASE);
const OUT = process.argv[3] || path.join(HERE, 'run', 'shots2');
fs.mkdirSync(OUT, { recursive: true });
const PY = path.join(HERE, '..', '.venv', 'bin', 'python');
let pass = 0, fail = 0, page;
const log = (...a) => console.log(...a);
function check(name, cond, detail = '') { if (cond) { pass++; log(`  PASS ${name}${detail ? ' — ' + detail : ''}`); } else { fail++; log(`  FAIL ${name}${detail ? ' — ' + detail : ''}`); } }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function api(p, body, method = 'POST') {
  const r = await fetch(BASE + p, { method, headers: { 'Content-Type': 'application/json', 'X-Author': 'agent' }, body: body ? JSON.stringify({ author: 'agent', ...body }) : undefined });
  const ct = r.headers.get('content-type') || '';
  return ct.includes('json') ? r.json() : { ok: r.ok, buf: Buffer.from(await r.arrayBuffer()), headers: r.headers };
}
const state = () => api('/api/state', null, 'GET');
const near = (a, b, tol) => Math.abs(a - b) <= tol;
// A write is confirmed in its own reply; the shared state follows with the next 0.5 s poll. Wait for it (up to ms)
// instead of sleeping a fixed time, so a busy machine cannot fail the run. Returns the last DPS status seen.
const dpsUntil = async (pred, ms = 8000) => { const t0 = Date.now(); for (;;) { const d = (await state()).dps.status || {}; let ok = false; try { ok = !!pred(d); } catch (e) { ok = false; } if (ok || Date.now() - t0 > ms) return d; await sleep(100); } };

// ---------------------------------------------------------------- safety precheck
log('== precheck: direct drivers on pty emulators only');
const dpsPort = s0.dps.status && s0.dps.status.port, o2Port = s0.o2.status && s0.o2.status.port;
log(`  dps: connected=${s0.dps.connected} port=${dpsPort} emulator=${s0.dps.status && s0.dps.status.emulator} link=${s0.link.dps.mode}`);
log(`  o2:  connected=${s0.o2.connected} port=${o2Port} simulated=${s0.o2.status && s0.o2.status.app && s0.o2.status.app.simulated} link=${s0.link.o2.mode}`);
if (!(s0.dps.connected && /^\/dev\/ttys\d+$/.test(dpsPort) && s0.dps.status.emulator && s0.link.dps.mode === 'direct')) { log('ABORT: DPS is not the direct driver on a pty emulator'); process.exit(2); }
if (!(s0.o2.connected && /^\/dev\/ttys\d+$/.test(o2Port) && s0.link.o2.mode === 'direct')) { log('ABORT: 2C23T is not the direct driver on a pty emulator'); process.exit(2); }
const ioreg = execFileSync('/usr/sbin/ioreg', ['-p', 'IOUSB', '-l', '-w0'], { encoding: 'utf8' });
log(`  USB 2E3C devices attached: ${/"idVendor" = 11836/.test(ioreg) ? 'YES (tests stay on the ptys above)' : 'none'}`);
const apps = execFileSync('/bin/sh', ['-c', 'pgrep -fl "DPS-150 Control|Open2C23T-Oscilloscope" || true'], { encoding: 'utf8' }).trim();
check('original apps not running (direct control only)', apps === '', apps || 'none');

const browser = await puppeteer.launch({
  executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new',
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run', '--hide-scrollbars'],
  defaultViewport: { width: 1440, height: 900, deviceScaleFactor: 2 },
});
page = await browser.newPage();
const errs = [];
page.on('pageerror', (e) => errs.push(String(e)));
page.on('console', (m) => { if (m.type() === 'error' && !/status of 40[349]/.test(m.text())) errs.push(m.text()); });
page.on('dialog', (d) => d.accept());
const ev = (fn, ...a) => page.evaluate(fn, ...a);
const txt = (sel) => page.$eval(sel, (e) => e.textContent.trim()).catch(() => '');
async function waitFor(fn, ms = 8000, ...a) { const t0 = Date.now(); while (Date.now() - t0 < ms) { if (await ev(fn, ...a).catch(() => false)) return true; await sleep(150); } return false; }
const shot = async (name) => { const p = path.join(OUT, name); await page.screenshot({ path: p }); log(`  screenshot ${p}`); };
async function fitReport() {
  return ev(() => ({
    docH: document.documentElement.scrollHeight, winH: innerHeight, docW: document.documentElement.scrollWidth, winW: innerWidth,
    panels: [...document.querySelectorAll('.panel')].filter((e) => e.offsetParent).map((e) => ({ id: e.id, over: e.scrollHeight - e.clientHeight, h: e.clientHeight })),
    plots: [...document.querySelectorAll('.chartbox .plot')].filter((e) => e.offsetParent).map((e) => [e.closest('.chartbox').id, Math.round(e.clientWidth), Math.round(e.clientHeight)]),
    uplotMatch: [...document.querySelectorAll('.chartbox .plot')].filter((e) => e.offsetParent).every((e) => { const u = e.querySelector('.uplot'); return u && Math.abs(u.offsetWidth - e.clientWidth) <= 2 && Math.abs(u.offsetHeight - e.clientHeight) <= 2; }),
    video: (() => { const v = document.getElementById('camView'); return v && v.offsetParent ? [v.clientWidth, v.clientHeight] : null; })(),
  }));
}
function fitOk(f, needVideo = true) {
  return f.docH <= f.winH && f.docW <= f.winW && f.panels.every((p) => p.over <= 1) && f.plots.every((p) => p[1] >= 80 && p[2] >= 50) && f.uplotMatch && (!needVideo || (f.video && f.video[0] > 150 && f.video[1] > 90));
}
function microscopeHeaderFits() {
  const head = document.querySelector('#pCam .ph'), pop = head.querySelector('.popout');
  const hidden = pop.hidden, label = $('calChip').textContent;
  try {
    pop.hidden = false; // include the desktop-only window action in the browser layout check
    const x = $('snapBtn').getBoundingClientRect().left;
    $('calChip').textContent = 'long calibration warning '.repeat(10);
    const [title, snap, rec, out, focus] = ['h2', '#snapBtn', '#recBtn', '.popout', '.focus'].map(s => head.querySelector(s).getBoundingClientRect());
    return [snap, rec, out, focus].every(r => Math.abs(r.top + r.height / 2 - title.top - title.height / 2) < 1)
      && snap.left === x && snap.right <= rec.left && out.left - rec.right >= 12 && out.right <= focus.left
      && head.scrollWidth <= head.clientWidth + 1;
  } finally {
    pop.hidden = hidden;
    $('calChip').textContent = label;
  }
}

try {
  await page.goto(BASE + '/?autocam=1', { waitUntil: 'networkidle0' });
  check('camera live (fake device)', await waitFor(() => /×/.test(document.getElementById('camBadge').textContent), 10000), await txt('#camBadge'));
  await api('/api/session/start', { name: 'e2e2 bench' });
  await waitFor(() => document.getElementById('sessBtn').textContent === 'Stop');
  await sleep(1500);
  check('replayed state does not double-count instrument readings', await ev(() => {
    const { dps, o2, o2Control, session, link, frame, recording } = BJ.S;
    const before = [BJ.hist.dps.length, BJ.hist.dmm.length, $('mStats').textContent];
    BJ.emit('state', { dps, o2, o2_control: o2Control, session, link, frame, recording });
    return before[0] === BJ.hist.dps.length && before[1] === BJ.hist.dmm.length && before[2] === $('mStats').textContent;
  }));

  // ============================================================ layout
  check('full wordmark loaded and visible', await ev(() => $('wordmark').naturalWidth > 0 && $('wordmark').clientHeight >= 16));
  for (const solo of ['dps', 'o2']) {
    const popout = await browser.newPage();
    await popout.setViewport({ width: 640, height: 480 });
    await popout.goto(BASE + '/?solo=' + solo, { waitUntil: 'networkidle0' });
    await sleep(650);
    check(solo + ' pop-out uses full width, leaves microscope alone and keeps OFF reachable', await popout.evaluate(() => {
      const panel = document.querySelector('.panel.focused');
      return panel.clientWidth > 590 && panel.scrollWidth <= panel.clientWidth + 1 && !BJ.cam.live()
        && (BJ.solo !== 'dps' || $('offBtn').getBoundingClientRect().bottom < innerHeight);
    }));
    await popout.close();
  }
  log('\n== layout: All fits at desktop window sizes, Focus fills');
  for (const [w, h, dsf] of [[1100, 700, 1], [1440, 900, 2], [1728, 1117, 2], [2560, 1440, 1]]) {
    await page.setViewport({ width: w, height: h, deviceScaleFactor: dsf });
    await ev(() => BJ.setView('all')); await sleep(900);
    check(`Microscope capture and window controls share the header at ${w}×${h}`, await ev(microscopeHeaderFits));
    const f = await fitReport();
    check(`All fits ${w}×${h}`, fitOk(f), `doc ${f.docW}×${f.docH}, panels ${f.panels.map((p) => p.id + ':' + p.h + (p.over > 1 ? '+' + p.over : '')).join(' ')}, plots ${f.plots.map((p) => p[0] + ' ' + p[1] + '×' + p[2]).join(', ')}, video ${f.video}`);
    await shot(`all-${w}x${h}.png`);
  }
  for (const [width, height, keys] of [[1100, 700, false], [1440, 900, true]]) {
    await page.setViewport({ width, height, deviceScaleFactor: keys ? 2 : 1 });
    for (const [k, view, id] of [['1', 'dps', 'pDps'], ['2', 'o2', 'pO2'], ['3', 'cam', 'pCam']]) {
      if (keys) await page.keyboard.press(k);
      else await page.click(`#views [data-view="${view}"]`);
      await sleep(700);
      const st = await ev((id) => {
        const stage = $('stage'), style = getComputedStyle(stage), panel = $(id);
        return {
          focus: document.body.classList.contains('mode-focus') && panel.classList.contains('focused'),
          shown: [...document.querySelectorAll('.panel')].filter((p) => p.offsetParent).map((p) => p.id),
          pressed: [...document.querySelectorAll('#views [aria-pressed=true]')].map((b) => b.dataset.view),
          previews: document.querySelectorAll('#rail, [data-tile], #tDps, #tO2, #tCam').length,
          width: panel.getBoundingClientRect().width,
          available: stage.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
        };
      }, id);
      check(`${keys ? 'key ' + k : 'top switcher'} focuses ${id} at full width without previews (${width}×${height})`,
        st.focus && st.shown.join() === id && st.pressed.join() === view && st.previews === 0 && near(st.width, st.available, 1), JSON.stringify(st));
      if (id === 'pCam') {
        const sizes = await ev(() => {
          const controls = ['snapBtn', 'recBtn', 'camSel', 'calSel', 'calUse', 'calDel', 'calOpen', 'calCheckBtn'];
          return controls.map(name => $(name).getBoundingClientRect().height);
        });
        check('Camera and calibration controls match the 34px icons', sizes.every(n => n === 34), sizes.join(', '));
        check('Scrollable panels use the brand accent', await ev(() =>
          getComputedStyle($('calSel').closest('.panel')).scrollbarColor.startsWith('rgb(227, 160, 58)')));
      }
      if (keys) {
        const f = await fitReport();
        check(`focus ${id} fits 1440×900`, fitOk(f, id === 'pCam'), `panel over ${f.panels.map((p) => p.over)}; plots ${f.plots.map((p) => p[1] + '×' + p[2]).join(', ')}`);
      }
    }
    if (keys) await page.keyboard.press('Escape');
    else await page.click('#views [data-view=all]');
    check(`${keys ? 'Esc' : 'All button'} returns to All`, await ev(() => document.body.classList.contains('mode-all')
      && !!document.querySelector('#views [data-view=all][aria-pressed=true]') && [...document.querySelectorAll('.panel')].filter((p) => p.offsetParent).length === 3));
  }
  await page.keyboard.press('2'); await sleep(300);
  await page.reload({ waitUntil: 'networkidle0' }); await sleep(1500);
  check('layout remembered after reload', await ev(() => document.getElementById('pO2').classList.contains('focused')));
  const before = await ev(() => document.getElementById('pO2').getBoundingClientRect().width);
  await page.keyboard.press('j'); await sleep(400);
  const after = await ev(() => ({ w: document.getElementById('pO2').getBoundingClientRect().width, open: !document.getElementById('drawer').hidden }));
  check('layout and drawer announce active controls', await ev(() => document.querySelector('#views [aria-pressed=true]')?.dataset.view === 'o2'
    && $('drawerBtn').getAttribute('aria-expanded') === 'true' && document.querySelector('[data-dtab][aria-pressed=true]')?.dataset.dtab === 'tl'));
  check('drawer opens over the instruments without resizing them', after.open && Math.abs(after.w - before) < 1, `width ${before} → ${after.w}`);
  await page.keyboard.press('j'); await page.keyboard.press('Escape'); await sleep(300);
  await waitFor(() => /×/.test(document.getElementById('camBadge').textContent), 10000);

  // ============================================================ DPS controls (emulator)
  log('\n== DPS-150 controls (direct driver → emulator)');
  await page.keyboard.press('1'); await sleep(500);
  const vset0 = (await state()).dps.status.vset;
  await ev(() => { const v = document.getElementById('inV'); v.value = '5.00'; v.dispatchEvent(new Event('input')); const i = document.getElementById('inI'); i.value = '0.300'; i.dispatchEvent(new Event('input')); });
  await page.click('#pDps [data-sp=v] [data-step="0.1"]'); await page.click('#pDps [data-sp=v] [data-step="0.01"]');
  check('steppers stage 5.11 V (pending, not sent)', (await ev(() => document.getElementById('inV').value)) === '5.11' && /pending/.test(await txt('#spPending')) && (await state()).dps.status.vset === vset0, await txt('#spPending'));
  await page.click('#setBtn');
  let d = await dpsUntil((x) => near(x.vset, 5.11, 1e-3) && near(x.iset, 0.3, 1e-4));
  check('Apply → read-back 5.11 V / 0.3 A', near(d.vset, 5.11, 1e-3) && near(d.iset, 0.3, 1e-4), await txt('#dpsMsg'));
  await ev(() => { const v = document.getElementById('inV'); v.value = '25'; v.dispatchEvent(new Event('input')); }); await page.click('#setBtn'); await sleep(500);
  check('25 V refused verbatim (server guard)', (await txt('#dpsMsg')) === 'guard_v: V 25.000 > 20.0 V: always refused', await txt('#dpsMsg'));
  await page.click('#presets [data-pn="2"]'); await sleep(200);
  check('preset M2 loads into the fields only', (await ev(() => document.getElementById('inV').value)) === '5.00' && near((await state()).dps.status.vset, 5.11, 1e-3));
  await page.click('#setBtn');
  d = await dpsUntil((x) => near(x.vset, 5.0, 1e-3));
  check('preset M2 applied', near(d.vset, 5.0, 1e-3), `vset ${d.vset}`);
  await ev(() => { const v = document.getElementById('inV'); v.value = '3.30'; v.dispatchEvent(new Event('input')); const i = document.getElementById('inI'); i.value = '0.250'; i.dispatchEvent(new Event('input')); });
  await page.keyboard.down('Alt'); await page.click('#presets [data-pn="6"]'); await page.keyboard.up('Alt');
  d = await dpsUntil((x) => { const m = x.presets.find((q) => q.n === 6); return m.v === 3.3 && m.i === 0.25; });
  check('⌥-click saves V/I into M6', d.presets.find((p) => p.n === 6).v === 3.3 && d.presets.find((p) => p.n === 6).i === 0.25, JSON.stringify(d.presets.find((p) => p.n === 6)));
  await ev(() => { document.getElementById('pi-opp').value = '25.5'; }); await page.click('[data-prot=opp]');
  d = await dpsUntil((x) => x.opp === 25.5);
  check('OPP written 25.5 W', d.opp === 25.5, await txt('#pc-opp'));
  await ev(() => { document.getElementById('pi-otp').value = '120'; }); await page.click('[data-prot=otp]'); await sleep(400);
  check('OTP 120 refused (range ≤ 100)', /range: otp must be in \(0, 100/.test(await txt('#dpsMsg')), await txt('#dpsMsg'));
  const met0 = (await state()).dps.status.metering;
  await page.click('#meterBtn');
  d = await dpsUntil((x) => x.metering === !met0);
  check(`Ah/Wh counter toggled (${met0 ? 'on → off' : 'off → on'})`, d.metering === !met0, await txt('#dAh'));
  if (met0) { await page.click('#meterBtn'); await dpsUntil((x) => x.metering === true); }
  await ev(() => { const b = document.getElementById('inBright'); b.value = '6'; b.dispatchEvent(new Event('change')); });
  d = await dpsUntil((x) => x.brightness === 6);
  check('brightness 6', d.brightness === 6);
  // two-step ON / OFF
  await ev(() => { const v = document.getElementById('inV'); v.value = '5.10'; v.dispatchEvent(new Event('input')); const i = document.getElementById('inI'); i.value = '0.300'; i.dispatchEvent(new Event('input')); });
  await page.click('#setBtn'); await dpsUntil((x) => near(x.vset, 5.1, 1e-3) && near(x.iset, 0.3, 1e-4));
  await page.click('#onBtn'); await page.waitForSelector('#onDlg[open]');
  check('ON dialog shows read-back 5.10 V / 0.300 A and EMULATOR', (await txt('#cV')) === '5.10' && (await txt('#cI')) === '0.300' && /EMULATOR/.test(await txt('#cMeta')));
  await page.click('#cOk');   // two-step ON: fresh read-back, ON, read back again (about 2 s on the emulator)
  d = await dpsUntil((x) => x.output === 'RUN', 12000);
  check('output ON (emulator)', d.output === 'RUN', await txt('#dpsMsg'));
  const reuse = await api('/api/dps/on', { token: 'stale' });
  check('ON without a fresh token refused', reuse.error === 'no_confirmation');
  await sleep(2500);
  await shot('focus-dps-on.png');
  await page.click('#offBtn');
  d = await dpsUntil((x) => x.output === 'STOP');
  check('OUTPUT OFF', d.output === 'STOP');

  // ============================================================ 2C23T controls (emulator)
  log('\n== 2C23T controls (direct driver → emulator)');
  await page.keyboard.press('2'); await sleep(500);
  check('controls disabled while read-only', await ev(() => document.querySelector('#dmmFuncs [data-func=RES]').disabled && document.getElementById('selTb').disabled));
  check('server refuses writes while read-only', (await api('/api/o2/scope', { what: 'run' })).error === 'read_only');
  await page.click('#o2Ctl'); await sleep(500);
  await page.click('#dmmFuncs [data-func=RES]');
  check('DMM function → RES (Ω)', await waitFor(() => document.getElementById('mUnit').textContent === 'Ω', 8000), `${await txt('#mVal')} ${await txt('#mUnit')}`);
  await page.click('#mRel'); await sleep(1200);
  check('REL on', (await state()).o2.status.dmm_state.rel === true, await txt('#mFlags'));
  await page.click('#mRel'); await page.click('#mHold'); await sleep(1200);
  check('HOLD on', (await state()).o2.status.dmm_state.hold === true);
  await page.click('#mHold'); await sleep(500);
  await page.click('#dmmFuncs [data-func=DCV]'); await sleep(1500);
  check('min/avg/max shown', /min .* avg .* max/.test(await txt('#mStats')), await txt('#mStats'));
  await page.click('#modeRow [data-mode=scope]');
  check('mode → SCOPE', await waitFor(() => document.body.dataset.o2mode === 'SCOPE', 15000));
  await waitFor(() => /TB /.test(document.getElementById('scInfo').textContent), 8000);
  // Timebase and V/div are changed with step commands only. Picking a value steps the device to it; the label is the device's own.
  const scopeUntil = async (pred, ms = 12000) => { const t0 = Date.now(); for (;;) { const x = (await state()).o2.status.scope || {}; if (pred(x) || Date.now() - t0 > ms) return x; await sleep(150); } };
  const pick = (id, v) => ev(([id, v]) => { const s = document.getElementById(id); s.value = String(v); s.dispatchEvent(new Event('change')); }, [id, v]);
  await pick('selTb', 5e6); let sco = await scopeUntil((x) => x.timebase === '5M');
  check('timebase select → 5 ms, reached by stepping', sco.timebase === '5M', sco.timebase);
  await page.click('.ctl-scope [data-sc=tb][data-v="+"]'); sco = await scopeUntil((x) => x.timebase === '10M');
  check('TB + → one step up (10 ms)', sco.timebase === '10M', sco.timebase);
  await page.click('.ctl-scope [data-sc=tb][data-v="-"]'); await scopeUntil((x) => x.timebase === '5M');
  await pick('selTb', 1e6); sco = await scopeUntil((x) => x.timebase === '1M');
  check('timebase select back to 1 ms; the select shows the device label', sco.timebase === '1M' && (await ev(() => document.getElementById('selTb').selectedOptions[0].textContent)) === '1 ms', sco.timebase);
  await pick('selV1', 2000); sco = await scopeUntil((x) => x.ch1_vdiv === '2V');
  check('CH1 V/div select → 2 V, then back to 1 V', sco.ch1_vdiv === '2V', sco.ch1_vdiv);
  await pick('selV1', 1000); await scopeUntil((x) => x.ch1_vdiv === '1V');
  await pick('selTb', 20e9); await sleep(400);
  check('a timebase the device does not have is refused with where it stopped', await waitFor(() => /stops at 10S/.test(document.getElementById('o2Msg').textContent), 15000), await txt('#o2Msg'));
  await pick('selTb', 1e6); await scopeUntil((x) => x.timebase === '1M');
  const en20 = (await state()).o2.status.scope_state.en2;
  await page.click('#en2'); await sleep(1200);
  let ss = (await state()).o2.status.scope_state;
  if (en20) { await page.click('#en2'); await sleep(1200); ss = (await state()).o2.status.scope_state; }
  check('CH1 1 V/div, CH2 enable toggles', ss.vdiv1 === 5 && ss.en2 === true, JSON.stringify(ss));
  await page.click('[data-coup="1"][data-dc="0"]'); await sleep(1000);
  check('CH1 AC coupling', (await state()).o2.status.scope_state.coup1 === false);
  await page.click('[data-coup="1"][data-dc="1"]'); await sleep(800);
  await ev(() => { const s = document.getElementById('trLevel'); s.value = '150'; s.dispatchEvent(new Event('change')); }); await sleep(1000);
  await page.click('[data-edge="1"]'); await sleep(1000);
  ss = (await state()).o2.status.scope_state;
  check('trigger level 150 (raw), falling edge', ss.trigLevel === 150 && ss.trigEdge === 1, await txt('#trLevelV'));
  await page.click('.ctl-scope [data-sc=single]'); await sleep(1000);
  check('Single → trigger mode SNGL', (await state()).o2.status.scope_state.trigMode === 2);
  await page.click('.ctl-scope [data-sc=run]'); await sleep(300);
  await ev(() => { const s = document.getElementById('trMode'); s.value = '0'; s.dispatchEvent(new Event('change')); }); await sleep(2500);
  const sc = await ev(() => { const f = BJ.charts.scope.o.frame(); return f ? { n: f[0].length, dt: f[0][1] - f[0][0] } : null; });
  const expectF = 1 / (25 * sc.dt);  // the emulator draws 25 samples per period
  let mz = await api('/api/o2/measure', null, 'GET');
  const c1 = mz.measure.ch1.calc;
  check('CH1 sine (1 V amplitude): Vpp ≈ 2 V, Vrms ≈ 0.707 V, Vavg ≈ 0', near(c1.vpp, 2, 0.1) && near(c1.vrms, 0.7071, 0.03) && near(c1.vavg, 0, 0.05), `Vpp ${c1.vpp.toFixed(3)} Vrms ${c1.vrms.toFixed(4)} Vavg ${c1.vavg.toFixed(4)}`);
  check('CH1 freq = 1/(25·dt) within 1 %, duty ≈ 50 %', near(c1.freq, expectF, expectF * 0.01) && near(c1.duty_pos, 50, 3), `f ${c1.freq.toFixed(1)} Hz (expected ${expectF.toFixed(1)}), duty ${c1.duty_pos.toFixed(1)} %, ${c1.n} samples, ${c1.cycles} cycles`);
  check('CH1 firmware values tagged separately (fw Vpp, fw freq)', mz.measure.ch1.fw.vpp === 2 && mz.measure.ch1.fw.freq === 1000);
  await page.click('#en2'); await sleep(2200);
  mz = await api('/api/o2/measure', null, 'GET');
  if (!mz.measure.ch2.enabled) { await page.click('#en2'); await sleep(2200); mz = await api('/api/o2/measure', null, 'GET'); }
  const c2 = mz.measure.ch2.calc;
  check('CH2 square (±0.5 V): Vpp ≈ 1 V, Vrms ≈ 0.5 V, duty ≈ 50 %', c2 && near(c2.vpp, 1, 0.08) && near(c2.vrms, 0.5, 0.04) && near(c2.duty_pos, 50, 6), c2 && `Vpp ${c2.vpp.toFixed(3)} Vrms ${c2.vrms.toFixed(3)} duty ${c2.duty_pos.toFixed(1)}`);
  check('CH2 rise/fall not resolvable at this sample rate → null (shown "—")', c2 && c2.rise === null && c2.fall === null);
  const panel = await ev(() => [...document.querySelectorAll('#measPanel .mblk')].map((b) => ({ hdr: [b.querySelector('header label').textContent.trim(),
    b.querySelector('header select').selectedOptions[0]?.textContent, b.querySelector('header [data-coup].on')?.textContent].join(' '), rows: [...b.querySelectorAll('.mr')].map((r) => [r.querySelector('.ml').textContent, r.querySelector('.mv').textContent, r.querySelector('.mu').textContent, r.querySelector('.ms').textContent]) })));
  check('panel: CH1 block header with V/div and coupling', /CH1\s*1 V\/div DC/.test(panel[0].hdr), panel[0].hdr);
  check('panel: fixed row order Vpp…Fall, values on fixed columns', panel[0].rows.map((r) => r[0]).join(',') === 'Vpp,Vrms,Vavg,Vmax,Vmin,Freq,Period,Duty +,Duty −,Rise,Fall', panel[0].rows.map((r) => r.join(' ')).slice(0, 3).join(' | '));
  check('panel: Vpp and Freq tagged fw, the rest calc', panel[0].rows[0][3] === 'fw' && panel[0].rows[5][3] === 'fw' && panel[0].rows[1][3] === 'calc');
  check('panel: CH2 rise shows "—"', panel[1].rows[9][1] === '—', JSON.stringify(panel[1].rows[9]));
  const colsAligned = await ev(() => { const xs = [...document.querySelectorAll('#measPanel .mblk:first-child .mr .mv')].map((e) => Math.round(e.getBoundingClientRect().right)); return xs.length === 11 && xs[0] < xs[5] &&
    new Set(xs.slice(0, 5)).size === 1 && new Set(xs.slice(5)).size === 1; });
  check('panel: value column right edges aligned', colsAligned);
  await shot('scope-focus-measurements.png');
  // a channel switched off shows "—" everywhere
  await page.click('#en2'); await sleep(2200);
  mz = await api('/api/o2/measure', null, 'GET');
  const offBlk = await ev(() => { const b = document.querySelectorAll('#measPanel .mblk')[1]; return { off: b.classList.contains('off'), vals: [...b.querySelectorAll('.mv')].map((e) => e.textContent) }; });
  check('CH2 off → enabled:false, every readout "—"', mz.measure.ch2.enabled === false && offBlk.off && offBlk.vals.every((v) => v === '—'));
  await page.click('#en2'); await sleep(2200);

  // ============================================================ cursors + zoom/range on the scope
  log('\n== scope cursors and zoom/range');
  check('reject malformed scope times and ambiguous values', await ev(() => {
    const c = BJ.charts.scope;
    return c.parseCursor('x1', '1e ms') === null && c.parseCursor('y1', '5 mV') === null && c.parseCursor('x1', '10 µs') === 10 * 1e-6;
  }));
  const SC = 'BJ.charts.scope';
  await page.click('#cScope [data-cm=xy]'); await sleep(300);
  const typeIn = async (k, v) => { await page.$eval(`#cScope [data-ci=${k}]`, (e, v) => { e.focus(); e.value = v; }, v); await page.keyboard.press('Enter'); await sleep(250); };
  await typeIn('x1', '1 ms'); await typeIn('x2', '2 ms'); await typeIn('y1', '0.5'); await typeIn('y2', '-0.5');
  const ro = await ev(() => ({ dt: document.querySelector('#cScope [data-co=dt]').textContent, f: document.querySelector('#cScope [data-co=f]').textContent, dv: document.querySelector('#cScope [data-co=dv]').textContent }));
  check('typed X1 1 ms, X2 2 ms → Δt 1.00 ms, 1/Δt 1000 Hz', ro.dt === '1.00ms' && ro.f === '1000 Hz', JSON.stringify(ro));
  check('typed Y1 0.5, Y2 −0.5 → ΔY −1 V', ro.dv === '-1 V', ro.dv);
  await sleep(500);
  let cg = await api('/api/chart/cursor?chart=scope', null, 'GET');
  check('server readout (what benchctl gets) matches', near(cg.dt, 0.001, 1e-12) && near(cg.freq, 1000, 1e-6) && near(cg.dv, -1, 1e-9) && cg.ych === 'ch1', JSON.stringify({ dt: cg.dt, freq: cg.freq, dv: cg.dv }));
  // drag the X2 handle to 3 ms
  const geo = await ev((sc) => { const c = eval(sc); const u = c.u; const r = u.over.getBoundingClientRect(); return { r: [r.x, r.y, r.width, r.height], x2: u.valToPos(c.cur.x2, 'x'), to: u.valToPos(0.003, 'x'), perPx: (u.scales.x.max - u.scales.x.min) / r.width }; }, SC);
  await page.mouse.move(geo.r[0] + geo.x2, geo.r[1] + 8); await page.mouse.down(); await page.mouse.move(geo.r[0] + geo.to, geo.r[1] + 8, { steps: 8 }); await page.mouse.up(); await sleep(400);
  let cur = await ev((sc) => ({ ...eval(sc).cur }), SC);
  check('drag the X2 handle to 3 ms', near(cur.x2, 0.003, geo.perPx * 1.5) && cur.active === 'x2', `x2 ${(cur.x2 * 1e3).toFixed(4)} ms (±${(geo.perPx * 1.5e3).toFixed(4)})`);
  check('Δt after the drag = 2 ms ±1 px', near(cur.x2 - cur.x1, 0.002, geo.perPx * 1.5));
  // keyboard: Tab cycles, arrows nudge 1 px, Shift = 10 px
  await page.mouse.move(geo.r[0] + geo.r[2] / 2, geo.r[1] + geo.r[3] / 2); await sleep(150);
  for (let k = 0; k < 4 && (await ev((sc) => eval(sc).cur.active, SC)) !== 'x1'; k++) { await page.keyboard.press('Tab'); await sleep(80); }
  const x1a = await ev((sc) => eval(sc).cur.x1, SC);
  await page.keyboard.press('ArrowRight'); await sleep(80);
  const x1b = await ev((sc) => eval(sc).cur.x1, SC);
  await page.keyboard.down('Shift'); await page.keyboard.press('ArrowRight'); await page.keyboard.up('Shift'); await sleep(80);
  const x1c = await ev((sc) => eval(sc).cur.x1, SC);
  check('Tab selects X1; → nudges 1 px; Shift+→ 10 px', near(x1b - x1a, geo.perPx, geo.perPx * 0.05) && near(x1c - x1b, 10 * geo.perPx, geo.perPx * 0.5), `${((x1b - x1a) * 1e6).toFixed(2)} µs, ${((x1c - x1b) * 1e6).toFixed(2)} µs per press (1 px = ${(geo.perPx * 1e6).toFixed(2)} µs)`);
  await page.keyboard.press('Tab'); await sleep(60); await page.keyboard.press('Tab'); await sleep(60);   // → y1
  const y1a = await ev((sc) => eval(sc).cur.y1, SC); await page.keyboard.press('ArrowUp'); await sleep(80);
  const y1b = await ev((sc) => eval(sc).cur.y1, SC);
  check('Tab to Y1; ↑ nudges it up', (await ev((sc) => eval(sc).cur.active, SC)) === 'y1' && y1b > y1a);
  await shot('scope-cursors-xy-unzoomed.png');
  // zoom keeps cursor values; badge; reset restores the full record
  const curBefore = await ev((sc) => ({ ...eval(sc).cur }), SC);
  await page.click('#cScope [data-c=xin]'); await sleep(200); await page.click('#cScope [data-c=xin]');
  await page.waitForFunction((sc) => Math.abs(eval(sc).zoomFactor() - 4) < 0.01 && /zoomed 4\.0×/.test(document.querySelector('#cScope .zbadge').textContent), { timeout: 5000 }, SC).catch(() => {});
  const z = await ev((sc) => ({ zf: eval(sc).zoomFactor(), badge: document.querySelector('#cScope .zbadge').textContent }), SC);
  check('X+ twice → "zoomed 4.0×" badge', near(z.zf, 4, 0.01) && /zoomed 4\.0×/.test(z.badge), z.badge);
  const beforePan = await ev(() => BJ.charts.scope.u.scales.x.min);
  await page.mouse.move(geo.r[0] + geo.r[2] * 0.5, geo.r[1] + geo.r[3] * 0.5);
  await page.keyboard.down('Shift'); await page.mouse.down();
  await page.mouse.move(geo.r[0] + geo.r[2] * 0.6, geo.r[1] + geo.r[3] * 0.5, { steps: 4 });
  await page.mouse.up(); await page.keyboard.up('Shift');
  check('Shift-drag pans at constant zoom', await waitFor((min) => BJ.charts.scope.u.scales.x.min < min && Math.abs(BJ.charts.scope.zoomFactor() - 4) < 0.01, 2000, beforePan));
  await page.mouse.move(geo.r[0] + geo.r[2] * 0.4, geo.r[1] + geo.r[3] * 0.5); await page.mouse.wheel({ deltaY: -200 }); await sleep(300);
  await ev(() => { BJ.charts.scope.onPos(800); }); await sleep(300);
  const afterZ = await ev((sc) => ({ ...eval(sc).cur }), SC);
  check('zoom + wheel + pan: cursor values unchanged (signal units)', ['x1', 'x2', 'y1', 'y2'].every((k) => afterZ[k] === curBefore[k]));
  await shot('scope-cursors-xy-zoomed.png');
  await page.click('#cScope .zbadge button');
  await page.waitForFunction((sc) => { const c = eval(sc); return document.querySelector('#cScope .zbadge').hidden && Math.abs(c.zoomFactor() - 1) < 0.01; }, { timeout: 5000 }, SC).catch(() => {});
  const rs2 = await ev((sc) => { const c = eval(sc); const f = c.o.frame(); return { min: c.u.scales.x.min, max: c.u.scales.x.max, f0: f[0][0], f1: f[0][f[0].length - 1], badge: !document.querySelector('#cScope .zbadge').hidden, btxt: document.querySelector('#cScope .zbadge').textContent, ym: Object.keys(c.yManual), yv: Object.keys(c.yView) }; }, SC);
  check('Reset restores the full record range', near(rs2.min, rs2.f0, 1e-9) && near(rs2.max, rs2.f1, 1e-9) && !rs2.badge, `${rs2.min}…${rs2.max} (record ${rs2.f0}…${rs2.f1}), badge ${rs2.badge ? `shown “${rs2.btxt}”` : 'hidden'}, yManual [${rs2.ym}], yView [${rs2.yv}]`);
  const grid = await ev(() => {
    const c = BJ.charts.scope, u = c.u;
    const zero = k => u.valToPos(0, k) / u.over.clientHeight;
    const ticks = u.axes.map((a, i) => a.splits(u, i, u.scales[a.scale].min, u.scales[a.scale].max).length);
    const snap = c.cur.snap; c.cur.snap = 'grid';
    const {min, max} = u.scales.v1;
    const snapped = (c.snapValue('y1', min + 0.4 * (max - min)) - min) / (max - min);
    c.cur.snap = snap;
    return { zeros: [zero('v1'), zero('v2')], ticks, snapped };
  });
  check('12 × 8 divisions, split channel zeros and snap to visible Y grid', grid.ticks.join() === '13,9,9' &&
    near(grid.zeros[0], 0.5 - 28 / 190, 0.003) && near(grid.zeros[1], 0.5 + 28 / 190, 0.003) && near(grid.snapped, 3 / 8, 1e-8), JSON.stringify(grid));
  const icons = await ev(() => [...document.querySelectorAll('#pO2 .panel-actions .icon, #cScope .chart-actions button')]
    .filter(b => b.offsetWidth).map(b => [b.offsetWidth, b.offsetHeight, b.querySelector('svg')?.getBoundingClientRect().width]));
  check('large panel and chart icons', icons.length >= 7 && icons.every(([w, h, i]) => w >= 34 && h >= 34 && i >= 24), JSON.stringify(icons));
  const zoom = await ev(async () => {
    const c = BJ.charts.scope, plot = document.getElementById('cScope');
    const idle = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    const span = () => c.u.scales.v1.max - c.u.scales.v1.min;
    const slide = (axis, n) => {
      const slider = plot.querySelector('[data-zoom=' + axis + ']');
      slider.value = n; slider.dispatchEvent(new Event('input', {bubbles: true}));
      return [...slider.list.options].map(o => +o.value);
    };
    const s = span(), start = {...c.cur};
    const marks = [slide('x', 15), slide('y', 5)];
    await idle();
    const factors = [c.zoomFactor(), s / span()];
    plot.querySelector('[data-c=yin]').click(); await idle(); factors.push(s / span());
    plot.querySelector('[data-c=yout]').click(); await idle(); factors.push(s / span());
    slide('x', 1); await idle(); factors.push(c.zoomFactor(), s / span());
    plot.querySelector('[data-c=vreset]').click(); await idle(); factors.push(s / span());
    return { marks, factors, stable: ['x1','x2','y1','y2'].every(k => start[k] === c.cur[k]) };
  });
  check('independent X/Y sliders, 5× stops, Y buttons and reset preserve cursor values', zoom.stable &&
    zoom.marks.every(m => m.length >= 5 && m.every((n, i) => n === 5 * (i + 1))) &&
    zoom.factors.every((n, i) => near(n, [15,5,10,5,1,5,1][i], 0.001)), JSON.stringify(zoom));
  // view V/div (display only) changes the display, not the device
  const dev0 = (await state()).o2.status.scope_state.vdiv1;
  await page.click('#measPanel [data-vk=v1][data-vd="-1"]'); await sleep(300);
  const yr1 = await ev(() => [BJ.charts.scope.u.scales.v1.min, BJ.charts.scope.u.scales.v1.max]);
  check('view V/div + keeps the CH1 zero position and leaves device V/div unchanged', near(yr1[1] - yr1[0], 4, 1e-9) && near(yr1[1] / 4, 0.5 - 28 / 190, 1e-9) && (await state()).o2.status.scope_state.vdiv1 === dev0, JSON.stringify(yr1));
  await page.click('#cScope [data-c=vreset]'); await sleep(300);
  await page.click('#cScope [data-cm=x]'); await sleep(300); await shot('scope-cursors-x.png');
  await page.click('#cScope [data-cm=y]'); await sleep(300); await shot('scope-cursors-y.png');
  // CLI/API sets cursors → UI follows
  await api('/api/chart/cursor', { chart: 'scope', x1: 0.004, x2: 0.005, mode: 'x' }); await sleep(500);
  check('API sets cursors → UI follows', (await ev(() => document.querySelector('#cScope [data-co=dt]').textContent)) === '1.00ms');
  const capR = await api('/api/o2/capture', { label: 'measure log test' });
  const ev2 = (await api('/api/events?limit=30', null, 'GET')).events.filter((e) => e.type === 'o2_capture').pop();
  check('capture logs per-channel readouts in the timeline', capR.ok && ev2 && /CH1 Vpp .* V, Vrms .* f .* Hz/.test(ev2.text) && ev2.data.measure.ch1.calc.vpp > 1.5, ev2 && ev2.text.slice(0, 120));
  const sessF = (await state()).session.folder;
  const mcsv = fs.readFileSync(path.join(sessF, 'scope_measurements.csv'), 'utf8').trim().split('\n');
  check('…and in scope_measurements.csv (header + one row per channel)', mcsv[0].startsWith('t_iso,t_s,event,label,channel') && mcsv.length >= 3 && /,CH1,/.test(mcsv[1]) && /,CH2,/.test(mcsv[2]), mcsv[1].slice(0, 90));
  // All mode: compact rows, click expands
  await page.keyboard.press('Escape'); await sleep(700);
  const comp = await ev(() => [...document.querySelectorAll('#measCompact .mrow')].map((r) => r.textContent.replace(/\s+/g, ' ').trim()));
  check('All: one compact row per channel (Vpp, Vrms, Freq)', comp.length === 2 && /CH1\s*Vpp.*Vrms.*Freq/.test(comp[0]) && /CH2\s*Vpp/.test(comp[1]), comp.join(' | '));
  await shot('all-scope-compact-measurements.png');
  await page.click('#measCompact .mrow'); await sleep(400);
  check('click expands the full per-channel panel', await ev(() => !document.getElementById('measPop').hidden && document.querySelectorAll('#measPop .mblk').length === 2));
  await shot('all-scope-measurements-expanded.png');
  await page.click('#measPop'); await sleep(200);
  const fAll = await fitReport();
  check('All still fits 1440×900 with the measurement rows', fitOk(fAll), `panels over ${fAll.panels.map((p) => p.over)}`);
  // DPS chart: the same cursor strip on a time chart
  await page.keyboard.press('1'); await sleep(600);
  await page.click('#cDps [data-cm=x]'); await sleep(200);
  await page.$eval('#cDps [data-ci=x1]', (e) => { e.focus(); e.value = '-20'; }); await page.keyboard.press('Enter'); await sleep(150);
  await page.$eval('#cDps [data-ci=x2]', (e) => { e.focus(); e.value = '-5'; }); await page.keyboard.press('Enter'); await sleep(300);
  check('DPS chart cursors: X1 −20 s, X2 −5 s → Δt 15 s', /^15(\.0+)? s$/.test(await txt('#cDps [data-co=dt]')) || near(parseFloat(await txt('#cDps [data-co=dt]')), 15, 0.2), await txt('#cDps [data-co=dt]'));
  await shot('dps-focus-cursors.png');
  await page.click('#cDps [data-cm=off]');
  await page.keyboard.press('2'); await sleep(500);
  await page.click('#modeRow [data-mode=gen]'); await waitFor(() => document.body.dataset.o2mode === 'GEN', 15000);
  check('leaving scope clears old traces and measurements', await ev(() => !BJ.charts.scope.o.frame() && !BJ.scopeMeasure()));
  await ev(() => { const w = document.getElementById('genWave'); w.value = '1'; w.dispatchEvent(new Event('change')); }); await sleep(800);
  await ev(() => { const f = document.getElementById('genFreq'); f.value = '2500'; f.dispatchEvent(new Event('change')); }); await sleep(800);
  await ev(() => { const a = document.getElementById('genAmp'); a.value = '1.5'; a.dispatchEvent(new Event('change')); }); await sleep(800);
  const g = (await state()).o2.status.gen;
  check('generator square 2500 Hz 1.5 V', g.wave === 1 && g.freq_hz === 2500 && g.amp_v === 1.5, JSON.stringify(g));
  check('generator shows its own readback and preview, with both charts hidden', await waitFor(() =>
    $('genBlk').offsetWidth && !$('dmmBlk').offsetWidth && !$('scopeBlk').offsetWidth &&
    $('genHz').textContent === '2500 Hz' && $('genVolts').textContent === '1.5 V' &&
    $('genDuty').value === '50' && $('genPath').getAttribute('d')?.startsWith('M0,100L200,100') &&
    $('genOutput').textContent === 'Output stopped'));
  await shot('focus-generator.png');
  check('generator offset refused (firmware has none)', (await api('/api/o2/gen', { action: 'offset', value: 0.5 })).error === 'unsupported');
  await page.click('#modeRow [data-mode=scope]'); await waitFor(() => document.body.dataset.o2mode === 'SCOPE', 15000); await sleep(2000);

  // ============================================================ chart markers / scale
  log('\n== chart markers, deltas, levels, annotations, view, export');
  const sf = await ev(() => { const f = BJ.charts.scope.o.frame(); return f[0]; });
  const dt = sf[1] - sf[0];
  let r1 = await api('/api/chart/marker', { chart: 'scope', t: sf[10], label: 'edge A' });
  let r2 = await api('/api/chart/marker', { chart: 'scope', t: sf[10] + 25 * dt, label: 'edge B' });
  let dl = await api(`/api/chart/delta?a=${r1.marker.id}&b=${r2.marker.id}`, null, 'GET');
  check('scope markers: Δt = one period, 1/Δt = frequency', near(dl.dt_s, 25 * dt, 1e-12) && near(dl.freq_hz, 1 / (25 * dt), 1e-6), `Δt ${(dl.dt_s * 1e3).toFixed(4)} ms, f ${dl.freq_hz.toFixed(2)} Hz, ΔCH1 ${dl.d_ch1_v}`);
  await sleep(600);
  check('scope delta strip in the UI', /Δt .* 1\/Δt/.test(await txt('#cScope .delta')), await txt('#cScope .delta'));
  await page.keyboard.press('1'); await sleep(600);
  const box = await page.$eval('#cDps .u-over', (e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; });
  await page.mouse.move(box[0] + box[2] * 0.6, box[1] + box[3] / 2); await sleep(200); await page.keyboard.press('m'); await sleep(600);
  await page.mouse.move(box[0] + box[2] * 0.95, box[1] + box[3] / 2); await sleep(200); await page.keyboard.press('m'); await sleep(800);
  let mk = await api('/api/chart/marks', null, 'GET');
  const dpsM = mk.markers.filter((m) => m.chart === 'dps');
  check('hover + M drops two DPS markers with values', dpsM.length === 2 && dpsM.every((m) => 'vout' in m.values && 'iout' in m.values), dpsM.map((m) => `${m.name} ${m.values.vout} V ${m.values.iout} A`).join('; '));
  check('DPS delta strip: Δt ΔV ΔI', /Δt .*ΔV .*ΔI/.test(await txt('#cDps .delta')), await txt('#cDps .delta'));
  await page.click('#cDps [data-c=lv]'); await page.mouse.click(box[0] + box[2] * 0.3, box[1] + box[3] * 0.3); await sleep(600); await page.click('#cDps [data-c=lv]');
  mk = await api('/api/chart/marks', null, 'GET');
  check('level cursor line added on DPS', mk.levels.some((l) => l.chart === 'dps'));
  const now = Date.now() / 1000;
  const an = await api('/api/chart/annotate', { chart: 'dps', t0: now - 20, t1: now - 5, label: 'warm-up' });
  check('range annotation (agent)', an.ok && an.annotation.author === 'agent');
  await api('/api/chart/view', { chart: 'dps', window: '10s' }); await sleep(600);
  check('chart window via API → 10s in the UI', (await ev(() => document.querySelector('#cDps [data-c=win]').value)) === '10s');
  await api('/api/chart/view', { chart: 'dps', y: [0, 8], trace: 'V' }); await sleep(700);
  const yr = await ev(() => [BJ.charts.dps.u.scales.V.min, BJ.charts.dps.u.scales.V.max]);
  check('manual Y range 0..8 V', yr[0] === 0 && yr[1] === 8, JSON.stringify(yr));
  await api('/api/chart/view', { chart: 'dps', y: 'auto', window: '1m' }); await sleep(500);
  await page.mouse.move(box[0] + box[2] / 2, box[1] + box[3] / 2); await page.keyboard.press('h'); await sleep(1300);
  const h1 = await ev(() => BJ.charts.dps.u.data[0].length); await sleep(1300);
  const h2 = await ev(() => BJ.charts.dps.u.data[0].length);
  check('H holds the view while logging continues', h1 === h2 && (await txt('#cDps .hold-tag')) === 'HOLD');
  await page.keyboard.press('h');
  await page.mouse.move(box[0] + box[2] / 2, box[1] + box[3] / 2); await page.mouse.wheel({ deltaY: -300 }); await sleep(500);
  check('wheel zoom → zoom badge with Reset', await ev(() => !document.querySelector('#cDps .zbadge').hidden && BJ.charts.dps.zoomFactor() > 1.2), await txt('#cDps .zbadge'));
  await page.click('#cDps [data-c=reset]'); await sleep(400);
  const ex = await api('/api/chart/export', { chart: 'dps', t0: now - 60, t1: Date.now() / 1000 });
  check('chart export PNG + CSV into the session', ex.ok && fs.existsSync(ex.png) && fs.existsSync(ex.csv), ex.png);
  await shot('focus-dps-markers.png');
  await page.keyboard.press('2'); await sleep(1200);
  await shot('focus-o2-scope-markers.png');

  // ============================================================ microscope: calibration + measurement math
  log('\n== microscope measurement math (synthetic frame geometry)');
  await page.keyboard.press('3'); await sleep(800);
  const fr = (await state()).frame;
  check('frame size known to the server', fr.w > 0 && fr.h > 0, `${fr.w}×${fr.h} ${fr.camera}`);
  let cal = await api('/api/scope/calibrations', { points: [[100, 100], [1100, 100]], units: 'px', length: 10, unit: 'mm', optics: 'test 1000px=10mm' });
  check('calibration 1000 px = 10 mm → 100 px/mm', cal.ok && near(cal.calibration.px_per_mm, 100, 1e-6));
  const line = await api('/api/scope/overlays', { kind: 'line', points: [[200, 200], [500, 600]], units: 'px', label: 'L1', author: 'user' });
  check('500 px line → 5.000 mm (server)', line.overlay.measure_text === '5.000 mm', line.overlay.measure_text);
  const js = await ev((pts, w, h) => BJ.camMath.fmt(BJ.camMath.measure('line', pts, w, h, BJ.ov.calibration.px_per_mm)), line.overlay.points, fr.w, fr.h);
  check('same in the browser (cam.js mirror)', js === '5.000 mm', js);
  const rect = await api('/api/scope/overlays', { kind: 'rect', points: [[700, 300], [1000, 450]], units: 'px', color: 'amber', author: 'user' });
  const circ = await api('/api/scope/overlays', { kind: 'circle', points: [[1400, 500], [1450, 500]], units: 'px', author: 'user' });
  const ang = await api('/api/scope/overlays', { kind: 'angle', points: [[400, 800], [300, 800], [300, 700]], units: 'px', author: 'user' });
  check('rect 300×150 px → 3.000 mm × 1.500 mm', rect.overlay.measure_text === '3.000 mm × 1.500 mm', rect.overlay.measure_text);
  check('circle r=50 px → Ø 1.000 mm', circ.overlay.measure_text === 'Ø 1.000 mm', circ.overlay.measure_text);
  check('angle → 90.0°', ang.overlay.measure_text === '90.0°', ang.overlay.measure_text);
  const mmpin = await api('/api/scope/overlays', { kind: 'pin', points: [[2.5, 1.0]], units: 'mm', number: 7, author: 'agent' });
  check('mm coordinates: (2.5 mm, 1.0 mm) → (250 px, 100 px)', near(mmpin.overlay.points[0][0] * fr.w, 250, 0.01) && near(mmpin.overlay.points[0][1] * fr.h, 100, 0.01));
  // after zoom + pan: overlays land where the view matrix says, and the pixels are there
  await ev(() => { Object.assign(BJ.cam.T, { zoom: 2, panX: 150, panY: -80, rot: 0, flipH: false, flipV: false }); }); await sleep(600);
  const zp = await ev((p) => {
    const cv = document.getElementById('ovCanvas'); const w = BJ.cam.imgW(), h = BJ.cam.imgH();
    const s = Math.min(cv.width / w, cv.height / h) * 2;
    const ex = [cv.width / 2 + s * (p[0] * w - (w / 2 + 150)), cv.height / 2 + s * (p[1] * h - (h / 2 - 80))];
    const got = BJ.cam.toScreen(p);
    // sample the overlay canvas along the drawn line, midway
    const mid = BJ.cam.toScreen([(p[4] + p[6]) / 2, p[5]]);  // rect top edge, visible after the pan
    const px = cv.getContext('2d').getImageData(Math.round(mid[0]), Math.round(mid[1]), 1, 1).data;
    return { ex, got, px: Array.from(px) };
  }, [...line.overlay.points[0], ...line.overlay.points[1], ...rect.overlay.points[0], ...rect.overlay.points[1]]);
  check('zoom 2× + pan: overlay point at the expected canvas pixel', near(zp.got[0], zp.ex[0], 0.01) && near(zp.got[1], zp.ex[1], 0.01), `expected ${zp.ex.map((x) => x.toFixed(1))}, got ${zp.got.map((x) => x.toFixed(1))}`);
  check('… and the rectangle edge is drawn there (amber pixel on the overlay canvas)', zp.px[3] > 0 && zp.px[0] > 180 && zp.px[1] > 120 && zp.px[2] < 140, `rgba ${zp.px}`);
  await shot('focus-cam-zoomed-overlays.png');
  await ev(() => Object.assign(BJ.cam.T, { zoom: 1, panX: 0, panY: 0 })); await sleep(300);
  // pixels in the burned-in frame (image coordinates, independent of zoom)
  const thick = await api('/api/scope/overlays', { kind: 'line', points: [[300, 1000], [1600, 1000]], units: 'px', color: 'attention', stroke: 6, author: 'agent', log: false });
  await sleep(400);
  const frImg = await api('/api/scope/frame', { with_overlays: true });
  const framePath = path.join(OUT, 'frame-with-overlays.png'); fs.writeFileSync(framePath, frImg.buf);
  const meta = JSON.parse(frImg.headers.get('x-frame-meta'));
  const pix = JSON.parse(execFileSync(PY, ['-c', `import sys,json; from PIL import Image; im=Image.open(sys.argv[1]).convert('RGB'); print(json.dumps([im.size, im.getpixel((950,1000)), im.getpixel((950,960))]))`, framePath], { encoding: 'utf8' }));
  check('frame PNG: full image size + calibration in the metadata', pix[0][0] === fr.w && pix[0][1] === fr.h && meta.calibration && near(meta.calibration.px_per_mm, 100, 1e-6), `${pix[0]} cal ${meta.calibration && meta.calibration.px_per_mm}`);
  check('frame PNG: attention line burned in at image y=1000', pix[1][0] > 200 && pix[1][1] < 120 && !(pix[2][0] > 200 && pix[2][1] < 120), `pixel(950,1000)=${pix[1]} pixel(950,960)=${pix[2]}`);
  await fetch(BASE + `/api/scope/overlays/${thick.overlay.id}`, { method: 'DELETE' });
  // resolution change → calibration not applied, never a wrong number
  await ev(() => { const s = document.getElementById('camRes'); s.value = '1280x720'; s.dispatchEvent(new Event('change')); });
  await waitFor(() => BJ.cam.imgW() === 1280, 10000); await sleep(1200);
  let ovs = await api('/api/scope/overlays', null, 'GET');
  const l2 = ovs.items.find((o) => o.id === line.overlay.id);
  check('at 1280×720 the 1920×1080 calibration is not applied (warning, px only)', !ovs.calibration && /NOT shown/.test(ovs.calibration_warning) && / px$/.test(l2.measure_text), `${l2.measure_text} — ${ovs.calibration_warning && ovs.calibration_warning.slice(0, 80)}`);
  check('the UI says so', /⚠/.test(await txt('#calChip')), await txt('#calChip'));
  await ev(() => { const s = document.getElementById('camRes'); s.value = '1920x1080'; s.dispatchEvent(new Event('change')); });
  await waitFor(() => BJ.cam.imgW() === 1920, 10000); await sleep(1200);
  ovs = await api('/api/scope/overlays', null, 'GET');
  check('back at 1920×1080 the calibration applies again', ovs.calibration && ovs.items.find((o) => o.id === line.overlay.id).measure_text === '5.000 mm');
  // TTL + per-author clear
  const ttl = await api('/api/scope/overlays', { kind: 'arrow', points: [[0.2, 0.2], [0.3, 0.3]], ttl: 2, author: 'agent-b', label: 'look here' });
  await sleep(900); ovs = await api('/api/scope/overlays', null, 'GET');
  const present = ovs.items.some((o) => o.id === ttl.overlay.id);
  await sleep(2600); ovs = await api('/api/scope/overlays', null, 'GET');
  check('TTL 2 s: present, then expired', present && !ovs.items.some((o) => o.id === ttl.overlay.id));
  // agent overlays for the screenshot: every shape kind
  const A = (b) => api('/api/scope/overlays', b);
  await A({ kind: 'arrow', points: [[0.62, 0.22], [0.52, 0.36]], color: 'attention', label: 'cold joint?', author: 'agent', blink: true });
  await A({ kind: 'ellipse', points: [[0.47, 0.42], [0.53, 0.47]], color: 'attention', author: 'agent' });
  await A({ kind: 'polygon', points: [[0.72, 0.6], [0.82, 0.58], [0.85, 0.7], [0.74, 0.74]], color: 'cyan', author: 'agent-b', label: 'flux residue' });
  await A({ kind: 'path', points: [[0.1, 0.7], [0.14, 0.66], [0.19, 0.69], [0.24, 0.63]], color: 'violet', author: 'agent-b' });
  await A({ kind: 'crosshair', points: [[0.9, 0.2]], color: 'green', author: 'agent-b' });
  await A({ kind: 'text', points: [[0.62, 0.86]], text: 'J11 shell', color: 'white', author: 'agent' });
  const pt = await api('/api/scope/point', { x: 0.36, y: 0.24, label: 'here', author: 'agent' });
  check('point → blinking numbered pin', pt.ok && pt.overlay.kind === 'pin' && pt.overlay.blink && pt.overlay.expires);
  await sleep(800);
  check('legend shows the authors', /agent/.test(await txt('#ovLegend')) && /agent-b/.test(await txt('#ovLegend')), await txt('#ovLegend'));
  await shot('focus-cam-agent-overlays.png');
  // snapshot: clean + overlay PNGs, measurements in the timeline
  await page.click('#snapBtn'); await sleep(2500);
  const evs = (await api('/api/events?limit=200', null, 'GET')).events;
  const sn = evs.filter((e) => e.type === 'snapshot').pop();
  check('snapshot: two PNGs (clean + overlays burned in)', sn && fs.existsSync(sn.data.clean) && fs.existsSync(sn.data.annotated), sn && `${path.basename(sn.data.clean)} + ${path.basename(sn.data.annotated)}`);
  check('snapshot event carries the measurements', sn && sn.data.measurements.some((m) => m.measure === '5.000 mm') && sn.data.measurements.some((m) => m.author === 'agent'));
  const pdiff = JSON.parse(execFileSync(PY, ['-c', `import sys,json; from PIL import Image, ImageChops; a=Image.open(sys.argv[1]).convert('RGB'); b=Image.open(sys.argv[2]).convert('RGB'); print(json.dumps([a.size, b.size, ImageChops.difference(a,b).getbbox() is not None]))`, sn.data.clean, sn.data.annotated], { encoding: 'utf8' }));
  check('clean and overlay PNGs: same size, overlay differs', JSON.stringify(pdiff[0]) === JSON.stringify(pdiff[1]) && pdiff[2], JSON.stringify(pdiff));
  fs.copyFileSync(sn.data.annotated, path.join(OUT, 'snapshot-overlay.png'));
  check('overlay events in the timeline with author', evs.filter((e) => e.type === 'overlay' && e.source === 'api:agent').length >= 3);
  await api('/api/scope/overlays/clear', { author_filter: 'agent' }); await sleep(400);
  ovs = await api('/api/scope/overlays', null, 'GET');
  check('clear agent only', !ovs.items.some((o) => o.author === 'agent') && ovs.items.some((o) => o.author === 'agent-b') && ovs.items.some((o) => o.author === 'user'));
  await api('/api/scope/overlays/clear', { agents_only: true }); await sleep(300);
  ovs = await api('/api/scope/overlays', null, 'GET');
  check("clear agents' keeps the user's own", ovs.items.length > 0 && ovs.items.every((o) => o.author === 'user'));
  // drawing with the mouse (line tool) and editing (move)
  await page.click('[data-tool=line]');
  const vb = await page.$eval('#ovCanvas', (e) => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; });
  await page.mouse.move(vb[0] + vb[2] * 0.3, vb[1] + vb[3] * 0.5); await page.mouse.down(); await page.mouse.move(vb[0] + vb[2] * 0.6, vb[1] + vb[3] * 0.5, { steps: 6 }); await page.mouse.up(); await sleep(800);
  ovs = await api('/api/scope/overlays', null, 'GET');
  const drawn = ovs.items[ovs.items.length - 1];
  const expectMm = (0.3 * fr.w) / 100;
  check('mouse-drawn line measures ≈ 0.3 × width / 100 px/mm', drawn.kind === 'line' && Math.abs(drawn.measure.length_mm - expectMm) < 0.15, `${drawn.measure_text} (expected ≈ ${expectMm.toFixed(2)} mm)`);
  await page.click('[data-tool=select]');
  const mid = await ev((p) => BJ.cam.toScreen([(p[0][0] + p[1][0]) / 2, (p[0][1] + p[1][1]) / 2]).map((x) => x / devicePixelRatio), drawn.points);
  await page.mouse.move(vb[0] + mid[0], vb[1] + mid[1]); await page.mouse.down(); await page.mouse.move(vb[0] + mid[0], vb[1] + mid[1] + 40, { steps: 5 }); await page.mouse.up(); await sleep(800);
  ovs = await api('/api/scope/overlays', null, 'GET');
  const moved = ovs.items.find((o) => o.id === drawn.id);
  check('select + drag moves the overlay (length unchanged)', moved && moved.points[0][1] > drawn.points[0][1] + 0.01 && moved.measure_text === drawn.measure_text, `${drawn.points[0][1].toFixed(3)} → ${moved && moved.points[0][1].toFixed(3)}`);
  // follow agent
  await page.keyboard.press('Escape'); await sleep(300);
  await api('/api/ui', { follow_agent: true });
  await api('/api/scope/point', { x: 0.5, y: 0.5, author: 'agent-b', label: 'follow test' }); await sleep(800);
  check('follow agent: a point brings the microscope to Focus', await ev(() => document.getElementById('pCam').classList.contains('focused')));
  await api('/api/ui', { follow_agent: false });

  // ============================================================ journal: notes, recording, checklist, export (round-1 checks)
  log('\n== journal (session, notes, recording, checklist, export)');
  const recIdle = () => $('recBtn').getAttribute('aria-pressed') === 'false' && $('recBtn').textContent.trim() === 'REC' && $('recPill').hidden;
  check('microscope ready to record', await ev(recIdle));
  await page.click('#recBtn'); await sleep(4200);
  check('active recording shows a stop action and elapsed time', await ev(() =>
    $('recBtn').getAttribute('aria-pressed') === 'true' && $('recBtn').textContent.trim() === 'STOP'
    && $('recPill').offsetWidth > 0 && $('recTime').textContent !== '0:00') && await ev(microscopeHeaderFits));
  await page.click('#recBtn'); await sleep(2500);
  check('microscope returns to REC after saving', await ev(recIdle));
  await page.keyboard.press('j'); await sleep(300);
  await page.type('#noteText', 'Typed note: board warm near U15'); await page.keyboard.down('Meta'); await page.keyboard.press('Enter'); await page.keyboard.up('Meta');
  check('note in the timeline', await waitFor(() => /Typed note/.test(document.getElementById('timeline').textContent)));
  const rs = (await api('/api/events?limit=300', null, 'GET')).events.filter((e) => e.type === 'rec_stop').pop();
  check('recording saved (MP4/WebM chunks)', rs && fs.statSync(rs.data.file).size > 10000, rs && `${path.basename(rs.data.file)} ${rs.data.bytes} B`);
  await api('/api/dps/set', { v: 5, i: 0.1 }); await dpsUntil((x) => near(x.iset, 0.1, 1e-4));   // example step B1: limit 0.10 A
  const ckr = await api('/api/checklist/reading', { step: 'B1', check: 'iset', source: 'live' });
  check('checklist live reading from the DPS (direct driver)', ckr.ok && ckr.check.verdict === 'pass', ckr.ok ? `${ckr.check.value} A` : ckr.message);
  const before2 = (await state()).dps.status;
  await page.click('[data-dtab=ck]'); await sleep(300);
  check('checklist rendered in the drawer', (await page.$$('.step')).length >= 8);
  check('checklist never changed the supply', (await state()).dps.status.vset === before2.vset);
  await shot('drawer-checklist.png');
  check('strict and exact limits match the checklist', await ev(() => {
    const values = ['A2', 'B1', 'B2'].map((id) => {
      const selector = `[data-step="${id}"]`;
      if (!document.querySelector(selector + ' .step-body')) document.querySelector(selector + ' [data-open]').click();
      return document.querySelector(selector + ' .exp b').textContent;
    });
    $('mv-B2-iin').value = '42';
    return values.join('|') === '> 1000 Ω|0.1 A|< 50 mA';
  }));
  check('replayed timeline events are shown once', await ev(() => {
    const length = BJ.S.events.length;
    BJ.emit('event', { event: BJ.S.events.at(-1) });
    return length > 0 && BJ.S.events.length === length;
  }));
  await page.keyboard.press('j');
  const rep = await api('/api/session/export', {});
  check('report exported', rep.ok && fs.existsSync(rep.html), rep.dir);
  const md = fs.readFileSync(rep.md, 'utf8');
  check('report lists overlays and chart markers', /drew|overlay/i.test(md) && /marker/i.test(md));
  const sess = (await state()).session;
  await api('/api/session/stop', {});
  check('checklist drafts end with their session', await waitFor(() => !BJ.S.session && $('mv-B2-iin')?.value === '' && $('mv-B2-iin')?.disabled));
  const files = fs.readdirSync(sess.folder);
  check('session folder: csv/jsonl/markers/images/video/scope/charts', ['session.json', 'events.jsonl', 'dps.csv', 'dmm.csv', 'markers.json', 'images', 'video', 'scope', 'charts', 'checklist.json'].every((f) => files.includes(f)), files.join(' '));
  const evAll = fs.readFileSync(path.join(sess.folder, 'events.jsonl'), 'utf8').trim().split('\n').map(JSON.parse);
  const types = [...new Set(evAll.map((e) => e.type))];
  check('timeline event types', ['dps_set', 'dps_refused', 'dps_config', 'dps_on', 'dps_off', 'o2_control', 'o2_set', 'o2_mode', 'chart_marker', 'chart_export', 'calibration', 'overlay', 'snapshot', 'rec_stop', 'note', 'checklist'].every((t) => types.includes(t)), types.join(','));
  check('loss of live status clears readings and blocks writes except OUTPUT OFF', await ev(() => {
    BJ.emit('disconnect');
    return $('dVout').textContent === '—' && $('onBtn').disabled && $('setBtn').disabled && $('selTb').disabled && !$('offBtn').disabled;
  }));
  check('no page errors', errs.length === 0, errs.slice(0, 3).join(' | '));
} catch (e) {
  fail++; log('  FAIL exception', e.stack);
  await shot('error.png').catch(() => {});
} finally {
  await browser.close();
  await api('/api/dps/off', {}).catch(() => {});
}
log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
