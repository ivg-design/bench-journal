# Changelog

All notable changes to Bench Journal. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [semantic versioning](https://semver.org/) (0.x: the API may still change).
The public repository starts at 0.3.0; the 0.1.0 and 0.2.0 entries describe the earlier private builds.

## [Unreleased]

## 0.8.1 - 2026-12-27
### Changed
- Keep Bench PC serial commands intact across SSH, release abandoned connections and detect silent links without retrying device writes.

## 0.8.0 - 2026-12-27
### Changed
- Timestamp 2C23T screenshots at request or device save confirmation. Import front-panel saves into an active Journal without polling the drive.

## 0.7.0 - 2026-12-27
### Changed
- Connect a 2C23T through a configured Linux bench PC over SSH. Save LCD imports screenshots from the unmounted scope drive while the serial link stays open. An unexpected disconnect immediately disables remote control.

## 0.6.4 - 2026-12-27
### Changed
- Use the same 34 px height for controls and status pills across instrument panels, toolbars, pop-outs, menus, dialogs and the Journal. Enlarge checkboxes and keep connection badges on one line.

## 0.6.3 - 2026-12-27
### Fixed
- Keep a Composite tile under the pointer during window resizing, save label edits on drag and respect newer layouts from other windows.

## 0.6.2 - 2026-12-27
### Fixed
- Prevent page selection while moving and resizing Composite tiles, including outside the canvas.
- Preserve the time plot when larger controls wrap on narrow windows.

## 0.6.1 - 2026-12-27
### Changed
- Align buttons and dropdowns with 34 px icons and use orange scrollbar thumbs throughout the app.

## 0.6.0 - 2026-12-27
### Added
- Save the 2C23T LCD directly over the open USB port. Import the confirmed screenshot into the Journal when the Mac can see the new file.

## 0.5.1 - 2026-12-27
### Changed
- Move microscope Snapshot and Record into the header, with a red dot above REC inside brackets and a gap before the window buttons. A red stop square and elapsed time indicate active recording.

## 0.5.0 - 2026-12-27
### Added
- Hold Space and drag to pan scope, multimeter and supply charts horizontally and vertically, including while reviewing disconnected data.

## 0.4.8 - 2026-12-27
### Changed
- Keep the last scope frame and time charts available for review after a port release or lost connection. Show reconnect options in the existing status badge without moving the controls.

## 0.4.7 - 2026-12-27
### Changed
- Group scope controls and measurements by channel. Give zoom, time and channel position their own tracks and keep buttons in place as live readings change.

## 0.4.6 - 2026-12-27
### Changed
- Keep X zoom responsive when several slider or button changes arrive before the chart repaints.

## 0.4.5 - 2026-12-27
### Changed
- The oscilloscope now shows a 12 × 8 grid, center axes, the record midpoint and numbered zero markers at the default OpenScope channel positions. Trigger annotations require device readback.
- Charts have independent X and Y zoom buttons and sliders with detents every 5×. Pan and per-channel position controls remain separate.
- Enlarged panel, chart and microscope icons and their click targets.

### Fixed
- The 2C23T driver can confirm timebase, volts per division, channel enable and run status from fresh USB frames on firmware without extended status. Unverified trigger and coupling settings remain unavailable.
- The desktop window now reconnects if WebKit returns to the startup screen while the server is running.
- Scope samples spanning fewer than three ADC counts no longer generate spurious frequency, duty cycle or edge estimates. Voltage measurements and firmware readouts remain visible.

## 0.4.4 - 2026-12-27
### Changed
- The 2C23T now follows the device with dedicated multimeter, oscilloscope and signal generator views. The generator shows its reported settings, output state and a calculated preview for supported shapes.
### Fixed
- Zooming or panning away from continuity readings keeps the Open/Closed track and DMM plot in place.
- Generator duty now updates from the device even if the setting was changed on the front panel.

## 0.4.3 - 2026-12-27
### Changed
- Show local time on the Journal timeline and live charts. The session header still shows elapsed time.

## 0.4.2 - 2026-12-27
### Fixed
- Keep DMM traces on the moving timeline when the range or function changes. Compatible ranges share
  a scale. Different quantities use separate axes. OPEN leaves a gap. The session view reads every logged
  meter sample, including brief contacts. The original values and units stay in the journal.

## 0.4.1 - 2026-12-27
### Changed
- Focused instruments use the full window width. Switch instruments in the top bar or with keys 1–3. Press Esc or 0 for All.

## 0.4.0 - 2026-12-27
### Added
- **Shared GitHub projects.** Each project can use its own independent `projects/<slug>` branch in one
  repository. Separate repositories remain the default. Publish only the projects you link.
- **Continuity history.** A separate Open/Closed trace keeps brief contacts visible when the meter changes
  units. Last-received labels distinguish older readings from fresh samples.
- **Journal editing.** Remove manual notes and markers from the active timeline and undo up to 100 removals.
  Other windows update as well. Saved reports can be regenerated. Existing commits keep their history.
- **Session resume.** Continue a stopped journal in the active project with `benchctl session resume ID`.
- **Startup status.** The main window automatically shows link status, reading age and available instrument
  settings without sending control commands.
- Versioned app assets, a version tooltip on the logo and an app version on session start and resume events.
  A version helper and automated checks keep the app manifests, lockfiles, server and changelog aligned.
- **Instrument checks** in Journal → Checklist and `benchctl session instruments`. The 14 steps cover
  multimeters, generator output, both scope channels and the DPS-150 without a camera. The choice lasts
  for one session. It never switches an output.
- A camera-free two-driver regression test with isolated PTYs, plus a browser test of the checklist.
- `BJ_LAUNCH_WRAPPER=/path/to/executable` for `scripts/install.sh`: start the server through your own signed launcher.

### Changed
- Direct meter readings now reach the display and journal as each USB sample arrives.
- Applied the Two Pulses identity to desktop icons, the waiting screen, web and composite views, exported
  reports, browser icons and documentation. The supplied small-size drawings are preserved.
- The pinned Python environment requires 3.12 or later. The installer checks for active sessions and connected
  instruments, detects icon-only changes, and verifies the staged app before replacing the installed copy.
- The native windows keep processing server requests when covered on macOS 14 and newer.
- The installer compares the LaunchAgent file by content, not byte for byte, and keeps a wrapper that is already in
  front of the program. A file that another tool rewrote with the same content, or put its launcher in front of, no
  longer causes a new registration.

### Fixed
- Missing optional 2C23T state replies no longer stall live readings. Show unknown HOLD/REL state and
  accept a confirmed combined diode/continuity response while preserving the actual function and unit.
- Keep unrelated DMM units off the same numeric axis and align the contact trace with chart markers.
- Correct the npm lockfile's stale desktop version.
- Recheck DPS output confirmation, port, setpoints and protections at execution. Prioritize OFF and report
  unconfirmed output explicitly. Reject expired writes, invalid inputs and abbreviated CLI confirmation.
- Tie scope measurements and exports to one frame. Correct perspective measurements, scale bars, overlay
  history, camera handoff and chart navigation. Keep controls usable in compact windows.
- Preserve video chunk order and wait for the final upload. Guard session changes during capture and recording.
- Resolve journals and reports inside the selected project. Preserve unrelated files during export and retry
  failed commits. Refresh background sync status and defer GitHub CLI login checks to the project tab.
- Apply strict checklist limits and reject incompatible readings. Isolate automated checks from live ports,
  user sessions and credentials.

## [0.3.0] - 2026-12-24
### Added
- **Projects and GitHub sync.** A project is a folder of sessions with its own git repository.
  - Commits are automatic: after a debounce, and immediately on session stop, snapshots and checklist verdicts.
  - Push to GitHub is optional, fast-forward only and never forced. A diverged remote stops sync and is shown.
    Offline pushes are retried with backoff.
  - New repositories are private unless public is confirmed.
  - Credentials: a token in the macOS Keychain (entered in the app only, read by git through `GIT_ASKPASS`), the
    `gh` CLI's login, or GitHub's device flow with your own OAuth client id.
  - Choose what to sync; videos go through Git LFS.
  - Header chip and a **Project & sync** tab; `benchctl project` and `benchctl sync`.
- **Microscope calibration models.**
  - Models: scale (X/Y + rotation), plane (homography) and optional lens distortion.
  - Methods: grid (checkerboard or dots), ruler auto-detection, two-point with a loupe and edge snap, and rough
    presets.
  - Every measurement carries an uncertainty. Calibration profiles, and recompute of earlier measurements with
    the previous values kept.
  - **Check** against a known length gives pass/fail and the error. It offers a correction factor, which is
    applied only on request and as a new calibration.
  - Strict camera/resolution matching: never a wrong mm value. Prompts to re-check an old calibration or after a
    resolution change. Calibrations from earlier builds are migrated and marked rough.
  - The calibration panel can be dragged off the target and fades while you pick.
  - `benchctl scope calibrate …` and `benchctl scope calibration …`. See docs/CALIBRATION.md.
- **Removing and editing overlays.**
  - Right-click (or Ctrl-click, or a two-finger click) menu: delete, edit label, colour, lock, hide, copy value, add
    to journal. On empty image: clear all, clear agent marks, hide overlays.
  - Selection: click, Shift-click, box select; Delete key.
  - An eraser tool; eye and trash buttons in the overlay list.
  - Undo/redo (⌘Z / ⇧⌘Z, 100 steps).
  - Hit testing with at least 8 px tolerance, topmost first.
  - Works in pop-out windows and the composite. Agents' overlays can be removed too, and every removal is logged
    with who removed whose.
- Bundled example checklist with its source procedure; your own checklists load from the config folder.
- `config.json` for the user name, sessions folder, report folder and checklist.
- CI on macOS and Ubuntu; a benchctl smoke test against the pty emulators.

### Changed
- The DPS-150 driver is a clean-room implementation written from the protocol facts in docs/PROTOCOLS.md.
- Config folder: `~/Library/Application Support/Bench Journal/`. The folder from earlier builds is moved on first start.
- Reports export to `~/Bench Sessions/reports/` by default (set `report_dir` to change it).
- LaunchAgent label `com.ivgdesign.bench-journal`. The installer retires older Bench Journal LaunchAgents.
- The LaunchAgent runs a small launcher inside the app, so macOS lists the server as "Bench Journal" in Login
  Items instead of "python". Installing again is quiet: an unchanged app and agent are left alone and the server
  is only restarted. `scripts/install.sh --server-only` installs without the app.
- DPS-150: more than 20 V is always refused, in the driver as well as the server. The driver's unused force option
  is gone and the refusal says "always refused".
- The installer no longer adds a Desktop link unless asked (`--desktop-link`) and picks any Python 3.11+.
- Composite recording holds its frame rate better when the browser delivers frames irregularly.
- 2C23T driver: it now uses only the commands the Open2C23T client sends.
  - Timebase and V/div change in steps (`SCOPE:TB:+/-`, `SCOPE:CH<n>:+/-`). A value such as `1ms` is reached by
    stepping until the device reports it; nothing is set by index.
  - Only the key names the client sends are accepted, and a hold/rel toggle is sent as an explicit on or off.
  - Waveform 11 is named "sinker pulse", as upstream calls it.
- GitHub sign-in by device code is offered only when an OAuth client id is configured.
- `?autocam=0` in the address opens a window without starting the camera.

## 0.2.0 - 2026-12-24
### Added
- **Direct drivers** for the FNIRSI DPS-150 and the FNIRSI 2C23T (OpenScope firmware), so the instruments' own apps
  aren't needed.
  - Ports are chosen by USB VID:PID. A port another process holds is never opened; **Release** hands it back.
  - DPS-150 panel-free mode keeps the supply's own controls usable.
  - The instruments' original apps remain available as a "bridge" backend.
- **Guards in the server** for every client: above 20 V refused (no force path), 5.1 A cap, protection ranges and
  sanity checks. Two-step output ON with a 30 s token and a fresh read-back. OFF always allowed and never queued.
  The 2C23T control gate is off at every server start.
- **Desktop app** (Tauri 2): camera with MP4 recording, pop-out windows, window snapshots, app icon, installed to
  /Applications.
- **Layouts:** All, Focus and Composite views. All fits 1440×900 through 2560 wide. Every control of both
  instruments.
- **Composite (picture-in-picture):** a 1920×1080 canvas with a main source and up to three tiles, presets, and
  snapshot and 30 fps recording. `benchctl view`.
- **Charts:**
  - markers and level lines; agents' range annotations;
  - X/Y cursors with handles, snapping, an editable readout and keyboard control;
  - zoom and pan, with a range strip and mini-map; hold;
  - view V/div separate from the device;
  - export to PNG + CSV.
- **Scope measurements** per channel: Vpp, Vrms, Vavg, Vmax, Vmin, frequency, period, duty ±, rise and fall. Each is
  tagged as the firmware's or computed. They are logged with captures and markers, and written to CSV.
- **Microscope overlays and calibration:**
  - drawing tools (line, caliper, rectangle, circle, angle, text) and mm calibration with mismatch guards;
  - snapshots as clean + annotated PNGs; a scale bar.
- **Agent overlays:** arrows, ellipses, polygons, paths, pins, crosshairs and text, with colour, blink and
  time-to-live; px, normalized or mm units; author colours.
  - Agents can also grab frames, point at things, have windows follow their points, and annotate charts.
- `benchctl`, one CLI for everything, with JSON output and exit codes.
- pty emulators for both instruments; tests run against the emulators only.

## 0.1.0 - 2026-12-24
### Added
- Local server (127.0.0.1:8787) with a LaunchAgent, and a web UI for the DPS-150, the 2C23T and a UVC microscope.
  The instruments went through their own apps' control sockets.
- Sessions in `~/Bench Sessions`: timeline, CSV logs, images, scope captures, video.
- Markdown and HTML report export.
- An agent API for notes, markers and snapshots.
- First power-up checklist panel bound to the session: steps with source references, live readings, copy-only
  supply suggestions.

[Unreleased]: https://github.com/ivg-design/bench-journal/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/ivg-design/bench-journal/releases/tag/v0.3.0
