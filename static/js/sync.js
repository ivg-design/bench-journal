/* Project & sync drawer tab + header chip. Credentials are entered here only, never read back. */
'use strict';
(function () {
  const CATS = { session: 'session.json', events: 'events (timeline)', csv: 'CSV logs', checklist: 'checklist state', images: 'snapshots + composites', scope: 'scope captures', reports: 'reports', videos: 'videos (Git LFS)' };
  let info = null;
  const chip = $('syncChip');
  chip.onclick = () => BJ.setDrawer(true, 'sy');
  function renderChip(st) {
    const s = (st && st.state) || 'none';
    const txt = { synced: 'synced', pending: `pending ${st.pending}`, offline: 'offline', error: 'sync error', diverged: 'diverged', paused: 'paused', local: 'local only', none: 'no project' }[s] || s;
    chip.textContent = (st && st.project ? st.project + ' · ' : '') + txt; chip.className = 'syncchip ' + s; chip.title = (st && st.error) || 'Project sync';
  }
  BJ.on('state', (d) => renderChip(d.sync));
  function render(d) {
    $('syDeviceRow').hidden = !d.device_flow;   // only with an OAuth client id configured (config.json: oauth_client_id)
    info = d; const p = d.project; const st = d.status || {};
    renderChip({ ...st, project: p && p.name });
    $('syProj').innerHTML = '<option value="">— no project —</option>' + (d.projects || []).map((x) => `<option value="${BJ.esc(x.slug)}" ${p && p.slug === x.slug ? 'selected' : ''}>${BJ.esc(x.name)}</option>`).join('');
    $('syFolder').textContent = p ? p.folder : 'Sessions go to the sessions folder root. Create a project to group sessions in a git repo.';
    const lc = d.last_commit;
    $('syStatus').innerHTML = p ? `<b>${BJ.esc(st.state)}</b> · ${st.pending || 0} commit(s) to push${lc ? `<br>last commit ${BJ.esc(lc.sha)} — ${BJ.esc(lc.message)}` : ''}${st.error ? `<br><span class="err">${BJ.esc(st.error)}</span>` : ''}` : '—';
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
  BJ.on('open', load);
  BJ.api('/api/sync/gh', undefined, 'GET').then((r) => { if (r.logged_in) { $('syGhRow').hidden = false; $('syGhUser').textContent = `gh is logged in${r.user ? ' as ' + r.user : ''}`; } });
  const act = async (path, body, okMsg) => { const r = await BJ.api(path, body); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); else { render(r); if (okMsg) BJ.toast(okMsg); } return r; };
  $('syCreate').onclick = () => { const n = $('syNewName').value.trim(); if (!n) return $('syNewName').focus(); act('/api/project/create', { name: n }, `Project "${n}" created`).then(() => ($('syNewName').value = '')); };
  $('syProj').onchange = () => act('/api/project/use', { slug: $('syProj').value || null });
  $('syNow').onclick = () => act('/api/sync/now', {}, 'Synced');
  $('syPause').onclick = () => act(`/api/sync/${info && info.project && info.project.sync.paused ? 'resume' : 'pause'}`, {});
  $('syInc').addEventListener('change', (e) => { const k = e.target.dataset.inc; if (!k) return; if (k === 'videos' && e.target.checked && !confirm('Sync videos through Git LFS? GitHub limits files to 100 MB and LFS has a storage/bandwidth quota.')) { e.target.checked = false; return; } act('/api/sync/config', { include: { [k]: e.target.checked } }); });
  $('syInterval').onchange = () => act('/api/sync/config', { interval: +$('syInterval').value });
  $('sySaveTok').onclick = async () => { const t = $('syToken').value.trim(); $('syToken').value = ''; if (t) act('/api/sync/credential', { auth: 'token', token: t }, 'Token saved in the Keychain'); };
  $('syUseGh').onclick = () => { if (confirm('Let Bench Journal push with the existing gh login (gh auth token)?')) act('/api/sync/credential', { auth: 'gh', confirm: true }, 'Using the gh login'); };
  $('syCred').addEventListener('click', (e) => { if (e.target.id === 'syRmTok' && confirm('Remove the stored credential?')) act('/api/sync/credential', { remove: true }, 'Credential removed'); });
  $('syDevice').onclick = async () => {
    const r = await BJ.api('/api/sync/device', { step: 'start' }); if (!r.ok) { $('syDeviceMsg').textContent = r.message; return; }
    $('syDeviceMsg').innerHTML = `Open <b>${BJ.esc(r.verification_uri)}</b> and enter <b>${BJ.esc(r.user_code)}</b>`;
    const poll = async () => { const q = await BJ.api('/api/sync/device', { step: 'poll' }); if (q.pending) return setTimeout(poll, (r.interval || 5) * 1000); if (q.ok) { render(q); $('syDeviceMsg').textContent = 'Signed in; token stored in the Keychain'; } else $('syDeviceMsg').textContent = q.message; };
    setTimeout(poll, (r.interval || 5) * 1000);
  };
  $('syCreateRepo').onclick = () => {
    const priv = $('syPrivate').checked; const body = { owner: $('syOwner').value.trim(), name: $('syRepo').value.trim(), private: priv };
    if (!priv) { if (!confirm('Create a PUBLIC repo? Everything this project logs (photos, readings, notes) becomes public and can reveal unreleased hardware.')) return; body.confirm_public = true; }
    act('/api/sync/create', body, `Repo ${body.owner}/${body.name} created (${priv ? 'private' : 'public'})`);
  };
  $('syLink').onclick = () => act('/api/sync/link', { owner: $('syOwner').value.trim(), name: $('syRepo').value.trim() }, 'Repo linked');
})();
