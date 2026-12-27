// Calibration UI: two-point with the loupe + edge snap + repeats, ruler (ticks drawn), grid, chip, Check (pass/fail,
// correction offered not applied), profile switching, plane model (server values, browser pending), mismatch warning
// and re-check prompts. Headless Chrome whose fake camera plays a synthetic frame drawn at a known 30 px/mm
// (tests/make_calib_video.py). Test server only (:8788).
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module'; import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(HERE, 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
import { requireEmulators } from './require_emulators.mjs';
const BASE = process.argv[2] || 'http://127.0.0.1:8788';
await requireEmulators(BASE);
const OUT = process.argv[3] || path.join(HERE, 'run-cal', 'shots');
fs.mkdirSync(OUT, { recursive: true });
const Y4M = path.join(OUT, 'calib.y4m');
const G = JSON.parse(execFileSync(path.join(HERE, '..', '.venv', 'bin', 'python'), [path.join(HERE, 'make_calib_video.py'), Y4M], { encoding: 'utf8' }));
let pass = 0, fail = 0;
const log = (...a) => console.log(...a);
const check = (n, c, d = '') => { c ? pass++ : fail++; log(`  ${c ? 'PASS' : 'FAIL'} ${n}${d ? ' — ' + d : ''}`); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const near = (a, b, rel) => Math.abs(a - b) <= Math.abs(b) * rel;
const api = async (p, b, m = 'POST') => (await fetch(BASE + p, { method: m, headers: { 'Content-Type': 'application/json' }, body: b ? JSON.stringify({ author: 'agent', ...b }) : undefined })).json();
const TRUE_MMPP = 1 / G.px_per_mm;

const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new',
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run', `--use-file-for-fake-video-capture=${Y4M}`], defaultViewport: { width: 1440, height: 900, deviceScaleFactor: 2 } });
const page = await b.newPage(); const errs = []; page.on('pageerror', (e) => errs.push(String(e)));
const ev = (fn, ...a) => page.evaluate(fn, ...a);
const txt = (sel) => page.$eval(sel, (e) => e.textContent.trim());
// screen (CSS px) position of a SOURCE-pixel point
const scr = (p) => ev((p) => { const r = document.getElementById('ovCanvas').getBoundingClientRect(); const q = BJ.cam.toScreen([p[0] / BJ.cam.imgW(), p[1] / BJ.cam.imgH()]); return [r.x + q[0] / devicePixelRatio, r.y + q[1] / devicePixelRatio]; }, p);
const drag = async (a, z, { holdCheck } = {}) => {
  const s = await scr(a), e = await scr(z);
  await page.mouse.move(s[0], s[1]); await page.mouse.down(); await page.mouse.move(e[0], e[1], { steps: 8 });
  const held = holdCheck ? await holdCheck(e) : null;
  await page.mouse.up(); await sleep(250); return held;
};
const waitResp = (frag) => page.waitForResponse((r) => r.url().includes(frag), { timeout: 20000 });
const ovPixel = (x, y) => ev(([x, y]) => { const c = document.getElementById('ovCanvas'); const r = c.getBoundingClientRect(); const d = devicePixelRatio; return Array.from(c.getContext('2d').getImageData(Math.round((x - r.x) * d), Math.round((y - r.y) * d), 1, 1).data); }, [x, y]);
try {
  await api('/api/scope/overlays/clear', { include_locked: true });
  const sess1 = (await api('/api/session/start', { name: 'calibration e2e' })).session.id;
  await page.goto(BASE + '/?autocam=1', { waitUntil: 'networkidle0' }); await sleep(2500);
  await page.keyboard.press('3'); await sleep(1000);
  const fr = await ev(() => [BJ.cam.imgW(), BJ.cam.imgH(), BJ.S.frame.w, BJ.S.frame.h]);
  check('synthetic camera live at 1280×720 (browser and server agree)', fr.join() === '1280,720,1280,720', fr.join());
  check('chip: not calibrated (warn style)', /not calibrated|⚠/.test(await txt('#calChip')) && await ev(() => document.getElementById('calChip').classList.contains('warn')), await txt('#calChip'));

  // Leaving the microscope must preserve the capture track. Check the actual image after returning.
  const trackId = await ev(() => $('video').srcObject.getVideoTracks()[0].id);
  await page.click('#views [data-view=dps]');
  await page.waitForFunction(() => $('pDps').offsetParent && !$('pCam').offsetParent);
  check('synthetic camera stays live while focusing DPS', await ev((id) => {
    const track = $('video').srcObject?.getVideoTracks()[0];
    return track?.id === id && track.readyState === 'live' && BJ.cam.live();
  }, trackId));
  const time = await ev(() => $('video').currentTime);
  await page.keyboard.press('3');
  await page.waitForFunction((t) => $('camCanvas').offsetParent && $('camCanvas').width > 1 && $('video').currentTime > t,
    { timeout: 5000 }, time);
  const image = await ev(() => {
    const video = $('video'), track = video.srcObject?.getVideoTracks()[0], g = $('camCanvas').getContext('2d');
    const red = (x, y) => {
      const [u, v] = BJ.cam.toScreen([x / BJ.cam.imgW(), y / BJ.cam.imgH()]);
      return g.getImageData(Math.round(u), Math.round(v), 1, 1).data[0];
    };
    return { id: track?.id, live: track?.readyState === 'live' && !video.paused, dark: red(115, 115), light: red(640, 650) };
  });
  check('switching back restores the microscope checkerboard on the same live track',
    image.id === trackId && image.live && image.dark < 110 && image.light > 150, JSON.stringify(image));

  log('\n== two-point: K opens the panel; loupe while picking; repeat; edge snap');
  const vc = await scr([640, 360]); await page.mouse.move(vc[0], vc[1]);
  await page.keyboard.press('k'); await sleep(300);
  check("'k' selects the calibrate tool and opens the panel", await ev(() => !document.getElementById('calPanel').hidden && document.querySelector('[data-tool=calibrate]').classList.contains('on')));
  // the panel floats over the image, so it has to get out of the way of the target: drag by the header, clamp, remember, reset
  const panelAt = () => ev(() => { const s = document.getElementById('camView').getBoundingClientRect(), r = document.getElementById('calPanel').getBoundingClientRect(); return { x: r.x - s.x, y: r.y - s.y, w: r.width, sw: s.width, sh: s.height }; });
  const grip = () => ev(() => { const r = document.querySelector('#calPanel header b').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; });
  const p0 = await panelAt(); let g0 = await grip();
  await page.mouse.move(g0[0], g0[1]); await page.mouse.down(); await page.mouse.move(g0[0] - 400, g0[1] + 180, { steps: 6 }); await page.mouse.up(); await sleep(150);
  const p1 = await panelAt();
  check('panel dragged by its header follows the pointer', Math.abs(p1.x - (p0.x - 400)) < 2 && Math.abs(p1.y - (p0.y + 180)) < 2, `${p0.x.toFixed(0)},${p0.y.toFixed(0)} → ${p1.x.toFixed(0)},${p1.y.toFixed(0)}`);
  g0 = await grip(); await page.mouse.move(g0[0], g0[1]); await page.mouse.down(); await page.mouse.move(2, 2, { steps: 4 }); await page.mouse.up(); await sleep(150);
  const p2 = await panelAt();
  check('… and is kept inside the image area when pushed out', p2.x >= -0.5 && p2.y >= -0.5 && p2.x + p2.w <= p2.sw + 0.5, `${p2.x.toFixed(0)},${p2.y.toFixed(0)}`);
  g0 = await grip(); await page.mouse.move(g0[0], g0[1]); await page.mouse.down(); await page.mouse.move(g0[0] + 240, g0[1] + 300, { steps: 4 }); await page.mouse.up(); await sleep(150);
  const p3 = await panelAt();
  await page.mouse.move(vc[0], vc[1]); await page.keyboard.press('Escape'); await sleep(200); await page.keyboard.press('k'); await sleep(300);
  const p4 = await panelAt();
  check('the position is remembered when the panel is closed and opened again', !(await ev(() => document.getElementById('calPanel').hidden)) && Math.abs(p4.x - p3.x) < 2 && Math.abs(p4.y - p3.y) < 2, `${p3.x.toFixed(0)},${p3.y.toFixed(0)} → ${p4.x.toFixed(0)},${p4.y.toFixed(0)}`);
  g0 = await grip(); await page.mouse.click(g0[0], g0[1], { clickCount: 2 }); await sleep(200);
  const p5 = await panelAt();
  check('double-click on the header puts it back', Math.abs(p5.x - p0.x) < 2 && Math.abs(p5.y - p0.y) < 2, `${p5.x.toFixed(0)},${p5.y.toFixed(0)}`);
  await page.click('#calTabs [data-ct=two]'); await page.click('#cpLen', { clickCount: 3 }); await page.type('#cpLen', '10'); await page.$eval('#cpName', (e) => (e.value = ''));
  await page.type('#cpName', 'bar 10 mm');
  const [bx0, by] = G.bar_px[0], bx1 = G.bar_px[1][0];
  const loupe = await drag([bx0 + 3, by - 20], [bx1 - 3, by - 20], { holdCheck: async (e) => {
    await sleep(120);
    // loupe: 150 CSS px square, 22 px right/below the cursor (flipped near the edges), amber border
    const [edgeX] = await scr([bx1, by - 20]);
    return ev(([x, y], edgeX) => { const c = document.getElementById('ovCanvas'); const r = c.getBoundingClientRect(); const d = devicePixelRatio; const g = c.getContext('2d');
      let lx = (x - r.x + 22), ly = (y - r.y + 22); if ((lx + 150) * d > c.width) lx = x - r.x - 22 - 150; if ((ly + 150) * d > c.height) ly = y - r.y - 22 - 150;
      // Sample the stroke center above the measurement line. The bar ends 3 source pixels to the right of the pointer.
      const px = (u) => Array.from(g.getImageData(Math.floor(u * d), Math.floor((ly + 50) * d), 1, 1).data);
      const scale = (edgeX - x) / 3 * 5;
      return { border: px(lx), dark: px(lx + 75 + 2 * scale), light: px(lx + 75 + 4 * scale),
        picking: document.getElementById('calPanel').classList.contains('picking') };
    }, e, edgeX);
  } });
  check('loupe drawn next to the cursor while dragging (amber frame, opaque 5× bar edge)',
    loupe.border[0] > 200 && loupe.border[1] > 130 && loupe.border[2] < 110
    && loupe.dark[3] === 255 && loupe.light[3] === 255 && loupe.dark[0] < 110 && loupe.light[0] > 150, JSON.stringify(loupe));
  check('the panel fades and lets the pointer through while a pick is dragged, and comes back after', loupe.picking === true && !(await ev(() => document.getElementById('calPanel').classList.contains('picking'))));
  await page.click('#cpRepeat');
  await drag([bx0 - 2, by + 25], [bx1 + 2, by + 25]);
  await page.click('#cpRepeat');
  await drag([bx0 + 1, by], [bx1 - 2, by]);
  const spread = await txt('#cpSpread');
  check('three picks listed with their spread', /^3 picks · mean .*µm\/px · spread [\d.]+ %/.test(spread), spread);
  await page.screenshot({ path: path.join(OUT, 'cal-two-point-picks.png') });
  check('edge snap is on by default', await ev(() => document.getElementById('cpSnap').checked));
  let resp = waitResp('/api/scope/calibrate/two-point'); await page.click('#cpSave'); let r = await (await resp).json();
  check('two-point saved: snapped picks give 33.33 µm/px (±0.3 %)', r.ok && r.snapped && near(r.mm_per_px, TRUE_MMPP, 0.003), `${r.mm_per_px && (r.mm_per_px * 1000).toFixed(4)} µm/px, spread ${r.spread_pct && r.spread_pct.toFixed(3)} %`);
  check('snapped ends land on the bar edges (±0.3 px)', r.pairs_px.every(([a, z]) => Math.abs(a[0] - bx0) < 0.3 && Math.abs(z[0] - bx1) < 0.3), JSON.stringify(r.pairs_px.map(([a, z]) => [a[0].toFixed(2), z[0].toFixed(2)])));
  const twoId = r.calibration.id;
  await sleep(500);
  let chip = await txt('#calChip');
  check('chip: name · µm/px · ±% · age', /^CAL bar 10 mm · 33\.3\d µm\/px · ±0\.\d\d % · new$/.test(chip), chip);

  log('\n== ruler: drag along the ticks → ticks detected and drawn');
  await page.click('#calTabs [data-ct=ruler]'); await page.click('#cpRPitch', { clickCount: 3 }); await page.type('#cpRPitch', String(G.ruler_pitch_mm));
  await page.$eval('#cpName', (e) => (e.value = '')); await page.type('#cpName', 'ruler 1 mm');
  await drag(G.ruler_px[0], G.ruler_px[1]);
  resp = waitResp('/api/scope/calibrate/ruler'); await page.click('#cpMeasure'); r = await (await resp).json();
  check('ruler: 21 ticks, 33.33 µm/px (±0.1 %)', r.ok && r.runs[0].n_ticks === 21 && near(r.mm_per_px, TRUE_MMPP, 0.001), `${r.runs && r.runs[0].n_ticks} ticks, ${r.mm_per_px && (r.mm_per_px * 1000).toFixed(4)} µm/px, spread ${r.spread_pct}`);
  await sleep(400);
  const viz = await ev(() => { const v = BJ.cam.calPanel.viz(); return v && { kind: v.kind, n: v.points.length }; });
  check('detected ticks are on the overlay layer', viz && viz.kind === 'ticks' && viz.n === 21, JSON.stringify(viz));
  const t5 = await scr(r.runs[0].ticks_px[5]);
  const tp = await ovPixel(t5[0], t5[1] - 6);
  check('… and drawn at a detected tick (cyan pixel)', tp[3] > 0 && tp[2] > 150 && tp[0] < 140, `rgba ${tp}`);
  await page.screenshot({ path: path.join(OUT, 'cal-ruler-ticks.png') });

  log('\n== grid');
  await page.click('#calTabs [data-ct=grid]');
  await page.$eval('#cpPitch', (e) => (e.value = '0'));
  resp = waitResp('/api/scope/calibrate/grid'); await page.click('#cpDetect'); r = await (await resp).json();
  await page.waitForSelector('#cpMsg.bad');
  check('invalid grid input reports the error and leaves Detect usable', !r.ok && (await txt('#cpMsg')).includes(r.message)
    && await ev(() => !document.getElementById('cpDetect').disabled));
  await page.$eval('#cpPitch', (e) => (e.value = '1'));
  await page.$eval('#cpName', (e) => (e.value = '')); await page.type('#cpName', 'checker 1 mm');
  resp = waitResp('/api/scope/calibrate/grid'); await page.click('#cpDetect'); r = await (await resp).json();
  check('grid: 54 corners, 33.33 µm/px (±0.1 %), rms < 2 µm', r.ok && r.n_points === 54 && near(r.calibration.mm_per_px, TRUE_MMPP, 0.001) && r.rms_um < 2, `${r.n_points} pts, rms ${r.rms_um} µm`);
  await sleep(500);
  check('panel reports the result', /checker 1 mm/.test(await txt('#cpMsg')) && /rms/.test(await txt('#cpMsg')), await txt('#cpMsg'));
  const gridId = r.calibration.id;
  // the browser mirror matches the server (measurement + uncertainty)
  const line = await api('/api/scope/overlays', { kind: 'line', points: [[100, 600], [1100, 650]], units: 'px', label: 'M1' });
  await sleep(400);
  const js = await ev((o) => { const m = BJ.camMath.measure(o.kind, o.points, BJ.cam.imgW(), BJ.cam.imgH(), BJ.ov.calibration); return [BJ.camMath.fmt(m), BJ.camMath.fmtU(m)]; }, line.overlay);
  check('browser mirror = server: value and ± uncertainty', js[0] === line.overlay.measure_text && js[1] === line.overlay.uncertainty.text, `${js.join(' ')} vs ${line.overlay.measure_text_u}`);
  check('overlay list shows the uncertainty', (await txt('#ovList')).includes(line.overlay.uncertainty.text), await txt('#ovList'));
  check('scale bar uses the visible axis of an anisotropic calibration', await ev(() => {
    const c = { model: { kind: 'scale', mm_per_px_x: 0.01, mm_per_px_y: 0.02 } };
    return BJ.camMath.barPxMm(c) === 100 && BJ.camMath.barPxMm(c, 90) === 50 && BJ.camMath.barPxMm(c, 180) === 100;
  }));

  log('\n== check: pass / fail, correction offered but never applied');
  await page.click('#calTabs [data-ct=check]');
  await drag([bx0 + 0.3, by + 40], [bx1 - 0.3, by + 40]);    // ≈ the bar length (picking ±1 px)
  await page.click('#cpTrue', { clickCount: 3 }); await page.type('#cpTrue', '10');
  resp = waitResp('/api/scope/calibration/check'); await page.click('#cpCheck'); r = await (await resp).json();
  await sleep(200);
  check('Check 10 mm → PASS with error %', r.ok && r.pass && /PASS/.test(await txt('#cpMsg')) && /error [+-][\d.]+ %/.test(await txt('#cpMsg')), await txt('#cpMsg'));
  await page.click('#cpTrue', { clickCount: 3 }); await page.type('#cpTrue', '10.4');
  resp = waitResp('/api/scope/calibration/check'); await page.click('#cpCheck'); r = await (await resp).json();
  await sleep(200);
  check('Check 10.4 mm → FAIL, correction offered (button), not applied', r.ok && !r.pass && /FAIL/.test(await txt('#cpMsg')) && await ev(() => !document.getElementById('cpFix').hidden), await txt('#cpMsg'));
  const still = (await api(`/api/scope/calibration/${gridId}`, null, 'GET')).calibration;
  check('… the calibration is unchanged and carries the last check', near(still.mm_per_px, TRUE_MMPP, 0.001) && still.last_check && still.last_check.pass === false);
  await sleep(300);
  check('side box shows the last check result', /last check FAIL/.test(await txt('#calBox')), await txt('#calBox'));
  await page.screenshot({ path: path.join(OUT, 'cal-check-fail.png') });

  log('\n== profiles');
  await page.select('#calSel', twoId); await page.click('#calUse'); await sleep(600);
  chip = await txt('#calChip');
  check('switching profile → chip names the two-point calibration', /^CAL bar 10 mm/.test(chip) && (await api('/api/scope/overlays', null, 'GET')).calibration.id === twoId, chip);
  check('switching profiles clears the previous correction offer', await ev(() => document.getElementById('cpFix').hidden && !BJ.cam.calPanel.state.last));
  const opts = await ev(() => [...document.querySelectorAll('#calSel option')].map((o) => o.textContent));
  check('profile list: 3 calibrations with method, µm/px, ±%', opts.length === 4 && opts.slice(1).every((o) => /^● .* · (two_point|ruler|grid_checker) · 1280×720 · 33\.3\d µm\/px ±/.test(o)), opts.slice(1).join(' | '));

  log('\n== preset (rough) and plane model');
  await page.click('#calTabs [data-ct=preset]'); await sleep(300);
  check('presets labelled rough', await ev(() => [...document.querySelectorAll('#cpPreset option')].every((o) => / — rough$/.test(o.textContent)) && document.querySelectorAll('#cpPreset option').length > 5));
  await page.select('#cpPreset', 'card_85_60');
  await page.click('#cpSnap');                                   // off
  await drag([bx0, by - 30], [bx1, by - 30]);
  resp = waitResp('/api/scope/calibrate/two-point'); await page.click('#cpSave'); r = await (await resp).json(); await sleep(500);
  chip = await txt('#calChip');
  check('preset calibration → chip warns "rough"', r.ok && r.calibration.target.rough && /⚠ rough/.test(chip) && await ev(() => document.getElementById('calChip').classList.contains('warn')), chip);
  r = await api('/api/scope/calibrate/grid', { cols: 9, rows: 6, pitch_mm: 1, model: 'plane', name: 'plane' }); await sleep(600);
  const pl = await ev((id) => { const o = BJ.ov.items.find((x) => x.id === id); const m = BJ.camMath.measure(o.kind, o.points, BJ.cam.imgW(), BJ.cam.imgH(), BJ.ov.calibration); return { pending: !!m.pending, mm: m.length_mm, list: document.getElementById('ovList').textContent, server: o.measure_text }; }, line.overlay.id);
  check('plane model: the browser does not compute mm (pending) and shows the server value', r.ok && pl.pending && pl.mm == null && pl.list.includes(pl.server) && / mm$/.test(pl.server), `${pl.server}`);
  await api('/api/scope/calibration/use', { id: gridId }); await sleep(400);

  log('\n== mismatch: resolution change → px only, warning, re-check prompt');
  await ev(() => { const s = document.getElementById('camRes'); s.value = '640x480'; s.dispatchEvent(new Event('change')); });
  await sleep(3000);
  let w = await ev(() => BJ.cam.imgW());
  if (w === 1280) {   // the fake file camera may refuse other sizes: announce a different source size instead
    await ev(() => BJ.send({ type: 'camera', live: true, device: BJ.S.frame.camera, w: 640, h: 360 })); await sleep(800);
  }
  let ovs = await api('/api/scope/overlays', null, 'GET');
  const it = ovs.items.find((o) => o.id === line.overlay.id);
  check('server: calibration not applied, px only + warning', !ovs.calibration && /NOT shown/.test(ovs.calibration_warning) && / px$/.test(it.measure_text) && !it.uncertainty, `${it.measure_text} — ${(ovs.calibration_warning || '').slice(0, 90)}`);
  chip = await txt('#calChip');
  check('chip warns', /^⚠/.test(chip) && await ev(() => document.getElementById('calChip').classList.contains('warn')), chip);
  check('no mm in the overlay list', !/ mm|µm/.test(await txt('#ovList')), await txt('#ovList'));
  check('non-blocking prompt about the resolution change', await ev(() => !document.getElementById('calPrompt').hidden) && /resolution changed/.test(await txt('#calPrompt')), await txt('#calPrompt'));
  await page.screenshot({ path: path.join(OUT, 'cal-mismatch.png') });
  await ev(() => { const s = document.getElementById('camRes'); s.value = ''; s.dispatchEvent(new Event('change')); }); await sleep(2500);
  await ev(() => BJ.send({ type: 'camera', live: true, device: BJ.S.frame.camera || 'x', w: BJ.cam.imgW(), h: BJ.cam.imgH() })); await sleep(800);
  ovs = await api('/api/scope/overlays', null, 'GET');
  check('back at 1280×720 the calibration applies again', ovs.calibration && ovs.calibration.id === gridId && / mm$/.test(ovs.items.find((o) => o.id === line.overlay.id).measure_text));
  await page.click('#calPrompt [data-cpa=later]').catch(() => {});

  log('\n== session start with an old calibration → re-check prompt');
  await ev(() => { BJ.ov.calibration.flags = ['old']; BJ.ov.calibration.created_ts = Date.now() / 1000 - 9 * 86400; });
  await api('/api/session/stop', {}); await sleep(400); await api('/api/session/start', { name: 'calibration e2e 2' }); await sleep(800);
  check('prompt offers a re-check', await ev(() => !document.getElementById('calPrompt').hidden) && /9 d old/.test(await txt('#calPrompt')), await txt('#calPrompt'));
  await page.click('#calPrompt [data-cpa=check]'); await sleep(300);
  check('… Check opens the panel on the Check tab', await ev(() => !document.getElementById('calPanel').hidden && document.querySelector('#calTabs [data-ct=check]').classList.contains('on')));

  log('\n== composite + timeline');
  await page.keyboard.press('Escape'); await sleep(200);
  check('Esc closes the panel, tool back to select', await ev(() => document.getElementById('calPanel').hidden && document.querySelector('[data-tool=select]').classList.contains('on')));
  await api('/api/view/layout', { main: 'cam', pips: [{ src: 'dps', corner: 'tr', w: 0.24 }] });
  await page.keyboard.press('4'); await sleep(1500);
  await page.screenshot({ path: path.join(OUT, 'cal-composite.png') });
  check('composite draws the microscope with overlays', await ev(() => !!BJ.cam.lastInto()));
  await page.keyboard.press('3');
  const all = (await api('/api/events?limit=500&id=' + encodeURIComponent(sess1), null, 'GET')).events || [];
  const ct = all.filter((e) => e.type === 'calibration').map((e) => e.text);
  check('timeline: calibrate ×3, check PASS + FAIL, profile switch', ct.filter((t) => t.startsWith('calibrated')).length >= 3 && ct.some((t) => /PASS/.test(t)) && ct.some((t) => /FAIL/.test(t)) && ct.some((t) => t.startsWith('using calibration')), `${ct.length} calibration events`);
  check('no page errors', errs.length === 0, errs.slice(0, 2).join(' | '));
  await api('/api/session/stop', {});
} catch (e) { fail++; log('  FAIL exception', e.stack); } finally { await b.close(); }
log(`\n${pass} passed, ${fail} failed`); process.exit(fail ? 1 : 0);
