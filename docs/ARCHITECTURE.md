# Architecture

```
Bench Journal.app (Tauri 2, WKWebView) ─┐
browser tab (http://127.0.0.1:8787) ────┼─► server (Python, aiohttp, 127.0.0.1:8787)
benchctl / agents (HTTP) ───────────────┘     │
                                              ├─► DPS-150 driver ──► /dev/cu.* (USB 2E3C:5740)
                                              ├─► 2C23T driver ────► /dev/cu.* (USB 2E3C:5720)
                                              ├─► sessions folder (journal, CSV, images, video)
                                              └─► git (project repo or shared branch, optional push to GitHub)
```

## Server (`server/`)
| File | What |
|---|---|
| `app.py` | the aiohttp app: pollers for both instruments, sessions and the timeline, DPS and 2C23T endpoints, WebSocket push |
| `api_body.py` | application key, shared decoding and validation of HTTP and WebSocket JSON objects |
| `extras.py` | everything else on the HTTP side: backends and links, settings, chart markers/cursors/views, overlays, calibrations, frames, composite, projects and sync endpoints |
| `config.py` | paths and user settings: `BJ_STATE_DIR` or `~/Library/Application Support/Bench Journal/`, `config.json`, sessions and report folders, user name |
| `guards.py` | DPS-150 guards, used by every path that writes to the supply |
| `drivers/dps150.py`, `drivers/o2c23t.py` | direct serial drivers (see [PROTOCOLS.md](PROTOCOLS.md), [DRIVER-DPS150.md](DRIVER-DPS150.md), [DRIVER-2C23T.md](DRIVER-2C23T.md)) |
| `instruments.py` | "bridge" clients for the instruments' original desktop apps, for people who run those with a control socket |
| `overlays.py`, `calib.py` | microscope overlays (normalized image coordinates) and calibration math ([CALIBRATION.md](CALIBRATION.md)) |
| `scopemeas.py` | scope measurements computed from the frame (Vpp … rise/fall), next to the device's own |
| `session.py`, `report.py`, `checklist.py` | session folders, Markdown/HTML report export, the checklist |
| `sync.py`, `askpass.py` | project repositories, commit/push, GitHub API, `GIT_ASKPASS` helper reading the Keychain |

State that the UI and the CLI must agree on (cursors, chart views, markers, overlays, calibrations, composite layout,
follow-agent) lives in the server and is pushed over the WebSocket, so a change from `benchctl` shows in every window
and a change in a window is visible to agents.

## Drivers
- A port is chosen by USB VID:PID without opening anything (pyserial's port list, `ioreg` as a fallback). Exactly one
  match is used; none or several is a clear refusal. Only `/dev/cu.*` names (and `/dev/ttys*` ptys for the test
  emulators) are accepted.
- Before opening, `lsof` checks that no other process holds the port; the port is then opened with `TIOCEXCL`. The
  server never fights for a port: **Release** closes it so another program can use the instrument.
- Blocking serial I/O runs in a reader thread; the event loop never blocks.
- DPS-150 **panel-free** mode (default) opens the protocol session only for each exchange, so the supply's own knob
  and buttons keep working between exchanges.

## Web UI (`static/`)
Classic scripts load in order and share the `BJ` object. There is no bundling step. The scripts include `core.js` (namespace, API, WebSocket bus, layout modes, keys), `charts.js` (the
uPlot chart box with markers, cursors, zoom, range strip; also renders offscreen for the composite), `dps.js`,
`o2.js`, `cam.js` (camera canvas, overlays, calibration, snapshots, recording), `composite.js`, `journal.js`,
`sync.js`. Vendored: uPlot, Geist fonts.

## Desktop shell (`desktop/`)
Tauri 2 with the Rust toolchain pinned in `rust-toolchain.toml`. It loads `http://127.0.0.1:8787` (a waiting page
in `dist/` until the server answers; it kicks the LaunchAgent if needed) and adds pop-out windows and a window
snapshot command (WKWebView `takeSnapshot`, so no Screen Recording permission is needed). Hardened runtime with the
camera and microphone entitlements and an ad-hoc signature. On macOS 14 and newer the shell disables WebKit
background throttling for the main window and pop-outs so a covered view can still handle server requests.
This can increase resource use while the app is in the background.

The repository contains the runtime artwork. To refresh it from the approved `logo/delivery/` package, run
`npm ci` in `desktop/`, then `python3 desktop/icon/make_icon.py` at the repository root. The script preserves
the supplied macOS icon sizes and copies the web and documentation assets. Rebuild the shell after changing
bundled resources. Reports embed a copy of the masthead so they can be opened offline.

## Composite
One 1920×1080 canvas draws the chosen sources (the camera with its overlays, and offscreen mirror charts) as a main
view with picture-in-picture tiles. Snapshots are PNGs of that canvas; recordings use `canvas.captureStream` and
MediaRecorder (H.264 MP4 where available) at 30 fps, dropping to 15 fps when a window can't keep up, uploaded in 2 s
chunks.

## Sync
Each project has its own folder. Separate projects use independent repositories. Shared projects use worktrees
of `<sessions_dir>/.bench-journal-shared.git`, one independent history per `projects/<slug>` branch. Each has its own
remote name and explicit push refspec. Session changes are committed after a debounce, immediately
on session stop, snapshots and checklist verdicts. Pushes are fast-forward only, retried with backoff when offline;
a diverged remote stops sync and is shown in the UI. git authenticates through `GIT_ASKPASS` → `askpass.py`, which
reads the token from the macOS Keychain (or uses the `gh` CLI's login). The remote URL never contains credentials.

## Files on disk
| Path | What |
|---|---|
| `~/Library/Application Support/Bench Journal/config.json` | `user_name`, `sessions_dir`, `report_dir`, `checklist`, `oauth_client_id` (all optional) |
| `…/settings.json`, `calibrations.json`, `checklists/` | UI settings, projects, microscope calibrations, your checklists |
| `~/Bench Sessions/` | sessions (and project folders) |
| `~/Bench Sessions/reports/` | exported reports (default) |
| `~/Library/LaunchAgents/com.ivgdesign.bench-journal.plist`, `~/Library/Logs/bench-journal.log` | the server's LaunchAgent and log |
| `/Applications/Bench Journal.app/Contents/MacOS/bench-journal-server` | the launcher the LaunchAgent runs. It only starts the server's Python; it sits inside the app so that macOS lists the background item as "Bench Journal". `scripts/agent_plist.py` decides the content of the LaunchAgent file; one more executable may stand in front of the launcher (`BJ_LAUNCH_WRAPPER`) |

Environment variables override config.json (mostly for tests): `BJ_PORT`, `BJ_STATE_DIR`, `BJ_SESSIONS_DIR`,
`BJ_REPORT_DIR`, `BJ_USER_NAME`, `BJ_CHECKLIST`, `BJ_GITHUB_OAUTH_CLIENT_ID`.
