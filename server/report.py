"""Export a session to <REPORT_DIR>/<session-folder-name>/ as report.md + report.html.

Only ever called when the person presses "Export report" (or POST /api/session/export).
Writes plain files. No git.
"""
import base64
import csv
import html
import json
import os
import math
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from PIL import Image, PngImagePlugin  # noqa: E402

from config import REPORT_DIR  # noqa: E402
from session import safe_join  # noqa: E402
MAX_IMG = 1280
_PLOT_LOCK = threading.RLock()
_MASTHEAD = Path(__file__).resolve().parents[1] / "static" / "masthead.svg"


@contextmanager
def plot_style():
    """Serialize pyplot use by report exports and chart exports in worker threads."""
    palette = {"figure.facecolor": "#191f27", "axes.facecolor": "#191f27", "axes.edgecolor": "#647386",
               "axes.labelcolor": "#e7ecf2", "text.color": "#e7ecf2", "xtick.color": "#bbc7d6",
               "ytick.color": "#bbc7d6", "grid.color": "#33404f", "text.parse_math": False}
    with _PLOT_LOCK, matplotlib.rc_context(palette):
        existing = set(plt.get_fignums())
        try:
            yield
        finally:
            for number in set(plt.get_fignums()) - existing:
                plt.close(number)


EVENT_LABEL = {
    "chart_marker": "Chart marker", "chart_export": "Chart export", "composite": "Composite",
    "overlay": "Overlay", "calibration": "Calibration",
    "session_start": "Session started", "session_stop": "Session stopped", "note": "Note", "marker": "Marker",
    "dps_set": "DPS setpoint", "dps_on": "DPS output ON", "dps_off": "DPS output OFF",
    "dps_refused": "DPS refused", "dps_change": "DPS (device)", "dps_link": "DPS link",
    "o2_mode": "2C23T mode", "o2_screen": "2C23T LCD", "o2_capture": "Scope capture", "o2_refused": "2C23T refused",
    "o2_change": "2C23T (device)", "o2_link": "2C23T link", "o2_control": "2C23T control",
    "snapshot": "Microscope snapshot", "checklist": "Checklist", "export": "Export", "dps_config": "DPS setting", "o2_set": "2C23T setting", "rec_start": "Recording started", "rec_stop": "Recording stopped",
}


