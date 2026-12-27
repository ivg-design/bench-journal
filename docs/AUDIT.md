# Bench Journal audit

**26 December 2026 · Local macOS build · Base revision `292950f`**

The instrument console has a clear hierarchy. Live readings, the output control and the recording state take
priority over decoration. The main problems were stale state during device or window changes, lost work at
session boundaries, and controls that could move out of reach at small sizes. The review resulted in fixes
across **three high, seven medium and one low priority groups**. Priorities describe the impact before the fixes.

The updated desktop build passed the native window checks on macOS 26.6. Automated instrument tests used serial
emulators. A passing emulator run cannot establish how physical hardware will respond.

## Coverage

The line review covered first-party source, scripts, markup, styles, emulators and tests. Counts include comments
and blank lines. The review also checked packaging, CI, capabilities, entitlements, dependency pins, checklist
data and the relevant documentation against the implementation.

| Area | Files at review start | Lines at review start |
|---|---:|---:|
| Server, drivers and measurement code | 17 | 7,956 |
| Browser UI | 11 | 3,565 |
| CLI | 1 | 999 |
| Desktop shell, waiting page and icon tooling | 4 | 361 |
| Install, launch and uninstall scripts | 4 | 253 |
| Test programs, fixtures and emulators | 28 | 4,939 |
| **Total** | **65** | **18,073** |

The count uses `.py`, `.rs`, `.js`, `.mjs`, `.sh`, `.html` and `.css` plus the two extensionless programs.
It excludes externally maintained libraries and fonts, generated files, dependency internals, build products,
binary assets and the separate logo design studies. Line review and automated path coverage are different
measures. No claim of 100% executed branches is implied.

## Findings and corrections

| Priority | Location | Failure and impact | Correction and verification |
|---|---|---|---|
| High | `server/app.py` · `api_dps_on`, `api_dps_off` · `server/drivers/dps150.py` · `guards.py` | An ON operation could outlive cancellation or changed settings. Incomplete read-back could imply the wrong output state. | Invalidate pending operations on OFF or link changes. Check the deadline, port, setpoints and protections again before the direct write. Request OFF on a mismatch and distinguish an unconfirmed OFF. Exercised cancellation, expiry, missing replies and mismatches. |
| High | `server/app.py` · `_o2_write`, `api_o2_control` · `server/api_body.py` · `bin/benchctl` | Queued commands could survive disabling control. Some invalid values and partial confirmation flags were accepted. | Recheck the control generation under the lock. Reject non-finite values, invalid boolean switches and abbreviated ON confirmation. Tests check refusal status and that no write reached the mock. |
| High | `server/app.py` · recording endpoints · `static/js/core.js`, `cam.js`, `composite.js` | Finishing a session or stopping video while uploads were in flight could truncate or reorder video. | Serialize uploads, verify sequence numbers and await the final chunk. Block ordinary session stop during recording or capture. Tested recording, repeated chunks, shutdown and recovery from an orphaned recording. |
| Medium | `server/drivers/o2c23t.py` · `server/scopemeas.py` · `server/instruments.py` | Scope measurements could refer to a different frame from the saved capture. Invalid device responses could leave stale readings. | Use the captured samples for the journal and export. Check handshake and response formats, apply bridge timeouts and validate generator commands. Covered with PTYs, synthetic signals and mock sockets. |
| Medium | `server/calib.py` · `calapi.py` · `overlays.py` · `static/js/cam.js` | Perspective, a changed camera, or a rejected edit could leave misleading dimensions or an inconsistent overlay. | Correct geometric mapping and scale display, reject degenerate inputs, check frame identity and apply edits atomically. Exercised synthetic calibration targets, camera changes, labels, snapshots and undo. |
| Medium | `server/session.py` · `report.py` · `checklist.py` · `static/js/journal.js` | Project files could be looked up in the wrong folder, events could repeat, and equality could pass a strict limit. Export could disturb unrelated files. | Scope files to the active project, identify events by session and sequence, implement exclusive limits and stage report writes. Tested project switching, repeated exports, preserved files, unit conversion and exact boundaries. |
| Medium | `server/sync.py` · `server/extras.py` · `askpass.py` · `static/js/sync.js` | Failed commits could lose pending work. Excluded files could remain tracked. Removing a CLI login could delete the shared token. Automatic saves could leave stale status. | Retain failed batches, remove excluded paths from the Git index, scope credential removal by method and report Keychain failures. Publish background progress and check CLI login on demand. Verified with a fake Keychain, local Git remotes and simulated GitHub responses. |
| Medium | `static/index.html` · `style.css` · `static/js/core.js`, `charts.js`, `dps.js`, `o2.js` | Disconnected controls retained old state. The compact layout could overflow, hiding controls. Chart navigation and keyboard focus were inconsistent. | Disable writes until current state arrives, preserve OFF access, constrain compact layouts and add labels, focus and state cues. Rechecked keyboard actions, plot bounds, narrow layouts and pop-outs. |
| Medium | `desktop/src-tauri/src/main.rs` · `tauri.conf.json` · `static/js/cam.js` | A covered native window deferred a pop-out and timed out on a snapshot. Instrument-only pop-outs could initialize the microscope. | Keep WebKit processing background requests on supported macOS versions. Restrict camera startup to camera-capable views. Repeated native open, snapshot and close tests for both instruments with the main window behind them. |
| Medium | `scripts/install.sh` · `scripts/uninstall.sh` · `tests/testserver_up.sh` | A resource-only change could leave the old app installed. A failed signature could disrupt replacement. Test helpers needed stronger separation from live state. | Include the icon and packaging inputs in the build fingerprint, verify a staged app, preserve the launcher and check active work. Require isolated test ports and emulator identities. Simulated a signing failure and repeated installation with the same build. |
| Low | `desktop/icon/make_icon.py` · `desktop/dist/` · `static/` · `server/report.py` · README | App, browser, report and documentation artwork differed. | Use the approved Two Pulses delivery throughout. Verify the installed resource, system icon, live assets, offline HTML reports and regenerated screenshots. |

