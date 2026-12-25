// README screenshots (docs/images/): the test server on the pty emulators and a synthetic camera frame.
// Never real hardware and never a real camera: it aborts unless both instruments are emulators.
//
//   BJ_TEST_RUN=$PWD/tests/run-shots bash tests/testserver_up.sh
//   node tests/make_screenshots.mjs [http://127.0.0.1:8788] [docs/images]
//
// The fake camera plays tests/make_calib_video.py's frame (a calibration slide: checkerboard, 10 mm bar, 1 mm ruler).
// Chrome is started in a temp folder with a relative file name, so the camera label is just "demo-microscope.y4m".
import fs from 'node:fs'; import os from 'node:os'; import path from 'node:path'; import { createRequire } from 'node:module'; import { execFileSync } from 'node:child_process';
const HERE = path.dirname(new URL(import.meta.url).pathname);
const require = createRequire(path.join(HERE, 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
const BASE = process.argv[2] || 'http://127.0.0.1:8788';
const OUT = path.resolve(process.argv[3] || path.join(HERE, '..', 'docs', 'images'));
const PY = path.join(HERE, '..', '.venv', 'bin', 'python');
const WIDTH = 1800;                       // saved width; rendered at 2880 and scaled down so text stays crisp
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const call = async (p, b, { ui = false, method } = {}) => (await fetch(BASE + p, { method: method || (b ? 'POST' : 'GET'),
  headers: { 'Content-Type': 'application/json', ...(ui ? { 'X-Bench-UI': '1' } : {}) }, body: b ? JSON.stringify(ui ? b : { author: 'agent', ...b }) : undefined })).json();
const state = () => call('/api/state');

let st = await state();
for (let k = 0; k < 40 && !(st.dps.connected && st.o2.connected); k++) { await sleep(250); st = await state(); }
if (!(st.dps.connected && st.o2.connected && st.dps.status.emulator === true && /^\/dev\/ttys\d+$/.test(st.dps.status.port) && /^\/dev\/ttys\d+$/.test(st.o2.status.port))) {
  console.log('ABORT: both instruments must be the pty emulators (start tests/testserver_up.sh)'); process.exit(2);
}
fs.mkdirSync(OUT, { recursive: true });
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'bj-shots-'));
const G = JSON.parse(execFileSync(PY, [path.join(HERE, 'make_calib_video.py'), path.join(tmp, 'demo-microscope.y4m')], { encoding: 'utf8' }));
process.chdir(tmp);

