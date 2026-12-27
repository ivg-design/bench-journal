// Passive launch checks on an isolated testserver_up.sh instance with both guarded PTYs.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';

const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2] || 'http://127.0.0.1:8795';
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
  await page.goto(base + '/?autocam=0', { waitUntil: 'networkidle0' });
  await page.waitForFunction(() => $('preflightBtn').textContent === '2 linked' && BJ.S.o2.status.dmm);
  assert(await page.$eval('#preflight', el => el.hidden));
  await page.click('#drawerBtn');
  await page.click('#preflightBtn');
  await page.waitForSelector('#preflight', { visible: true });
  const details = await page.$eval('#preflight', el => el.innerText);
  assert.equal(details.match(/Connected · emulator/g)?.length, 2, details);
  assert.match(details, /DCV .*s ago/);
  assert.match(details, /Output off/);
  assert.equal(await page.evaluate(() => document.elementFromPoint(innerWidth - 70, $('preflight').getBoundingClientRect().top + 12).closest('#preflight') !== null), true);
  await page.keyboard.press('Escape');
  assert(await page.evaluate(() => $('preflight').hidden && !$('drawer').hidden && document.activeElement === $('preflightBtn')));
  await page.click('#drawerBtn');
  console.log('PASS automatic link summary, emulator identity, read-back age, output, Escape over Journal');

  // Synchronous, local-only snapshots. No commands or instrument setting changes.
  const samples = await page.evaluate(() => {
    const { o2, dps } = BJ.S;
    const sample = (meter, supply) => {
      BJ.S.o2 = meter;
      BJ.S.dps = supply;
      $('preflightBtn').click();
      const text = [$('preflightBtn').textContent, $('preflight').innerText].join(' ');
      $('preflightBtn').click();
      return text;
    };
    const at = Date.now() / 1000;
    try {
      return [
        sample({ connected: false }, { connected: false }),
        sample({ connected: true, at, link: { emulator: false }, status: { mode: 'DMM', dmm: { function: 'DCV', value: 0, unit: 'V', age_ms: 12000 } } },
          { connected: true, at, status: {} }),
        sample({ connected: true, at, status: { mode: 'DMM' } }, { connected: true, at, status: { vout: 0 } }),
      ];
    } finally { BJ.S.o2 = o2; BJ.S.dps = dps; }
  });
  assert.match(samples[0], /^Idle .*not connected/s);
  assert.match(samples[1], /Connected · hardware/);
  assert.match(samples[1], /0 V · 12 s ago · stale/);
  assert.match(samples[1], /HOLD unknown · REL unknown/);
  assert.match(samples[2], /DMM · No data/);
  for (const text of samples) assert.doesNotMatch(text, /Output (on|off)|\bpass\b/i);
  console.log('PASS idle, stale, missing data, unknown flags and unreported output');

  await page.click('#preflightBtn');
  for (const width of [1440, 390, 1391, 1251, 1161, 1081, 721, 320]) {
    await page.setViewport({ width, height: 840 });
    const bounds = await page.evaluate(() => {
      if (innerWidth === 1391) {
        // Exercise the longest sync label and a four-digit timeline count as well.
        $('syncChip').style.width = '150px';
        $('tlCount').textContent = '1000';
      }
      const ids = ['sessBtn', 'views', 'syncChip', 'drawerBtn', 'exportBtn', 'preflightBtn', 'linkState', 'preflight'];
      const boxes = ids.map(id => $(id).getBoundingClientRect());
      return ids.filter((id, i) => {
        const a = boxes[i];
        return a.left < 0 || a.right > innerWidth || a.top < 0 || a.bottom > innerHeight ||
          boxes.slice(i + 1).some(b => a.right > b.left && b.right > a.left && a.top < b.bottom && b.top < a.bottom);
      });
    });
    assert.deepEqual(bounds, [], 'Header and panel fit at ' + width + 'px: ' + bounds);
    if (process.argv[3] && [1440, 390].includes(width)) await page.screenshot({ path: process.argv[3] + '/preflight-' + width + '.png' });
  }
  await page.goto(base + '/?solo=o2&autocam=0', { waitUntil: 'networkidle0' });
  assert(await page.evaluate(() => $('preflightBtn').hidden && $('preflight').hidden));
  const after = await requireEmulators(base);
  assert(!after.session && !after.o2_control && !after.camera_tabs && after.dps.status.output === 'STOP');
  assert.deepEqual(writes, []);
  assert.deepEqual(errors, []);
  console.log('PASS narrow layouts, no popout checks, no POSTs, session or control changes');
} finally {
  await browser.close();
}
