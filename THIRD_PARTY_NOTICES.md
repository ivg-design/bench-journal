# Third-party notices

Bench Journal is MIT-licensed (see LICENSE). It includes or builds on the following.

## Included in this repository

### uPlot 1.6.31 — `static/vendor/uPlot.iife.min.js`, `static/vendor/uPlot.min.css`
MIT License, Copyright (c) 2022 Leon Sorokin. Full text: `static/vendor/LICENSE`.

### Geist and Geist Mono — `static/vendor/fonts/`
SIL Open Font License 1.1, Copyright (c) 2023 Vercel, in collaboration with basement.studio.
Full text: `static/vendor/fonts/GEIST-LICENSE.txt`.

### Open2C23T Studio — portions of `server/drivers/o2c23t.py` and `tests/emulators/o2c23t_emu.py`
The 2C23T driver and its test emulator follow the client code of Open2C23T Studio
(https://github.com/Daddelgreis74/Open2C23T-Oscilloscope): its line parsing (`src/renderer/cdc_meta.js`,
`src/renderer/app.js`), sample scaling and waveform measurements (`src/renderer/scope_math.js`), output path rules
(`src/storage_safety.js`), USB id (`src/serial_ports.js`), and the commands and value limits its desktop and
Android clients send. The Python code is a port written for Bench Journal; the notice below covers the parts
that follow that client.

```
MIT License

Copyright (c) 2026 Daddelgreis74

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Protocol sources (facts only, no code included)

- **FNIRSI DPS-150:** the protocol documentation by cho45 (fnirsi-dps-150), philipp-iot (fnirsi_protocol) and
  xdevapp (dps-150). The Python driver in `server/drivers/dps150.py` is written from the documented protocol
  facts summarised in `docs/PROTOCOLS.md`. No code from GPL-licensed DPS-150 projects is included.
- **OpenScope firmware (GPL-3.0)** for the 2C23T. No firmware code is included, and Bench Journal never flashes
  or updates firmware. The driver and the emulator follow the Open2C23T Studio client above and the OpenScope
  README. A few facts about the device's behaviour were learned from reading the firmware source, not from its
  documentation or from that client:
  - that `$MODE` is sent only on a change;
  - that the device takes one command per USB packet;
  - the reply rules of the test emulator.

  `docs/PROTOCOLS.md` marks each of them.

## Installed at setup time (not included here)

Python packages from `requirements.lock`, each under its own license: aiohttp (Apache-2.0), matplotlib
(Matplotlib License, PSF-based), Pillow (MIT-CMU), pyserial (BSD-3-Clause), keyring (MIT), NumPy (BSD-3-Clause),
SciPy (BSD-3-Clause), opencv-python-headless (Apache-2.0; OpenCV itself Apache-2.0), pytest (MIT).

The desktop shell is built with Tauri 2 (MIT or Apache-2.0) and objc2 (MIT); Cargo fetches these and their
dependencies at build time.