def _f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _read_csv(path):
    if not os.path.isfile(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _style(ax):
    ax.grid(True, lw=0.6)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.tick_params(labelsize=8)


@plot_style()
def plot_dps(rows, out):
    t = [_f(r["t_s"]) for r in rows]
    v = [_f(r["vout"]) for r in rows]
    i = [_f(r["iout"]) for r in rows]
    fig, ax1 = plt.subplots(figsize=(9, 3.2), dpi=120)
    ax1.plot(t, v, color="#efb04f", lw=1.4, label="Vout (V)")
    ax1.set_ylabel("V", color="#efb04f")
    ax1.set_xlabel("time since session start (s)", fontsize=8)
    _style(ax1)
    ax2 = ax1.twinx()
    ax2.plot(t, i, color="#63d1e4", lw=1.4, label="Iout (A)")
    ax2.set_ylabel("A", color="#63d1e4")
    ax2.tick_params(labelsize=8)
    ax2.spines["top"].set_visible(False)
    ax1.set_title("DPS-150 output", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


@plot_style()
def plot_dmm(rows, out):
    groups = {}
    for r in rows:
        if _f(r["value"]) is None:
            continue
        groups.setdefault((r["function"], r["unit"]), []).append((_f(r["t_s"]), _f(r["value"])))
    fig, ax = plt.subplots(figsize=(9, 3.2), dpi=120)
    colors = ["#71d39c", "#baa4f2", "#efb04f", "#63d1e4"]
    for k, ((fn, unit), pts) in enumerate(groups.items()):
        ax.plot([p[0] for p in pts], [p[1] for p in pts], ".", ms=2.5, color=colors[k % 4], label=f"{fn} ({unit})")
    _style(ax)
    ax.set_xlabel("time since session start (s)", fontsize=8)
    if groups:
        ax.legend(fontsize=8, frameon=False)
    ax.set_title("2C23T DMM", fontsize=10, loc="left")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def _downsize(src, dst):
    with Image.open(src) as im:
        im.thumbnail((MAX_IMG, MAX_IMG))
        if dst.lower().endswith(".jpg"):
            im.convert("RGB").save(dst, "JPEG", quality=85, optimize=True)
        else:
            meta = PngImagePlugin.PngInfo()
            for key in ("Creation Time", "Timestamp source", "Source", "Software"):
                if isinstance(im.info.get(key), str):
                    meta.add_text(key, im.info[key])
            im.save(dst, optimize=True, pnginfo=meta)


def _checklist_rows(folder):
    """[step, status, readings, note] for each step touched in this session (definition order)."""
    p = safe_join(folder, "checklist.json")
    if not os.path.isfile(p):
        return []
    import checklist as ckl
    with open(p, encoding="utf-8") as f:
        state = json.load(f)
    try:
        defn = ckl.load_definition(ckl.INSTRUMENT_PATH) if state.get("checklist") == "instruments" else ckl.load_definition()
    except Exception:  # noqa: BLE001
        defn = {"sections": []}
    # Older sessions may have a different checklist, or their definition may no longer exist.
    definitions = {}
    if defn.get("id") == state.get("checklist") and defn.get("version") == state.get("version"):
        definitions = {s["id"]: s for sec in defn["sections"] for s in sec["steps"]}
    rows = []
    for sid in dict.fromkeys([*definitions, *state["steps"]]):
        s = state["steps"].get(sid)
        if not s:
            continue
        st = definitions.get(sid, {})
        status = ("✓ done" if s.get("done") else "open") + (f", {s['verdict'].upper()}" if s.get("verdict") else "")
        reads = []
        checks = {c["id"]: c for c in st.get("checks", [])}
        for cid, r in s.get("checks", {}).items():
            c = {**checks.get(cid, {}), **r}
            unit = c.get("unit", "")
            delta = f" (Δ {r['compared']:.4g} {unit} vs {c['relative_to']})" if c.get("relative_to") else ""
            details = [f"expect {c['expect_text']}"] if c.get("expect_text") else []
            if (r.get("origin") or {}).get("source"):
                details.append(r["origin"]["source"])
            suffix = " (" + ", ".join(details) + ")" if details else ""
            reads.append(f"{c.get('label', cid)}: {r['value']:.6g} {unit}{delta} → {r.get('verdict') or 'recorded'}{suffix}")
        title = s.get("title") or st.get("title") or ""
        rows.append([f"{sid} {title}".strip(), status, "; ".join(reads), s.get("note") or ""])
    return rows


def _hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _event_text(e):
    d = e.get("data") or {}
    t = e.get("type")
    if t in ("note", "marker"):
        return e.get("text") or ""
    if t == "dps_set":
        req = ", ".join(f"{k}={d[k]}" for k in ("v", "i") if d.get(k) is not None)
        return f"set {req} → read-back Vset {d.get('vset')} V, Iset {d.get('iset')} A"
    if t == "dps_on":
        return f"ON at Vset {d.get('vset')} V, Iset {d.get('iset')} A ({'emulator' if d.get('emulator') else 'device'})"
    if t in ("dps_refused", "o2_refused"):
        return f"{d.get('request', '')}: {d.get('error')}: {d.get('message')}"
    if t == "o2_capture":
        return f"{os.path.basename(d.get('png') or '')} {d.get('summary') or ''}".strip()
    if t == "snapshot":
        details = [os.path.basename(d.get("file") or ""), e.get("text")]
        for m in d.get("measurements") or []:
            if m.get("measure"):
                details.append(" ".join(filter(None, [m.get("label") or m.get("kind"), m["measure"], m.get("uncertainty")])))
        return " — ".join(filter(None, details))
    if t == "rec_start":
        return f"{os.path.basename(d.get('file') or '')} ({(d.get('mime') or '').split(';')[0]}, {d.get('device') or 'camera'})"
    if t == "rec_stop":
        return f"{os.path.basename(d.get('file') or '')} ({d.get('seconds', 0):.0f} s, {d.get('bytes', 0) / 1e6:.1f} MB)"
    if e.get("text"):
        return e["text"]
    return ", ".join(f"{k}: {v}" for k, v in d.items() if not isinstance(v, (dict, list)))


def export(session_folder: str, out_root: str | None = None) -> dict:
    session_folder = os.path.abspath(session_folder)
    sid = os.path.basename(session_folder)
    root = Path(out_root or REPORT_DIR).resolve()
    out = root / sid
    source = Path(session_folder).resolve()
    if not sid or out.is_symlink() or source == out or out in source.parents or source in out.parents:
        raise ValueError("report folder must be separate from the session")
    # Build before replacing anything. A failed render must not erase a previous report
    # or remove unrelated files in a user-configured destination.
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, suffix=".tmp") as tmp:
        result = _render(session_folder, tmp)
        for sub in ("images", "plots"):
            if (out / sub).is_symlink():
                raise ValueError("report subfolder cannot be a symlink")
        for sub in ("images", "plots", ""):
            dest = out / sub
            dest.mkdir(parents=True, exist_ok=True)
            for generated in (Path(tmp) / sub).iterdir():
                if generated.is_file():
                    os.replace(generated, dest / generated.name)
    return {"ok": True, "dir": str(out), "md": str(out / "report.md"), "html": str(out / "report.html"), **result}


def _render(session_folder, out):
    os.makedirs(os.path.join(out, "plots"))
    os.makedirs(os.path.join(out, "images"))
    with open(safe_join(session_folder, "session.json"), encoding="utf-8") as f:
        info = json.load(f)
    events = []
    ep = safe_join(session_folder, "events.jsonl")
    if os.path.isfile(ep):
        with open(ep, encoding="utf-8") as f:
            for line in f:
                try:
                    ev = json.loads(line)
                    if isinstance(ev, dict) and isinstance(ev.get("type"), str) and _f(ev.get("ts")) is not None:
                        ev["ts"] = float(ev["ts"])
                        ev.setdefault("t", "")
                        events.append(ev)
                except json.JSONDecodeError:
                    pass
    t0 = info.get("started_ts", events[0]["ts"] if events else 0)

    dps = _read_csv(safe_join(session_folder, "dps.csv"))
    dmm = _read_csv(safe_join(session_folder, "dmm.csv"))
    plots = []
    if dps:
        plot_dps(dps, os.path.join(out, "plots", "dps.png"))
        plots.append(("DPS-150 output (Vout, Iout)", "plots/dps.png"))
    if dmm:
        plot_dmm(dmm, os.path.join(out, "plots", "dmm.png"))
        plots.append(("2C23T DMM", "plots/dmm.png"))

    figures = []  # (caption, relpath, rel time)
    for e in events:
        d = e.get("data") or {}
        spec = {
            "snapshot": ("images", "file", "Microscope snapshot"),
            "composite": ("images", "file", "Composite"),
            "o2_screen": ("scope", "png", "2C23T LCD"),
            "o2_capture": ("scope", "png", f"Scope capture {d.get('summary') or ''}".strip()),
            "chart_export": ("charts", "png", "Chart export"),
        }.get(e.get("type"))
        if not spec:
            continue
        folder, key, caption = spec
        if not d.get(key):
            continue
        # Recorded paths may be from a different machine. Only use this session's attachments.
        try:
            src = safe_join(session_folder, folder, os.path.basename(d[key]))
            if not os.path.isfile(src):
                continue
            name = os.path.splitext(os.path.basename(src))[0] + (".jpg" if folder == "images" else ".png")
            _downsize(src, os.path.join(out, "images", name))
        except (ValueError, OSError, Image.DecompressionBombError):
            continue
        figures.append((e.get("text") or caption, f"images/{name}", e["ts"] - t0))
    videos = [e for e in events if e.get("type") == "rec_stop"]
    ck_rows = _checklist_rows(session_folder)

    def stat(rows, col):
        vals = [_f(r[col]) for r in rows if _f(r[col]) is not None]
        return (min(vals), max(vals)) if vals else (None, None)

    title = f"Bench session: {info.get('name')}"
    started = info.get("started") or ""
    stopped = info.get("stopped") or "(still running at export)"
    dur = max(0, events[-1]["ts"] - t0 if events else 0,
              *(_f(rows[-1].get("t_s")) or 0 for rows in (dps, dmm) if rows))
    if info.get("stopped"):
        dur = max(dur, datetime.fromisoformat(info["stopped"]).timestamp() - t0)
    exported = datetime.now().astimezone().isoformat(timespec="seconds")
    vmin, vmax = stat(dps, "vout")
    imin, imax = stat(dps, "iout")

    # ---------- Markdown
    md = [f"# {title}", "",
          f"- Session folder: `{session_folder}`",
          f"- Started: {started}", f"- Stopped: {stopped}", f"- Length: {_hms(dur)}",
          f"- Exported: {exported}", ""]
    meta = info.get("meta") or {}
    if meta:
        def _inst(v):
            if not isinstance(v, dict):
                return str(v)
            if not v.get("connected"):
                return "not connected"
            tag = " (emulator)" if v.get("emulator") else " (mock)" if v.get("simulated") else ""
            return f"{v.get('port')}{tag}, fw {v.get('fw')}"
        md.append("Instruments at start: " + "; ".join(f"{k.upper()} {_inst(v)}" for k, v in meta.items()))
        md.append("")
    summary = [f"{len(events)} events, {sum(1 for e in events if e.get('type') == 'note')} notes",
               f"DPS rows: {len(dps)}" + (f", Vout {vmin:.3f}–{vmax:.3f} V" if vmin is not None else "")
               + (f", Iout {imin:.4f}–{imax:.4f} A" if imin is not None else ""),
               f"DMM rows: {len(dmm)}",
               f"Microscope snapshots: {sum(1 for e in events if e.get('type') == 'snapshot')}, "
               f"scope captures: {sum(1 for e in events if e.get('type') == 'o2_capture')}, recordings: {len(videos)}"]
    md += ["## Summary", ""] + [f"- {x}" for x in summary] + [""]
    if plots:
        md += ["## Plots", ""] + [f"![{c}]({p})\n" for c, p in plots]
    md += ["## Timeline", "", "| t | time | event | detail | by |", "|---|---|---|---|---|"]
    for e in events:
        cell = _event_text(e).replace("|", "\\|").replace("\n", " ")
        md.append(f"| {_hms(e['ts'] - t0)} | {e['t'][11:19]} | {EVENT_LABEL.get(e['type'], e['type'])} | {cell} | {e.get('source', '')} |")
    md.append("")
    if figures:
        md += ["## Images", ""]
        for c, p, rt in figures:
            md += [f"**{_hms(rt)}** {c}", "", f"![{c}]({p})", ""]
    if videos:
        md += ["## Recordings (not copied, in the session folder)", ""]
        for e in videos:
            md.append(f"- {_hms(e['ts'] - t0)} `{(e.get('data') or {}).get('file')}` ({_event_text(e)})")
        md.append("")
    if ck_rows:
        md += ["## Session checklist", "", "| step | status | readings | note |", "|---|---|---|---|"]
        for r in ck_rows:
            md.append("| " + " | ".join(x.replace("|", "\\|") for x in r) + " |")
        md.append("")
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md))

    # ---------- HTML
    h = html.escape
    rows_html = "".join(
        f"<tr class='ev-{h(e['type'])}'><td>{_hms(e['ts'] - t0)}</td><td>{h(e['t'][11:19])}</td>"
        f"<td>{h(EVENT_LABEL.get(e['type'], e['type']))}</td><td>{h(_event_text(e))}</td><td>{h(e.get('source', ''))}</td></tr>"
        for e in events)
    figs_html = "".join(f"<figure><img src='{h(p)}' loading='lazy'><figcaption><b>{_hms(rt)}</b> {h(c)}</figcaption></figure>"
                        for c, p, rt in figures)
    plots_html = "".join(f"<figure><img src='{h(p)}'><figcaption>{h(c)}</figcaption></figure>" for c, p in plots)
    ck_html = "".join("<tr>" + "".join(f"<td>{h(x)}</td>" for x in r) + "</tr>" for r in ck_rows)
    vids_html = "".join(f"<li><code>{h((e.get('data') or {}).get('file') or '')}</code> {h(_event_text(e))}</li>" for e in videos)
    summary_html = "".join(f"<li>{h(x)}</li>" for x in summary)
    logo = base64.b64encode(_MASTHEAD.read_bytes()).decode("ascii")
    doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{h(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{{color-scheme:dark;background:#10151b;color:#e7ecf2}}
body{{font:14px/1.55 -apple-system,BlinkMacSystemFont,"Helvetica Neue",sans-serif;max-width:1000px;margin:28px auto;padding:0 20px;overflow-wrap:anywhere}}
.logo{{display:block;height:62px;margin:20px 0}}
h1{{font-size:24px;margin:0 0 6px}} h2{{font-size:14px;margin:30px 0 10px;text-transform:uppercase;letter-spacing:.07em;color:#efb04f}}
.meta,figcaption{{color:#bbc7d6;font-size:13px}} code{{font:12px ui-monospace,Menlo,monospace;background:#222c37;padding:2px 5px;border-radius:4px}}
table{{border-collapse:collapse;width:100%;font-size:13px;background:#191f27}}
td,th{{border-bottom:1px solid #33404f;text-align:left;padding:7px 10px;vertical-align:top}}
th{{color:#c4cfdd;background:#222c37;font-size:12px}}
td:first-child,td:nth-child(2){{font-family:ui-monospace,Menlo,monospace;color:#bbc7d6;white-space:nowrap}}
tr.ev-note td:nth-child(4){{font-weight:600}} tr.ev-marker td,tr.ev-chart_marker td{{background:#372e20}}
tr.ev-dps_on td,tr.ev-dps_refused td,tr.ev-o2_refused td{{color:#ff9c91}}
table.ck td:first-child,table.ck td:nth-child(2){{font-family:inherit;color:inherit;white-space:normal}}
figure{{margin:12px 0 20px}} figure img{{box-sizing:border-box;max-width:100%;border:1px solid #33404f;border-radius:5px}}
@media(max-width:650px){{table{{display:block;overflow-x:auto}} td{{min-width:75px}} td:nth-child(4){{min-width:170px}}}}
</style></head><body>
<img class="logo" src="data:image/svg+xml;base64,{logo}" alt="Bench Journal">
<h1>{h(title)}</h1>
<div class="meta">Started {h(started)} · stopped {h(stopped)} · length {_hms(dur)} · exported {h(exported)}<br>Session folder <code>{h(session_folder)}</code></div>
<h2>Summary</h2><ul>{summary_html}</ul>
{'<h2>Plots</h2>' + plots_html if plots else ''}
<h2>Timeline</h2><table><tr><th>Elapsed</th><th>Time</th><th>Event</th><th>Detail</th><th>By</th></tr>{rows_html}</table>
{'<h2>Session checklist</h2><table class="ck"><tr><th>step</th><th>status</th><th>readings</th><th>note</th></tr>' + ck_html + '</table>' if ck_rows else ''}
{'<h2>Images</h2>' + figs_html if figures else ''}
{'<h2>Recordings (in the session folder)</h2><ul>' + vids_html + '</ul>' if videos else ''}
</body></html>"""
    with open(os.path.join(out, "report.html"), "w", encoding="utf-8") as f:
        f.write(doc)
    return {"plots": len(plots), "images": len(figures), "events": len(events)}
