<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/logo-on-dark.svg">
  <img src="docs/images/logo-on-light.svg" alt="Bench Journal" height="70">
</picture>

A bench app for macOS. It puts a **FNIRSI DPS-150** power supply, a **FNIRSI 2C23T** scope/meter/generator
(running the OpenScope firmware) and a **USB microscope** in one window. Everything you do at the bench is
recorded as a session journal: setpoints, readings, waveforms, snapshots, measurements and notes. AI agents and
scripts can work alongside you through a local API and a CLI.

![All three instruments in one window](docs/images/all.png)

- **One window, three instruments.** Every control of both instruments, with no vendor app needed. Three views:
  All (fits a laptop screen), Focus (one instrument large) and Composite (picture-in-picture for recording).
- **Safe by default.** Supply guards live in the server, so the UI, the CLI and agents get the same checks:
  - no more than 20 V and 5.1 A;
  - two-step output ON with a fresh read-back;
  - OFF is always available.
- **Charts that measure.** Markers, X/Y cursors, zoom with a mini-map, and per-channel scope measurements, each
  tagged as the device's own or computed from the waveform.
- **Remote 2C23T.** A [Linux bench PC](docs/BENCH-PC.md) can stream the scope and import its LCD
  screenshots over SSH without forwarding or remounting USB storage.
- **Microscope with real dimensions.** Calibrate with a grid, a ruler or two points, then measure lines, circles,
  angles and areas in mm with an uncertainty. If the camera or resolution changes, sizes fall back to pixels with a
  warning. Recheck the calibration after changing optics or swapping identical cameras.
- **Sessions you can share.** Each session is a folder with CSV logs, images, captures and video, plus a Markdown/HTML
  report. Sync each project to its own GitHub repository or give it a named branch in a shared repository.
- **Agents as lab partners.** An agent can read the instruments, grab a microscope frame, point at a solder joint
  with a blinking arrow, put markers on a chart and write notes. Every action carries its name.

