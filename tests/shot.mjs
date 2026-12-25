// Screenshot a Bench Journal page: node tests/shot.mjs URL OUT.png [W H waitMs] [--fakecam]
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module';
const require = createRequire(path.join(path.dirname(new URL(import.meta.url).pathname), 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
const a = process.argv.slice(2); const fake = a.includes('--fakecam'); const pos = a.filter((x) => !x.startsWith('--'));
const [url, out, W = 1440, Hh = 900, wait = 4000] = pos;
const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new',
  userDataDir: fs.mkdtempSync('/tmp/bj-shot-'), args: ['--no-first-run', ...(fake ? ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] : [])],
  defaultViewport: { width: +W, height: +Hh, deviceScaleFactor: 2 } });
const p = await b.newPage(); const errs = []; p.on('pageerror', (e) => errs.push(String(e))); p.on('console', (m) => m.type() === 'error' && errs.push(m.text()));
await p.goto(url, { waitUntil: 'networkidle0' }); await new Promise((r) => setTimeout(r, +wait));
const fit = await p.evaluate(() => ({ docH: document.documentElement.scrollHeight, winH: innerHeight, docW: document.documentElement.scrollWidth, winW: innerWidth,
  over: [...document.querySelectorAll('.panel')].filter((e) => e.offsetParent).map((e) => ({ id: e.id, scroll: e.scrollHeight - e.clientHeight })) }));
await p.screenshot({ path: out }); console.log('screenshot', out, JSON.stringify(fit), errs.length ? 'ERRORS: ' + errs.join(' | ') : 'no page errors'); await b.close();
