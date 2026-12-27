/* core: helpers, websocket bus, layout (All / Focus), session bar, keys. */
'use strict';
const $ = (id) => document.getElementById(id);
const QS = new URLSearchParams(location.search);
const BJ = window.BJ = {
  S: { userName: 'user', session: null, dps: null, o2: null, o2Control: false, link: {}, popouts: [], followAgent: false, frame: {} },
  subs: {},
  solo: QS.get('solo'),
  shell: QS.get('shell') || 'browser',
  tauri: !!(window.__TAURI__ && window.__TAURI__.core),
};
BJ.on = (type, fn) => { (BJ.subs[type] = BJ.subs[type] || []).push(fn); };
BJ.emit = (type, d) => { (BJ.subs[type] || []).forEach((fn) => { try { fn(d); } catch (e) { console.error(type, e); } }); };

const H = { 'Content-Type': 'application/json', 'X-Bench-UI': '1' };
BJ.api = async function (path, body, method = 'POST') {
  let r;
  try { r = await fetch(path, { method, headers: H, body: body === undefined ? undefined : JSON.stringify(body) }); }
  catch { return { ok: false, error: 'network', message: 'No response from Bench Journal. Check the connection and verify the current state.' }; }
  try { return await r.json(); } catch { return { ok: false, error: 'http_' + r.status, message: r.statusText }; }
};
// Both video recorders must finish every chunk, in order, before /rec/stop.
BJ.queueRecordingChunks = function (mr, info, failure) {
  mr.ondataavailable = ({ data }) => {
    if (!data?.size || info.uploadFailed) return;
    const seq = info.seq++;
    info.chain = info.chain.then(async () => {
      if (info.uploadFailed) return;
      const response = await fetch(`/api/rec/chunk?rec=${info.rec}&seq=${seq}`, {
        method: 'POST', headers: { 'X-Bench-UI': '1' }, body: data,
      });
      const chunk = await response.json();
      if (!chunk.ok) throw new Error(chunk.message || chunk.error);
    }).catch((error) => {
      info.uploadFailed = true;
      info.failure = failure(error);
      if (mr.state !== 'inactive') mr.stop();
    });
  };
};
BJ.fmt = (v, d) => (v === null || v === undefined || Number.isNaN(v)) ? '—' : Number(v).toFixed(d);
BJ.sig = (v, n = 4) => { if (v === null || v === undefined || !isFinite(v)) return '—'; const a = Math.abs(v); if (a === 0) return '0'; return a >= 1e5 || a < 1e-3 ? Number(v).toPrecision(n) : String(Number(Number(v).toPrecision(n))); };
BJ.esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
BJ.hms = (s) => { s = Math.max(0, Math.floor(s || 0)); return `${Math.floor(s / 3600)}:${String(Math.floor(s % 3600 / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; };
BJ.localTime = (time, precision = 0) => {
  const d = new Date(typeof time === 'number' ? time * 1000 : time);
  if (time == null || !Number.isFinite(d.getTime())) return '—';
  const hms = [d.getHours(), d.getMinutes(), d.getSeconds()].map(n => String(n).padStart(2, '0')).join(':');
  return precision ? hms + '.' + String(d.getMilliseconds()).padStart(3, '0').slice(0, precision) : hms;
};
BJ.toast = (text, bad) => { const t = $('toast'); t.textContent = text; t.className = 'toast' + (bad ? ' bad' : ''); t.hidden = false; clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), bad ? 7000 : 3500); };
BJ.setMsg = (el, r, okText) => {
  if (r.ok) { el.className = 'msg ok'; el.textContent = okText || 'ok'; }
  else { el.className = 'msg bad'; el.textContent = `${r.error || 'error'}: ${r.message || ''}`; }  // refusals verbatim
};
BJ.copy = async (text, btn) => {
  try { await navigator.clipboard.writeText(text); } catch { const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove(); }
  if (btn) { btn.classList.add('done'); const o = btn.textContent; btn.textContent = 'copied'; setTimeout(() => { btn.classList.remove('done'); btn.textContent = o; }, 1100); }
};
BJ.fileUrl = (path) => {
  const s = BJ.S.session; if (!s || !path || !path.startsWith(s.folder + '/')) return null;
  return `/files/${encodeURIComponent(s.id)}/${path.slice(s.folder.length + 1).split('/').map(encodeURIComponent).join('/')}`;
};
BJ.ask = (title, value = '') => new Promise((res) => {
  const d = $('txtDlg'); $('txtTitle').textContent = title; $('txtIn').value = value; d.returnValue = '';
  d.showModal(); $('txtIn').focus(); $('txtIn').select();
  d.onclose = () => res(d.returnValue === 'ok' ? $('txtIn').value.trim() : null);
});

// ------------------------------------------------------------------ websocket
let ws, wsBackoff = 400;
BJ.send = (m) => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(m)); };
function connectWS() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => { wsBackoff = 400; $('linkState').className = 'link-state ok'; $('linkState').title = 'server: live'; BJ.emit('open'); };
  ws.onclose = () => {
    $('linkState').className = 'link-state'; $('linkState').title = 'server offline — retrying';
    BJ.emit('disconnect');
    setTimeout(connectWS, wsBackoff); wsBackoff = Math.min(5000, wsBackoff * 2);
  };
  ws.onmessage = (m) => { let d; try { d = JSON.parse(m.data); } catch { return; } BJ.emit(d.type, d); };
}
BJ.connect = connectWS;

BJ.on('disconnect', () => {
  BJ.S.o2Control = false;
  $('o2Ctl').checked = false; $('o2Ctl').disabled = true;
  const offline = { connected: false, error: 'offline', message: 'Waiting for the server' };
  BJ.emit('dps', { dps: offline }); BJ.emit('o2', { o2: offline });
});
BJ.on('state', (d) => {
  BJ.S.o2Control = d.o2_control; BJ.S.link = d.link || {}; BJ.S.followAgent = !!d.follow_agent;
  $('o2Ctl').disabled = false; BJ.S.recording = d.recording || [];
  BJ.S.popouts = d.popouts || []; BJ.S.frame = d.frame || {}; BJ.S.userName = d.user_name || 'user';
  // A state broadcast replays the last polls. Only the poll messages add samples.
  BJ.emit('dps', { dps: d.dps, replay: true }); BJ.emit('o2', { o2: d.o2, replay: true });
  setSession(d.session, !!d.history);
});

// ------------------------------------------------------------------ layout: All / Focus
const VIEW_KEY = 'bj.view';
BJ.view = (() => { try { return JSON.parse(localStorage.getItem(VIEW_KEY)) || {}; } catch { return {}; } })();
BJ.setView = function (v, opts = {}) {
  if (BJ.solo) v = BJ.solo;
  const comp = v === 'comp';
  const focus = ['dps', 'o2', 'cam'].includes(v) ? v : null;
  document.body.classList.toggle('mode-all', !focus && !comp);
  document.body.classList.toggle('mode-focus', !!focus);
  document.body.classList.toggle('mode-comp', comp);
  document.querySelectorAll('.panel').forEach((p) => p.classList.toggle('focused', p.dataset.panel === focus));
  BJ.view.mode = comp ? 'comp' : focus || 'all';
  document.querySelectorAll('#views button').forEach((b) => {
    b.classList.toggle('on', b.dataset.view === BJ.view.mode);
    b.setAttribute('aria-pressed', b.dataset.view === BJ.view.mode);
  });
  if (!BJ.solo) localStorage.setItem(VIEW_KEY, JSON.stringify(BJ.view));
  BJ.emit('layout', { focus, comp });
  if (opts.by) BJ.toast(`${opts.by} switched to ${comp ? 'the composite view' : focus === 'cam' ? 'the microscope' : focus || 'all'}`);
};
document.querySelectorAll('#views button').forEach((b) => (b.onclick = () => BJ.setView(b.dataset.view)));
document.querySelectorAll('[data-focus]').forEach((b) => (b.onclick = () => BJ.setView(BJ.view.mode === b.dataset.focus ? 'all' : b.dataset.focus)));
BJ.on('focus', (d) => { if (!BJ.solo) BJ.setView(d.panel, { by: d.by }); });

// drawer
BJ.setDrawer = function (open, tab) {
  $('drawer').hidden = !open;
  $('drawerBtn').setAttribute('aria-expanded', open);
  const cur = ['tl', 'ck', 'sy'].includes(tab) ? tab : document.querySelector('[data-dtab].on').dataset.dtab;
  document.querySelectorAll('[data-dtab]').forEach((b) => {
    b.classList.toggle('on', b.dataset.dtab === cur);
    b.setAttribute('aria-pressed', b.dataset.dtab === cur);
  });
  $('dTl').hidden = cur !== 'tl'; $('dCk').hidden = cur !== 'ck'; $('dSy').hidden = cur !== 'sy';
  BJ.view.drawer = open; BJ.view.dtab = cur;
  BJ.emit('drawer', { open, tab: cur });
  if (!BJ.solo) localStorage.setItem(VIEW_KEY, JSON.stringify(BJ.view));
};
$('drawerBtn').onclick = () => BJ.setDrawer($('drawer').hidden);
$('drawerClose').onclick = () => BJ.setDrawer(false);
document.querySelectorAll('[data-dtab]').forEach((b) => (b.onclick = () => BJ.setDrawer(true, b.dataset.dtab)));

// keys: 1/2/3 focus, Esc/0 all, J journal; others are routed to modules
document.addEventListener('keydown', (e) => {
  const t = e.target;
  const typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
  if (document.querySelector('dialog[open]')) return;
  if (e.key === 'Escape') {
    if (typing) { t.blur(); return; }
    if (BJ.emitKey('Escape', e)) return;
    if (!$('drawer').hidden) { BJ.setDrawer(false); return; }
    BJ.setView('all'); return;
  }
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === '1') BJ.setView('dps');
  else if (e.key === '2') BJ.setView('o2');
  else if (e.key === '3') BJ.setView('cam');
  else if (e.key === '4') BJ.setView('comp');
  else if (e.key === '0') BJ.setView('all');
  else if (e.key === 'j' || e.key === 'J') BJ.setDrawer($('drawer').hidden);
  else BJ.emitKey(e.key, e);
});
BJ.keyHandlers = [];
BJ.emitKey = (k, e) => BJ.keyHandlers.some((fn) => fn(k, e) === true);

// pop-outs (Tauri only): an instrument in its own window
if (BJ.tauri && !BJ.solo) document.querySelectorAll('[data-popout]').forEach((b) => {
  b.hidden = false;
  b.onclick = () => window.__TAURI__.core.invoke('popout', { panel: b.dataset.popout }).catch((e) => BJ.toast(String(e), true));
});
BJ.on('shell_snapshot', async (d) => {
  if (!BJ.tauri) return BJ.send({ type: 'shell_snapshot_done', id: d.id, ok: false, error: 'not a desktop window' });
  try { const r = await window.__TAURI__.core.invoke('snapshot', { path: d.path }); BJ.send({ type: 'shell_snapshot_done', id: d.id, ok: true, result: r }); }
  catch (e) { BJ.send({ type: 'shell_snapshot_done', id: d.id, ok: false, error: String(e) }); }
});
BJ.on('popout', (d) => {
  if (!BJ.tauri || BJ.solo) return;
  window.__TAURI__.core.invoke(d.close ? 'close_popout' : 'popout', { panel: d.panel }).catch((e) => BJ.toast(String(e), true));
});
BJ.popped = (panel) => !BJ.solo && (BJ.S.popouts || []).includes(panel);

// ------------------------------------------------------------------ session bar
let sessTimer;
function setSession(sess, resync) {
  const prevFolder = BJ.S.session?.folder;
  BJ.S.session = sess;
  const running = !!sess;
  $('sessDot').className = 'dot' + (running ? ' live' : '');
  $('sessBtn').textContent = running ? 'Stop' : 'Start session';
  $('sessBtn').className = 'btn ' + (running ? '' : 'primary');
  $('sessName').disabled = running;
  if (running) $('sessName').value = sess.name;
  clearInterval(sessTimer);
  const paint = () => {
    if (!BJ.S.session) { $('sessInfo').textContent = 'not recording'; $('sessInfo').title = ''; return; }
    $('sessInfo').innerHTML = `<b>${BJ.hms(Date.now() / 1000 - BJ.S.session.started_ts)}</b> ${BJ.esc(BJ.S.session.id)}`;
    $('sessInfo').title = BJ.S.session.folder + ' (click to copy)';
  };
  paint(); if (running) sessTimer = setInterval(paint, 1000);
  const changed = sess?.folder !== prevFolder;
  if (changed || resync) BJ.emit('session', { session: sess, changed });
}
$('sessInfo').onclick = async () => { if (BJ.S.session) { await BJ.copy(BJ.S.session.folder); BJ.toast('Session folder path copied'); } };
$('sessBtn').onclick = async () => {
  if (BJ.S.session) {
    if (BJ.cam?.recording() || BJ.comp?.recording()) { BJ.toast('Stop the recording first', true); return; }
    const force = !!BJ.S.recording?.length;
    if (force && !confirm('A recording is still open in another window or was interrupted. Force the session to stop? Unsaved video chunks will be lost.')) return;
    const r = await BJ.api('/api/session/stop', { force }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); else BJ.toast(`Session saved: ${r.session.folder}`);
  } else {
    const name = $('sessName').value.trim(); if (!name) { $('sessName').focus(); BJ.toast('Name the session first', true); return; }
    const r = await BJ.api('/api/session/start', { name }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true);
  }
};
$('sessName').onkeydown = (e) => { if (e.key === 'Enter') $('sessBtn').click(); };
$('exportBtn').onclick = async () => {
  $('exportBtn').disabled = true; $('exportBtn').textContent = 'Exporting…';
  const r = await BJ.api('/api/session/export', {});
  $('exportBtn').disabled = false; $('exportBtn').textContent = 'Export';
  if (r.ok) BJ.toast(`Report written: ${r.html}`); else BJ.toast(`${r.error}: ${r.message}`, true);
};

// link bar (direct driver vs app bridge; connect / release / retry)
BJ.renderLink = function (kind, d, el) {
  const lk = (d && d.link) || BJ.S.link[kind] || {};
  const name = kind === 'dps' ? 'DPS-150' : '2C23T';
  const app = kind === 'dps' ? 'DPS-150 Control' : 'Open2C23T';
  const badge = $(kind + 'Badge');
  badge.disabled = !!d?.connected;
  if (badge.disabled) {
    if (el.matches(':popover-open')) el.hidePopover();
    badge.title = '';
  } else {
    const released = lk.released || d?.error === 'released';
    const status = released ? 'Released' : 'Disconnected';
    if (badge.textContent !== status) badge.textContent = status;
    badge.className = 'badge instrument-link offline';
    badge.title = name + ' ' + status.toLowerCase() + '. Review only. Click for connection options.';
  }
  if (d?.error === 'offline') { el.textContent = d.message; el.className = 'linkbar'; return; }
  if (d && d.connected) { el.innerHTML = ''; el.className = 'linkbar'; return; }
  let html;
  if (lk.mode === 'bridge') {
    html = d && !d.reachable
      ? `<b>${app} (CLI) is not running.</b> Bridge mode uses the app's socket. <code>${BJ.esc(d.error)}: ${BJ.esc(d.message || '')}</code>`
      : `<b>${app} is running but has no device connected.</b> <code>${BJ.esc(d && d.message || '')}</code>`;
    html += `<span class="grow"></span><button class="btn sm" data-lk="direct">Use direct driver</button>`;
  } else {
    const err = lk.released ? '' : lk.last_error || (d?.message && d.error !== 'not_connected' ? d.message : '');
    html = lk.held_by ? `<b>Port held by ${BJ.esc(lk.held_by)}.</b> Close it, or press Retry.`
      : lk.released ? `<b>${name} port released.</b>`
      : `<b>${name} not connected.</b>`;
    if (err && !lk.held_by) html += ` <code>${BJ.esc(err)}</code>`;
    if (lk.mode === 'bench') html += ' <span>Bench PC · SSH</span>';
    html += `<span class="grow"></span><button class="btn sm primary" data-lk="connect">${lk.held_by ? 'Retry' : 'Connect'}</button>`
      + `<label class="toggle"><input type="checkbox" data-lk="auto" ${lk.settings && lk.settings.auto_connect ? 'checked' : ''}><span>auto-connect</span></label>`
      + (lk.mode === 'bench' ? '<button class="btn sm" data-lk="direct">Local USB</button>'
        : lk.bench_configured ? '<button class="btn sm" data-lk="bench">Bench PC</button>' : '')
      + `<button class="btn sm" data-lk="bridge" title="Use the original app's control socket instead">Bridge</button>`;
  }
  el.className = 'linkbar' + (lk.mode === 'bridge' || lk.released ? ' info' : '');
  // Polls must not replace a focused reconnect button or checkbox.
  if (el.dataset.content !== html || !el.children.length) {
    el.innerHTML = html;
    el.dataset.content = html;
  }
};
document.addEventListener('click', async (e) => {
  const b = e.target.closest('[data-lk]'); if (!b || b.tagName === 'INPUT') return;
  const kind = b.closest('#pDps') ? 'dps' : 'o2';
  const a = b.dataset.lk;
  let r;
  if (a === 'connect') { b.disabled = true; b.textContent = 'Connecting…'; r = await BJ.api(`/api/${kind}/link/connect`, {}); }
  else if (a === 'release') r = await BJ.api(`/api/${kind}/link/release`, {});
  else if (['bridge', 'direct', 'bench'].includes(a)) r = await BJ.api(`/api/${kind}/link/settings`, { backend: a });
  if (r && !r.ok) BJ.toast(`${r.error}: ${r.message}`, true);
});
document.addEventListener('change', async (e) => {
  const b = e.target.closest('input[data-lk=auto]'); if (!b) return;
  const kind = b.closest('#pDps') ? 'dps' : 'o2';
  const r = await BJ.api(`/api/${kind}/link/settings`, { auto_connect: b.checked });
  if (!r.ok) { b.checked = !b.checked; BJ.toast(`${r.error}: ${r.message}`, true); }
});
