// Removing and editing microscope overlays: right-click menu, select + Delete, eraser, lock, undo/redo, agent overlays,
// hit-test tolerance, composite right-click. Headless Chrome + fake camera, test server.
import fs from 'node:fs'; import path from 'node:path'; import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
const HERE = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(HERE, 'node', 'x.js'));
const puppeteer = require('puppeteer-core');
import { requireEmulators } from './require_emulators.mjs';
const BASE = process.argv[2] || 'http://127.0.0.1:8788';
await requireEmulators(BASE);
const OUT = process.argv[3] || path.join(HERE, 'run', 'shots2');
fs.mkdirSync(OUT, { recursive: true });
let pass = 0, fail = 0;
const log = (...a) => console.log(...a);
const check = (n, c, d = '') => { c ? pass++ : fail++; log(`  ${c ? 'PASS' : 'FAIL'} ${n}${d ? ' — ' + d : ''}`); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (p, b, m = 'POST') => (await fetch(BASE + p, { method: m, headers: { 'Content-Type': 'application/json' }, body: b ? JSON.stringify({ author: 'agent', ...b }) : undefined })).json();
const ovs = async () => (await api('/api/scope/overlays', null, 'GET')).items;

const b = await puppeteer.launch({ executablePath: process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', headless: 'new',
  args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--no-first-run'], defaultViewport: { width: 1440, height: 900, deviceScaleFactor: 2 } });
const page = await b.newPage(); const errs = []; page.on('pageerror', (e) => errs.push(String(e)));
const ev = (fn, ...a) => page.evaluate(fn, ...a);
// screen (CSS px) position of an image-normalized point
const scr = async (p) => ev((p) => { const r = document.getElementById('ovCanvas').getBoundingClientRect(); const q = BJ.cam.toScreen(p); return [r.x + q[0] / devicePixelRatio, r.y + q[1] / devicePixelRatio]; }, p);
const menuItems = () => ev(() => { const m = document.querySelector('.ctxmenu'); return m && !m.hidden ? [...m.querySelectorAll('button[data-m]')].map((x) => x.dataset.m + (x.disabled ? ':off' : '')) : null; });
const clickMenu = (m) => page.click(`.ctxmenu button[data-m=${m}]`);
try {
  await api('/api/scope/overlays/clear', { include_locked: true });
  await api('/api/session/start', { name: 'overlay removal test' });
  await page.goto(BASE + '/?autocam=1', { waitUntil: 'networkidle0' }); await sleep(2500);
  await page.keyboard.press('3'); await sleep(1200);
  // a user line (drawn with the mouse) and an agent arrow
  await page.click('[data-tool=line]');
  let a = await scr([0.2, 0.5]), z = await scr([0.5, 0.5]);
  await page.mouse.move(a[0], a[1]); await page.mouse.down(); await page.mouse.move(z[0], z[1], { steps: 6 }); await page.mouse.up(); await sleep(700);
  await api('/api/scope/overlays', { kind: 'arrow', points: [[0.7, 0.2], [0.6, 0.35]], color: 'attention', label: 'look', author: 'agent', blink: true, ttl: 600 }); await sleep(600);
  let L = await ovs(); const line = L.find((o) => o.kind === 'line'), arrow = L.find((o) => o.kind === 'arrow');
  check('setup: user line + agent arrow', line && line.author === 'user' && arrow && arrow.author === 'agent');
  await page.click('[data-tool=select]');

  log('\n== hit-test tolerance (≥ 8 px on thin lines)');
  const mid = await scr([0.35, 0.5]);
  await page.mouse.click(mid[0], mid[1] + 7, { button: 'right' }); await sleep(250);
  let items = await menuItems();
  check('right-click 7 px off the line → its menu', items && items.includes('delete'), JSON.stringify(items));
  await page.keyboard.press('Escape'); await sleep(150);
  await page.mouse.click(mid[0], mid[1] + 16, { button: 'right' }); await sleep(250);
  items = await menuItems();
  check('right-click 16 px off → empty-image menu', items && items.includes('clearall') && !items.includes('delete'), JSON.stringify(items));
  await page.keyboard.press('Escape'); await sleep(150);

  log('\n== right-click → Delete; undo / redo');
  await page.mouse.click(mid[0], mid[1], { button: 'right' }); await sleep(250); await clickMenu('delete'); await sleep(600);
  check('line deleted from the menu', !(await ovs()).some((o) => o.id === line.id));
  await page.keyboard.down('Meta'); await page.keyboard.press('z'); await page.keyboard.up('Meta'); await sleep(700);
  L = await ovs();
  check('⌘Z restores it (same id, same author)', L.some((o) => o.id === line.id && o.author === 'user' && o.kind === 'line'));
  await page.keyboard.down('Meta'); await page.keyboard.down('Shift'); await page.keyboard.press('z'); await page.keyboard.up('Shift'); await page.keyboard.up('Meta'); await sleep(700);
  check('⇧⌘Z removes it again', !(await ovs()).some((o) => o.id === line.id));
  await page.keyboard.down('Meta'); await page.keyboard.press('z'); await page.keyboard.up('Meta'); await sleep(700);

  log('\n== select + Delete key; agent overlay removal');
  const am = await scr([0.65, 0.275]);
  await page.mouse.click(am[0], am[1]); await sleep(200);
  check('click selects the agent arrow', await ev((id) => document.querySelector(`#ovList li[data-ov="${id}"]`).classList.contains('sel'), arrow.id));
  await page.keyboard.press('Delete'); await sleep(700);
  check('Delete removes the agent arrow', !(await ovs()).some((o) => o.id === arrow.id));
  let evs = (await api('/api/events?limit=40', null, 'GET')).events;
  check('removal logged: "user removed agent\'s arrow"', evs.some((e) => e.type === 'overlay' && /user removed agent's arrow/.test(e.text || '')), (evs.filter((e) => e.type === 'overlay').pop() || {}).text);
  await page.keyboard.down('Meta'); await page.keyboard.press('z'); await page.keyboard.up('Meta'); await sleep(700);
  check('undo restores the agent arrow under author "agent"', (await ovs()).some((o) => o.id === arrow.id && o.author === 'agent' && o.label === 'look'));
  const restored = (await ovs()).find((o) => o.id === arrow.id);
  check('undo preserves blink and the original expiry time', restored.blink && Math.abs(restored.expires - arrow.expires) < 1);
  await ev(async (id) => { await BJ.camOps.patchOverlay(BJ.ov.items.find((o) => o.id === id), { label: 'temporary' }); await BJ.camOps.undo(); }, line.id);
  check('undoing the first label restores an unlabeled line', !(await ovs()).find((o) => o.id === line.id).label);

  log('\n== lock; eraser');
  await page.mouse.click(mid[0], mid[1], { button: 'right' }); await sleep(250); await clickMenu('lock'); await sleep(600);
  check('locked from the menu', (await ovs()).find((o) => o.id === line.id).locked === true);
  await page.mouse.click(mid[0], mid[1], { button: 'right' }); await sleep(250);
  check('Delete is disabled on a locked overlay', (await menuItems()).includes('delete:off'));
  await page.keyboard.press('Escape');
  await api('/api/scope/overlays', { kind: 'circle', points: [[0.3, 0.75], [0.34, 0.75]], author: 'agent' }); await sleep(500);
  await page.keyboard.press('e'); await sleep(150);   // eraser tool
  const s1 = await scr([0.25, 0.5]), s2 = await scr([0.75, 0.5]), s3 = await scr([0.34, 0.75]), s4 = await scr([0.6, 0.3]);
  await page.mouse.move(s1[0], s1[1]); await page.mouse.down(); await page.mouse.move(s2[0], s2[1], { steps: 10 }); await page.mouse.move(s4[0], s4[1], { steps: 6 }); await page.mouse.move(s3[0], s3[1], { steps: 10 }); await page.mouse.up(); await sleep(900);
  L = await ovs();
  check('eraser removes what it crosses, keeps the locked line', L.some((o) => o.id === line.id) && !L.some((o) => o.kind === 'circle') && !L.some((o) => o.id === arrow.id), L.map((o) => o.kind + (o.locked ? '🔒' : '')).join(','));
  await page.keyboard.down('Meta'); await page.keyboard.press('z'); await page.keyboard.up('Meta'); await sleep(900);
  L = await ovs();
  check('one ⌘Z restores everything the eraser stroke removed', L.some((o) => o.kind === 'circle') && L.some((o) => o.id === arrow.id));
  await page.keyboard.press('s');

  log('\n== box select + Delete');
  const b1 = await scr([0.55, 0.1]), b2 = await scr([0.95, 0.95]);
  await page.mouse.move(b1[0], b1[1]); await page.mouse.down(); await page.mouse.move(b2[0], b2[1], { steps: 8 }); await page.mouse.up(); await sleep(250);
  const nsel = await ev(() => document.querySelectorAll('#ovList li.sel').length);
  check('drag box selects the overlays inside', nsel >= 1, `${nsel} selected`);
  await page.screenshot({ path: path.join(OUT, 'overlay-box-select.png') });

  log('\n== composite: right-click over the microscope');
  await api('/api/view/layout', { main: 'cam', pips: [{ src: 'dps', corner: 'tr', w: 0.24 }] });
  await page.keyboard.press('4'); await sleep(1800);
  const cpt = await ev((p) => { const li = BJ.cam.lastInto(); const q = li.m.transformPoint(new DOMPoint(p[0] * li.w, p[1] * li.h)); const r = document.getElementById('compFrame').getBoundingClientRect(); const k = r.width / 1920; return [r.x + q.x * k, r.y + q.y * k]; }, [0.35, 0.5]);
  await page.mouse.click(cpt[0], cpt[1], { button: 'right' }); await sleep(300);
  items = await menuItems();
  check('composite right-click opens the overlay menu', items && items.includes('lock'), JSON.stringify(items));
  await page.screenshot({ path: path.join(OUT, 'overlay-menu-composite.png') });
  await page.keyboard.press('Escape'); await page.keyboard.press('3'); await sleep(800);
  await page.mouse.click(mid[0], mid[1], { button: 'right' }); await sleep(250);
  await page.screenshot({ path: path.join(OUT, 'overlay-context-menu.png') });
  await page.keyboard.press('Escape');

  log('\n== undo depth ≥ 50');
  const d0 = await ev(() => BJ.camOps.undoDepth());
  await ev(async (id) => { for (let k = 0; k < 55; k++) { const o = BJ.ov.items.find((x) => x.id === id); await BJ.camOps.patchOverlay(o, { label: 'step ' + k }); await new Promise((r) => setTimeout(r, 30)); } }, arrow.id);
  const d1 = await ev(() => BJ.camOps.undoDepth());
  check('55 edits recorded (≥ 50 undo steps)', d1 - d0 >= 50, `${d1 - d0} new steps`);
  await ev(async () => { for (let k = 0; k < 55; k++) await BJ.camOps.undo(); });
  await sleep(600);
  check('55 × undo → original label back', (await ovs()).find((o) => o.id === arrow.id).label === 'look');
  check('no page errors', errs.length === 0, errs.slice(0, 2).join(' | '));
  await api('/api/session/stop', {});
} catch (e) { fail++; log('  FAIL exception', e.stack); } finally { await b.close(); }
log(`\n${pass} passed, ${fail} failed`); process.exit(fail ? 1 : 0);
