/* Journal drawer: timeline, notes and the active session's checklist. */
'use strict';
(function () {
  BJ.S.events = [];
  let revision = 0;
// ------------------------------------------------------------------ timeline
const TYPE = {
  session_start: 'session', session_resume: 'session', session_stop: 'session', note: 'note', marker: 'marker', dps_set: 'DPS set', dps_on: 'DPS ON', dps_off: 'DPS OFF',
  dps_refused: 'DPS refused', dps_change: 'DPS', dps_link: 'DPS link', o2_mode: '2C23T mode', o2_capture: 'scope', o2_screen: '2C23T LCD', o2_refused: '2C23T refused',
  o2_change: '2C23T', o2_link: '2C23T link', o2_control: '2C23T ctl', snapshot: 'snapshot', rec_start: 'rec start', rec_stop: 'rec stop',
  checklist: 'checklist', export: 'export', dps_config: 'DPS setting', o2_set: '2C23T set', chart_marker: 'marker',
  chart_export: 'chart', overlay: 'overlay', calibration: 'calibration',
};
function evText(e) {
  const d = e.data || {};
  switch (e.type) {
    case 'o2_screen': return d.device_file && d.png ? `${d.device_file} · ${d.time_source === 'observed' ? 'save observed' : 'requested'}` : e.text;
    case 'dps_set': return `set ${['v', 'i'].filter((k) => d[k] != null).map((k) => `${k.toUpperCase()}=${d[k]}`).join(' ')} → read-back ${d.vset} V / ${d.iset} A`;
    case 'dps_on': return `output ON at ${d.vset} V / ${d.iset} A${d.emulator ? ' (emulator)' : ''}`;
    case 'dps_off': return 'output OFF';
    case 'dps_refused': case 'o2_refused': return `${d.request}: ${d.error}: ${d.message}`;
    case 'o2_capture': return `${(d.png || '').split('/').pop()} · ${d.summary || ''}${e.text ? ' — ' + e.text : ''}`;
    case 'snapshot': return `${(d.file || '').split('/').pop()}${e.text ? ' — ' + e.text : ''}${(d.measurements || []).filter((m) => m.measure).length ? ' · ' + d.measurements.filter((m) => m.measure).map((m) => `${m.kind} ${m.measure}${m.label ? ' (' + m.label + ')' : ''}`).join(', ') : ''}`;
    case 'rec_start': return `${(d.file || '').split('/').pop()} (${(d.mime || '').split(';')[0]})`;
    case 'rec_stop': return `${(d.file || '').split('/').pop()} · ${Number(d.seconds || 0).toFixed(0)} s · ${((d.bytes || 0) / 1e6).toFixed(1)} MB${d.reason ? ' · ' + d.reason : ''}`;
    case 'session_start': return `started “${e.text}”`;
    case 'session_stop': return 'stopped';
    default: return e.text || JSON.stringify(d);
  }
}
let lastSeq = 0, timelineRevision = 0, incoming = null;
function showUndo(entry) {
  $('tlRemoval').hidden = !entry;
  $('tlRemoved').textContent = entry ? (entry.type === 'note' ? 'Note removed' : 'Marker removed') : '';
  $('tlUndo').onclick = entry ? () => editEntry('restore', entry.seq, $('tlUndo')) : null;
}
async function editEntry(action, seq, button) {
  const s = BJ.S.session;
  if (!s || button.disabled) return;
  button.disabled = true;
  const r = await BJ.api('/api/events/' + action, { session_id: s.id, started_ts: s.started_ts, seq });
  button.disabled = false;
  if (r.ok) receive(r);
  else BJ.toast(r.message, true);
}
function applyChange(d) {
  const s = BJ.S.session;
  if (!s || s.id !== d.session_id || s.started_ts !== d.timeline.started_ts || d.timeline.revision <= timelineRevision) return;
  // An HTTP response can overtake another window's WebSocket updates.
  if (d.timeline.revision > timelineRevision + 1 || d.timeline.last_seq > lastSeq) {
    loadEvents(s);
    return;
  }
  timelineRevision = d.timeline.revision;
  s.counts = d.counts;
  const i = BJ.S.events.findIndex((e) => e.seq === d.seq);
  if (d.restored) {
    if (i === -1) addEvent(d.restored, false, true);
  } else if (i !== -1) {
    $('timeline').children[BJ.S.events.length - 1 - i].remove();
    BJ.S.events.splice(i, 1);
    $('tlCount').textContent = BJ.S.events.length;
  }
  showUndo(d.timeline.undo);
}
function addEvent(e, live, restored = false) {
  if (!BJ.S.session || (e.session_id && e.session_id !== BJ.S.session.id)) return;
  if (!restored && e.seq != null && e.seq <= lastSeq) return;
  lastSeq = Math.max(lastSeq, e.seq || 0);
  const next = restored ? BJ.S.events.findIndex((other) => other.seq > e.seq) : -1;
  const i = next === -1 ? BJ.S.events.length : next;
  BJ.S.events.splice(i, 0, e);
  const li = document.createElement('li');
  const cls = { note: 'note', marker: 'marker', dps_refused: 'bad', o2_refused: 'bad', dps_on: 'on', checklist: 'ck', snapshot: 'media', o2_capture: 'media', o2_screen: 'media', rec_stop: 'media', rec_start: 'media', chart_marker: 'mk', overlay: 'media', calibration: 'media', chart_export: 'media' }[e.type] || '';
  const agent = e.source && e.source.startsWith('api:');
  if (e.type === 'checklist' && /→ fail/.test(e.text || '')) li.className = 'bad'; else li.className = cls + (agent && (e.type === 'overlay' || e.type === 'chart_marker') ? ' agent' : '');
  const lcd = e.type === 'o2_screen' && e.data?.timestamp;
  const at = BJ.localTime(lcd || (e.ts ?? e.t));
  const detail = [lcd, lcd ? 'Logged ' + e.t : e.t, e.t_rel != null ? '+' + BJ.hms(e.t_rel) + ' elapsed' : ''].filter(Boolean).join(' · ');
  li.innerHTML = `<time class="tt" title="${BJ.esc(detail)}">${at}</time><span class="ty">${BJ.esc(TYPE[e.type] || e.type)}</span><span class="tx">${BJ.esc(evText(e))}</span>` + (e.source && e.source !== 'ui' ? `<span class="by">${BJ.esc(e.source)}</span>` : '');
  const img = ['snapshot', 'composite'].includes(e.type) ? e.data?.file : ['o2_capture', 'o2_screen', 'chart_export'].includes(e.type) ? e.data?.png : null;
  if (img && BJ.fileUrl(img)) { const im = document.createElement('img'); im.alt = `${TYPE[e.type] || e.type} at ${at}`; im.src = BJ.fileUrl(img); im.loading = 'lazy'; li.appendChild(im); }
  if (e.source === 'ui' && (e.type === 'note' || e.type === 'marker') && Number.isInteger(e.seq)) {
    const button = document.createElement('button');
    button.className = 'btn ghost remove-entry';
    button.textContent = 'Remove';
    button.setAttribute('aria-label', `Remove ${e.type} at ${at}`);
    button.onclick = () => editEntry('remove', e.seq, button);
    li.classList.add('editable');
    li.appendChild(button);
  }
  const list = $('timeline');
  list.insertBefore(li, list.children[list.children.length - i] || null);
  $('tlCount').textContent = BJ.S.events.length;
  if (live) {
    const counts = BJ.S.session.counts;
    counts.events++;
    if (e.type === 'note') counts.notes++;
  }
  if (live && e.type === 'note' && e.source && e.source.startsWith('api')) BJ.toast(`Note from ${e.source.slice(4) || 'agent'}: ${e.text}`);
}
$('noteBtn').onclick = async () => {
  const text = $('noteText').value.trim(); if (!text) return;
  const r = await BJ.api('/api/note', { text }); if (r.ok) $('noteText').value = ''; else BJ.toast(`${r.error}: ${r.message}`, true);
};
$('noteText').onkeydown = (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) $('noteBtn').click(); };
$('markBtn').onclick = async () => {
  const label = $('noteText').value.trim() || 'marker';
  const r = await BJ.api('/api/marker', { label }); if (r.ok) $('noteText').value = ''; else BJ.toast(`${r.error}: ${r.message}`, true);
};

// ------------------------------------------------------------------ checklist
const startInstruments = $('startInstruments');
BJ.on('disconnect', () => { startInstruments.disabled = true; });
startInstruments.onclick = async () => {
  if (BJ.S.session || startInstruments.disabled) return;
  startInstruments.disabled = true;
  const r = await BJ.api('/api/session/start', { name: 'Instrument checks', checklist: 'instruments' });
  if (!r.ok) {
    startInstruments.disabled = !!BJ.S.session || ws?.readyState !== 1;
    BJ.toast(`${r.error}: ${r.message}`, true);
  }
};
async function loadChecklist(version) {
  const before = BJ.S.ckState;
  const r = await BJ.api('/api/checklist', undefined, 'GET');
  if (!r.ok || version !== revision || r.session !== (BJ.S.session?.id ?? null)) return;
  BJ.S.ckDef = r.definition;
  startInstruments.disabled = !!BJ.S.session || ws?.readyState !== 1;
  if (BJ.S.ckState === before) BJ.S.ckState = r.state; // a live update may already be newer
  renderChecklist();
}
const READ_LABEL = { dmm: '2C23T DMM', 'dps.vout': 'DPS Vout', 'dps.iout': 'DPS Iout', 'dps.vset': 'DPS Vset', 'dps.iset': 'DPS Iset', 'dps.vin': 'DPS Vin' };
function expectStr(c) {
  const u = c.unit === 'count' ? '' : ' ' + c.unit;
  if (c.min != null && c.max != null && !c.exclusive_min && !c.exclusive_max) {
    return c.min === c.max ? `${c.min}${u}` : `${c.min}–${c.max}${u}`;
  }
  const bounds = [];
  if (c.min != null) bounds.push(`${c.exclusive_min ? '>' : '≥'} ${c.min}${u}`);
  if (c.max != null) bounds.push(`${c.exclusive_max ? '<' : '≤'} ${c.max}${u}`);
  if (bounds.length) return bounds.join(' and ');
  if (c.nominal != null) return `≈ ${c.nominal}${u}`;
  return 'record';
}
const openSteps = new Set(JSON.parse(localStorage.getItem('bj.ckopen') || '[]'));
const openSecs = new Set(JSON.parse(localStorage.getItem('bj.cksec') || '["pre","power"]'));
function renderChecklist() {
  const def = BJ.S.ckDef; if (!def) return;
  const st = (BJ.S.ckState && BJ.S.ckState.steps) || {};
  const has = !!(BJ.S.session && BJ.S.ckState);
  $('ckNoSess').hidden = !!BJ.S.session;
  $('ckBody').className = has ? '' : 'ck-disabled';
  $('ckTitle').textContent = def.title;
  let total = 0, done = 0, fails = 0;
  const focusId = document.activeElement && document.activeElement.id;
  const typed = {}; $('ckBody').querySelectorAll('input[id^="mv-"],input[id^="note-"]').forEach((i) => { if (i.value !== i.defaultValue) typed[i.id] = i.value; });
  const html = def.sections.map((sec) => {
    const src = def.sources[sec.source] || {};
    let sDone = 0;
    const steps = sec.steps.map((s) => {
      total++; const ss = st[s.id] || {}; if (ss.done) { done++; sDone++; } if (ss.verdict === 'fail') fails++;
      const sid = BJ.esc(s.id);
      const doc = def.sources[s.source.doc];
      const srcLabel = def.id === 'instruments' ? `Guide ${s.source.lines}` : `${doc.path.split('/').slice(-1)[0]}:${s.source.lines}`;
      const readings = ss.checks || {};
      const badges = (s.checks || []).map((c) => { const r = readings[c.id]; return r ? `<span class="chip-mini ${r.verdict || 'rec'}">${BJ.esc(c.id)}</span>` : ''; }).join('');
      const isOpen = openSteps.has(s.id);
      const body = !isOpen ? '' : `<div class="step-body">
          <div class="step-text">${BJ.esc(s.text).replace(/`([^`]+)`/g, '<code>$1</code>')}</div>
          ${(s.suggest || []).map((g) => `<div class="suggest"><span class="lbl">Suggested DPS setting · ${BJ.esc(g.label)}:</span>
              ${g.v != null ? `<span>V <button class="copy" data-copy="${g.v.toFixed(2)}" title="copy, then paste into the DPS panel's V box">${g.v.toFixed(2)}</button></span>` : ''}
              ${g.i != null ? `<span>I limit <button class="copy" data-copy="${g.i.toFixed(3)}" title="copy, then paste into the DPS panel's I box">${g.i.toFixed(3)}</button></span>` : ''}
              <span class="lbl">apply it yourself in the DPS panel</span></div>`).join('')}
          ${(s.checks || []).length ? `<table class="checks"><tr><th>check</th><th>expected</th><th>recorded</th><th></th></tr>
            ${(s.checks).map((c) => { const r = readings[c.id]; return `<tr>
              <td class="lbl">${BJ.esc(c.label)}${c.require_rel ? ' <span class="src" title="the 2C23T REL must be on (leads nulled)">REL</span>' : ''}</td>
              <td class="exp"><b>${BJ.esc(expectStr(c))}</b>${c.expect_text && c.expect_text !== expectStr(c) ? '<br>' + BJ.esc(c.expect_text) : ''}${c.relative_to ? ` (relative to ${BJ.esc(c.relative_to)})` : ''}</td>
              <td class="val ${r ? (r.verdict || 'rec') : ''}">${r ? `${BJ.sig(r.value, 5)} ${BJ.esc(c.unit)} ${r.verdict ? '· ' + r.verdict.toUpperCase() : ''}<small>${c.relative_to && r.compared != null ? 'Δ ' + BJ.sig(r.compared, 4) + ' ' + BJ.esc(c.unit) + ' · ' : ''}${BJ.esc(r.origin.source)}${r.origin.emulator ? ' (emulator)' : ''}</small>` : '—'}</td>
              <td><div class="manual">
                ${c.reading ? `<button class="btn take" data-take="${BJ.esc(c.id)}" title="record the live ${READ_LABEL[c.reading]} value">Take reading · ${READ_LABEL[c.reading]}</button>` : ''}
                <input id="mv-${sid}-${BJ.esc(c.id)}" aria-label="${sid} ${BJ.esc(c.label)} (${BJ.esc(c.unit)})" type="number" step="any" placeholder="${BJ.esc(c.unit)}"><button class="btn" data-manual="${BJ.esc(c.id)}">Save</button>
              </div></td></tr>`; }).join('')}</table>` : ''}
          <div class="step-note"><input id="note-${sid}" aria-label="Note for ${sid}" placeholder="note for ${sid} (↩ to save)" value="${BJ.esc(ss.note || '')}" data-note="${sid}"></div>
        </div>`;
      return `<div class="step ${ss.done ? 'done' : ''}" data-step="${sid}">
        <div class="step-row">
          <input type="checkbox" data-done="${sid}" aria-label="Mark ${sid} done" ${ss.done ? 'checked' : ''} title="ticked = done">
          <span class="step-id">${BJ.esc(s.id)}</span>
          <span class="step-title" data-open="${sid}" role="button" tabindex="0" aria-expanded="${isOpen}">${BJ.esc(s.title)} ${badges}</span>
          <span class="src" title="${BJ.esc(doc.path)}:${BJ.esc(s.source.lines)} — ${BJ.esc(doc.section)}${s.source.ref ? ', ' + BJ.esc(s.source.ref) : ''}">${BJ.esc(srcLabel)}</span>
          <span class="verd">${['pass', 'fail', 'skip'].map((v) => `<button class="${v} ${ss.verdict === v ? 'on' : ''}" data-verdict="${v}">${v}</button>`).join('')}</span>
        </div>${body}</div>`;
    }).join('');
    return `<details class="ck-sec" data-sec="${BJ.esc(sec.id)}" ${openSecs.has(sec.id) ? 'open' : ''}><summary>${BJ.esc(sec.title)} ${src.untested ? '<span class="untested">UNTESTED ON HARDWARE</span>' : ''}<span class="secprog">${sDone}/${sec.steps.length}</span></summary>
      ${sec.preamble ? `<div class="ck-pre">${BJ.esc(sec.preamble.text)} <span class="src" title="${BJ.esc(src.path)}">${BJ.esc(src.path.split('/').pop())}:${BJ.esc(sec.preamble.source.lines)}</span></div>` : ''}
      ${steps}</details>`;
  }).join('');
  $('ckBody').innerHTML = html;
  if (!has) $('ckBody').querySelectorAll('input,button:not([data-copy])').forEach((el) => { el.disabled = true; });
  $('ckProgress').textContent = `${done}/${total} done${fails ? ` · ${fails} fail` : ''}`;
  $('ckProgress').className = 'count' + (fails ? ' fail' : done === total ? ' ok' : '');
  for (const [id, v] of Object.entries(typed)) if ($(id)) $(id).value = v;
  if (focusId && $(focusId)) $(focusId).focus();
}
$('ckBody').addEventListener('toggle', (e) => {
  const d = e.target.closest('details[data-sec]'); if (!d) return;
  d.open ? openSecs.add(d.dataset.sec) : openSecs.delete(d.dataset.sec); localStorage.setItem('bj.cksec', JSON.stringify([...openSecs]));
}, true);
$('ckBody').addEventListener('click', async (e) => {
  const t = e.target.closest('[data-open],[data-verdict],[data-take],[data-manual],[data-copy],[data-done]'); if (!t) return;
  if (t.dataset.copy) { BJ.copy(t.dataset.copy, t); return; }
  if (t.dataset.open) { const id = t.dataset.open; openSteps.has(id) ? openSteps.delete(id) : openSteps.add(id); localStorage.setItem('bj.ckopen', JSON.stringify([...openSteps])); renderChecklist(); return; }
  if (!BJ.S.session || !BJ.S.ckState) { BJ.toast(BJ.S.session ? 'Waiting for the checklist' : 'Start a session first: the checklist is recorded into it', true); if (t.dataset.done) t.checked = false; return; }
  const step = t.closest('[data-step]').dataset.step;
  if (t.dataset.done) { const r = await BJ.api('/api/checklist/step', { step, done: t.checked }); if (!r.ok) { t.checked = !t.checked; BJ.toast(`${r.error}: ${r.message}`, true); } return; }
  if (t.dataset.verdict) {
    const v = t.dataset.verdict; const cur = ((BJ.S.ckState.steps || {})[step] || {}).verdict;
    const r = await BJ.api('/api/checklist/step', { step, verdict: cur === v ? null : v }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); return;
  }
  if (t.dataset.take) {
    const check = t.dataset.take;
    const r = await BJ.api('/api/checklist/reading', { step, check, source: 'live' });
    if (!r.ok) BJ.toast(`${step} ${check}: ${r.message}`, true); return;
  }
  if (t.dataset.manual) {
    const check = t.dataset.manual; const inp = t.previousElementSibling;
    if (inp.value === '') { inp.focus(); return; }
    const r = await BJ.api('/api/checklist/reading', { step, check, source: 'manual', value: Number(inp.value) });
    if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true);
  }
});
$('ckBody').addEventListener('keydown', async (e) => {
  if ((e.key === 'Enter' || e.key === ' ') && e.target.dataset.open) {
    e.preventDefault();
    const id = e.target.dataset.open;
    e.target.click();
    Array.from($('ckBody').querySelectorAll('[data-open]')).find((el) => el.dataset.open === id)?.focus();
    return;
  }
  if (e.key === 'Enter' && e.target.dataset.note) { e.preventDefault(); const r = await BJ.api('/api/checklist/step', { step: e.target.dataset.note, note: e.target.value }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); else BJ.toast(`Note saved for ${e.target.dataset.note}`); }
});

  function receive(d) {
    if (incoming) incoming.push(d);
    else if (d.type === 'timeline_changed') applyChange(d);
    else addEvent(d.event, true);
  }
  BJ.on('event', receive);
  BJ.on('timeline_changed', receive);
  BJ.on('checklist', (d) => { BJ.S.ckState = d.state; renderChecklist(); });
  function resetEvents() {
    BJ.S.events = [];
    lastSeq = timelineRevision = 0;
    $('timeline').replaceChildren();
    $('tlCount').textContent = '0';
    showUndo(null);
  }
  BJ.on('session', ({ session, changed }) => {
    const version = ++revision;
    if (changed) {
      resetEvents();
      BJ.S.ckState = null; $('ckBody').replaceChildren(); renderChecklist();
    }
    loadChecklist(version);
    incoming = null;
    if (session) loadEvents(session);
  });
  async function loadEvents(session) {
    const pending = [];
    incoming = pending;
    const r = await BJ.api('/api/events?limit=400', undefined, 'GET');
    if (pending !== incoming) return;
    incoming = null;
    if (r.ok && r.session === session.id && r.timeline?.started_ts === session.started_ts) {
      resetEvents();
      for (const e of r.events) addEvent(e, false);
      lastSeq = r.timeline.last_seq;
      timelineRevision = r.timeline.revision;
      BJ.S.session.counts = r.counts;
      showUndo(r.timeline.undo);
    } else if (!r.ok) BJ.toast(r.message, true);
    // Deduplicate events and edits received while loading the history.
    for (const d of pending) receive(d);
  }
})();
