// Keep a Bench Journal page open (fake camera) for N seconds so camera-dependent API calls have a window.
// BJ_FAKE_VIDEO=/path/file.y4m makes the fake camera play that file (calibration tests).
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module';
const require = createRequire(path.join(path.dirname(new URL(import.meta.url).pathname), 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
const [url = 'http://127.0.0.1:8788/?autocam=1', secs = 120] = process.argv.slice(2);
const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new', userDataDir: fs.mkdtempSync('/tmp/bj-hold-'),
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run', ...(process.env.BJ_FAKE_VIDEO ? [`--use-file-for-fake-video-capture=${process.env.BJ_FAKE_VIDEO}`] : [])], defaultViewport: { width: 1440, height: 900 } });
const p = await b.newPage(); await p.goto(url, { waitUntil: 'networkidle0' });
console.log('page open'); await new Promise((r) => setTimeout(r, +secs * 1000)); await b.close();