const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new', userDataDir: fs.mkdtempSync(path.join(os.tmpdir(), 'bj-shots-profile-')),
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run', '--use-file-for-fake-video-capture=demo-microscope.y4m'], defaultViewport: { width: 1440, height: 900, deviceScaleFactor: 2 } });
const page = await b.newPage(); const errs = []; page.on('pageerror', (e) => errs.push(String(e)));
const shot = async (name, sel) => {
  const f = path.join(OUT, name);
  if (sel) await (await page.$(sel)).screenshot({ path: f }); else await page.screenshot({ path: f });
  execFileSync(PY, ['-c', 'import sys\nfrom PIL import Image\nim = Image.open(sys.argv[1]).convert("RGB")\nw = int(sys.argv[2])\nim.resize((w, round(im.height * w / im.width)), Image.LANCZOS).save(sys.argv[1], optimize=True)', f, String(WIDTH)]);
  console.log(`  ${name}  ${(fs.statSync(f).size / 1024).toFixed(0)} kB`);
};
const key = async (k, ms = 1200) => { await page.keyboard.press(k); await sleep(ms); };
let dpsOn = false;
try {
  await call('/api/scope/overlays/clear', { include_locked: true });
  await call('/api/session/start', { name: 'bring-up demo' });
  // 2C23T: scope with both channels;  DPS: a setpoint step with the (emulated) output on, so the chart has a story
  await call('/api/o2/control', { enabled: true }); await call('/api/o2/mode', { mode: 'scope' }); await call('/api/o2/scope', { what: 'ch', ch: 2, value: 1 });
  await call('/api/dps/set', { v: 3.3, i: 1.0 });
  const prep = await call('/api/dps/prepare_on', {});
  if (!prep.ok || prep.status.emulator !== true) throw new Error('not an emulator: the output stays off');
  dpsOn = (await call('/api/dps/on', { token: prep.token })).ok === true;
  await page.goto(BASE + '/?autocam=1', { waitUntil: 'networkidle0' }); await sleep(3000);
  await page.evaluate(() => localStorage.removeItem('bj.calPanelPos'));
  await sleep(5000);
  await call('/api/chart/marker', { chart: 'dps', t: Date.now() / 1000, label: 'step to 5.1 V' });
  await call('/api/dps/set', { v: 5.1, i: 1.0 });

  // microscope: calibrate on the ruler in the panel (as a person would), then measurements by the user and pointers by an agent
  await key('3', 1500);
  const [r0, r1] = G.ruler_px, [b0, b1] = G.bar_px;
  // screen (CSS px) position of a source-pixel point of the camera image
  const scr = (p) => page.evaluate((p) => { const r = document.getElementById('ovCanvas').getBoundingClientRect(); const q = BJ.cam.toScreen([p[0] / BJ.cam.imgW(), p[1] / BJ.cam.imgH()]); return [r.x + q[0] / devicePixelRatio, r.y + q[1] / devicePixelRatio]; }, p);
  const drag = async (a, z) => { await page.mouse.move(a[0], a[1]); await page.mouse.down(); await page.mouse.move(z[0], z[1], { steps: 8 }); await page.mouse.up(); await sleep(300); };
  let m = await scr([640, 360]); await page.mouse.move(m[0], m[1]);
  await page.keyboard.press('k'); await sleep(500); await page.click('#calTabs [data-ct=ruler]');
  await page.click('#cpRPitch', { clickCount: 3 }); await page.type('#cpRPitch', String(G.ruler_pitch_mm));
  await page.$eval('#cpName', (e) => (e.value = '')); await page.type('#cpName', '0.7x ring');
  await drag(await scr(r0), await scr(r1));
  const done = page.waitForResponse((r) => r.url().includes('/api/scope/calibrate/ruler'), { timeout: 20000 });
  await page.click('#cpMeasure'); const cal = await (await done).json();
  if (!cal.ok) throw new Error(`calibration failed: ${cal.message}`);
  await sleep(800);
  m = await scr([640, 492]); await page.mouse.move(m[0], m[1]); await sleep(500);        // the loupe on a tick
  await shot('calibration.png');
  m = await scr([640, 360]); await page.mouse.move(m[0], m[1]); await page.keyboard.press('Escape'); await sleep(400);

  const U = (o) => call('/api/scope/overlays', { units: 'px', ...o }, { ui: true });
  await U({ kind: 'caliper', points: [[b0[0], b0[1] - 75], [b1[0], b1[1] - 75]], label: 'bar' });
  await U({ kind: 'rect', points: [[100, 100], [370, 280]], label: 'pattern' });
  await U({ kind: 'circle', points: [[1105, 470], [1145, 470]] });
  await call('/api/scope/overlays', { kind: 'arrow', units: 'px', points: [[800, 640], [905, 545]], color: 'attention', label: 'check focus' });
  await call('/api/scope/overlays', { kind: 'pin', units: 'px', points: [[640, 300]], number: 1, color: 'cyan' });
  await sleep(1500);

  await key('0', 2000); await page.mouse.move(700, 895);
  await shot('all.png');

  await key('3', 1500); await page.mouse.move(700, 895); await sleep(400);
  await shot('microscope.png');

  await key('2', 1500);
  await call('/api/chart/cursor', { chart: 'scope', mode: 'xy', x1: 0.0025, x2: 0.0075, y1: -1, y2: 1, ych: 'ch1' });
  await sleep(1500); await page.mouse.move(700, 895);
  await shot('scope.png');
  await call('/api/chart/cursor', { chart: 'scope', mode: 'off' });

  // composite: the picture itself (what a composite snapshot or recording contains)
  await key('4', 1500);
  await call('/api/view/preset/use', { name: 'Scope + microscope PiP + DPS' }); await sleep(2500); await page.mouse.move(700, 895);
  await shot('composite.png', '#compFrame');
  if (errs.length) console.log('page errors:', errs.slice(0, 3));
} finally {
  if (dpsOn) await call('/api/dps/off', {});
  await call('/api/session/stop', {});
  await b.close();
}
console.log(`screenshots in ${OUT}`); process.exit(errs.length ? 1 : 0);
