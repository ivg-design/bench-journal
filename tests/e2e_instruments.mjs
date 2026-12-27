// Exercise the visible, session-specific test plan without enabling either instrument or a camera.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdir } from 'node:fs/promises';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2] || 'http://127.0.0.1:8788';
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
  page.on('request', r => { if (r.method() === 'POST') writes.push(new URL(r.url()).pathname); });
  await page.goto(base + '/?autocam=0', { waitUntil: 'networkidle0' });
  await page.click('#drawerBtn');
  await page.click('[data-dtab="ck"]');
  await page.waitForSelector('#startInstruments:enabled', { visible: true });
  const original = await page.$eval('#ckTitle', el => el.textContent);
  await page.click('#startInstruments');
  await page.waitForFunction(() => BJ.S.ckState?.checklist === 'instruments' && $('ckNoSess').hidden);
  assert.equal(await page.$$eval('#ckBody .step', rows => rows.length), 14);
  console.log('PASS start from Journal and load all 14 instrument steps');
  await page.click('details[data-sec="meters"] summary');
  await page.click('[data-open="M2"]');
  await page.type('#mv-M2-cell', '1.55');
  await page.click('[data-manual="cell"]');
  await page.waitForFunction(() => BJ.S.ckState.steps.M2?.checks.cell?.verdict === 'pass');
  await page.click('[data-open="P1"]');
  await page.click('[data-take="vset"]');
  await page.waitForFunction(() => BJ.S.ckState.steps.P1?.checks.vset?.origin.emulator);
  const setting = await page.evaluate(() => BJ.S.ckState.steps.P1.checks.vset);
  assert.equal(setting.value, initial.dps.status.vset);
  assert.equal(setting.verdict, setting.value === 3 ? 'pass' : 'fail');
  assert(await page.evaluate(() => $('dCk').scrollWidth <= $('dCk').clientWidth + 1));
  if (process.argv[3]) {
    await mkdir(process.argv[3], { recursive: true });
    await page.$eval('#dCk', el => { el.scrollTop = 0; });
    await (await page.$('#drawer')).screenshot({ path: process.argv[3] + '/instrument-checklist.png' });
  }
  console.log('PASS manual voltage and live emulator setpoint, drawer fits');
  await page.click('#sessBtn');
  await page.waitForFunction(title => !BJ.S.session && $('ckTitle').textContent === title, {}, original);
  assert.equal(await page.$eval('#startInstruments', el => el.disabled), false);
  const after = await requireEmulators(base);
  assert(!after.o2_control && !after.camera_tabs && !after.session && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, ['/api/session/start', '/api/checklist/reading', '/api/checklist/reading', '/api/session/stop']);
  assert.deepEqual(errors, []);
  console.log('PASS normal checklist restored, outputs and control unchanged, no instrument writes or page errors');
} finally {
  await browser.close();
}
