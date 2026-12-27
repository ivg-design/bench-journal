/* Microscope: live view through a canvas (zoom/pan/rotate/flip), measurement + agent overlays in IMAGE
   coordinates (normalized 0..1, so they stay attached to the image), calibration, snapshots (clean + overlay). */
'use strict';
(function () {
  const video = $('video'), cv = $('camCanvas'), ov = $('ovCanvas'), view = $('camView');
  const ctx = cv.getContext('2d'), octx = ov.getContext('2d');
  const COLORS = { attention: '#ff3b6b', amber: '#f2b84b', cyan: '#52c1d8', green: '#7fd492', white: '#f4f6f8', violet: '#b9a2ff' };
  const AGENT_COLORS = ['#ff3b6b', '#52c1d8', '#b9a2ff', '#7fd492', '#fd9a5b'];
  const authorColor = (a) => (a === BJ.S.userName ? '#f2b84b' : AGENT_COLORS[[...String(a)].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7) % AGENT_COLORS.length]);
  let stream = null, recorder = null, recInfo = null, frozen = null, tool = 'select', camGeneration = 0;
  const T = { zoom: 1, panX: 0, panY: 0, rot: 0, flipH: false, flipV: false };
  BJ.ov = { items: [], frame: {}, calibration: null, calibration_warning: null, calibrations: [], active_calibration: null };
  const selSet = new Set();
  let sel = null, drawing = null, drag = null, guide = 'none', showOv = true, M = new DOMMatrix(), Minv = new DOMMatrix(), sc = 1;

  // ------------------------------------------------------------------ geometry (mirrors server/calib.py measure() via overlays.py)
  const imgW = () => (frozen ? frozen.width : video.videoWidth) || 0;
  const imgH = () => (frozen ? frozen.height : video.videoHeight) || 0;
  // cal: a calibration record, a bare px_per_mm number (older callers) or null. Scale models (X/Y + rotation) are
  // computed here exactly as on the server; plane / lens-distortion models are not mirrored: those give px with
  // pending: true (the server's measure_text is shown instead) — never a wrong mm number.
  const calOf = (cal) => (typeof cal === 'number' ? (cal > 0 ? { model: { kind: 'scale', mm_per_px_x: 1 / cal, mm_per_px_y: 1 / cal, rotation_deg: 0 } } : null) : cal || null);
  const mirrored = (c) => !!(c && c.model && c.model.kind === 'scale' && !(c.distortion && (c.distortion.k1 || c.distortion.k2)));
  function relErr(c) {
    if (!c || !c.model) return 0;
    if (c.rel_err != null) return +c.rel_err;
    const t = c.target || {}; const sp = t.pitch_mm || t.length_mm || t.spacing_mm;
    return c.rms_um && sp ? c.rms_um / 1000 / sp : 0;
  }
  BJ.camMath = {
    mirrored,
    relErr,
    measure(kind, pts, w, h, calIn) {
      const P = (p) => [p[0] * w, p[1] * h];
      const c = calOf(calIn); const ok = mirrored(c); const pend = !!c && !ok;
      const m = c && ok ? c.model : null;
      const th = m ? (m.rotation_deg || 0) * Math.PI / 180 : 0, cs = Math.cos(th), sn = Math.sin(th);
      const A = m ? [[cs * m.mm_per_px_x, -sn * m.mm_per_px_y], [sn * m.mm_per_px_x, cs * m.mm_per_px_y]] : null;
      const toMm = (q) => [A[0][0] * q[0] + A[0][1] * q[1], A[1][0] * q[0] + A[1][1] * q[1]];
      const vlen = (v) => Math.hypot(v[0], v[1]);
      const segMm = (a, b) => vlen(toMm([b[0] - a[0], b[1] - a[1]]));
      const sdir = (a, b) => { const d = [b[0] - a[0], b[1] - a[1]]; const n = vlen(d); return n ? vlen(toMm(d)) / n : 0; };
      const rel = relErr(c);
      const unc = (L, scales) => Math.sqrt((rel * L) ** 2 + scales.reduce((s, x) => s + x * x, 0));
      const dpx = (a, b) => vlen([b[0] - a[0], b[1] - a[1]]);
      const out = pend ? { pending: true } : {};
      const q = pts.map(P);
      if (['line', 'caliper', 'arrow'].includes(kind)) {
        Object.assign(out, { length_px: dpx(q[0], q[1]), length_mm: null });
        if (A) { out.length_mm = segMm(q[0], q[1]); out.uncertainty_mm = unc(out.length_mm, [sdir(q[0], q[1])]); }
        return out;
      }
      if (kind === 'rect') {
        const W = Math.abs(q[1][0] - q[0][0]), Hh = Math.abs(q[1][1] - q[0][1]);
        Object.assign(out, { w_px: W, h_px: Hh, w_mm: null, h_mm: null });
        if (A) { out.w_mm = W * vlen(toMm([1, 0])); out.h_mm = Hh * vlen(toMm([0, 1])); const uw = unc(out.w_mm, [vlen(toMm([1, 0]))]), uh = unc(out.h_mm, [vlen(toMm([0, 1]))]); Object.assign(out, { uncertainty_w_mm: uw, uncertainty_h_mm: uh, uncertainty_mm: Math.max(uw, uh) }); }
        return out;
      }
      if (kind === 'circle') {
        Object.assign(out, { diameter_px: 2 * dpx(q[0], q[1]), diameter_mm: null });
        if (A) { out.diameter_mm = 2 * segMm(q[0], q[1]); out.uncertainty_mm = unc(out.diameter_mm, [2 * sdir(q[0], q[1])]); }
        return out;
      }
      if (kind === 'ellipse') {
        const rx = Math.abs(q[1][0] - q[0][0]), ry = Math.abs(q[1][1] - q[0][1]);
        Object.assign(out, { rx_px: rx, ry_px: ry, dx_mm: null, dy_mm: null });
        if (A) { const sx = vlen(toMm([1, 0])), sy = vlen(toMm([0, 1])); out.dx_mm = 2 * rx * sx; out.dy_mm = 2 * ry * sy; const ux = unc(out.dx_mm, [2 * sx]), uy = unc(out.dy_mm, [2 * sy]); Object.assign(out, { uncertainty_dx_mm: ux, uncertainty_dy_mm: uy, uncertainty_mm: Math.max(ux, uy) }); }
        return out;
      }
      if (kind === 'angle' && pts.length >= 3) {
        const [a, v, b] = A ? q.slice(0, 3).map(toMm) : q.slice(0, 3);
        const v1 = [a[0] - v[0], a[1] - v[1]], v2 = [b[0] - v[0], b[1] - v[1]];
        const res = { angle_deg: Math.atan2(Math.abs(v1[0] * v2[1] - v1[1] * v2[0]), v1[0] * v2[0] + v1[1] * v2[1]) * 180 / Math.PI };
        const la = dpx(q[0], q[1]), lb = dpx(q[2], q[1]);
        if (la > 0 && lb > 0) res.uncertainty_deg = Math.hypot(1 / la, 1 / lb) * 180 / Math.PI;
        if (pend) { res.angle_deg = null; res.pending = true; }    // angles in a homography / distorted plane: ask the server
        return res;
      }
      if ((kind === 'path' || kind === 'polygon') && pts.length >= 2) {
        const idx = [...Array(q.length - 1).keys()]; if (kind === 'polygon') idx.push(q.length - 1);
        Object.assign(out, { length_px: idx.reduce((s, i) => s + dpx(q[i], q[(i + 1) % q.length]), 0), length_mm: null });
        if (A) { out.length_mm = idx.reduce((s, i) => s + segMm(q[i], q[(i + 1) % q.length]), 0); out.uncertainty_mm = unc(out.length_mm, idx.map((i) => sdir(q[i], q[(i + 1) % q.length]))); }
        return out;
      }
      return {};
    },
    fmt(m) {
      const u = (x) => (x == null ? null : Math.round(x * 1e6) / 1e6 < 1 ? `${(x * 1000).toFixed(0)} µm` : `${x.toFixed(3)} mm`);
      const pend = m.pending ? ' …' : '';
      if ('length_px' in m) return u(m.length_mm) || `${m.length_px.toFixed(1)} px${pend}`;
      if ('w_px' in m) return m.w_mm != null ? `${u(m.w_mm)} × ${u(m.h_mm)}` : `${m.w_px.toFixed(0)} × ${m.h_px.toFixed(0)} px${pend}`;
      if ('diameter_px' in m) return m.diameter_mm != null ? `Ø ${u(m.diameter_mm)}` : `Ø ${m.diameter_px.toFixed(1)} px${pend}`;
      if ('rx_px' in m) return m.dx_mm != null ? `${u(m.dx_mm)} × ${u(m.dy_mm)}` : `${(2 * m.rx_px).toFixed(0)} × ${(2 * m.ry_px).toFixed(0)} px${pend}`;
      if ('angle_deg' in m) return m.angle_deg == null ? `…°` : `${m.angle_deg.toFixed(1)}°`;
      return '';
    },
    fmtU(m) {   // 1-sigma uncertainty, same text as the server's fmt_unc
      if (m.uncertainty_mm != null) { const x = m.uncertainty_mm; return x < 0.01 ? `± ${(x * 1000).toFixed(1)} µm` : x < 1 ? `± ${(x * 1000).toFixed(0)} µm` : `± ${x.toFixed(3)} mm`; }
      if (m.uncertainty_deg != null && m.angle_deg != null) return `± ${m.uncertainty_deg.toFixed(1)}°`;
      return '';
    },
    // the view matrix: image px → canvas px
    matrix(w, h, cw, ch, t) {
      const rw = t.rot % 180 ? h : w, rh = t.rot % 180 ? w : h;
      const s = Math.min(cw / rw, ch / rh) * t.zoom;
      const m = new DOMMatrix().translate(cw / 2, ch / 2).scale(s).rotate(t.rot).scale(t.flipH ? -1 : 1, t.flipV ? -1 : 1).translate(-(w / 2 + t.panX), -(h / 2 + t.panY));
      return { m, s };
    },
  };
  // the calibration to measure with in this window: the server's resolved one, and only while this window's image
  // has the size it was made for (the browser can see a resolution change before the server does)
  const localFrame = (fr) => !!(fr && stream && fr.w === imgW() && fr.h === imgH()
    && (!fr.camera || fr.camera === stream.getVideoTracks()[0]?.label));
  const calCur = () => localFrame(BJ.ov.calibration) ? BJ.ov.calibration : null;
  // A horizontal bar tracks the image Y axis after a quarter-turn. Snapshots use native orientation.
  BJ.camMath.barPxMm = (c, rotation = 0) => mirrored(c) ? 1 / (rotation % 180 ? c.model.mm_per_px_y : c.model.mm_per_px_x) : null;

  // ------------------------------------------------------------------ camera
  const cameraWindow = !BJ.solo || BJ.solo === 'cam';
  async function listCams(selectId) {
    if (!cameraWindow || !navigator.mediaDevices) return [];
    let devs;
    try { devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput'); }
    catch (e) { $('camMsg').textContent = 'Could not list cameras: ' + e.message; return []; }
    const s = $('camSel'); const keep = selectId || s.value || localStorage.getItem('bj.cam') || '';
    const seen = {};
    s.innerHTML = '<option value="">— camera —</option>' + devs.map((d, k) => { const l = d.label || 'Camera ' + (k + 1); seen[l] = (seen[l] || 0) + 1; return `<option value="${BJ.esc(d.deviceId)}">${BJ.esc(l)}${seen[l] > 1 ? ' (' + seen[l] + ')' : ''}</option>`; }).join('');
    const pref = devs.find((d) => d.deviceId === keep) || devs.find((d) => /ugreen|capture|usb video|hdmi|25773/i.test(d.label));
    if (pref) s.value = pref.deviceId;
    return devs;
  }
  let camError = null;
  async function startCam() {
    if (!cameraWindow) return;
    if (BJ.popped('cam')) { BJ.toast('The microscope is open in its own window', true); return; }
    stopCam(true);
    const generation = camGeneration;
    const id = $('camSel').value, res = $('camRes').value;
    const c = { width: { ideal: 1920 }, height: { ideal: 1080 } };
    if (res) { const [w, h] = res.split('x').map(Number); c.width = { ideal: w }; c.height = { ideal: h }; }
    if (id) c.deviceId = { exact: id };
    $('camNote').textContent = 'Opening camera…'; $('camNote').hidden = false;
    try {
      const next = await navigator.mediaDevices.getUserMedia({ video: c, audio: false });
      if (generation !== camGeneration || BJ.popped('cam')) { next.getTracks().forEach((t) => t.stop()); return; }
      stream = next; camError = null;
    }
    catch (e) {
      if (generation !== camGeneration) return;
      stream = null; camError = `${e.name}: ${e.message}`;
      const denied = e.name === 'NotAllowedError' || e.name === 'SecurityError';
      $('camNote').textContent = denied ? 'Camera permission denied. Allow it in System Settings › Privacy › Camera, then press Start.' : `Camera error: ${camError}`;
      $('camBadge').textContent = denied ? 'denied' : 'error'; $('camBadge').className = 'badge real';
      announce(); return;
    }
    video.srcObject = stream;
    try { await video.play(); }
    catch (e) {
      if (generation !== camGeneration) return;
      stopCam(true); camError = e.message; $('camNote').textContent = `Camera playback failed: ${camError}`;
      return;
    }
    if (generation !== camGeneration) return;
    const tr = stream.getVideoTracks()[0]; const s = tr.getSettings();
    localStorage.setItem('bj.cam', s.deviceId || id); localStorage.setItem('bj.camOn', '1');
    await listCams(s.deviceId).catch(() => {});
    if (generation !== camGeneration) return;
    $('camNote').hidden = true;
    $('camBadge').textContent = `${video.videoWidth || s.width}×${video.videoHeight || s.height}`; $('camBadge').className = 'badge ok';
    $('snapBtn').disabled = false; $('recBtn').disabled = false; $('camStart').textContent = 'Restart';
    $('camMsg').textContent = tr.label;
    tr.onended = () => { if (generation === camGeneration) { $('camMsg').textContent = 'camera disconnected'; stopCam(); } };
    announce();
  }
  function stopCam(quiet) {
    camGeneration++;
    if (recorder || recStarting) recStop();
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null; video.srcObject = null; frozen = null;
    $('freezeBtn').classList.remove('on'); $('camStart').textContent = 'Start';
    cancelGesture(); clearPicks();
    $('snapBtn').disabled = true; $('recBtn').disabled = true; $('camBadge').textContent = 'off'; $('camBadge').className = 'badge';
    if (!quiet) { $('camNote').hidden = false; $('camNote').textContent = 'Camera stopped.'; localStorage.removeItem('bj.camOn'); }
    announce();
  }
  function announce() {
    const live = !!(stream && stream.active);
    BJ.send({ type: 'camera', live, device: live ? stream.getVideoTracks()[0].label : null, w: live ? video.videoWidth : null, h: live ? video.videoHeight : null });
    const MR = window.MediaRecorder;
    BJ.send({ type: 'diag', ua: navigator.userAgent, shell: BJ.shell, solo: BJ.solo, media: !!navigator.mediaDevices,
      mp4: !!(MR && MR.isTypeSupported('video/mp4')), webm: !!(MR && MR.isTypeSupported('video/webm')),
      camera: live ? `${video.videoWidth}x${video.videoHeight} ${stream.getVideoTracks()[0].label}` : null, error: camError, rec: recorder ? recorder.mimeType : null });
  }
  video.addEventListener('resize', announce);
  BJ.on('open', () => setTimeout(announce, 200));
  $('camStart').onclick = startCam;
  $('camSel').onchange = () => { if (stream) startCam(); };
  $('camRes').onchange = () => { if (stream) startCam(); };
  navigator.mediaDevices && navigator.mediaDevices.addEventListener && navigator.mediaDevices.addEventListener('devicechange', () => listCams());
  BJ.on('camera_request', (d) => cameraWindow && (d.action === 'start' ? startCam() : stopCam()));

  // pop-out: one camera stream per window
  BJ.on('state', () => {
    if (!cameraWindow) return;
    if (BJ.popped('cam')) {
      if (stream) { stopCam(true); }
      $('camNote').hidden = false;
      $('camNote').innerHTML = 'The microscope is open in its own window. ' + (BJ.tauri ? '<button class="btn sm" id="camBack">Bring it back</button>' : '');
      const b = $('camBack'); if (b) b.onclick = () => window.__TAURI__.core.invoke('close_popout', { panel: 'cam' }).catch((e) => BJ.toast(String(e), true));
      BJ.camWasPopped = true;
    } else if (BJ.camWasPopped) {
      BJ.camWasPopped = false;
      if (QS.get('autocam') !== '0' && localStorage.getItem('bj.camOn') === '1') setTimeout(startCam, 400);
      else $('camNote').textContent = 'Press Start.';
    }
  });

  // ------------------------------------------------------------------ render loop
  function sizeCanvases() {
    const r = view.getBoundingClientRect(); const dpr = devicePixelRatio || 1;
    const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
    for (const c of [cv, ov]) if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  }
  new ResizeObserver(sizeCanvases).observe(view);
  function frame() {
    sizeCanvases();
    const w = imgW(), h = imgH();
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.fillStyle = '#07080a'; ctx.fillRect(0, 0, cv.width, cv.height);
    if (w && h && (stream || frozen)) {
      const r = BJ.camMath.matrix(w, h, cv.width, cv.height, T); M = r.m; sc = r.s; Minv = M.inverse();
      ctx.setTransform(M); ctx.imageSmoothingEnabled = T.zoom < 3;
      ctx.drawImage(frozen || video, 0, 0, w, h);
    }
    drawOverlays();
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);

  const toScreen = (p) => { const q = M.transformPoint(new DOMPoint(p[0] * imgW(), p[1] * imgH())); return [q.x, q.y]; };
  const toNorm = (x, y) => { const q = Minv.transformPoint(new DOMPoint(x, y)); return [q.x / imgW(), q.y / imgH()]; };
  const evPt = (e) => { const r = ov.getBoundingClientRect(); const dpr = devicePixelRatio || 1; return [(e.clientX - r.left) * dpr, (e.clientY - r.top) * dpr]; };

  // ------------------------------------------------------------------ overlay drawing
  // measurement text of an overlay: mirrored here for scale models (live while drawing/dragging); for plane /
  // distortion models the server's value, or "px …" (pending) while the shape is being edited
  function measureText(o, live, w0, h0, withU) {
    if (!imgW() && !w0) return (withU && o.measure_text_u) || o.measure_text || '';
    // measure_warning: drawn on another camera / aspect ratio (server decides): px only, never mm
    const m = BJ.camMath.measure(o.kind, o.points, imgW() || w0, imgH() || h0, o.measure_warning ? null : calCur());
    if (m.pending && !live && o.measure_text && o.measured_with) return withU && o.measure_text_u ? o.measure_text_u : o.measure_text;
    const t = BJ.camMath.fmt(m); const u = withU ? BJ.camMath.fmtU(m) : '';
    return t && u ? `${t} ${u}` : t;
  }
  function colorOf(o) { return COLORS[o.color] || (o.color && o.color.startsWith('#') ? o.color : authorColor(o.author) || '#f2b84b'); }
  function drawShape(c, o, toS, dpr, opts = {}) {
    const pts = o.points.map(toS); const col = colorOf(o);
    const lw = (o.stroke || 2) * dpr * (opts.scale || 1);
    let alpha = 1;
    if (o.blink && !opts.static) alpha = 0.45 + 0.55 * (0.5 + 0.5 * Math.sin(performance.now() / 160));
    c.save(); c.globalAlpha = alpha; c.strokeStyle = col; c.fillStyle = col; c.lineWidth = lw; c.lineJoin = 'round'; c.lineCap = 'round';
    c.shadowColor = 'rgba(0,0,0,0.75)'; c.shadowBlur = 3 * dpr;
    const line = (a, b) => { c.beginPath(); c.moveTo(a[0], a[1]); c.lineTo(b[0], b[1]); c.stroke(); };
    const k = o.kind; const tick = 9 * dpr * (opts.scale || 1);
    if (k === 'line' || k === 'caliper' || k === 'arrow') {
      line(pts[0], pts[1]);
      const ang = Math.atan2(pts[1][1] - pts[0][1], pts[1][0] - pts[0][0]);
      if (k === 'caliper') for (const p of pts) line([p[0] - tick * Math.sin(ang), p[1] + tick * Math.cos(ang)], [p[0] + tick * Math.sin(ang), p[1] - tick * Math.cos(ang)]);
      if (k === 'arrow') { const hl = 14 * dpr * (opts.scale || 1); c.beginPath(); c.moveTo(pts[1][0], pts[1][1]); c.lineTo(pts[1][0] - hl * Math.cos(ang - 0.42), pts[1][1] - hl * Math.sin(ang - 0.42)); c.lineTo(pts[1][0] - hl * Math.cos(ang + 0.42), pts[1][1] - hl * Math.sin(ang + 0.42)); c.closePath(); c.fill(); }
    } else if (k === 'rect') {
      c.strokeRect(Math.min(pts[0][0], pts[1][0]), Math.min(pts[0][1], pts[1][1]), Math.abs(pts[1][0] - pts[0][0]), Math.abs(pts[1][1] - pts[0][1]));
    } else if (k === 'circle') {
      c.beginPath(); c.arc(pts[0][0], pts[0][1], Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]), 0, 2 * Math.PI); c.stroke();
    } else if (k === 'ellipse') {
      c.beginPath(); c.ellipse(pts[0][0], pts[0][1], Math.abs(pts[1][0] - pts[0][0]), Math.abs(pts[1][1] - pts[0][1]), 0, 0, 2 * Math.PI); c.stroke();
    } else if (k === 'angle' && pts.length >= 2) {
      line(pts[1], pts[0]); if (pts[2]) { line(pts[1], pts[2]); const a1 = Math.atan2(pts[0][1] - pts[1][1], pts[0][0] - pts[1][0]), a2 = Math.atan2(pts[2][1] - pts[1][1], pts[2][0] - pts[1][0]); c.beginPath(); c.arc(pts[1][0], pts[1][1], 22 * dpr, a1, a2, ((a2 - a1 + 2 * Math.PI) % (2 * Math.PI)) > Math.PI); c.stroke(); }
    } else if (k === 'path' || k === 'polygon') {
      c.beginPath(); pts.forEach((p, j) => (j ? c.lineTo(p[0], p[1]) : c.moveTo(p[0], p[1]))); if (k === 'polygon' || o.closed) c.closePath(); c.stroke();
    } else if (k === 'pin') {
      const p = pts[0]; const R = 11 * dpr * (opts.scale || 1);
      if (o.blink && !opts.static) { c.globalAlpha = 0.5; c.beginPath(); c.arc(p[0], p[1], R * (1.4 + 0.6 * Math.sin(performance.now() / 160)), 0, 2 * Math.PI); c.stroke(); c.globalAlpha = 1; }
      c.beginPath(); c.arc(p[0], p[1], R, 0, 2 * Math.PI); c.fill();
      c.shadowBlur = 0; c.fillStyle = '#0b0d10'; c.font = `700 ${12 * dpr * (opts.scale || 1)}px Geist Mono, monospace`; c.textAlign = 'center'; c.textBaseline = 'middle'; c.fillText(String(o.number ?? '•'), p[0], p[1] + 0.5);
    } else if (k === 'crosshair') {
      const p = pts[0]; const L = 16 * dpr * (opts.scale || 1); line([p[0] - L, p[1]], [p[0] + L, p[1]]); line([p[0], p[1] - L], [p[0], p[1] + L]);
    } else if (k === 'text') {
      const p = pts[0]; c.beginPath(); c.arc(p[0], p[1], 3 * dpr, 0, 2 * Math.PI); c.fill();
    }
    // label: measurement (+ label/text) near the end point
    const mt = measureText(o, opts.live, opts.w, opts.h);
    const txt = (o.locked ? '🔒 ' : '') + [o.text, o.label, mt].filter(Boolean).join('  ');
    if (txt) {
      const anchor = k === 'circle' || k === 'ellipse' || k === 'pin' || k === 'crosshair' || k === 'text' ? pts[0] : k === 'angle' ? pts[1] : pts[pts.length - 1];
      const fs = 12 * dpr * (opts.scale || 1);
      c.shadowBlur = 0; c.font = `600 ${fs}px Geist, sans-serif`; c.textAlign = 'left'; c.textBaseline = 'alphabetic';
      const tw = c.measureText(txt).width; const x = anchor[0] + 10 * dpr * (opts.scale || 1), y = anchor[1] - 8 * dpr * (opts.scale || 1);
      c.globalAlpha = Math.min(1, alpha + 0.2); c.fillStyle = 'rgba(11,13,16,0.82)'; c.fillRect(x - 4 * dpr, y - fs, tw + 8 * dpr, fs * 1.35);
      c.fillStyle = col; c.fillText(txt, x, y);
    }
    if (opts.selected) { c.globalAlpha = 1; c.shadowBlur = 0; c.fillStyle = '#fff'; for (const p of pts) c.fillRect(p[0] - 3.5 * dpr, p[1] - 3.5 * dpr, 7 * dpr, 7 * dpr); }
    c.restore();
  }
  function scaleBar(c, pxPerMmScreen, dpr, x, y, s = 1) {
    if (!pxPerMmScreen) return;
    const target = 120 * dpr * s; const steps = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100];
    const L = steps.reduce((best, v) => (Math.abs(v * pxPerMmScreen - target) < Math.abs(best * pxPerMmScreen - target) ? v : best), steps[0]);
    const w = L * pxPerMmScreen; const txt = L < 1 ? `${Math.round(L * 1000)} µm` : `${L} mm`;
    c.save(); c.fillStyle = 'rgba(11,13,16,0.78)'; c.fillRect(x - 8 * dpr * s, y - 24 * dpr * s, w + 16 * dpr * s, 32 * dpr * s);
    c.fillStyle = '#f4f6f8'; c.fillRect(x, y, w, 4 * dpr * s); c.fillRect(x, y - 5 * dpr * s, 1.5 * dpr * s, 14 * dpr * s); c.fillRect(x + w - 1.5 * dpr * s, y - 5 * dpr * s, 1.5 * dpr * s, 14 * dpr * s);
    c.font = `600 ${11 * dpr * s}px Geist Mono, monospace`; c.fillText(txt, x, y - 9 * dpr * s); c.restore();
  }
  const eraseHidden = (id) => !!(erasing && erasing.has(id));
  function drawOverlays() {
    const dpr = devicePixelRatio || 1;
    octx.setTransform(1, 0, 0, 1, 0, 0); octx.clearRect(0, 0, ov.width, ov.height);
    const w = imgW(), h = imgH(); if (!w || !h) return;
    if (guide !== 'none') {
      octx.save(); octx.strokeStyle = 'rgba(244,246,248,0.45)'; octx.lineWidth = dpr;
      if (guide === 'cross') { octx.beginPath(); octx.moveTo(ov.width / 2, 0); octx.lineTo(ov.width / 2, ov.height); octx.moveTo(0, ov.height / 2); octx.lineTo(ov.width, ov.height / 2); octx.stroke(); }
      else { for (let k = 1; k < 10; k++) { octx.beginPath(); octx.moveTo((ov.width * k) / 10, 0); octx.lineTo((ov.width * k) / 10, ov.height); octx.moveTo(0, (ov.height * k) / 10); octx.lineTo(ov.width, (ov.height * k) / 10); octx.stroke(); } }
      octx.restore();
    }
    if (showOv) for (const o of BJ.ov.items) {
      if (o.visible === false) continue;
      const shown = drag && drag.id === o.id ? { ...o, points: drag.points } : o;
      if (eraseHidden(o.id)) continue;
      drawShape(octx, shown, toScreen, dpr, { selected: selSet.has(o.id), live: shown !== o });
    }
    drawCalLayer(octx, toScreen, dpr);
    if (drawing) drawShape(octx, drawing, toScreen, dpr, { static: true, live: true });
    if (box) { octx.save(); octx.strokeStyle = '#e3a03a'; octx.setLineDash([4 * dpr, 3 * dpr]); octx.lineWidth = dpr; octx.fillStyle = 'rgba(227,160,58,0.08)'; const [a, b] = [box.start, box.end]; octx.fillRect(a[0], a[1], b[0] - a[0], b[1] - a[1]); octx.strokeRect(a[0], a[1], b[0] - a[0], b[1] - a[1]); octx.restore(); }
    const pxmm = BJ.camMath.barPxMm(calCur(), T.rot); if (pxmm) scaleBar(octx, pxmm * sc, dpr, 18 * dpr, ov.height - 18 * dpr);
    drawLoupe(dpr);
    $('camView2').textContent = `${w}×${h} · zoom ${T.zoom.toFixed(1)}×${T.rot ? ' · ' + T.rot + '°' : ''}${T.flipH ? ' · ↔' : ''}${T.flipV ? ' · ↕' : ''}${frozen ? ' · FROZEN' : ''}`;
  }

  // ------------------------------------------------------------------ overlays from the server
  BJ.on('overlays', (d) => {
    const prev = BJ.ov.frame || {}, next = d.frame || {};
    if (prev.w && (prev.w !== next.w || prev.h !== next.h || prev.camera !== next.camera)) {
      cancelGesture(); clearPicks();
    } else if (BJ.ov.active_calibration !== d.active_calibration) invalidateCheck();
    BJ.ov = d; if (sel && !d.items.find((o) => o.id === sel)) sel = null;
    for (const id of selSet) if (!d.items.some((o) => o.id === id)) selSet.delete(id);
    renderCal(); renderList();
    if (panelOpen()) renderPanel();
    const authors = [...new Set(d.items.map((o) => o.author))];
    $('ovLegend').innerHTML = authors.length > 1 || authors.some((a) => a !== BJ.S.userName) ? authors.map((a) => `<span><i style="background:${authorColor(a)}"></i>${BJ.esc(a)}</span>`).join('') : '';
  });
  // ------------------------------------------------------------------ calibration: chip, profiles, prompts
  const scaleText = (c) => { const v = c && c.mm_per_px; if (!v) return '—'; const t = v < 0.1 ? `${(v * 1000).toPrecision(4)} µm/px` : `${v.toPrecision(4)} mm/px`; return (c.model && c.model.kind === 'plane' ? '≈' : '') + t; };
  const ageText = (c) => { const d = (Date.now() / 1000 - (c.created_ts || Date.now() / 1000)) / 86400; return d < 1 / 24 ? 'new' : d < 1 ? `${Math.round(d * 24)} h` : `${Math.round(d)} d`; };
  const FLAG_TXT = { rough: 'rough', rms_high: 'poor fit', old: 'old', incompatible: 'other camera/res' };
  function renderCal() {
    const other = imgW() && BJ.ov.frame?.w && !localFrame(BJ.ov.frame);
    const c = other ? null : BJ.ov.calibration;
    const w = other ? 'Another camera or resolution is active. Sizes are in px.' : BJ.ov.calibration_warning;
    const chip = $('calChip');
    if (c) {
      const fl = c.flags || [];
      chip.textContent = `CAL ${c.name || c.optics} · ${scaleText(c)} · ±${(c.rel_err_pct || 0).toFixed(2)} % · ${ageText(c)}` + (fl.length ? ` · ⚠ ${fl.map((f) => FLAG_TXT[f] || f).join(', ')}` : '');
      chip.className = 'calchip' + (fl.length ? ' warn' : '');
      chip.title = `${c.method}${c.distortion ? ' + lens distortion' : ''}, ${c.model.kind} model, ${c.w}×${c.h} on ${c.camera || '?'}`
        + (c.rms_um != null ? `, rms ${c.rms_um.toFixed(2)} µm` : '') + ` (by ${c.author || '?'}, ${c.created || ''})`
        + (c.last_check ? `\nlast check: ${c.last_check.pass ? 'PASS' : 'FAIL'} ${c.last_check.error_pct.toFixed(2)} %` : '\nnot checked yet') + '\nclick to calibrate / check';
    } else { chip.textContent = w ? `⚠ ${w.split(':')[0].slice(0, 70)}` : 'not calibrated'; chip.className = 'calchip warn'; chip.title = (w || '') + '\nclick to calibrate'; }
    $('calBox').innerHTML = c ? `Active: <b>${BJ.esc(c.name || c.optics)}</b> · ${BJ.esc(c.method)}${c.model.kind === 'plane' ? ' · plane' : ''}${c.distortion ? ' · lens' : ''} · ${c.w}×${c.h}<br><b>${scaleText(c)}</b> ± ${(c.rel_err_pct || 0).toFixed(2)} %`
        + (c.rms_um != null ? ` · rms ${c.rms_um.toFixed(2)} µm` : '') + ` · ${ageText(c)}`
        + (c.last_check ? `<br>last check <b class="${c.last_check.pass ? 'pass' : 'fail'}">${c.last_check.pass ? 'PASS' : 'FAIL'}</b> ${c.last_check.error_pct >= 0 ? '+' : ''}${c.last_check.error_pct.toFixed(2)} %` : '<br><span class="warn">not checked yet</span>')
      : `<span class="warn">${BJ.esc(w || 'No calibration: sizes are shown in pixels.')}</span>`;
    const keep = $('calSel').value;
    $('calSel').innerHTML = '<option value="">— none —</option>' + (BJ.ov.calibrations || []).map((x) => {
      const match = !(x.flags || []).includes('incompatible');
      const fl = (x.flags || []).filter((f) => f !== 'incompatible');
      return `<option value="${x.id}" ${x.id === BJ.ov.active_calibration ? 'selected' : ''}>${match ? '● ' : '○ '}${BJ.esc(x.name || x.optics)} · ${BJ.esc(x.method)} · ${x.w}×${x.h} · ${scaleText(x)} ±${(x.rel_err_pct || 0).toFixed(2)} % · ${ageText(x)}${fl.length ? ' · ' + fl.map((f) => FLAG_TXT[f] || f).join(', ') : ''}</option>`;
    }).join('');
    if (document.activeElement === $('calSel') && keep) $('calSel').value = keep;
    calPromptCheck();
  }
  // non-blocking re-check prompt: at session start when the active calibration is > 7 days old, and when the
  // camera resolution changes
  let lastRes = null, lastSess = undefined, promptKey = null;
  function showPrompt(key, html, actions) {
    if (promptKey === key && !$('calPrompt').hidden) return;
    if (sessionStorage.getItem('bj.calPromptDismissed') === key) return;
    promptKey = key;
    $('calPrompt').innerHTML = `<span>${html}</span>` + actions.map(([id, t]) => `<button class="btn sm" data-cpa="${id}">${t}</button>`).join('') + '<button class="btn sm ghost" data-cpa="later">Later</button>';
    $('calPrompt').hidden = false;
  }
  $('calPrompt').addEventListener('click', (e) => {
    const b = e.target.closest('[data-cpa]'); if (!b) return;
    $('calPrompt').hidden = true;
    if (b.dataset.cpa === 'later') sessionStorage.setItem('bj.calPromptDismissed', promptKey);
    else if (b.dataset.cpa === 'check') openCal('check');
    else if (b.dataset.cpa === 'cal') openCal();
    else if (b.dataset.cpa === 'pick') { $('calSel').focus(); }
  });
  function calPromptCheck() {
    const fr = BJ.ov.frame || {}; const c = BJ.ov.calibration;
    const res = fr.w ? `${fr.w}×${fr.h}` : null;
    if (res && lastRes && res !== lastRes) {
      if (c) showPrompt('res:' + res, `Camera resolution changed to ${res}: re-check calibration “${BJ.esc(c.name)}”.`, [['check', 'Check']]);
      else showPrompt('res:' + res, `Camera resolution changed to ${res}: sizes are in px until a calibration for ${res} is picked or made.`, [['cal', 'Calibrate'], ['pick', 'Profiles']]);
    }
    if (res) lastRes = res;
  }
  BJ.on('state', () => {
    const sid = BJ.S.session ? BJ.S.session.id : null;
    if (lastSess !== undefined && sid && sid !== lastSess) {
      const c = BJ.ov.calibration;
      if (c && (c.flags || []).includes('old')) showPrompt('old:' + sid, `Calibration “${BJ.esc(c.name)}” is ${ageText(c)} old: measure a known length to re-check it.`, [['check', 'Check']]);
    }
    lastSess = sid;
  });
  $('calChip').onclick = () => openCal(BJ.ov.calibration ? 'check' : null);
  function renderList() {
    const items = BJ.ov.items;
    $('ovCount').textContent = items.length ? `${items.length}` : '';
    $('ovList').innerHTML = items.slice().reverse().map((o) => {
      const m = measureText(o, false, 0, 0, true);
      return `<li data-ov="${o.id}" class="${selSet.has(o.id) ? 'sel' : ''}" title="by ${BJ.esc(o.author)}${o.expires ? ' · expires' : ''}"><i style="background:${colorOf(o)}"></i>
        <span>${BJ.esc(o.kind)} ${BJ.esc(o.text || o.label || '')} <span class="m"${o.measure_warning ? ` title="${BJ.esc(o.measure_warning)}"` : ''}>${o.measure_warning ? '⚠ ' : ''}${BJ.esc(m)}</span> <span class="a">${BJ.esc(o.author)}</span></span>
        <span class="actions">
          <button data-lock="${o.id}" title="${o.locked ? 'Unlock' : 'Lock'} overlay"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><rect x="4" y="10" width="16" height="12" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0${o.locked ? 'v3' : ''}M12 15v2"/></svg></button>
          <button data-vis="${o.id}" title="${o.visible === false ? 'Show' : 'Hide'} overlay"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path d="M1 12Q12-5 23 12Q12 29 1 12Z${o.visible === false ? 'M3 3l18 18' : ''}"/><circle cx="12" cy="12" r="3.5"/></svg></button>
          <button data-del="${o.id}" title="Delete overlay"><svg class="glyph" aria-hidden="true" viewBox="0 0 24 24"><path d="M2 5h20M9 5V2h6v3M5 5l1 17h12l1-17M10 10v7m4-7v7"/></svg></button>
        </span></li>`;
    }).join('');
  }
  $('ovList').addEventListener('click', async (e) => {
    const del = e.target.closest('[data-del]'), vis = e.target.closest('[data-vis]'), lk = e.target.closest('[data-lock]'), li = e.target.closest('[data-ov]');
    const o = li && BJ.ov.items.find((x) => x.id === li.dataset.ov);
    if (!o) return;
    if (del) return removeOverlays([o]);
    if (vis) return patchOverlay(o, { visible: o.visible === false });
    if (lk) return patchOverlay(o, { locked: !o.locked });
    if (e.shiftKey) selSet.has(o.id) ? selSet.delete(o.id) : selSet.add(o.id); else { selSet.clear(); selSet.add(o.id); }
    sel = o.id; renderList();
  });
  $('ovShow').onchange = () => (showOv = $('ovShow').checked);
  $('ovClearMine').onclick = () => removeOverlays(BJ.ov.items.filter((o) => o.author === userName()), 'cleared mine');
  $('ovClearAgents').onclick = () => removeOverlays(BJ.ov.items.filter((o) => o.author !== userName()), "cleared agents' marks");
  $('followAgent').onchange = () => BJ.api('/api/ui', { follow_agent: $('followAgent').checked });
  BJ.on('state', () => { $('followAgent').checked = !!BJ.S.followAgent; });
  $('calUse').onclick = async () => { const r = await BJ.api('/api/scope/calibration/use', { id: $('calSel').value || null }); if (r.warning) BJ.toast(r.warning, true); };
  $('calDel').onclick = async () => { const id = $('calSel').value; if (id && confirm('Delete this calibration?')) await fetch(`/api/scope/calibrations/${id}`, { method: 'DELETE', headers: { 'X-Bench-UI': '1' } }); };

  // ------------------------------------------------------------------ operations with undo/redo (add / delete / patch)
  const userName = () => BJ.S.userName || 'user';
  const undoStack = [], redoStack = [], MAX_UNDO = 100;
  const restoreBody = (o) => ({ id: o.id, kind: o.kind, points: o.points, units: 'norm', color: o.color, stroke: o.stroke, label: o.label, text: o.text,
    number: o.number, closed: o.closed, locked: !!o.locked, visible: o.visible !== false, blink: !!o.blink,
    ttl: o.expires ? o.expires - Date.now() / 1000 : undefined, restore_frame: o.frame, restore_author: o.author, log: false });
  const del = (id, force) => fetch(`/api/scope/overlays/${id}${force ? '?force=1' : ''}`, { method: 'DELETE', headers: { 'X-Bench-UI': '1' } }).then((r) => r.json());
  async function run(op, dir) {   // dir: 'do' | 'undo'
    const t = dir === 'undo' ? { add: 'del', del: 'add', patch: 'patch' }[op.type] : op.type;
    if (t === 'add') for (const o of op.ovs) { const body = restoreBody(o); if (body.ttl <= 0) continue; const r = await BJ.api('/api/scope/overlays', body); if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); }
    if (t === 'del') for (const o of op.ovs) await del(o.id);
    if (t === 'patch') await BJ.api(`/api/scope/overlays/${op.id}`, { ...(dir === 'undo' ? op.before : op.after), units: 'norm', log: true }, 'PATCH');
  }
  function record(op) { undoStack.push(op); if (undoStack.length > MAX_UNDO) undoStack.shift(); redoStack.length = 0; }
  async function undo() { const op = undoStack.pop(); if (!op) return BJ.toast('Nothing to undo'); await run(op, 'undo'); redoStack.push(op); BJ.toast(`Undo: ${op.label}`); }
  async function redo() { const op = redoStack.pop(); if (!op) return BJ.toast('Nothing to redo'); await run(op, 'do'); undoStack.push(op); BJ.toast(`Redo: ${op.label}`); }
  async function removeOverlays(list, label) {
    const ovs = list.filter((o) => !o.locked); const locked = list.length - ovs.length;
    if (!ovs.length) { if (locked) BJ.toast(`${locked} locked overlay(s) kept: unlock to remove`, true); return; }
    for (const o of ovs) await del(o.id);
    record({ type: 'del', ovs: ovs.map((o) => ({ ...o })), label: label || `removed ${ovs.length === 1 ? ovs[0].kind : ovs.length + ' overlays'}` });
    ovs.forEach((o) => selSet.delete(o.id));
    if (locked) BJ.toast(`${locked} locked overlay(s) kept`, true);
  }
  async function patchOverlay(o, after) {
    const before = {}; for (const k of Object.keys(after)) before[k] = k === 'points' ? o.points.map((p) => p.slice()) : o[k] ?? (k === 'visible' ? true : k === 'locked' ? false : null);
    const r = await BJ.api(`/api/scope/overlays/${o.id}`, { ...after, units: 'norm', log: true }, 'PATCH');
    if (!r.ok) return BJ.toast(`${r.error}: ${r.message}`, true);
    record({ type: 'patch', id: o.id, before, after, label: `edited ${o.kind}` });
  }
  BJ.camOps = { undo, redo, removeOverlays, patchOverlay, undoDepth: () => undoStack.length, redoDepth: () => redoStack.length };

  // ------------------------------------------------------------------ hit testing (≥ 8 px on thin lines; topmost first)
  function hits(x, y, toS = toScreen, tol = 9) {
    if (!showOv) return [];
    const dpr = devicePixelRatio || 1; const lim = Math.max(8, tol) * dpr; const out = [];
    BJ.ov.items.forEach((o, idx) => {
      if (o.visible === false) return;
      const pts = o.points.map(toS); let best = Infinity, handle = null;
      pts.forEach((p, j) => { const d = Math.hypot(p[0] - x, p[1] - y); if (d < best) { best = d; handle = j; } });
      const segs = [];
      if (!['rect', 'circle', 'ellipse'].includes(o.kind)) for (let j = 0; j < pts.length - 1; j++) segs.push([pts[j], pts[j + 1]]);
      if (o.kind === 'polygon' || o.closed) segs.push([pts[pts.length - 1], pts[0]]);
      if (o.kind === 'rect') { const [a, b] = pts; const c = [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]]; for (let j = 0; j < 4; j++) segs.push([c[j], c[(j + 1) % 4]]); }
      let segBest = Infinity;
      for (const [a, b] of segs) { const L2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 || 1; const t = Math.max(0, Math.min(1, ((x - a[0]) * (b[0] - a[0]) + (y - a[1]) * (b[1] - a[1])) / L2)); segBest = Math.min(segBest, Math.hypot(a[0] + t * (b[0] - a[0]) - x, a[1] + t * (b[1] - a[1]) - y)); }
      if (o.kind === 'circle') { const r = Math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]); segBest = Math.min(segBest, Math.abs(Math.hypot(x - pts[0][0], y - pts[0][1]) - r)); }
      if (o.kind === 'ellipse') { const rx = Math.abs(pts[1][0] - pts[0][0]) || 1, ry = Math.abs(pts[1][1] - pts[0][1]) || 1; const k = Math.hypot((x - pts[0][0]) / rx, (y - pts[0][1]) / ry); segBest = Math.min(segBest, Math.abs(k - 1) * Math.min(rx, ry)); }
      if (['pin', 'text', 'crosshair'].includes(o.kind)) segBest = Math.min(segBest, Math.max(0, best - 10 * dpr));
      const d = Math.min(best, segBest);
      if (d <= lim) out.push({ id: o.id, o, d, idx, handle: best <= lim * 0.8 ? handle : null });
    });
    return out.sort((a, b) => b.idx - a.idx || a.d - b.d);   // topmost (drawn last) first
  }
  const hit = (x, y) => hits(x, y)[0] || null;

  // ------------------------------------------------------------------ context menu (right-click / ctrl-click / two-finger tap)
  const menu = document.createElement('div'); menu.className = 'ctxmenu'; menu.hidden = true; document.body.appendChild(menu);
  const closeMenu = () => (menu.hidden = true);
  document.addEventListener('pointerdown', (e) => { if (!menu.hidden && !menu.contains(e.target)) closeMenu(); }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !menu.hidden) { closeMenu(); e.stopPropagation(); } }, true);
  function openMenu(cx, cy, cands) {
    const o = cands[0] && cands[0].o;
    let html;
    if (o) {
      const m = measureText(o, false, 0, 0, true);
      html = `<header>${BJ.esc(o.kind)}${o.label ? ' “' + BJ.esc(o.label) + '”' : ''} <small>by ${BJ.esc(o.author)}${m ? ' · ' + BJ.esc(m) : ''}</small></header>
        <button data-m="delete" ${o.locked ? 'disabled title="locked"' : ''}>Delete <kbd>⌫</kbd></button>
        <button data-m="label">Edit label…</button>
        <div class="row colors">${Object.entries(COLORS).map(([k, c]) => `<button data-m="color" data-c="${k}" style="background:${c}" title="${k}"></button>`).join('')}</div>
        <button data-m="lock">${o.locked ? 'Unlock' : 'Lock'}</button>
        <button data-m="hide">Hide</button>
        <button data-m="copy" ${m || o.label || o.text ? '' : 'disabled'}>Copy value</button>
        <button data-m="journal">Add to journal</button>`
        + (cands.length > 1 ? `<header>Also here</header>${cands.slice(1, 6).map((c) => `<button data-m="pick" data-id="${c.id}">${BJ.esc(c.o.kind)} ${BJ.esc(c.o.label || '')} <small>${BJ.esc(c.o.author)}</small></button>`).join('')}` : '');
    } else {
      html = `<header>Overlays</header><button data-m="clearall">Clear all</button><button data-m="clearagents">Clear agent marks</button>
        <button data-m="toggle">${showOv ? 'Hide overlays' : 'Show overlays'}</button>`;
    }
    menu.innerHTML = html; menu.hidden = false;
    const r = menu.getBoundingClientRect();
    menu.style.left = Math.min(cx, innerWidth - r.width - 8) + 'px'; menu.style.top = Math.min(cy, innerHeight - r.height - 8) + 'px';
    menu.dataset.id = o ? o.id : '';
    menu._cands = cands;
  }
  menu.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-m]'); if (!b || b.disabled) return;
    const o = BJ.ov.items.find((x) => x.id === menu.dataset.id);
    const a = b.dataset.m;
    if (a === 'pick') { const c = menu._cands.find((x) => x.id === b.dataset.id); return openMenu(parseFloat(menu.style.left), parseFloat(menu.style.top), [c, ...menu._cands.filter((x) => x !== c)]); }
    closeMenu();
    if (a === 'delete' && o) return removeOverlays([o]);
    if (a === 'label' && o) { const t = await BJ.ask('Label', o.label || ''); if (t !== null) patchOverlay(o, { label: t }); return; }
    if (a === 'color' && o) return patchOverlay(o, { color: b.dataset.c });
    if (a === 'lock' && o) return patchOverlay(o, { locked: !o.locked });
    if (a === 'hide' && o) return patchOverlay(o, { visible: false });
    if (a === 'copy' && o) { const m = measureText(o, false, 0, 0, true); await BJ.copy([o.label || o.text, m].filter(Boolean).join(' ')); return BJ.toast('Copied'); }
    if (a === 'journal' && o) { const m = measureText(o, false, 0, 0, true); const r = await BJ.api('/api/note', { text: `Microscope ${o.kind}${o.label ? ' “' + o.label + '”' : ''}${o.text ? ' “' + o.text + '”' : ''}${m ? ' = ' + m : ''} (by ${o.author})` }); return BJ.toast(r.ok ? 'Added to the journal' : r.message, !r.ok); }
    if (a === 'clearall') return removeOverlays(BJ.ov.items.slice(), 'cleared all');
    if (a === 'clearagents') return removeOverlays(BJ.ov.items.filter((x) => x.author !== userName()), "cleared agents' marks");
    if (a === 'toggle') { showOv = !showOv; $('ovShow').checked = showOv; }
  });
  ov.addEventListener('contextmenu', (e) => { e.preventDefault(); if (!imgW()) return; const [x, y] = evPt(e); openMenu(e.clientX, e.clientY, hits(x, y)); });
  view.addEventListener('contextmenu', (e) => e.preventDefault());   // no webview context menu over the image
  BJ.camMenu = { open: openMenu, hits };

  // ------------------------------------------------------------------ tools + pointer
  function setTool(t) { if (t === 'calibrate' && $('calPanel').hidden) { tool = t; openCal(); } tool = t; document.querySelectorAll('#drawTools [data-tool]').forEach((b) => b.classList.toggle('on', b.dataset.tool === t)); ov.classList.toggle('select', t === 'select'); ov.classList.toggle('erase', t === 'erase'); drawing = null; }
  document.querySelectorAll('#drawTools [data-tool]').forEach((b) => (b.onclick = () => setTool(b.dataset.tool)));
  let box = null, erasing = null;
  function cancelGesture() {
    box = erasing = drag = drawing = hover = null;
    ov.classList.remove('drag'); syncPick();
  }
  ov.addEventListener('pointercancel', cancelGesture);
  ov.addEventListener('pointermove', (e) => {
    const [x, y] = evPt(e); hover = [x, y];
    if (drawing) { const p = toNorm(x, y); if (drawing.kind === 'angle') drawing.points[drawing.points.length - 1] = p; else drawing.points[1] = p; return; }
    if (erasing) { for (const h of hits(x, y)) if (!h.o.locked) erasing.set(h.id, h.o); return; }
    if (box) { box.end = [x, y]; return; }
    if (drag) {
      const p = toNorm(x, y);
      if (drag.mode === 'pan') { const s0 = drag.start; const q0 = Minv.transformPoint(new DOMPoint(s0[0], s0[1])), q1 = Minv.transformPoint(new DOMPoint(x, y)); T.panX = drag.pan0[0] - (q1.x - q0.x); T.panY = drag.pan0[1] - (q1.y - q0.y); drag.start = [x, y]; drag.pan0 = [T.panX, T.panY]; return; }
      if (drag.handle != null) drag.points = drag.orig.map((q, j) => (j === drag.handle ? p : q));
      else { const du = p[0] - drag.p0[0], dv = p[1] - drag.p0[1]; drag.points = drag.orig.map((q) => [q[0] + du, q[1] + dv]); }
      return;
    }
    const h = hit(x, y);
    ov.title = h ? `${h.o.kind} by ${h.o.author}${h.o.label ? ' — ' + h.o.label : ''}${h.o.locked ? ' (locked)' : ''} · right-click for options` : '';
  });
  ov.addEventListener('pointerdown', async (e) => {
    if (!imgW() || e.button === 2 || (e.button === 0 && e.ctrlKey)) return;   // right / ctrl-click → context menu
    const [x, y] = evPt(e); const p = toNorm(x, y);
    ov.setPointerCapture(e.pointerId);
    if (e.button === 1 || e.altKey || (tool === 'select' && e.code === 'Space')) { drag = { mode: 'pan', start: [x, y], pan0: [T.panX, T.panY] }; return; }
    if (tool === 'erase') { erasing = new Map(); for (const h of hits(x, y)) if (!h.o.locked) erasing.set(h.id, h.o); return; }
    if (tool === 'select') {
      const h = hit(x, y);
      if (h) {
        if (e.shiftKey) { selSet.has(h.id) ? selSet.delete(h.id) : selSet.add(h.id); sel = h.id; renderList(); return; }
        if (!selSet.has(h.id)) { selSet.clear(); selSet.add(h.id); }
        sel = h.id; renderList();
        if (!h.o.locked) { drag = { id: h.id, handle: h.handle, orig: h.o.points.map((q) => q.slice()), points: h.o.points, p0: p }; ov.classList.add('drag'); }
      } else { if (!e.shiftKey) selSet.clear(); sel = null; renderList(); box = { start: [x, y], end: [x, y], add: e.shiftKey }; }
      return;
    }
    if (tool === 'text') { const t = await BJ.ask('Text label'); if (t) post({ kind: 'text', points: [p], text: t }); return; }
    if (tool === 'angle') {
      if (drawing && drawing.kind === 'angle' && drawing.stage === 2) { drawing.points[2] = p; const d = drawing; drawing = null; post({ kind: 'angle', points: d.points }); return; }
      drawing = { kind: 'angle', points: [p, p], stage: 1, color: 'amber', author: userName() }; return;
    }
    const kind = tool === 'calibrate' ? 'line' : tool;
    drawing = { kind, points: [p, p], color: tool === 'calibrate' ? 'green' : 'amber', author: userName(), calibrate: tool === 'calibrate' };
    syncPick();
  });
  ov.addEventListener('pointerup', async () => {
    ov.classList.remove('drag');
    if (erasing) { const list = [...erasing.values()]; erasing = null; if (list.length) removeOverlays(list, `erased ${list.length}`); return; }
    if (box) {
      const [a, b] = [box.start, box.end]; const x0 = Math.min(a[0], b[0]), x1 = Math.max(a[0], b[0]), y0 = Math.min(a[1], b[1]), y1 = Math.max(a[1], b[1]);
      if (showOv && (x1 - x0 > 4 || y1 - y0 > 4)) for (const o of BJ.ov.items) if (o.visible !== false && o.points.map(toScreen).some(([x, y]) => x >= x0 && x <= x1 && y >= y0 && y <= y1)) selSet.add(o.id);
      box = null; renderList(); return;
    }
    if (drag) {
      const d = drag; drag = null;
      if (d.mode === 'pan' || !d.orig) return;
      const moved = d.points.some((q, j) => Math.abs(q[0] - d.orig[j][0]) + Math.abs(q[1] - d.orig[j][1]) > 1e-4);
      if (moved) { const o = BJ.ov.items.find((x) => x.id === d.id); if (o) await patchOverlay({ ...o, points: d.orig }, { points: d.points }); }
      return;
    }
    if (!drawing) return;
    if (drawing.kind === 'angle') { if (drawing.stage === 1) { const [v, a] = drawing.points; drawing.points = [a, v, v]; drawing.stage = 2; } return; }
    const d = drawing; drawing = null; syncPick();
    const [a, b] = d.points;
    if (Math.hypot((b[0] - a[0]) * imgW(), (b[1] - a[1]) * imgH()) < 3) return;  // a click, not a drag
    if (d.calibrate) return calibrate(d.points);
    post({ kind: d.kind, points: d.points });
  });
  ov.addEventListener('dblclick', async (e) => {
    const [x, y] = evPt(e); const h = hit(x, y); if (!h) return;
    const t = await BJ.ask('Label', h.o.label || ''); if (t !== null) patchOverlay(h.o, { label: t });
  });
  ov.addEventListener('wheel', (e) => {
    if (!imgW()) return; e.preventDefault();
    const [x, y] = evPt(e); const before = Minv.transformPoint(new DOMPoint(x, y));
    T.zoom = Math.min(8, Math.max(1, T.zoom * (e.deltaY > 0 ? 0.88 : 1.14)));
    const r = BJ.camMath.matrix(imgW(), imgH(), cv.width, cv.height, T); const after = r.m.inverse().transformPoint(new DOMPoint(x, y));
    T.panX += before.x - after.x; T.panY += before.y - after.y; clampPan(); syncView();
  }, { passive: false });
  function clampPan() { if (T.zoom <= 1) { T.panX = 0; T.panY = 0; } }
  function syncView() { $('zoom').value = T.zoom; $('zoomV').textContent = `${T.zoom.toFixed(1)}×`; }
  async function post(body) {
    const r = await BJ.api('/api/scope/overlays', { ...body, units: 'norm' });
    if (!r.ok) BJ.toast(`${r.error}: ${r.message}`, true); else { sel = r.overlay.id; selSet.clear(); selSet.add(sel); record({ type: 'add', ovs: [r.overlay], label: `drew ${r.overlay.kind}` }); }
  }
  // ------------------------------------------------------------------ calibration panel (tool K): grid / ruler / two-point / preset / check
  const cp = { tab: localStorage.getItem('bj.calTab') || 'two', pairs: [], armed: false, ruler: [null, null], run: 0, check: null, last: null, presets: null };
  let calViz = null, hover = null;
  BJ.on('cal_viz', (d) => { calViz = { ...d, until: performance.now() + (d.ttl || 30) * 1000 }; });
  const pxLen = (pts) => Math.hypot((pts[1][0] - pts[0][0]) * imgW(), (pts[1][1] - pts[0][1]) * imgH());
  const panelOpen = () => !$('calPanel').hidden;
  function openCal(tab) {
    if (tab) cp.tab = tab;
    $('calPanel').hidden = false; calPos.restore(); if (tool !== 'calibrate') setTool('calibrate');
    if (!$('cpName').value) $('cpName').value = (BJ.ov.calibration && BJ.ov.calibration.name) || localStorage.getItem('bj.optics') || '';
    loadPresets(); renderPanel();
  }
  function closeCal() { $('calPanel').hidden = true; if (tool === 'calibrate') setTool('select'); }
  async function loadPresets() {
    if (cp.presets) return;
    const r = await BJ.api('/api/scope/calibration/presets', undefined, 'GET'); if (!r.ok) return;
    cp.presets = r.items;
    $('cpPreset').innerHTML = r.items.map((p) => `<option value="${p.name}">${BJ.esc(p.label)} — rough</option>`).join('');
    renderPanel();
  }
  function pairStats() {
    const L = cp.tab === 'preset' ? ((cp.presets || []).find((p) => p.name === $('cpPreset').value) || {}).mm : lenMm();
    const v = L > 0 ? cp.pairs.map((pp) => L / pxLen(pp)) : [];
    const mean = v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
    const sd = v.length > 1 ? Math.sqrt(v.reduce((a, b) => a + (b - mean) ** 2, 0) / (v.length - 1)) : 0;
    return { L, v, mean, sd, spread: mean ? (sd / mean) * 100 : 0 };
  }
  const lenMm = () => { const x = parseFloat($('cpLen').value); return x > 0 ? ($('cpUnit').value === 'um' ? x / 1000 : x) : null; };
  const umpp = (v) => (v < 1e-4 ? `${(v * 1e6).toPrecision(4)} nm/px` : v < 0.1 ? `${(v * 1000).toPrecision(4)} µm/px` : `${v.toPrecision(4)} mm/px`);
  function renderPanel() {
    document.querySelectorAll('#calTabs [data-ct]').forEach((b) => b.classList.toggle('on', b.dataset.ct === cp.tab));
    document.querySelectorAll('#calPanel [data-cp]').forEach((s) => (s.hidden = !s.dataset.cp.split(' ').includes(cp.tab)));
    localStorage.setItem('bj.calTab', cp.tab);
    if (cp.tab === 'two' || cp.tab === 'preset') {
      const st = pairStats();
      $('cpPairs').innerHTML = cp.pairs.length ? cp.pairs.map((pp, i) => `<li>${i + 1}. ${pxLen(pp).toFixed(1)} px${st.v[i] ? ' → ' + umpp(st.v[i]) : ''}</li>`).join('')
        : '<li class="dim">Drag across the known length on the image (edge to edge).</li>';
      $('cpSpread').textContent = cp.pairs.length > 1 && st.mean ? `${cp.pairs.length} picks · mean ${umpp(st.mean)} · spread ${st.spread.toFixed(2)} %` : cp.pairs.length === 1 && st.mean ? `1 pick · ${umpp(st.mean)} · press Repeat and pick again to see the spread` : '';
      $('cpRepeat').classList.toggle('on', cp.armed);
      $('cpSave').disabled = !cp.pairs.length || !(st.L > 0);
    }
    if (cp.tab === 'ruler') {
      $('cpRunInfo').textContent = [0, 1].map((k) => (cp.ruler[k] ? `run ${k + 1}: ${pxLen(cp.ruler[k]).toFixed(0)} px` : k === 0 ? 'run 1: drag a line along the ticks' : '')).filter(Boolean).join(' · ');
      $('cpRun2').classList.toggle('on', cp.run === 1);
      $('cpMeasure').disabled = !cp.ruler[0];
    }
    if (cp.tab === 'check') {
      const c = calCur();
      if (cp.check) { const m = BJ.camMath.measure('line', cp.check, imgW(), imgH(), c); const t = c && !m.pending ? `${BJ.camMath.fmt(m)} ${BJ.camMath.fmtU(m)}` : `${pxLen(cp.check).toFixed(1)} px${c ? ' (mm from the server on Check)' : ''}`; $('cpCheckLine').textContent = `drawn: ${t}`; }
      else $('cpCheckLine').textContent = c ? `checking “${c.name}”: drag across a known length` : 'no usable calibration to check';
      $('cpCheck').disabled = !cp.check || !c;
    }
  }
  document.querySelectorAll('#calTabs [data-ct]').forEach((b) => (b.onclick = () => { cp.tab = b.dataset.ct; if (cp.tab === 'two' || cp.tab === 'preset') cp.armed = false; renderPanel(); }));
  ['cpLen', 'cpUnit', 'cpPreset'].forEach((id) => $(id).addEventListener('input', renderPanel));
  $('calPanelClose').onclick = closeCal;
  // The panel floats over the image, so it must never be in the way of the target: drag it by its header
  // (kept as a fraction of the stage, so it survives a resize); double-click the header puts it back.
  const calPos = (() => {
    const p = $('calPanel'), head = p.querySelector('header'), free = (e) => !e.target.closest('button, input, label, select');
    let d = null;
    const place = (x, y) => {
      const s = view.getBoundingClientRect(), r = p.getBoundingClientRect();
      p.style.left = `${Math.max(0, Math.min(s.width - r.width, x))}px`; p.style.top = `${Math.max(0, Math.min(s.height - 36, y))}px`; p.style.right = 'auto';
    };
    const restore = () => {
      let f = null; try { f = JSON.parse(localStorage.getItem('bj.calPanelPos') || 'null'); } catch (e) { f = null; }
      if (!Array.isArray(f)) { p.style.left = p.style.top = p.style.right = ''; return; }
      const s = view.getBoundingClientRect(); place(f[0] * s.width, f[1] * s.height);
    };
    head.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || !free(e)) return;
      const r = p.getBoundingClientRect(), s = view.getBoundingClientRect();
      d = { dx: e.clientX - r.left + s.left, dy: e.clientY - r.top + s.top }; head.setPointerCapture(e.pointerId); p.classList.add('moving'); e.preventDefault();
    });
    head.addEventListener('pointermove', (e) => { if (d) place(e.clientX - d.dx, e.clientY - d.dy); });
    const end = () => {
      if (!d) return; d = null; p.classList.remove('moving');
      const r = p.getBoundingClientRect(), s = view.getBoundingClientRect();
      localStorage.setItem('bj.calPanelPos', JSON.stringify([(r.left - s.left) / s.width, (r.top - s.top) / s.height]));
    };
    head.addEventListener('pointerup', end); head.addEventListener('pointercancel', end);
    head.addEventListener('dblclick', (e) => { if (free(e)) { localStorage.removeItem('bj.calPanelPos'); restore(); } });
    window.addEventListener('resize', () => { if (!p.hidden) restore(); });
    return { restore };
  })();
  // while a calibration pick is being dragged the panel fades and lets the pointer through, so the target under it stays visible
  const syncPick = () => $('calPanel').classList.toggle('picking', !!(drawing && drawing.calibrate));
  $('cpRepeat').onclick = () => { cp.armed = true; renderPanel(); };
  function invalidateCheck() {
    if (cp.last) $('cpMsg').textContent = '';
    cp.last = null; $('cpFix').hidden = true;
  }
  function clearPicks() {
    invalidateCheck();
    cp.pairs = []; cp.armed = false; cp.ruler = [null, null]; cp.run = 0; cp.check = null; calViz = null;
    $('cpMsg').textContent = '';
    if (panelOpen()) renderPanel();
  }
  $('cpClear').onclick = clearPicks;
  for (const id of ['cpTrue', 'cpTrueUnit', 'cpTol']) $(id).addEventListener('input', invalidateCheck);
  $('cpRun2').onclick = () => { cp.run = cp.run ? 0 : 1; renderPanel(); };
  function calibrate(points) {   // a line drawn with the calibrate tool
    if (!panelOpen()) openCal();
    if (cp.tab === 'two' || cp.tab === 'preset') { if (cp.armed || !cp.pairs.length) cp.pairs.push(points); else cp.pairs[cp.pairs.length - 1] = points; cp.armed = false; }
    else if (cp.tab === 'ruler') cp.ruler[cp.run] = points;
    else if (cp.tab === 'check') { invalidateCheck(); cp.check = points; }
    else BJ.toast('Grid: nothing to draw — show the whole target and press Detect');
    renderPanel();
  }
  function say(r, okText) {
    const el = $('cpMsg');
    if (!r.ok) { el.className = 'msg bad'; el.textContent = `${r.error}: ${r.message}`; return false; }
    el.className = 'msg ok'; el.innerHTML = okText + ((r.warnings || []).length ? `<br><span class="warn">${r.warnings.map(BJ.esc).join('<br>')}</span>` : '');
    return true;
  }
  const calDesc = (c) => `<b>${BJ.esc(c.name)}</b>: ${scaleText(c)} ± ${(c.rel_err_pct || 0).toFixed(2)} %` + ((c.flags || []).length ? ` · ${c.flags.map((f) => FLAG_TXT[f] || f).join(', ')}` : '');
  const busy = (b, on) => { b.disabled = on; b.classList.toggle('busy', on); };
  const nameOf = () => { const n = $('cpName').value.trim(); if (n) localStorage.setItem('bj.optics', n); return n || undefined; };
  function canCalibrate() {
    if (localFrame(BJ.ov.frame)) return true;
    say({ ok: false, error: 'no_frame', message: 'Start this camera and wait for the live image to match the active camera.' });
    return false;
  }
  $('cpDetect').onclick = async () => {
    if (!canCalibrate()) return;
    busy($('cpDetect'), true); $('cpMsg').className = 'msg'; $('cpMsg').textContent = 'detecting…';
    const r = await BJ.api('/api/scope/calibrate/grid', { pattern: $('cpPattern').value, cols: +$('cpCols').value, rows: +$('cpRows').value, pitch_mm: +$('cpPitch').value,
      model: $('cpModel').value, distortion: $('cpDist').checked, name: nameOf() });
    busy($('cpDetect'), false);
    if (!r.ok && r.points) calViz = { kind: 'grid_bad', points: r.points, until: performance.now() + 30000 };
    if (!r.ok) return say(r);
    if (say(r, `${calDesc(r.calibration || {})}<br>${r.n_points} points · rms ${r.rms_um.toFixed(2)} µm (max ${r.max_um.toFixed(2)})`)) BJ.toast(`Calibrated: ${scaleText(r.calibration)}`);
  };
  $('cpMeasure').onclick = async () => {
    const [a, b] = cp.ruler; if (!a || !canCalibrate()) return;
    busy($('cpMeasure'), true); $('cpMsg').className = 'msg'; $('cpMsg').textContent = 'reading the ticks…';
    const body = { p1: a[0], p2: a[1], units: 'norm', pitch_mm: +$('cpRPitch').value, band_px: +$('cpBand').value || 12, name: nameOf() };
    if (b) Object.assign(body, { p1b: b[0], p2b: b[1] });
    const r = await BJ.api('/api/scope/calibrate/ruler', body);
    busy($('cpMeasure'), false);
    if (r.ok) calViz = { kind: 'ticks', points: r.runs.flatMap((x) => x.ticks), until: performance.now() + 60000 };
    if (say(r, `${calDesc(r.calibration || {})}<br>${(r.runs || []).map((x, i) => `run ${i + 1}: ${x.n_ticks} ticks, spread ${x.spread_pct.toFixed(2)} %, tilt ${x.tilt_deg.toFixed(1)}°`).join('<br>')}`)) BJ.toast(`Calibrated: ${scaleText(r.calibration)}`);
  };
  $('cpSave').onclick = async () => {
    if (!cp.pairs.length || !canCalibrate()) return;
    const st = pairStats();
    const body = { p1: cp.pairs[0][0], p2: cp.pairs[0][1], units: 'norm', repeats: cp.pairs.slice(1).map((pp) => [pp[0], pp[1]]), snap: $('cpSnap').checked, name: nameOf() };
    if (cp.tab === 'preset') body.preset = $('cpPreset').value; else body.length_mm = st.L;
    busy($('cpSave'), true);
    const r = await BJ.api('/api/scope/calibrate/two-point', body);
    busy($('cpSave'), false);
    if (say(r, `${calDesc(r.calibration || {})}<br>${r.n} pick(s)${r.n > 1 ? `, spread ${r.spread_pct.toFixed(2)} %` : ''}${r.snapped ? ', snapped to edges' : ''}`)) {
      BJ.toast(`Calibrated: ${scaleText(r.calibration)}`); cp.pairs = r.pairs; cp.armed = false; renderPanel();
    }
  };
  $('cpCheck').onclick = async () => {
    const cal = calCur(), pick = cp.check;
    if (!pick || !cal || !canCalibrate()) return;
    const t = parseFloat($('cpTrue').value); if (!(t > 0)) { BJ.toast('Type the true length', true); return; }
    invalidateCheck();
    const r = await BJ.api('/api/scope/calibration/check', { id: cal.id, p1: pick[0], p2: pick[1], units: 'norm', true_mm: $('cpTrueUnit').value === 'um' ? t / 1000 : t, tol_pct: $('cpTol').value === '' ? 1 : +$('cpTol').value });
    if (pick !== cp.check || cal.id !== calCur()?.id) return;
    if (!r.ok) return say(r);
    cp.last = r.check;
    const k = r.check;
    $('cpMsg').className = 'msg ' + (k.pass ? 'ok' : 'bad');
    $('cpMsg').innerHTML = `<b class="${k.pass ? 'pass' : 'fail'}">${k.pass ? 'PASS' : 'FAIL'}</b> measured ${k.measured_mm.toFixed(4)} mm ± ${(k.uncertainty_mm * 1000).toFixed(1)} µm vs ${k.true_mm} mm: error ${k.error_pct >= 0 ? '+' : ''}${k.error_pct.toFixed(2)} % (tol ±${k.tol_pct} %)`
      + (k.pass ? '' : `<br>correction × ${k.correction_factor.toFixed(5)} is offered, not applied${k.within_uncertainty ? ' (the error is within the picking uncertainty: pick again first)' : ''}`);
    if (k.can_correct ?? (!k.pass && k.correction_factor >= 0.8 && k.correction_factor <= 1.25)) {
      $('cpFix').hidden = false; $('cpFix').textContent = `Apply × ${k.correction_factor.toFixed(5)} (new calibration)`;
    } else if (!k.pass) $('cpMsg').textContent = `FAIL · measured ${k.measured_mm.toFixed(4)} mm vs ${k.true_mm} mm, error ${k.error_pct.toFixed(2)} %. ${k.suggestion}`;
  };
  $('cpFix').onclick = async () => {
    const k = cp.last; if (!k || k.calibration_id !== calCur()?.id) return;
    if (!confirm(`Create a corrected copy of “${k.calibration_name}” with every length × ${k.correction_factor.toFixed(5)}? The original stays.`)) return;
    const r = await BJ.api('/api/scope/calibration/correct', { id: k.calibration_id, factor: k.correction_factor });
    $('cpFix').hidden = true;
    say(r, r.ok ? `new calibration ${calDesc(r.calibration)} (from ${BJ.esc(k.calibration_name)})` : '');
  };
  $('calOpen').onclick = () => openCal();
  $('calCheckBtn').onclick = () => openCal('check');
  // detected ticks / grid points / picks (from the server, shown everywhere the view is drawn) and the panel's lines
  function drawCalLayer(g, toS, dpr, composite) {
    const now = performance.now();
    g.save(); g.lineWidth = 1.5 * dpr; g.shadowColor = 'rgba(0,0,0,0.8)'; g.shadowBlur = 2 * dpr;
    if (calViz && calViz.until > now && imgW()) {
      const bad = calViz.kind === 'grid_bad' || (calViz.kind === 'check' && calViz.pass === false);
      g.strokeStyle = bad ? '#ff3b6b' : calViz.kind === 'ticks' ? '#52c1d8' : '#7fd492';
      const pts = calViz.points.map(toS); const r = 5 * dpr;
      if (calViz.kind === 'picks' || calViz.kind === 'check') for (let i = 0; i + 1 < pts.length; i += 2) { g.beginPath(); g.moveTo(pts[i][0], pts[i][1]); g.lineTo(pts[i + 1][0], pts[i + 1][1]); g.stroke(); }
      for (const p of pts) {
        g.beginPath();
        if (calViz.kind === 'ticks') { g.moveTo(p[0], p[1] - 2 * r); g.lineTo(p[0], p[1] + 2 * r); }
        else { g.moveTo(p[0] - r, p[1]); g.lineTo(p[0] + r, p[1]); g.moveTo(p[0], p[1] - r); g.lineTo(p[0], p[1] + r); }
        g.stroke();
      }
    }
    if (!composite && panelOpen() && imgW()) {
      g.setLineDash([5 * dpr, 4 * dpr]);
      const seg = (pp, col) => { const [a, b] = pp.map(toS); g.strokeStyle = col; g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); };
      if (cp.tab === 'two' || cp.tab === 'preset') cp.pairs.forEach((pp) => seg(pp, '#7fd492'));
      if (cp.tab === 'ruler') cp.ruler.forEach((pp) => pp && seg(pp, '#52c1d8'));
      if (cp.tab === 'check' && cp.check) seg(cp.check, '#b9a2ff');
    }
    g.restore();
  }
  // loupe: a magnified inset next to the cursor while picking points with the calibrate tool
  function drawLoupe(dpr) {
    if (!hover || tool !== 'calibrate' || !panelOpen() || cp.tab === 'grid' || !$('cpLoupe').checked || !(stream || frozen) || !imgW()) return;
    const L = 150 * dpr, k = 5, gap = 22 * dpr;
    let lx = hover[0] + gap, ly = hover[1] + gap;
    if (lx + L > ov.width) lx = hover[0] - gap - L;
    if (ly + L > ov.height) ly = hover[1] - gap - L;
    octx.save(); octx.beginPath(); octx.rect(lx, ly, L, L); octx.clip();
    octx.fillStyle = '#07080a'; octx.fillRect(lx, ly, L, L);
    const cx = lx + L / 2, cy = ly + L / 2;
    const Tm = new DOMMatrix().translate(cx, cy).scale(k).translate(-hover[0], -hover[1]).multiply(M);
    octx.setTransform(Tm); octx.imageSmoothingEnabled = false; octx.drawImage(frozen || video, 0, 0, imgW(), imgH());
    octx.setTransform(1, 0, 0, 1, 0, 0);
    const toL = (p) => { const q = Tm.transformPoint(new DOMPoint(p[0] * imgW(), p[1] * imgH())); return [q.x, q.y]; };
    if (drawing && drawing.calibrate) { const [a, b] = drawing.points.map(toL); octx.strokeStyle = '#7fd492'; octx.lineWidth = 1.5 * dpr; octx.beginPath(); octx.moveTo(a[0], a[1]); octx.lineTo(b[0], b[1]); octx.stroke(); }
    octx.strokeStyle = 'rgba(244,246,248,0.85)'; octx.lineWidth = dpr;
    octx.beginPath(); octx.moveTo(cx - 12 * dpr, cy); octx.lineTo(cx - 3 * dpr, cy); octx.moveTo(cx + 3 * dpr, cy); octx.lineTo(cx + 12 * dpr, cy);
    octx.moveTo(cx, cy - 12 * dpr); octx.lineTo(cx, cy - 3 * dpr); octx.moveTo(cx, cy + 3 * dpr); octx.lineTo(cx, cy + 12 * dpr); octx.stroke();
    const q = toNorm(hover[0], hover[1]);
    octx.font = `600 ${10 * dpr}px Geist Mono, monospace`; octx.fillStyle = 'rgba(11,13,16,0.8)'; octx.fillRect(lx, ly + L - 16 * dpr, L, 16 * dpr);
    octx.fillStyle = '#f4f6f8'; octx.fillText(`${(q[0] * imgW()).toFixed(1)}, ${(q[1] * imgH()).toFixed(1)} px · ${k}×`, lx + 5 * dpr, ly + L - 5 * dpr);
    octx.restore();
    octx.save(); octx.strokeStyle = '#e3a03a'; octx.lineWidth = 1.5 * dpr; octx.strokeRect(lx, ly, L, L); octx.restore();
  }
  ov.addEventListener('pointerleave', () => (hover = null));

  // view controls
  $('zoom').oninput = () => { T.zoom = parseFloat($('zoom').value); clampPan(); syncView(); };
  $('viewReset').onclick = () => { Object.assign(T, { zoom: 1, panX: 0, panY: 0, rot: 0, flipH: false, flipV: false }); syncView(); ['flipH', 'flipV'].forEach((k) => $(k).classList.remove('on')); };
  $('rotBtn').onclick = () => { T.rot = (T.rot + 90) % 360; };
  $('flipH').onclick = () => { T.flipH = !T.flipH; $('flipH').classList.toggle('on', T.flipH); };
  $('flipV').onclick = () => { T.flipV = !T.flipV; $('flipV').classList.toggle('on', T.flipV); };
  $('freezeBtn').onclick = () => toggleFreeze();
  function toggleFreeze() {
    if (frozen) frozen = null;
    else if (video.videoWidth) { const c = document.createElement('canvas'); c.width = video.videoWidth; c.height = video.videoHeight; c.getContext('2d').drawImage(video, 0, 0); frozen = c; }
    $('freezeBtn').classList.toggle('on', !!frozen);
  }
  document.querySelectorAll('#guideSeg [data-guide]').forEach((b) => (b.onclick = () => { guide = b.dataset.guide; document.querySelectorAll('#guideSeg button').forEach((x) => x.classList.toggle('on', x === b)); }));
  BJ.keyHandlers.push((k, e) => {
    const camActive = document.body.classList.contains('mode-focus') ? $('pCam').classList.contains('focused') : view.matches(':hover');
    if (!camActive) return false;
    if (k === 'Escape' && (drawing || drag || box || erasing || sel || selSet.size)) { cancelGesture(); sel = null; selSet.clear(); renderList(); return true; }
    if (k === 'Escape' && panelOpen()) { closeCal(); return true; }
    if ((k === 'Delete' || k === 'Backspace') && selSet.size) { removeOverlays(BJ.ov.items.filter((o) => selSet.has(o.id))); sel = null; return true; }
    const map = { s: 'select', l: 'line', c: 'caliper', r: 'rect', o: 'circle', a: 'angle', t: 'text', k: 'calibrate', e: 'erase' };
    if (map[k]) { setTool(map[k]); return true; }
    if (k === 'f') { toggleFreeze(); return true; }
    if (k === ' ') { e.preventDefault(); $('snapBtn').click(); return true; }
    return false;
  });

  document.addEventListener('keydown', (e) => {   // ⌘Z / ⇧⌘Z (core.js skips modifier keys)
    if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== 'z') return;
    const t = e.target; if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
    const camActive = BJ.solo === 'cam' || (document.body.classList.contains('mode-focus') ? $('pCam').classList.contains('focused') : document.body.classList.contains('mode-comp') || view.matches(':hover'));
    if (!camActive) return;
    e.preventDefault(); e.shiftKey ? redo() : undo();
  });

  // ------------------------------------------------------------------ snapshots and frames (full image resolution)
  function renderImage(withOverlays, src = frozen || video) {
    const w = imgW(), h = imgH();
    const c = document.createElement('canvas'); c.width = w; c.height = h; const g = c.getContext('2d');
    g.drawImage(src, 0, 0, w, h);
    if (withOverlays) {
      const s = Math.max(1, w / 1280) * 1.2;
      for (const o of BJ.ov.items) if (o.visible !== false) drawShape(g, o, (p) => [p[0] * w, p[1] * h], 1, { scale: s, static: true, w, h });
      const pxmm = BJ.camMath.barPxMm(calCur()); if (pxmm) scaleBar(g, pxmm, 1, 24 * s, h - 24 * s, s);
      const cal = calCur();
      g.font = `600 ${12 * s}px Geist Mono, monospace`; g.fillStyle = 'rgba(11,13,16,0.75)';
      const foot = cal ? `CAL ${cal.name || cal.optics} · ${scaleText(cal)} · ±${(cal.rel_err_pct || 0).toFixed(2)} % · ${w}×${h}` : `uncalibrated · ${w}×${h}`;
      const tw = g.measureText(foot).width; g.fillRect(w - tw - 20 * s, h - 30 * s, tw + 14 * s, 22 * s); g.fillStyle = '#f4f6f8'; g.fillText(foot, w - tw - 13 * s, h - 14 * s);
    }
    return c;
  }
  const toBlob = (c) => new Promise((res) => c.toBlob(res, 'image/png'));
  async function snapshot(reqId, label) {
    if (!(stream || frozen) || !imgW()) { if (reqId) BJ.send({ type: 'snapshot_failed', id: reqId }); BJ.toast('No live camera to snapshot', true); return; }
    const fd = new FormData();
    fd.append('meta', JSON.stringify({ w: imgW(), h: imgH(), device: stream ? stream.getVideoTracks()[0].label : 'frozen', req: reqId, label }));
    // Both files depict the same instant, even if encoding takes several video frames.
    const clean = renderImage(false), annotated = renderImage(true, clean);
    const [raw, marked] = await Promise.all([toBlob(clean), toBlob(annotated)]);
    if (!raw || !marked) { if (reqId) BJ.send({ type: 'snapshot_failed', id: reqId }); BJ.toast('Could not encode snapshot', true); return; }
    fd.append('clean', raw, 'clean.png');
    fd.append('annotated', marked, 'overlay.png');
    const r = await fetch('/api/upload/snapshot', { method: 'POST', headers: { 'X-Bench-UI': '1' }, body: fd }).then((x) => x.json());
    if (!r.ok) { BJ.toast(`${r.error}: ${r.message}`, true); return; }
    $('camMsg').textContent = (reqId ? 'agent snapshot → ' : 'snapshot → ') + r.file.split('/').pop() + (r.annotated ? ' (+ clean)' : '');
  }
  $('snapBtn').onclick = () => snapshot();
  BJ.on('snapshot_request', (d) => snapshot(d.id, d.label));
  BJ.on('frame_request', async (d) => {
    if (!imgW()) return;
    const b = await toBlob(renderImage(!!d.overlays));
    await fetch(`/api/upload/frame?req=${d.id}`, { method: 'POST', headers: { 'X-Bench-UI': '1', 'Content-Type': 'image/png' }, body: b });
  });

  // ------------------------------------------------------------------ recording (raw camera stream, chunks uploaded as they come)
  function pickMime() { const c = ['video/mp4;codecs=avc1.640028', 'video/mp4;codecs=avc1', 'video/mp4', 'video/webm;codecs=vp9', 'video/webm;codecs=vp8', 'video/webm']; return c.find((m) => window.MediaRecorder && MediaRecorder.isTypeSupported(m)) || ''; }
  let recStarting = null;
  function showRecording(active) {
    const button = $('recBtn');
    button.setAttribute('aria-pressed', String(active));
    button.title = active ? 'Stop microscope recording' : 'Record microscope video';
    button.setAttribute('aria-label', button.title);
    button.querySelector('span').textContent = active ? 'STOP' : 'REC';
    $('recPill').hidden = !active;
    if (active) $('recTime').textContent = '0:00';
  }
  const recFailure = (e) => ({ ok: false, error: 'recording_failed', message: e.message || String(e) });
  async function openRecording(input) {
    const mime = pickMime();
    const mr = new MediaRecorder(input, mime ? { mimeType: mime, videoBitsPerSecond: 8e6 } : undefined);
    const r = await BJ.api('/api/rec/start', { mime: mr.mimeType || mime, device: input.getVideoTracks()[0].label });
    if (!r.ok) return r;
    const info = { rec: r.rec, seq: 0, t0: performance.now(), chain: Promise.resolve(), failure: null };
    info.closed = new Promise((resolve) => { info.resolve = resolve; });
    recInfo = info; recorder = mr;
    BJ.queueRecordingChunks(mr, info, recFailure);
    mr.onerror = (e) => { info.failure = recFailure(e.error || 'Media recorder failed'); };
    mr.onstop = async () => {
      clearInterval(info.tick);
      const secs = (performance.now() - info.t0) / 1000;
      await info.chain;
      const saved = await BJ.api('/api/rec/stop', { rec: info.rec, seconds: secs }).catch(recFailure);
      const s = info.failure || saved;
      recorder = recInfo = null;
      showRecording(false); announce();
      $('camMsg').textContent = s.ok ? `saved ${s.file.split('/').pop()} (${secs.toFixed(0)} s, ${(s.bytes / 1e6).toFixed(1)} MB)` : `${s.error}: ${s.message}`;
      info.resolve(s);
    };
    try {
      if (input !== stream || !input.active) throw new Error('Camera stopped while starting the recording');
      mr.start(2000);
    } catch (e) {
      info.failure = recFailure(e);
      await mr.onstop();
      return info.failure;
    }
    announce();
    showRecording(true);
    info.tick = setInterval(() => { const s = (performance.now() - info.t0) / 1000; $('recTime').textContent = `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`; }, 500);
    return r;
  }
  async function recStart() {
    if (recorder || recStarting) return { ok: false, error: 'busy', message: 'A microscope recording is already open' };
    if (!stream?.active) return { ok: false, error: 'no_camera', message: 'No live camera to record' };
    recStarting = openRecording(stream).catch(recFailure);
    try { return await recStarting; } finally { recStarting = null; }
  }
  async function recStop(expectedId) {
    if (recStarting) {
      const started = await recStarting;
      if (!started.ok) return started;
    }
    if (!recorder) return { ok: false, error: 'not_recording', message: 'No microscope recording is open' };
    if (expectedId && recInfo.rec !== expectedId) return { ok: false, error: 'recording_changed', message: 'The original microscope recording ended' };
    if (recorder.state !== 'inactive') recorder.stop();
    return recInfo.closed;
  }
  const recording = () => !!(recorder || recStarting);
  $('recBtn').onclick = async () => {
    const result = await (recording() ? recStop() : recStart());
    if (!result.ok) BJ.toast(`${result.error}: ${result.message}`, true);
  };
  BJ.on('record_request', (d) => { if ((d.action === 'start') !== recording()) $('recBtn').click(); });

  // draw the live (or frozen) view with the current zoom/pan/rotate/flip, overlays and scale bar into any rectangle
  let lastInto = null;
  function drawInto(g, rx, ry, rw, rh, opts = {}) {
    const w = imgW(), h = imgH();
    g.save(); g.beginPath(); g.rect(rx, ry, rw, rh); g.clip();
    g.fillStyle = '#07080a'; g.fillRect(rx, ry, rw, rh);
    if (!w || !h || !(stream || frozen)) {
      g.fillStyle = '#5a6370'; g.font = `600 ${Math.max(12, rw / 40)}px Geist, sans-serif`; g.textAlign = 'center';
      g.fillText(BJ.popped('cam') ? 'microscope in its own window' : 'microscope off', rx + rw / 2, ry + rh / 2); g.restore(); return false;
    }
    const r = BJ.camMath.matrix(w, h, rw, rh, T);
    const m = new DOMMatrix().translate(rx, ry).multiply(r.m);
    g.setTransform(m); g.drawImage(frozen || video, 0, 0, w, h); g.setTransform(1, 0, 0, 1, 0, 0);
    const sc = Math.max(0.8, rw / 1100);
    if (opts.track !== false) lastInto = { rx, ry, rw, rh, m, w, h };   // where the composite last drew the image (its right-click hit test)
    const toS2 = (p) => { const q = m.transformPoint(new DOMPoint(p[0] * w, p[1] * h)); return [q.x, q.y]; };
    if (opts.overlays !== false && showOv) { for (const o of BJ.ov.items) if (o.visible !== false) drawShape(g, o, toS2, 1, { scale: sc }); drawCalLayer(g, toS2, sc, true); }
    const pxmm = BJ.camMath.barPxMm(calCur(), T.rot); if (pxmm && opts.scalebar !== false) scaleBar(g, pxmm * r.s, 1, rx + 14 * sc, ry + rh - 14 * sc, sc);
    g.restore(); return true;
  }
  async function cleanPNG() { if (!imgW() || !(stream || frozen)) return null; return toBlob(renderImage(false)); }
  BJ.cam = { calPanel: { open: openCal, close: closeCal, state: cp, viz: () => calViz }, recording, start: startCam, stop: stopCam, T, setTool, toScreen, toNorm, imgW, imgH, snapshot, drawInto, cleanPNG,
    live: () => !!((stream && stream.active) || frozen), lastInto: () => lastInto, recStart, recStop };
  // boot
  (async () => {
    if (!cameraWindow) return;
    if (!navigator.mediaDevices) { $('camNote').textContent = 'No camera API on this page.'; return; }
    await listCams();
    // ?autocam=0 never starts the camera by itself (it then only starts on Start); ?autocam=1 always does
    const auto = QS.get('autocam') !== '0' && (QS.get('autocam') === '1' || BJ.solo === 'cam' || localStorage.getItem('bj.camOn') === '1');
    let granted = false;
    try { granted = (await navigator.permissions.query({ name: 'camera' })).state === 'granted'; } catch { granted = BJ.tauri; }
    // WebKit (desktop app) reports 'prompt' even after macOS granted the camera: trust the remembered state there
    if (auto && (granted || BJ.tauri || QS.get('autocam') === '1' || BJ.solo === 'cam') && !BJ.popped('cam')) setTimeout(startCam, 500);
  })();
})();
