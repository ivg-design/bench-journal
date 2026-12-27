/* Passive launch checks. The existing WebSocket supplies the initial state and subsequent updates. */
'use strict';
(function () {
  if (BJ.solo) return;
  const button = $('preflightBtn'), panel = $('preflight');
  let timer;

  function connection(device) {
    if (!device || device.error === 'starting') return 'Checking';
    if (!device.connected) return 'Idle · not connected';
    const flags = [device.link?.emulator, device.status?.emulator, device.status?.app?.simulated];
    if (flags.includes(true)) return 'Connected · emulator';
    return flags.includes(false) ? 'Connected · hardware' : 'Connected';
  }

  function age(device, frame) {
    // Replayed status may predate this client. A new poll alone never refreshes a DMM value.
    const poll = Number.isFinite(device.at) ? device.at * 1000 : NaN;
    const at = !frame ? poll : Number.isFinite(frame.age_ms) && frame.age_ms >= 0 && Number.isFinite(poll)
      ? poll - frame.age_ms : Date.parse(frame.at);
    const seconds = Math.floor((Date.now() - at) / 1000);
    if (!Number.isFinite(seconds) || seconds < 0) return 'age unknown';
    return seconds < 1 ? '<1 s ago' : seconds + ' s ago' + (seconds >= 3 ? ' · stale' : '');
  }

  const flag = value => value === true ? 'on' : value === false ? 'off' : 'unknown';
  function render() {
    const { o2, dps } = BJ.S;
    const count = Number(!!o2?.connected) + Number(!!dps?.connected);
    const meter = connection(o2), supply = connection(dps);
    const label = count ? count + ' linked' : [meter, supply].includes('Checking') ? 'Checking' : 'Idle';
    const summary = 'Instrument checks · 2C23T ' + meter + ' · DPS-150 ' + supply;
    if (button.textContent !== label) button.textContent = label;
    if (button.title !== summary) {
      button.title = summary;
      button.setAttribute('aria-label', label + ' · ' + summary);
    }
    if (panel.hidden) return;
    $('preflightMeter').textContent = meter;
    $('preflightSupply').textContent = supply;

    const st = o2?.connected && o2.status;
    let reading = 'No data', flags = '';
    if (st?.mode === 'DMM') {
      const m = st.dmm, ds = st.dmm_state;
      const value = m?.overload ? 'OL' : Number.isFinite(m?.value) ? BJ.sig(m.value, 5) + ' ' + (m.unit || '') : null;
      reading = (m?.function || 'DMM') + ' · ' + (value ? value + ' · ' + age(o2, m) : 'No data');
      flags = 'HOLD ' + flag(ds?.hold) + ' · REL ' + flag(ds?.rel);
    } else if (st?.mode === 'SCOPE') {
      reading = 'Scope · ' + (st.scope ? 'Status ' + age(o2, st.scope) : 'No data');
    } else if (st?.mode === 'GEN') {
      reading = 'Generator' + (st.gen ? ' · ' + age(o2, st.gen) : ' · No data');
    }
    $('preflightReading').textContent = reading;
    $('preflightFlags').textContent = flags;

    const ps = dps?.connected && dps.status;
    const output = ps?.output === 'RUN' ? 'Output on' : ps?.output === 'STOP' ? 'Output off' : '';
    const voltage = Number.isFinite(ps?.vout) ? BJ.sig(ps.vout, 5) + ' V' : '';
    $('preflightOutput').textContent = [output, voltage, output || voltage ? age(dps) : 'No data'].filter(Boolean).join(' · ');
  }

  function toggle(open) {
    panel.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
    clearInterval(timer);
    if (open) {
      render();
      timer = setInterval(render, 1000);
    }
  }
  button.hidden = false;
  button.onclick = () => toggle(panel.hidden);
  function dismiss(event) {
    if (!panel.hidden && !panel.contains(event.target) && !button.contains(event.target)) toggle(false);
  }
  document.addEventListener('pointerdown', dismiss);
  document.addEventListener('focusin', dismiss);
  BJ.keyHandlers.unshift(key => {
    if (key !== 'Escape' || panel.hidden) return false;
    toggle(false);
    button.focus();
    return true;
  });
  BJ.on('o2', render);
  BJ.on('dps', render);
  render();
})();
