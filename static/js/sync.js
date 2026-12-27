/* Project & sync drawer tab + header chip. Credentials are entered here only, never read back. */
'use strict';
(function () {
  const CATS = { session: 'session.json', events: 'events (timeline)', csv: 'CSV logs', checklist: 'checklist state', images: 'snapshots + composites', scope: 'scope captures', reports: 'reports', videos: 'videos (Git LFS)' };
  let info = null;
  const chip = $('syncChip');
  chip.onclick = () => BJ.setDrawer(true, 'sy');
  function renderChip(st) {
    const s = (st && st.state) || 'none';
    const txt = { synced: 'synced', pending: `pending ${st?.pending ?? 0}`, offline: 'offline', error: 'sync error', diverged: 'diverged', paused: 'paused', local: 'local only', none: 'no project' }[s] || s;
    chip.textContent = (st && st.project ? st.project + ' · ' : '') + txt; chip.className = 'syncchip ' + s; chip.title = (st && st.error) || 'Project sync';
  }
  BJ.on('state', (d) => renderChip(d.sync));
  function renderStatus(d) {
    const p = d.project, st = d.status || {}, lc = d.last_commit;
    renderChip({ ...st, project: p && p.name });
    $('syStatus').innerHTML = p ? `<b>${BJ.esc(st.state)}</b> · ${st.pending || 0} commit(s) to push${lc ? `<br>last commit ${BJ.esc(lc.sha)} — ${BJ.esc(lc.message)}` : ''}${st.error ? `<br><span class="err">${BJ.esc(st.error)}</span>` : ''}` : '—';
  }
  let checkingGh = false;
  async function checkGh() {
    if (checkingGh || !info?.project || $('drawer').hidden || $('dSy').hidden) return;
    checkingGh = true;
    const r = await BJ.api('/api/sync/gh', undefined, 'GET');
    checkingGh = false;
    $('syGhRow').hidden = !info?.project || !r.logged_in;
    $('syGhUser').textContent = r.logged_in ? `gh is logged in${r.user ? ' as ' + r.user : ''}` : '';
  }
  function render(d) {
    $('syDeviceRow').hidden = !d.device_flow;   // only with an OAuth client id configured (config.json: oauth_client_id)
    const p = d.project;
    const switched = info?.project?.slug !== p?.slug;
    if (switched) {
      $('syGhRow').hidden = true;
      $('syToken').value = $('syOwner').value = $('syRepo').value = '';
      $('syPrivate').checked = true;
    }
    info = d;
    if (switched) checkGh();
    renderStatus(d);
    $('syProj').innerHTML = '<option value="">— no project —</option>' + (d.projects || []).map((x) => `<option value="${BJ.esc(x.slug)}" ${p && p.slug === x.slug ? 'selected' : ''}>${BJ.esc(x.name)}</option>`).join('');
    $('syFolder').textContent = p ? `${p.layout === 'shared' ? 'Shared repository' : 'Separate repository'} · ${p.branch || 'main'} · ${p.folder}` : 'Sessions are saved in the sessions folder. Create a project to group them in Git.';
    $('syPause').textContent = p && p.sync.paused ? 'Resume' : 'Pause';
    const inc = (p && p.sync.include) || {};
    $('syInc').innerHTML = Object.entries(CATS).map(([k, l]) => `<label class="toggle"><input type="checkbox" data-inc="${k}" ${inc[k] ? 'checked' : ''} ${p ? '' : 'disabled'}><span>${l}</span></label>`).join('');
    if (document.activeElement !== $('syInterval')) $('syInterval').value = p ? p.sync.interval : '';
    const c = p && p.credential;
    $('syCred').innerHTML = `<span class="sy-cred">${c && c.set ? `set${c.last4 ? ' • ' + BJ.esc(c.last4) : ''} (${c.auth === 'gh' ? 'gh login' : 'Keychain token'}) <button class="btn sm" id="syRmTok">Remove</button>` : 'not set'}</span>`;
    const rmt = p && p.sync.remote;
    $('syRemote').innerHTML = rmt ? `→ <b>${BJ.esc(rmt.owner)}/${BJ.esc(rmt.name)}</b> <span class="hint">${BJ.esc(rmt.url)}</span>` : 'No remote: commits stay in the local repo.';
    document.querySelectorAll('#dSy button, #dSy input').forEach((e) => { if (!['syCreate', 'syNewName', 'syProj'].includes(e.id)) e.disabled = !p; });
  }
  BJ.on('sync', (d) => render(d.info));
  const load = () => BJ.api('/api/project', undefined, 'GET').then((r) => r.ok && render(r));
  BJ.on('sync_progress', (d) => {
    if (info?.project?.slug === d.slug) {
      Object.assign(info, { status: d.status, last_commit: d.last_commit, last_push: d.last_push });
      renderStatus(info);
    } else if (!info && d.slug) renderChip({ ...d.status, project: d.project });
  });
  BJ.on('open', () => { if (!$('drawer').hidden && !$('dSy').hidden) load(); });
  BJ.on('drawer', ({ open, tab }) => {
    if (open && tab === 'sy' && ws?.readyState === 1) { checkGh(); load(); }
  });
  const act = async (path, body, okMsg) => {
    const r = await BJ.api(path, body);
    if (!r.ok) {
      if (info) { render(info); $('syInterval').value = info.project?.sync.interval ?? ''; }
      BJ.toast(`${r.error}: ${r.message}`, true);
    } else { render(r); if (okMsg) BJ.toast(okMsg); }
    return r;
  };
  function describeLayout() {
    const name = $('syNewName').value.trim();
    const slug = (name.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^[.-]+|[.-]+$/g, '').toLowerCase() || (name && 'project'))
      .slice(0, 60).replace(/\.{2,}/g, '.').replace(/\.$/, '').replace(/\.lock$/, '-lock');
    $('syLayoutHint').textContent = $('syLayout').value === 'shared'
      ? `Local branch projects/${slug || 'project-name'}. Link the same GitHub repository for each project you want to publish.`
      : 'Local repository with its own main branch. GitHub sync is optional.';
  }
  $('syLayout').onchange = $('syNewName').oninput = describeLayout;
  describeLayout();
  $('syCreate').onclick = async () => {
    const n = $('syNewName').value.trim(); if (!n) return $('syNewName').focus();
    const r = await act('/api/project/create', { name: n, layout: $('syLayout').value }, `Project "${n}" created`);
    if (r.ok && $('syNewName').value.trim() === n) $('syNewName').value = '';
    describeLayout();
  };
  $('syProj').onchange = () => act('/api/project/use', { slug: $('syProj').value || null });
  $('syNow').onclick = async () => {
    const r = await act('/api/sync/now', {});
    if (r.ok) BJ.toast(r.status.error || chip.textContent, ['error', 'offline', 'diverged'].includes(r.status.state));
  };
  $('syPause').onclick = () => act(`/api/sync/${info && info.project && info.project.sync.paused ? 'resume' : 'pause'}`, {});
  $('syInc').addEventListener('change', (e) => { const k = e.target.dataset.inc; if (!k) return; if (k === 'videos' && e.target.checked && !confirm('Sync videos through Git LFS? GitHub limits files to 100 MB and LFS has a storage/bandwidth quota.')) { e.target.checked = false; return; } act('/api/sync/config', { include: { [k]: e.target.checked } }); });
  $('syInterval').onchange = () => act('/api/sync/config', { interval: +$('syInterval').value });
  $('sySaveTok').onclick = async () => { const t = $('syToken').value.trim(); $('syToken').value = ''; if (t) act('/api/sync/credential', { auth: 'token', token: t }, 'Token saved in the Keychain'); };
  $('syUseGh').onclick = () => { if (confirm('Let Bench Journal push with the existing gh login (gh auth token)?')) act('/api/sync/credential', { auth: 'gh', confirm: true }, 'Using the gh login'); };
  $('syCred').addEventListener('click', (e) => {
    if (e.target.id !== 'syRmTok') return;
    const message = info.project?.credential?.auth === 'gh' ? 'Stop using the gh login for this project?'
      : 'Remove the shared Keychain token? All projects using this token will need a new one.';
    if (confirm(message)) act('/api/sync/credential', { remove: true }, 'Credential removed');
  });
  $('syDevice').onclick = async () => {
    const r = await BJ.api('/api/sync/device', { step: 'start' }); if (!r.ok) { $('syDeviceMsg').textContent = r.message; return; }
    $('syDeviceMsg').innerHTML = `Open <b>${BJ.esc(r.verification_uri)}</b> and enter <b>${BJ.esc(r.user_code)}</b>`;
    let delay = (r.interval || 5) * 1000;
    const poll = async () => {
      const q = await BJ.api('/api/sync/device', { step: 'poll' });
      if (q.pending) { if (q.error === 'slow_down') delay += 5000; return setTimeout(poll, delay); }
      if (q.ok) { render(q); $('syDeviceMsg').textContent = 'Signed in. Token stored in the Keychain.' }
      else $('syDeviceMsg').textContent = q.message;
    };
    setTimeout(poll, delay);
  };
  $('syCreateRepo').onclick = () => {
    const priv = $('syPrivate').checked; const body = { owner: $('syOwner').value.trim(), name: $('syRepo').value.trim(), private: priv };
    if (!priv) { if (!confirm('Create a PUBLIC repo? Everything this project logs (photos, readings, notes) becomes public and can reveal unreleased hardware.')) return; body.confirm_public = true; }
    act('/api/sync/create', body, `Repo ${body.owner}/${body.name} created (${priv ? 'private' : 'public'})`);
  };
  $('syLink').onclick = () => act('/api/sync/link', { owner: $('syOwner').value.trim(), name: $('syRepo').value.trim() }, 'Repo linked');
})();
