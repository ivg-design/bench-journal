// Run on a fresh tests/testserver_up.sh instance. Local git only, with a simulated gh login.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { requireEmulators } from './require_emulators.mjs';
const require = createRequire(new URL('./node/package.json', import.meta.url));
const puppeteer = require('puppeteer-core');
const base = process.argv[2] || 'http://127.0.0.1:8788';
const state = await requireEmulators(base);
assert(!state.session && !state.sync.project, 'Use a clean test server');
const browser = await puppeteer.launch({
  executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  headless: true, defaultViewport: { width: 1440, height: 900 },
});
try {
  const page = await browser.newPage();
  let checks = 0;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.setRequestInterception(true);
  page.on('request', request => {
    if (request.url() !== base + '/api/sync/gh') return request.continue();
    checks++;
    return request.respond({ contentType: 'application/json', body: JSON.stringify({ ok: true, logged_in: true, user: 'fixture' }) });
  });
  await page.goto(base + '/?autocam=0', { waitUntil: 'networkidle0' });
  const post = async (url, body = {}) => {
    const result = await page.evaluate((p, b) => BJ.api(p, b), url, body);
    assert.equal(result.ok, true, result.message);
  };
  await post('/api/project/create', { name: 'Test project' });
  await page.waitForFunction(() => $('syncChip').textContent.includes('Test project'));
  assert.equal(checks, 0);
  console.log('PASS no background gh lookup at startup or project activation');
  await page.click('#syncChip');
  await page.waitForFunction(() => !$('syGhRow').hidden && $('syGhUser').textContent.includes('fixture'));
  assert.equal(checks, 1);
  console.log('PASS the project tab requests gh on demand');
  await post('/api/session/start', { name: 'Automatic commit' });
  await post('/api/note', { text: 'Background change' });
  await page.waitForFunction(() => $('syStatus').textContent.includes('Background change'));
  assert.equal(checks, 1);
  console.log('PASS automatic commit updates the visible drawer without another credential check');
  await post('/api/session/stop');
  await post('/api/project/use', { slug: null });
  await page.waitForFunction(() => $('syGhRow').hidden && $('syncChip').textContent === 'no project');
  assert.deepEqual(errors, []);
  console.log('PASS switching out of project clears the drawer and chip, no page errors');
} finally {
  await browser.close();
}
