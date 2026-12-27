/* DPS-150 panel. Guards run in the server (and in the driver / app); there is no override anywhere. */
'use strict';
(function () {
  BJ.hist = BJ.hist || { dps: [], dmm: [] };
  const H = BJ.hist;
  const MAXROWS = 1800;
  let st = {}, live = false, dirty = { v: false, i: false };

  const chart = new BJ.ChartBox($('cDps'), {
    id: 'dps', history: 'dps', source: () => H.dps,
    series: [{ label: 'Vout', stroke: '#e8b55a', scale: 'V', col: 1 }, { label: 'Iout', stroke: '#5cc2d6', scale: 'A', col: 2 }, { label: 'Pout', stroke: '#b49cf2', scale: 'W', col: 3 }],
    scales: { V: { unit: 'V', zero: true, label: 'Vout' }, A: { unit: 'A', zero: true, label: 'Iout' }, W: { unit: 'W', zero: true, label: 'Pout' } },
    yChoices: [{ key: 'V', label: 'Vout', scale: 'V', series: 1, color: '#e8b55a' }, { key: 'A', label: 'Iout', scale: 'A', series: 2, color: '#5cc2d6' }, { key: 'W', label: 'Pout', scale: 'W', series: 3, color: '#b49cf2' }],
    axes: [{ scale: 'V', unit: 'V' }, { scale: 'A', unit: 'A', side: 1 }],
    markerText: (m) => `Vout ${BJ.sig(m.values.vout, 4)} V · Iout ${BJ.sig(m.values.iout, 4)} A`,
  });
  // Pout hidden by default (legend click toggles)
  setTimeout(() => chart.u && chart.u.setSeries(3, { show: false }), 0);

  BJ.on('state', (d) => {
    if (d.history) { H.dps.length = 0; d.history.dps.forEach((r) => H.dps.push(r)); chart.render(); }
  });

  // release button in the header (direct driver, connected)
  const rel = document.createElement('button');
  rel.className = 'icon'; rel.dataset.lk = 'release'; rel.title = 'Release the port (output left as it is) so the DPS-150 app can use it'; rel.textContent = '⏏'; rel.hidden = true;
  document.querySelector('#pDps .ph .grow').after(rel);

  let preparing = false, linkVersion = 0;
  BJ.on('dps', ({ dps: d, replay }) => {
    if (!d) return;
    BJ.S.dps = d; st = d.status || {}; live = !!d.connected;
    if (!live) {
      linkVersion++;
      if ($('onDlg').open) $('onDlg').close('cancel');
    }
    BJ.renderLink('dps', d, $('dpsLink'));
    const lk = d.link || {};
    rel.hidden = !(live && lk.mode === 'direct');
    renderPresets(); renderProt();
    $('onBtn').disabled = !live || preparing;
    ['setBtn', 'inV', 'inI', 'meterBtn', 'inBright', 'inVol'].forEach((k) => ($(k).disabled = !live));
    document.querySelectorAll('#pDps .st, #presets button, #protTbl button, #protTbl input').forEach((b) => (b.disabled = !live));
    const b = $('dpsBadge');
    if (live) {
      const via = lk.mode === 'bridge' ? 'via app' : 'direct';
      b.textContent = st.emulator ? `EMULATOR · ${via}` : `${st.port || ''} · ${via}`;
      b.className = 'badge ' + (st.emulator ? 'emu' : 'real');
      b.title = `port ${st.port} · fw ${st.fw || '?'}${lk.panel_free ? ' · panel-free' : ''}`;
    } else { b.textContent = lk.mode === 'bridge' ? 'app bridge' : 'not connected'; b.className = 'badge'; }
    const on = st.output === 'RUN';
    $('dpsOut').textContent = live ? (on ? 'OUTPUT ON' : 'output off') : '—'; $('dpsOut').className = 'pill' + (live && on ? ' run' : '');
    $('dpsMode').textContent = live ? st.mode || '—' : '—';
    const prot = live && st.protection && st.protection !== 'OK';
    $('dpsProt').textContent = live ? (prot ? `⚠ ${st.protection}` : 'prot OK') : '—'; $('dpsProt').className = 'pill' + (prot ? ' bad' : '');
    $('dVout').textContent = live ? BJ.fmt(st.vout, 3) : '—';
    $('dIout').textContent = live ? BJ.fmt(st.iout, 4) : '—';
    $('dPout').textContent = live ? BJ.fmt(st.pout, 3) : '—';
    $('dVin').textContent = live ? BJ.fmt(st.vin, 2) + ' V' : '—';
    $('dTemp').textContent = live ? BJ.fmt(st.temp, 0) + ' °C' : '—';
    if (live && !dirty.v && document.activeElement !== $('inV')) $('inV').value = BJ.fmt(st.vset, 2);
    if (live && !dirty.i && document.activeElement !== $('inI')) $('inI').value = BJ.fmt(st.iset, 3);
    renderPending();
    if (!replay && live && d.at) { H.dps.push([d.at, st.vout, st.iout, st.pout]); if (H.dps.length > MAXROWS) H.dps.splice(0, H.dps.length - MAXROWS); }
    $('dAh').textContent = live && st.ah != null ? (st.ah < 1 ? BJ.fmt(st.ah * 1000, 1) + ' mAh' : BJ.fmt(st.ah, 3) + ' Ah') : '—';
    $('dWh').textContent = live && st.wh != null ? BJ.fmt(st.wh, 3) + ' Wh' : '—';
    $('meterBtn').textContent = st.metering ? 'Stop' : 'Start (reset)';
    if (document.activeElement !== $('inBright')) $('inBright').value = st.brightness ?? '';
    if (document.activeElement !== $('inVol')) $('inVol').value = st.volume ?? '';
    // tile
    $('tDps').textContent = live ? `${BJ.fmt(st.vout, 2)} V  ${BJ.fmt(st.iout, 3)} A` : (lk.held_by ? 'held' : 'offline');
    $('tDpsSub').textContent = live ? `${on ? 'ON' : 'off'} · ${st.mode} · ${st.emulator ? 'emulator' : st.port}` : (lk.mode || '');
  });

  // ---------------- setpoints: staged, applied with Apply / Enter
  function renderPending() {
    const v = parseFloat($('inV').value), i = parseFloat($('inI').value);
    dirty.v = live && isFinite(v) && Math.abs(v - st.vset) > 1e-4;
    dirty.i = live && isFinite(i) && Math.abs(i - st.iset) > 1e-5;
    $('inV').classList.toggle('dirty', dirty.v); $('inI').classList.toggle('dirty', dirty.i);
    $('spPending').textContent = dirty.v || dirty.i ? `pending → ${dirty.v ? v.toFixed(2) + ' V ' : ''}${dirty.i ? i.toFixed(3) + ' A' : ''}` : '';
  }
  ['inV', 'inI'].forEach((k) => {
    $(k).addEventListener('input', renderPending);
    $(k).addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); apply(); }
      if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        e.preventDefault();
        const coarse = k === 'inV' ? 0.1 : 0.01, fine = k === 'inV' ? 0.01 : 0.001;
        step(k, (e.key === 'ArrowUp' ? 1 : -1) * (e.altKey ? fine : coarse));
      }
    });
  });
  function step(k, d) {
    const el = $(k); const max = k === 'inV' ? 20 : 5.1; const dec = k === 'inV' ? 2 : 3;
    const x = Math.min(max, Math.max(0, (parseFloat(el.value) || 0) + d));
    el.value = x.toFixed(dec); renderPending();
  }
  document.querySelectorAll('#pDps .st').forEach((b) => (b.onclick = () => step(b.closest('.sp').dataset.sp === 'v' ? 'inV' : 'inI', parseFloat(b.dataset.step))));
  async function apply(label) {
    const body = {};
    if (dirty.v || label) body.v = parseFloat($('inV').value);
    if (dirty.i || label) body.i = parseFloat($('inI').value);
    if (!('v' in body) && !('i' in body)) { BJ.toast('Nothing to apply'); return; }
    if (label) body.label = label;
    const r = await BJ.api('/api/dps/set', body);
    BJ.setMsg($('dpsMsg'), r, r.ok ? `set → read-back ${r.vset} V / ${r.iset} A` : undefined);
    if (r.ok) { dirty.v = dirty.i = false; renderPending(); }
  }
  $('setBtn').onclick = () => apply();

  // ---------------- output
  $('onBtn').onclick = async () => {
    if (!live || preparing) return;
    const version = linkVersion;
    $('onBtn').disabled = preparing = true;
    const r = await BJ.api('/api/dps/prepare_on', {});
    preparing = false; $('onBtn').disabled = !live;
    if (version !== linkVersion) return;
    if (!r.ok) { BJ.setMsg($('dpsMsg'), r); return; }
    const s = r.status;
    $('cV').textContent = BJ.fmt(s.vset, 2); $('cI').textContent = BJ.fmt(s.iset, 3);
    $('cMeta').innerHTML = `${s.emulator ? 'EMULATOR' : '<span style="color:#ff8d8f">REAL SUPPLY</span> ' + BJ.esc(s.port)} · OVP ${BJ.esc(s.ovp)} V · OCP ${BJ.esc(s.ocp)} A · OPP ${BJ.esc(s.opp ?? '—')} W · protection ${BJ.esc(s.protection)}`;
    const dlg = $('onDlg'); dlg.returnValue = ''; dlg.showModal(); $('cCancel').focus();
    dlg.onclose = async () => {
      if (dlg.returnValue !== 'ok' || version !== linkVersion) { $('dpsMsg').className = 'msg'; $('dpsMsg').textContent = 'ON cancelled'; return; }
      const r2 = await BJ.api('/api/dps/on', { token: r.token });
      BJ.setMsg($('dpsMsg'), r2, r2.ok ? `ON at ${r2.vset} V / ${r2.iset} A (read back)` : undefined);
    };
  };
  $('offBtn').onclick = async () => { linkVersion++; const r = await BJ.api('/api/dps/off', {}); BJ.setMsg($('dpsMsg'), r, 'output OFF'); };

  // ---------------- presets
  function renderPresets() {
    const ps = st.presets || [];
    const html = [1, 2, 3, 4, 5, 6].map((n) => { const p = ps.find((x) => x.n === n); return `<button data-pn="${n}" title="click: load into V/I (then Apply) · ⌥-click: save the V/I fields into M${n}" ${live ? '' : 'disabled'}><b>M${n}</b>${p ? `${BJ.fmt(p.v, 2)}V ${BJ.fmt(p.i, 3)}A` : '—'}</button>`; }).join('');
    if ($('presets').dataset.h !== html) { $('presets').innerHTML = html; $('presets').dataset.h = html; }
  }
  $('presets').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-pn]'); if (!b) return;
    const n = +b.dataset.pn; const p = (st.presets || []).find((x) => x.n === n);
    if (e.altKey) {
      const v = parseFloat($('inV').value), i = parseFloat($('inI').value);
      if (!confirm(`Save ${v.toFixed(2)} V / ${i.toFixed(3)} A into M${n}?`)) return;
      const r = await BJ.api('/api/dps/preset/save', { n, v, i });
      BJ.setMsg($('dpsMsg'), r, `M${n} saved`); return;
    }
    if (!p) return;
    $('inV').value = BJ.fmt(p.v, 2); $('inI').value = BJ.fmt(p.i, 3); renderPending();
    $('dpsMsg').className = 'msg'; $('dpsMsg').textContent = `M${n} loaded into V/I: press Apply to set it`;
  });

  // ---------------- protections
  const PROT = [['ovp', 'OVP', 'V', 32, 2], ['ocp', 'OCP', 'A', 5.5, 3], ['opp', 'OPP', 'W', 160, 1], ['otp', 'OTP', '°C', 100, 0], ['lvp', 'LVP', 'V', 30, 2]];
  function renderProt() {
    const tbl = $('protTbl');
    if (!tbl.dataset.built) {
      tbl.innerHTML = PROT.map(([k, n, u, hi]) => `<tr><td>${n}</td><td class="cur" id="pc-${k}">—</td><td><input id="pi-${k}" aria-label="${n} (${u})" type="number" step="any" min="0" max="${hi}" placeholder="≤ ${hi}"> ${u}</td><td><button class="btn sm" data-prot="${k}">Write</button></td></tr>`).join('');
      tbl.dataset.built = 1;
    }
    PROT.forEach(([k, , u, , dec]) => { $(`pc-${k}`).textContent = live && st[k] != null ? `${BJ.fmt(st[k], dec)} ${u}` : '—'; });
  }
  $('protTbl').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-prot]'); if (!b) return;
    const k = b.dataset.prot; const v = parseFloat($(`pi-${k}`).value);
    if (!isFinite(v)) { $(`pi-${k}`).focus(); return; }
    const r = await BJ.api('/api/dps/protect', { which: k, value: v });
    BJ.setMsg($('dpsMsg'), r, `${k.toUpperCase()} written`);
    if (r.ok) $(`pi-${k}`).value = '';
  });
  $('meterBtn').onclick = async () => { const on = !st.metering; const r = await BJ.api('/api/dps/metering', { on }); BJ.setMsg($('dpsMsg'), r, on ? 'counter started' : 'counter stopped'); };
  [['inBright', 'brightness'], ['inVol', 'volume']].forEach(([id, what]) => $(id).addEventListener('change', async () => {
    const r = await BJ.api('/api/dps/device', { what, value: parseInt($(id).value, 10) }); BJ.setMsg($('dpsMsg'), r, `${what} set`);
  }));
  BJ.dpsChart = chart;
})();
