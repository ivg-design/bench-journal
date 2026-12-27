// Composite (PiP) view: presets → snapshots, agent overlays inside the composite, tile drag/snap, recording.
// Headless Chrome with a fake camera against the test server whose drivers are on the pty emulators.
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { requireEmulators } from './require_emulators.mjs';
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(HERE, 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
const BASE = process.argv[2] || 'http://127.0.0.1:8788';
const st = await requireEmulators(BASE);
const OUT = process.argv[3] || path.join(HERE, 'run', 'shots2');
fs.mkdirSync(OUT, { recursive: true });
const PY = path.join(HERE, '..', '.venv', 'bin', 'python');
let pass = 0, fail = 0;
const log = (...a) => console.log(...a);
const check = (n, c, d = '') => { c ? pass++ : fail++; log(`  ${c ? 'PASS' : 'FAIL'} ${n}${d ? ' — ' + d : ''}`); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (p, b, m = 'POST') => (await fetch(BASE + p, { method: m, headers: { 'Content-Type': 'application/json' }, body: b ? JSON.stringify({ author: 'agent', ...b }) : undefined })).json();
const near = (a, b, t) => Math.abs(a - b) <= t;
const png = (f, ...pts) => JSON.parse(execFileSync(PY, ['-c', `import sys,json; from PIL import Image; im=Image.open(sys.argv[1]).convert('RGB'); pts=json.loads(sys.argv[2]); print(json.dumps([im.size]+[im.getpixel(tuple(p)) for p in pts]))`, f, JSON.stringify(pts)], { encoding: 'utf8' }));

if (!(/^\/dev\/ttys/.test(st.dps.status.port) && st.dps.status.emulator && /^\/dev\/ttys/.test(st.o2.status.port))) { log('ABORT: not on the emulators'); process.exit(2); }
log(`== precheck: DPS ${st.dps.status.port} (emulator), 2C23T ${st.o2.status.port}`);

const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new',
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run'], defaultViewport: { width: 1440, height: 900, deviceScaleFactor: 2 } });
const page = await b.newPage(); const errs = []; page.on('pageerror', (e) => errs.push(String(e)));
const ev = (fn, ...a) => page.evaluate(fn, ...a);
try {
  await api('/api/session/start', { name: 'composite test' });
  await api('/api/o2/control', { enabled: true }); await api('/api/o2/mode', { mode: 'scope' }); await api('/api/o2/scope', { what: 'ch', ch: 2, value: 1 });
  await api('/api/dps/set', { v: 5.1, i: 0.3 });
  await page.goto(BASE + '/?autocam=1', { waitUntil: 'networkidle0' }); await sleep(3000);
  await page.keyboard.press('4'); await sleep(1500);
  check('key 4 → Composite', await ev(() => document.body.classList.contains('mode-comp') && !!document.getElementById('compCanvas').offsetParent));
  check('wordmark loaded for the composite header', await ev(() => $('wordmark').complete && $('wordmark').naturalWidth > 0));

  log('\n== presets → composite snapshots');
  const presets = (await api('/api/view/preset/list', null, 'GET')).presets;
  let k = 0;
  for (const name of Object.keys(presets)) {
    await api('/api/view/preset/use', { name }); await sleep(2200);
    await page.screenshot({ path: path.join(OUT, `composite-window-${++k}.png`) });
    const r = await api('/api/view/composite', { action: 'snapshot', label: name });
    const p = presets[name]; const srcs = [p.main, ...p.pips.map((q) => q.src)];
    const px = r.ok ? png(r.file) : [[0, 0]];
    check(`"${name}": composite PNG 1920×1080`, r.ok && px[0][0] === 1920 && px[0][1] === 1080, r.file && path.basename(r.file));
    check(`"${name}": clean sources saved`, r.ok && (!srcs.includes('cam') || fs.existsSync(r.files.microscope_clean)) && srcs.filter((x) => x !== 'cam').every((x) => fs.existsSync(r.files[`${x}_csv`]) && fs.existsSync(r.files[`${x}_png`])),
      Object.keys(r.files || {}).filter((x) => x !== 'composite').join(', '));
    fs.copyFileSync(r.file, path.join(OUT, `composite-snapshot-${k}.png`));
  }

  log('\n== agent overlay inside the composite (microscope as main view)');
  await api('/api/view/layout', { main: 'cam', pips: [{ src: 'dps', corner: 'tr', w: 0.26 }] }); await sleep(1500);
  const ov = await api('/api/scope/overlays', { kind: 'line', points: [[0.3, 0.9], [0.7, 0.9]], color: 'attention', stroke: 8, author: 'agent', label: 'here' });
  await sleep(600);
  const r2 = await api('/api/view/composite', { action: 'snapshot', label: 'overlay check' });
  // cam main rect = (0, 52, 1920, 1028); the 1920×1080 frame is fitted (contain): scale 1028/1080
  const s = 1028 / 1080, ox = (1920 - 1920 * s) / 2;
  const at = [Math.round(ox + 0.5 * 1920 * s), Math.round(52 + 0.9 * 1080 * s)], off = [at[0], at[1] - 40];
  const pp = png(r2.file, at, off);
  check('agent overlay drawn at the expected composite pixel', pp[1][0] > 200 && pp[1][1] < 120 && !(pp[2][0] > 200 && pp[2][1] < 120), `pixel ${at} = ${pp[1]}, 40 px above = ${pp[2]}`);
  await fetch(`${BASE}/api/scope/overlays/${ov.overlay.id}`, { method: 'DELETE' });

  log('\n== tile drag → snaps to a corner; opacity');
  await api('/api/view/preset/use', { name: 'Scope + microscope PiP + DPS' }); await sleep(1500);
  const noSelection = () => ev(() => window.getSelection().isCollapsed);
  check('native selection is disabled only on the preview', await ev(() =>
    getComputedStyle($('compCanvas')).userSelect === 'none' &&
    getComputedStyle($('compLabel')).userSelect !== 'none'));
  await page.$eval('#compLabel', el => { el.focus(); el.select(); });
  await page.keyboard.type('DPS drag');
  const fr = await ev(() => { const f = document.querySelector('.pipframe[data-src=dps]').getBoundingClientRect(); const s = document.getElementById('compFrame').getBoundingClientRect(); return { f: [f.x, f.y, f.width, f.height], s: [s.x, s.y, s.width, s.height] }; });
  await page.mouse.move(fr.f[0] + fr.f[2] / 2, fr.f[1] + fr.f[3] / 2); await page.mouse.down();
  check('starting a drag releases label focus', await ev(() => document.activeElement !== $('compLabel')));
  await page.mouse.move(fr.s[0] + fr.f[2] / 2 + 10, fr.s[1] + fr.f[3] / 2 + 40, { steps: 12 }); await page.mouse.up(); await sleep(900);
  check('moving the tile does not select the preview', await noSelection());
  let lay = (await api('/api/view/layout', null, 'GET')).current;
  check('the drag saves the typed label', lay.label === 'DPS drag');
  check('dragging the DPS tile to the top-left snaps it to "tl"', lay.pips.find((p) => p.src === 'dps').corner === 'tl', JSON.stringify(lay.pips.find((p) => p.src === 'dps')));
  const grip = await page.$eval('.pipframe[data-src=dps] .rz', el => {
    const r = el.getBoundingClientRect();
    return [r.left + r.width / 2, r.top + r.height / 2];
  });
  await page.mouse.move(...grip); await page.mouse.down();
  await page.mouse.move(grip[0] + 80, grip[1] + 45, { steps: 8 });
  check('resize does not create a selection', await noSelection());
  await page.mouse.up(); await sleep(500);
  check('resize widened the tile', await page.$eval('.pipframe[data-src=dps]', el =>
    el.getBoundingClientRect().width) > fr.f[2] + 40);
  const tileCenter = () => page.$eval('.pipframe[data-src=dps]', (e) => {
    const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2];
  });
  await page.mouse.move(...await tileCenter()); await page.mouse.down();
  await ev(() => { $('compStage').style.maxWidth = '50%'; });
  // Selecting a tile can wrap the toolbar and shrink the frame even before
  // ResizeObserver fits it to the narrower stage.
  await page.waitForFunction(() => $('compFrame').clientWidth === $('compStage').clientWidth);
  const edge = await ev(() => { const r = $('compFrame').getBoundingClientRect(); return [r.left + r.width / 2, r.bottom + 5]; });
  const savedDrag = page.waitForResponse(r => r.url().endsWith('/api/view/layout') && r.request().method() === 'POST');
  await page.mouse.move(...edge, { steps: 6 });
  await page.mouse.up();
  const moved = (await (await savedDrag).json()).layout.pips.find(p => p.src === 'dps');
  check('a stage resize preserves the drag and saves its new position', Math.abs(moved.x + moved.w / 2 - 0.5) < 0.01);
  check('dragging outside the canvas does not select the page', await noSelection());
  check('a free tile stays reachable at the bottom edge', await ev(() => {
    const r = document.querySelector('.pipframe[data-src=dps]').getBoundingClientRect();
    return Math.abs(r.bottom - $('compFrame').getBoundingClientRect().bottom) < 2;
  }));
  await ev(() => { $('compStage').style.maxWidth = ''; });
  const lr = await api('/api/view/layout', { pips: lay.pips.map((p) => (p.src === 'dps' ? { ...p, opacity: 0.6 } : p)) });
  check('opacity 0.6 accepted', lr.ok && lr.layout.pips.find((p) => p.src === 'dps').opacity === 0.6);
  await page.waitForFunction(() => $('compOp')?.value === '0.6' && $('compFrame').clientWidth > $('compStage').clientWidth / 2);
  await page.mouse.move(...await tileCenter()); await page.mouse.down();
  await api('/api/view/layout', { label: 'Newer layout', pips: [] });
  await page.waitForFunction(() => $('compLabel').value === 'Newer layout');
  let stalePosts = 0;
  const countPosts = req => { if (req.url().endsWith('/api/view/layout') && req.method() === 'POST') stalePosts++; };
  page.on('request', countPosts);
  await page.mouse.move(...edge); await page.mouse.up();
  await ev(() => new Promise(requestAnimationFrame));
  page.off('request', countPosts);
  check('releasing a superseded drag sends no stale layout', !stalePosts && await ev(() => !document.querySelector('.pipframe')));
  const bad = await api('/api/view/layout', { pips: [{ src: 'scope', corner: 'tr' }] });
  check('a PiP equal to the main view is refused', !bad.ok && bad.error === 'bad_layout', bad.message);
  await api('/api/view/preset/use', { name: 'Scope + microscope PiP + DPS' }); await sleep(1500);

  log('\n== composite recording (canvas stream, 2 s chunks)');
  const rs = await api('/api/view/composite', { action: 'record_start', clean_video: true });
  check('record start', rs.ok, `${rs.file && path.basename(rs.file)} ${rs.mime || ''}`);
  check('session stop cannot discard ongoing video', await ev(() => {
    $('sessBtn').click();
    return BJ.comp.recording() && $('toast').textContent === 'Stop the recording first';
  }));
  const blocked = await api('/api/session/stop', {});
  check('server also refuses to discard ongoing video', blocked.error === 'recording_active');
  await sleep(2000);
  // Frame rate while recording, against what this browser can deliver at the moment: a busy machine can hold headless
  // Chrome well under 60 animation callbacks per second, and no page can render faster than that. The composite has to
  // reach 80 % of min(30, the browser's own rate), which is 24 fps on a healthy machine. Medians over 4 s.
  const perf = await ev(async () => {
    let n = 0, on = true; const f = () => { n++; if (on) requestAnimationFrame(f); }; requestAnimationFrame(f);
    const t0 = performance.now(), fps = [];
    for (let k = 0; k < 16; k++) { await new Promise((r) => setTimeout(r, 250)); fps.push(BJ.comp.fps()); }
    on = false; fps.sort((a, b) => a - b);
    return { fps: fps[fps.length >> 1], raf: n / ((performance.now() - t0) / 1000) };
  });
  const stats = (await api('/api/view/stats', null, 'GET')).windows[0] || {};
  const want = 0.8 * Math.min(30, perf.raf);
  check('composite keeps up with the browser at 1920×1080 while recording (≥ 80 % of min(30, browser rate))', perf.fps >= want && stats.w === 1920 && stats.h === 1080 && stats.recording === true,
    `${perf.fps} fps (median), browser ${perf.raf.toFixed(1)} callbacks/s → needs ≥ ${want.toFixed(1)}; target ${stats.target}${stats.reduced ? ' reduced' : ''}, ${stats.w}×${stats.h}`);
  await sleep(1200);
  const re = await api('/api/view/composite', { action: 'record_stop' });
  check('record stop', re.ok && fs.existsSync(re.file), re.file && `${path.basename(re.file)} ${re.bytes} B ${re.seconds} s`);
  check('stop finalizes both recordings before replying', await ev(() => !BJ.comp.recording() && !BJ.cam.recording()) && !(await api('/api/state', null, 'GET')).recording.length);
  const probe = re.ok ? execFileSync('ffprobe', ['-v', 'error', '-show_entries', 'stream=codec_name,width,height', '-show_entries', 'format=duration', '-of', 'json', re.file], { encoding: 'utf8' }) : '{}';
  const pj = JSON.parse(probe); const dur = parseFloat((pj.format || {}).duration);
  const vs = (pj.streams || [])[0] || {};
  check('playable video: 1920×1080, duration ≈ 6 s', vs.width === 1920 && vs.height === 1080 && near(dur, 6.2, 1.5), `${vs.codec_name} ${vs.width}×${vs.height} ${dur} s`);
  check('raw data alongside (chart CSVs for the recorded interval)', re.dps_csv && fs.existsSync(re.dps_csv) && re.scope_csv && fs.existsSync(re.scope_csv), [re.dps_csv, re.scope_csv].map((x) => x && path.basename(x)).join(', '));
  await sleep(2500);
  const evs = (await api('/api/events?limit=60', null, 'GET')).events;
  check('timeline: composite snapshots and the composite recording', evs.filter((e) => e.type === 'composite').length >= 4 && evs.some((e) => e.type === 'rec_stop' && (e.data || {}).kind === 'composite'));
  check('clean microscope video recorded alongside', evs.some((e) => e.type === 'rec_stop' && (e.data || {}).kind === 'microscope'));
  await page.screenshot({ path: path.join(OUT, 'composite-window-final.png') });
  check('no page errors', errs.length === 0, errs.slice(0, 2).join(' | '));
  await api('/api/session/stop', {});
} catch (e) { fail++; log('  FAIL exception', e.stack); } finally { await b.close(); await api('/api/dps/off', {}); }
log(`\n${pass} passed, ${fail} failed`); process.exit(fail ? 1 : 0);