## Screenshots
| | |
|---|---|
| ![Scope with cursors and measurements](docs/images/scope.png) | ![Microscope with measurements and an agent's pointer](docs/images/microscope.png) |
| **Scope:** X/Y cursors, zoom with a mini-map, and per-channel measurements. | **Microscope:** measurements in mm with their uncertainty, and an agent's arrow. |
| ![Ruler calibration with the detected ticks](docs/images/calibration.png) | ![Composite picture](docs/images/composite.png) |
| **Calibration:** the ruler's ticks are found automatically; a loupe helps with picking. | **Composite:** one 1920×1080 picture for snapshots and recording. |

Every screenshot comes from the built-in instrument emulators and a synthetic camera frame
(`tests/make_screenshots.mjs`); no real hardware or camera is involved.

## Requirements
- macOS 13 or newer (Apple silicon or Intel), Python 3.12+.
- For the desktop app: Rust (pinned in `desktop/rust-toolchain.toml`) and Node 18+. The server and web UI also
  work without it, in Chrome or Safari at http://127.0.0.1:8787.
- Instruments:
  - FNIRSI DPS-150, connected by its micro-USB data port.
  - FNIRSI 2C23T with OpenScope firmware.
  - Any UVC camera; an HDMI microscope works through an HDMI-to-USB capture dongle.

## Install
```sh
git clone https://github.com/ivg-design/bench-journal.git
cd bench-journal
scripts/install.sh            # Python environment, the desktop app, and the server as a LaunchAgent (127.0.0.1 only)
```
Then open **Bench Journal** from /Applications. macOS asks for camera access the first time you start the
microscope.

- **Without Rust:** take the app from the release DMG, drag it to /Applications, then run `scripts/install.sh`. The
  DMG is built for Apple silicon. Or run `scripts/install.sh --server-only` and use http://127.0.0.1:8787 in a
  browser.
- **Gatekeeper:** the DMG's app is ad-hoc signed, not notarized. macOS will say it "cannot be opened because Apple
  cannot check it". Right-click the app, choose **Open**, then **Open** again. Or run
  `xattr -dr com.apple.quarantine "/Applications/Bench Journal.app"`.
- **Login Items:** the server starts at login. macOS shows one "background item added" notification, and lists it
  as **Bench Journal** in System Settings › General › Login Items. To get that name, the installer adds a small
  launcher to the installed app and signs the app again (ad hoc). With `--server-only` the item is listed as
  "python".
- **Updating from source.** Finish recordings, stop the session, release both instruments and quit the desktop app.
  Run `scripts/install.sh --build` to rebuild the shell and icons. The installer verifies a staged copy before
  replacing the app. An unchanged build only needs a server restart.
- **Your own launcher:** if you start your background services through a launcher you signed yourself, so that
  macOS groups them under it in Login Items, run `BJ_LAUNCH_WRAPPER=/path/to/executable scripts/install.sh`. The
  server is then started through that executable, which must run the arguments it is given. A wrapper that is
  already in the LaunchAgent file is kept on later installs; `BJ_LAUNCH_WRAPPER=` (empty) removes it.

`scripts/uninstall.sh` removes the LaunchAgent and the app, and keeps your sessions and settings.

## Use
1. Plug in the instruments and press **Connect** on each panel. Ports are found by USB ID; a port another program
   holds is never taken.
2. **Start session**, then work. The direct meter driver logs each received reading. DPS readings are logged at about 2 Hz. Snapshots, captures, markers, measurements
   and notes go into the timeline (`J`).
3. **Export** writes a report next to your sessions.

Keys: `0` All · `1` DPS · `2` 2C23T · `3` microscope · `4` composite · `J` journal · `H` hold chart ·
`M` marker · ⌘Z undo.
The [user guide](docs/USER-GUIDE.md) covers every panel.

## For agents and scripts
```sh
bin/benchctl status
bin/benchctl meter scope measure
bin/benchctl scope frame -o now.png
bin/benchctl --author reviewer scope point --x 0.42 --y 0.31 --label "cold joint?" --ttl 20
bin/benchctl note "ripple 38 mV p-p at 5.10 V"
```
Read the [agent guide](docs/AGENT-GUIDE.md) first. Then see the [CLI reference](docs/CLI.md) and the
[HTTP API](docs/API.md).

## Check the instruments

When no session is running, open **Journal → Checklist → Start instrument checks**. This starts a
[14-step functional check](checklist/instrument-checks.md) for the multimeter, signal generator, both
oscilloscope channels and the DPS-150. It leaves all output decisions to the person at the bench.
The microscope is optional and stays out of this check. The next ordinary session uses your usual checklist.

## Documentation
| | |
|---|---|
| [User guide](docs/USER-GUIDE.md) | every panel, sessions, checklist, projects and sync, configuration |
| [Calibration](docs/CALIBRATION.md) | microscope calibration methods, accuracy, uncertainty |
| [Agent guide](docs/AGENT-GUIDE.md) | how agents should use the bench |
| [CLI](docs/CLI.md) · [API](docs/API.md) | `benchctl` and HTTP/WebSocket reference |
| [Audit](docs/AUDIT.md) | review scope, fixes, test results and remaining hardware checks |
| [Architecture](docs/ARCHITECTURE.md) | how the pieces fit, files on disk |
| [Protocols](docs/PROTOCOLS.md) | DPS-150 and 2C23T USB protocols, with credits |
| [DPS-150 driver](docs/DRIVER-DPS150.md) · [2C23T driver](docs/DRIVER-2C23T.md) | driver notes and test results |

## Development
```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m pytest -q          # drivers on pty emulators, guards, calibration, overlays, sync (local repos, mocked GitHub)
tests/ci_smoke.sh                      # server + benchctl against the emulators
```
The browser end-to-end tests (`tests/e2e*.mjs`) need Chrome and `npm ci` in `tests/node`. They use a fake camera
and the emulators. **No test ever opens a real instrument port.** See [CONTRIBUTING.md](CONTRIBUTING.md).

## Safety
Bench Journal drives a real power supply. The guards are described in [SECURITY.md](SECURITY.md); they are a safety
net, not a substitute for your own limits. The server listens on 127.0.0.1 only and has no authentication. Don't
expose it to a network.

## License
MIT, © 2026 IVG Design. Bench Journal builds on others' work: Open2C23T Studio (MIT), uPlot (MIT), the Geist fonts
(OFL), and the DPS-150 protocol documentation by cho45, philipp-iot and xdevapp. Details are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Not affiliated with FNIRSI.