## Verification record

| Check | Result |
|---|---|
| Python suite | **262 passed** in 138.76 seconds, including regression checks for device control, session lifecycle, credential errors and installer rollback. |
| Chrome with PTY instruments and synthetic camera | 136 main workflow checks, 45 calibration, 21 overlay, 24 composite and 4 project sync checks passed. **230 total.** |
| CLI | 15 smoke cases passed. The longer transcript also exercised refusal, offline and invalid command paths. |
| Layout | Checked 1100×700, 1440×900, 1728×1117 and 2560×1440. Additional checks included 640×480 pop-outs and a 390 px wide browser. Small windows allow vertical scrolling. |
| Native desktop | Release build, strict signature verification, existing launcher preserved, local server healthy. Main window snapshots at 3200×2000 and both instrument pop-outs at 2200×1520. The camera stayed off. |
| Artwork | 22 file comparisons matched the delivery, including the built and installed ICNS and desktop shortcut. Seven assets matched over HTTP. Two standalone reports contained the correct embedded masthead. macOS returned the new notebook icon. |
| Source checks | Python compilation and package consistency, JavaScript and shell syntax, Rust release compilation, and whitespace checks passed. |

The full checks can be repeated using [the development instructions](../CONTRIBUTING.md) and the
[emulator smoke script](../tests/ci_smoke.sh). Run each browser suite against a fresh isolated test server.
The visible reference images in the [README](../README.md) use generated inputs.

## Remaining verification

- **Physical equipment.** No real power supply, oscilloscope, vendor bridge or microscope was operated.
  Verify supported firmware replies on a controlled bench before relying on the direct drivers. The DPS protocol
  has no request identifier for distinguishing every delayed reply. The direct 2C23T expects valid version and
  generator replies and complete traces.
- **Measurements.** Two cameras with identical labels and resolution may be indistinguishable. Recheck a known
  length after changing cameras, optics or working distance. The synthetic tests do not establish real accuracy.
- **Project sync.** Live GitHub sign-in, real Keychain changes and Git LFS transfers remain untested. Token projects
  share one Keychain entry. Exclusions leave previous Git history intact, and reports may contain copies of images.
- **Desktop support.** The local app is ad-hoc signed. Notarization, other architectures and older macOS versions
  were outside this run. The WebKit background setting applies on macOS 14 and newer and can increase background
  activity. Keep the window visible on older systems when requesting a window response.
