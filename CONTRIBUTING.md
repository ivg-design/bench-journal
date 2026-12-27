# Contributing

Issues and pull requests are welcome.

## Setup
Use Python 3.12 or newer with the pinned dependencies.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.lock
.venv/bin/python -m pytest -q
```
The desktop shell needs Rust (the version in `desktop/rust-toolchain.toml`) and Node; see docs/ARCHITECTURE.md.

The browser suites (`tests/e2e*.mjs`) need Chrome and `npm ci` in `tests/node`; set `CHROME` to use another
Chrome or Chromium binary. Start a fresh test server for each one with `tests/testserver_up.sh` (port 8788, pty
emulators), then run for example `node tests/e2e2.mjs`. `node tests/make_screenshots.mjs` regenerates
`docs/images/` from the emulators and a synthetic camera frame. The project sync suite uses a fresh local
repository and intercepts the GitHub CLI status request in Chrome.

## Instrument regression tests

On macOS, run `.venv/bin/python -m pytest -q tests/test_bench_workflow.py` for one camera-free session
through the HTTP API and both direct serial drivers. The fixture creates its own pair of PTYs and refuses
other devices. It checks DPS confirmation, current limiting and OFF, DMM mode, generator control, both scope
traces, saved samples and shutdown. The emulators have independent synthetic sources. They do not simulate
an electrical connection. For the checklist UI, run `node tests/e2e_instruments.mjs` on a fresh emulator
server as described above. To check scope controls during changing measurements, run
`node tests/e2e_scope_layout.mjs http://127.0.0.1:8788` against a fresh emulator server.
An optional second argument names an existing directory for screenshots at each window size.
Run `node tests/e2e_control_sizes.mjs http://127.0.0.1:8788` to check control heights across
the app, connection badge layout and access to Output Off. The test uses a read-only emulator tab.
The shared control height is `--control-h` in `static/style.css`.
Physical observations belong in a separate session.

## Rules
- **Tests never touch real hardware.** Use the pty emulators in `tests/emulators/` and mocks. Driver tests must
  refuse to run if they would open a real `/dev/cu.*` port.
- **Keep the supply guards in the server** (`server/guards.py`). Don't add a path that bypasses them, and don't
  add an override: more than 20 V or 5.1 A is always refused.
- **Licensing.** Contributions are MIT. Don't copy code from GPL projects (including DPS-150 tools and the OpenScope
  firmware); protocol facts with attribution are fine. Add any new third-party file to THIRD_PARTY_NOTICES.md.
- **No personal data** in code, tests, fixtures or screenshots: no usernames, home paths, IPs, hostnames or tokens.
  Screenshots come from the emulators and a fake camera.
- Python: standard library style, 4 spaces, 120 columns. JS uses classic scripts loaded in order with a shared `BJ` object. There is no build step.
- For each app change, bump the version and update `CHANGELOG.md` in the same commit. Run
  `python3 scripts/bump_version.py X.Y.Z "What changed for the user"` with the next numeric version.
  Use a patch for fixes and a minor version for features. Edit the dated entry to group added, changed
  and fixed behavior. Run `.venv/bin/python -m pytest -q tests/test_version.py`.
  CI also compares application changes with the previous push or pull request base.
