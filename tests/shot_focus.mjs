// screenshot a focused view: node tests/shot_focus.mjs URL OUT.png VIEW [W H] [js-to-run-before]
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module';
const require = createRequire(path.join(path.dirname(new URL(import.meta.url).pathname), 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
const [url, out, view = 'all', W = 1440, H = 900, pre = ''] = process.argv.slice(2);
const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new', userDataDir: fs.mkdtempSync('/tmp/bj-sf-'),
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run'], defaultViewport: { width: +W, height: +H, deviceScaleFactor: 2 } });
const p = await b.newPage(); const errs = []; p.on('pageerror', (e) => errs.push(String(e)));
await p.goto(url, { waitUntil: 'networkidle0' }); await new Promise((r) => setTimeout(r, 2500));
await p.evaluate((v) => BJ.setView(v), view); await new Promise((r) => setTimeout(r, 1500));
if (pre) { await p.evaluate(pre); await new Promise((r) => setTimeout(r, 1500)); }
const fit = await p.evaluate(() => ({ doc: [document.documentElement.scrollWidth, document.documentElement.scrollHeight], over: [...document.querySelectorAll('.panel')].filter((e) => e.offsetParent).map((e) => e.scrollHeight - e.clientHeight) }));
await p.screenshot({ path: out }); console.log(out, JSON.stringify(fit), errs.length ? 'ERRORS ' + errs.join(' | ') : 'no page errors'); await b.close();
