/* Journal drawer: timeline + notes, first power-up checklist (bound to the running session). */
'use strict';
(function () {
  BJ.S.events = [];
// ------------------------------------------------------------------ timeline
const TYPE = {
  session_start: 'session', session_stop: 'session', note: 'note', marker: 'marker', dps_set: 'DPS set', dps_on: 'DPS ON', dps_off: 'DPS OFF',
  dps_refused: 'DPS refused', dps_change: 'DPS', dps_link: 'DPS link', o2_mode: '2C23T mode', o2_capture: 'scope', o2_refused: '2C23T refused',
  o2_change: '2C23T', o2_link: '2C23T link', o2_control: '2C23T ctl', snapshot: 'snapshot', rec_start: 'rec start', rec_stop: 'rec stop',
  checklist: 'checklist', export: 'export', dps_config: 'DPS setting', o2_set: '2C23T set', chart_marker: 'marker',
  chart_export: 'chart', overlay: 'overlay', calibration: 'calibration',
};
function evText(e) {
  const d = e.data || {};
  switch (e.type) {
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
function addEvent(e, live) {
  if (!BJ.S.session && e.type !== 'session_stop') return;
  BJ.S.events.push(e);
  const li = document.createElement('li');
  const cls = { note: 'note', marker: 'marker', dps_refused: 'bad', o2_refused: 'bad', dps_on: 'on', checklist: 'ck', snapshot: 'media', o2_capture: 'media', rec_stop: 'media', rec_start: 'media', chart_marker: 'mk', overlay: 'media', calibration: 'media', chart_export: 'media' }[e.type] || '';
  const agent = e.source && e.source.startsWith('api:');
  if (e.type === 'checklist' && /→ fail/.test(e.text || '')) li.className = 'bad'; else li.className = cls + (agent && (e.type === 'overlay' || e.type === 'chart_marker') ? ' agent' : '');
  li.innerHTML = `<span class="tt" title="${BJ.esc(e.t)}">${BJ.hms(e.t_rel)}</span><span class="ty">${BJ.esc(TYPE[e.type] || e.type)}</span><span class="tx">${BJ.esc(evText(e))}</span>` + (e.source && e.source !== 'ui' ? `<span class="by">${BJ.esc(e.source)}</span>` : '');
  const img = e.type === 'snapshot' ? e.data?.file : e.type === 'o2_capture' ? e.data?.png : e.type === 'chart_export' ? e.data?.png : null;
  if (img && BJ.fileUrl(img)) { const im = document.createElement('img'); im.src = BJ.fileUrl(img); im.loading = 'lazy'; li.appendChild(im); }
  $('timeline').prepend(li);
  $('tlCount').textContent = BJ.S.events.length;
  if (live && BJ.S.session) { BJ.S.session.counts = BJ.S.session.counts || {}; BJ.S.session.counts.events = (BJ.S.session.counts.events || 0) + 1; }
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
async function loadChecklist() {
  const r = await BJ.api('/api/checklist', undefined, 'GET');
  if (!r.ok) return;
  BJ.S.ckDef = r.definition; BJ.S.ckState = r.state;
  renderChecklist(true);
}
const READ_LABEL = { dmm: '2C23T DMM', 'dps.vout': 'DPS Vout', 'dps.iout': 'DPS Iout', 'dps.vset': 'DPS Vset', 'dps.iset': 'DPS Iset', 'dps.vin': 'DPS Vin' };
function expectStr(c) {
  const u = c.unit === 'count' ? '' : ' ' + c.unit;
  if (c.min != null && c.max != null) return `${c.min}–${c.max}${u}`;
  if (c.max != null) return `≤ ${c.max}${u}`;
  if (c.min != null) return `≥ ${c.min}${u}`;
  if (c.nominal != null) return `≈ ${c.nominal}${u}`;
  return 'record';
}
const openSteps = new Set(JSON.parse(localStorage.getItem('bj.ckopen') || '[]'));
const openSecs = new Set(JSON.parse(localStorage.getItem('bj.cksec') || '["assembly","supply"]'));
function renderChecklist() {
  const def = BJ.S.ckDef; if (!def) return;
  const st = (BJ.S.ckState && BJ.S.ckState.steps) || {};
  const has = !!(BJ.S.session && BJ.S.ckState);
  $('ckNoSess').hidden = has;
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
      const doc = def.sources[s.source.doc];
      const srcLabel = `${doc.path.split('/').slice(-1)[0]}:${s.source.lines}`;
      const readings = ss.checks || {};
      const badges = (s.checks || []).map((c) => { const r = readings[c.id]; return r ? `<span class="chip-mini ${r.verdict || 'rec'}">${BJ.esc(c.id)}</span>` : ''; }).join('');
      const isOpen = openSteps.has(s.id);
      const body = !isOpen ? '' : `<div class="step-body">
          <div class="step-text">${BJ.esc(s.text).replace(/`([^`]+)`/g, '<code>$1</code>')}</div>
          ${(s.suggest || []).map((g) => `<div class="suggest"><span class="lbl">Suggested DPS setting · ${BJ.esc(g.label)}:</span>
              ${g.v != null ? `<span>V <button class="copy" data-copy="${g.v.toFixed(2)}" title="copy, then paste into the DPS panel's V box">${g.v.toFixed(2)}</button></span>` : ''}
              ${g.i != null ? `<span>I limit <button class="copy" data-copy="${g.i.toFixed(3)}" title="copy, then paste into the DPS panel's I box">${g.i.toFixed(3)}</button></span>` : ''}
              <span class="lbl">apply it yourself in the DPS panel</span></div>`).join('')}
          ${(s.checks || []).length ? `<table class="checks"><tr><th>check</th><th>expected (from the docs)</th><th>recorded</th><th></th></tr>
            ${(s.checks).map((c) => { const r = readings[c.id]; return `<tr>
              <td class="lbl">${BJ.esc(c.label)}${c.require_rel ? ' <span class="src" title="the 2C23T REL must be on (leads nulled)">REL</span>' : ''}</td>
              <td class="exp"><b>${BJ.esc(expectStr(c))}</b><br>${BJ.esc(c.expect_text || '')}${c.relative_to ? ` (relative to ${BJ.esc(c.relative_to)})` : ''}</td>
              <td class="val ${r ? (r.verdict || 'rec') : ''}">${r ? `${BJ.sig(r.value, 5)} ${BJ.esc(c.unit)} ${r.verdict ? '· ' + r.verdict.toUpperCase() : ''}<small>${c.relative_to && r.compared != null ? 'Δ ' + BJ.sig(r.compared, 4) + ' ' + BJ.esc(c.unit) + ' · ' : ''}${BJ.esc(r.origin.source)}${r.origin.emulator ? ' (emulator)' : ''}</small>` : '—'}</td>
              <td><div class="manual">
                ${c.reading ? `<button class="btn take" data-take="${s.id}|${c.id}" title="record the live ${READ_LABEL[c.reading]} value">Take reading · ${READ_LABEL[c.reading]}</button>` : ''}
                <input id="mv-${s.id}-${c.id}" type="number" step="any" placeholder="${BJ.esc(c.unit)}"><button class="btn" data-manual="${s.id}|${c.id}">Save</button>
              </div></td></tr>`; }).join('')}</table>` : ''}
          <div class="step-note"><input id="note-${s.id}" placeholder="note for ${s.id} (↩ to save)" value="${BJ.esc(ss.note || '')}" data-note="${s.id}"></div>
        </div>`;
      return `<div class="step ${ss.done ? 'done' : ''}" data-step="${s.id}">
        <div class="step-row">
          <input type="checkbox" data-done="${s.id}" ${ss.done ? 'checked' : ''} title="ticked = done">
          <span class="step-id">${BJ.esc(s.id)}</span>
          <span class="step-title" data-open="${s.id}">${BJ.esc(s.title)} ${badges}</span>
          <span class="src" title="${BJ.esc(doc.path)} — ${BJ.esc(doc.section)}${s.source.ref ? ', ' + BJ.esc(s.source.ref) : ''}">${BJ.esc(srcLabel)}</span>
          <span class="verd">${['pass', 'fail', 'skip'].map((v) => `<button class="${v} ${ss.verdict === v ? 'on' : ''}" data-verdict="${s.id}|${v}">${v}</button>`).join('')}</span>
        </div>${body}</div>`;
    }).join('');
    return `<details class="ck-sec" data-sec="${sec.id}" ${openSecs.has(sec.id) ? 'open' : ''}><summary>${BJ.esc(sec.title)} ${src.untested ? '<span class="untested">UNTESTED ON HARDWARE</span>' : ''}<span class="secprog">${sDone}/${sec.steps.length}</span></summary>
      ${sec.preamble ? `<div class="ck-pre">${BJ.esc(sec.preamble.text)} <span class="src" title="${BJ.esc(src.path)}">${BJ.esc(src.path.split('/').pop())}:${BJ.esc(sec.preamble.source.lines)}</span></div>` : ''}
      ${steps}</details>`;
  }).join('');
  $('ckBody').innerHTML = html;
  $('ckProgress').textContent = `${done}/${total} done${fails ? ` · ${fails} fail` : ''}`;
  $('ckProgress').className = 'badge' + (fails ? ' real' : done === total ? ' ok' : '');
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
  if (!BJ.S.session) { BJ.toast('Start a session first: the checklist is recorded into it', true); if (t.dataset.done) t.checked = false; return; }
  if (t.dataset.done) { const r = await BJ.api('/api/checklist/step', { step: t.dataset.done, done: t.checked }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); return; }
  if (t.dataset.verdict) {
    const [step, v] = t.dataset.verdict.split('|'); const cur = ((BJ.S.ckState.steps || {})[step] || {}).verdict;
    const r = await BJ.api('/api/checklist/step', { step, verdict: cur === v ? null : v }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); return;
  }
  if (t.dataset.take) {
    const [step, check] = t.dataset.take.split('|');
    const r = await BJ.api('/api/checklist/reading', { step, check, source: 'live' });
    if (!r.ok) BJ.toast(`${step} ${check}: ${r.message}`, true); return;
  }
  if (t.dataset.manual) {
    const [step, check] = t.dataset.manual.split('|'); const inp = $(`mv-${step}-${check}`);
    if (inp.value === '') { inp.focus(); return; }
    const r = await BJ.api('/api/checklist/reading', { step, check, source: 'manual', value: Number(inp.value) });
    if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true);
  }
});
$('ckBody').addEventListener('keydown', async (e) => {
  if (e.key === 'Enter' && e.target.dataset.note) { e.preventDefault(); const r = await BJ.api('/api/checklist/step', { step: e.target.dataset.note, note: e.target.value }); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); else BJ.toast(`Note saved for ${e.target.dataset.note}`); }
});

  BJ.on('event', (d) => addEvent(d.event, true));
  BJ.on('checklist', (d) => { BJ.S.ckState = d.state; renderChecklist(); });
  BJ.on('session', async ({ session }) => {
    BJ.S.events = []; $('timeline').innerHTML = ''; $('tlCount').textContent = '0';
    if (session) { const r = await BJ.api('/api/events?limit=400', undefined, 'GET'); (r.events || []).forEach((e) => addEvent(e, false)); }
    await loadChecklist();
  });
  loadChecklist();
})();
