# Direct 2C23T driver (`server/drivers/o2c23t.py`)

This driver talks to the FNIRSI 2C23T running OpenScope over its USB CDC text protocol, so no other app is
needed. Its replies have the same shape as the bridge backend (`instruments.O2C23T`), so the server can swap
the two.

**Where the protocol knowledge comes from.** [PROTOCOLS.md](PROTOCOLS.md) lists every line and command with its
source. In short:

- **Open2C23T Studio's client code (MIT):** line formats, sample scaling, the commands the client sends and their
  value limits, key names, DMM functions, waveform numbers, the USB id and the output path rules.
- **The OpenScope README:** `VER?`, `UPD?`, `SCOPE:FREQ?`, `GEN:DUTY`.
- **The OpenScope firmware source (GPL), as facts about the device's behaviour only:**
  - that `$MODE` is sent only when the mode changes;
  - that the device takes one command per USB packet.

  No firmware code is included. This driver was not written clean-room: the firmware source was open while it was
  written.

```python
from drivers.o2c23t import O2C23TDirect
drv = O2C23TDirect(on_event=cb)      # cb(dict), sync or async; called on the event loop
await drv.connect(port=None)          # auto-select by USB 2E3C:5720, or an explicit /dev/cu.* (ptys for tests)
drv.info()                            # {"mode":"direct","connected","port","usb_id","emulator"}
await drv.call({"cmd": "status"})     # ping status dmm scope mode key gen query dmmset scopeset
await drv.release()
```

Events: `{"type":"mode","value":"SCOPE"}` (only when the device's announced mode changes),
`{"type":"screen_saved","port","at"}` (unclaimed save confirmation with host receipt time),
`{"type":"connected","port"}` and `{"type":"disconnected","port","message"}` (read error, unplug or two failed liveness probes).

## Connect

- **No port given:** the driver lists ports with pyserial `list_ports`, which uses IOKit and opens nothing. If no listed port has a VID/PID, it falls back to `ioreg -l -w0 -r -c IOUSBHostDevice`. Only `2E3C:5720` on a `/dev/cu.*` name counts. One match → use it (through a USB-over-network tool it looks the same, for example `/dev/cu.usbmodemXXXX`); none → `no_device`; several → `ambiguous` (with `candidates`).
- **Explicit port:** it must be a listed `2E3C:5720` `/dev/cu.*` port, otherwise `not_2c23t`. The only exception is a `/dev/ttys*` pty (the emulator), which is reported as `emulator`/`simulated` true.
- **Held port:** before opening, the driver runs `lsof -t` on the port and its `/dev/tty.*` twin. If another process holds either, it returns `{"ok":false,"error":"held","held_by":"<process name> (pid N)","pids":[…],"message":"… is held by …; close it or press Retry"}` and does not open the port. It never fights for it.
- **Open:** 115200 8N1, as Open2C23T Studio's `src/serial_manager.js` opens it. Lines go out as `CMD\n`; replies split on CR/LF. The port is locked with pyserial `exclusive=True` (flock, like node-serialport's lock) and with `TIOCEXCL`.
- **After open:** the driver sends `VER?` and `GEN:?`, as the Open2C23T client does.
- **I/O:** a daemon reader thread parses each line and keeps the latest telemetry. Read-back waiters are resolved on the event loop. Writes run in `asyncio.to_thread`, at least 30 ms apart, because the device takes one command per USB packet (a fact from the firmware source).

## Guards

- `KEY_NAMES` are the names the Open2C23T client sends: 14 keys and 7 long presses (anything else → `bad_key`). The device's other labels for the same keys (F1, CURSOR, TRIGGER, PRM, MEAS, PLAY) are not accepted. `MODES` and `DMM_FUNCS` are checked against their lists. Generator ranges: freq 1..2 000 000 Hz, amp 0.1..3.3 V (tenths), duty 1..99 %, sweep 0..2 / 1..9999 ms / 1..2 MHz ×2, fm 0..1 / 0..2 / 1..10 Hz. A refused request sends nothing.
- `gen offset` → `{"ok":false,"error":"unsupported","message":"the OpenScope firmware has no generator offset command"}`.
- The dedicated `save_device_screen()` method sends only `SHOT` over the existing port. The generic command interface remains restricted. `raw`/`devshot`/`screenshot`/`log`/`flash`/`update` → `unsupported`, and nothing is sent.
- Output files must end in `.png`/`.csv`, and their parent directory must exist. Nothing is written under `/Volumes` (by realpath), and names containing `F2C23T` are refused (`bad_path`).
- Write commands (`mode key gen query dmmset scopeset`) run one at a time, in order.

## Behaviour notes

- **Generator display.** In GEN mode, status refreshes `GEN:?` and `GEN:DUTY:?` about once per second
  when the command queue is free. Missing replies back off. Settings older than three seconds or from
  before the latest mode announcement are unavailable to the GEN display. A `$GEN` reply by itself
  does not identify the current screen, since the firmware answers this query in other modes.
- **DMM changes:** the direct driver forwards each received reading to the journal and WebSocket clients.
  Some firmware sends changes only and leaves the optional switch query unanswered. Missing switch state
  is shown as unknown. Background status queries back off independently of explicit control requests.
- **Continuity:** OpenScope v2026.12.10 on HW4.0 can report `DIODE` after selecting `CONT`. A fresh, successful
  reading in that combined mode can confirm the request. The driver preserves the reported function and unit.
- **`mode` when already in that mode:** the device sends `$MODE` only on a real change (a fact from the firmware source), so a request for the current mode gets no reply. The driver accepts it if the announced mode, or a data stream less than 1.5 s old, already shows that mode. The reply then includes `"already": true`.
- **`hold` / `rel` toggle:** the device is always told `1` or `0`. For a toggle the driver first asks `DMM:?` and sends the opposite of the reported state.
- **`dmm` with `watch: N`:** one reply, `{"readings": N, "items": [...]}`, capped at 100.
- **Timebase and V/div** use the client's step commands (`SCOPE:TB:+/-`, `SCOPE:CH<n>:+/-`). `scopeset tb 1ms` or `vdiv 1 500mV` steps until the label in `$SCOPE` matches. The reply includes `sent`, `steps` and `value`. The driver refuses unsupported settings where stepping stops or jumps over them. Supply units with each value.
- **Scope readback** uses fresh `$SCOPE` frames for timebase, V/div, run and enable flags when `$SCOPESTATE` is absent. In this case `scope_state` remains null and `settings` contains the observed fields. Trigger, coupling, Single and Auto require extended status. [OpenScope v2026.12.10](https://github.com/rosenrot00/OpenScope-2C23T/blob/c50965ea6af3f08c8894e7579019f2cb20b060b0/src/ui.c#L11504-L11568) streams a 300-point viewport and separate instrument readouts. Peak-to-peak measurements over a longer acquisition can differ from the visible samples.
- **`gen wave 0`** is accepted (sine).
- **Argument checks before any I/O:** arguments are checked before anything is sent. An empty string is a `range` error.
- **`status.app`:** `{"name":"Bench Journal direct","mode":"direct","simulated","test_port","port_held"}`. There is no `socket`. `logging` is always null because the driver has no `log` command.
- **`connect` replies:** `connect`/`release` have their own replies: `{"ok","cmd":"connect",…info,"firmware"}` or an error with `no_device`/`ambiguous`/`not_2c23t`/`held`/`open_failed`/`busy`.
- **Scope PNG:** drawn with matplotlib's Agg canvas (no global backend change): 1200×800, a 12×8 division grid and 20000/754 counts per division (Open2C23T Studio's scaling). The title reads "2C23T (Bench Journal direct)".
- **Number rounding:** halves round up, as JavaScript's `Math.round` does in the Open2C23T client (`js_round`), for volts and CSV values.

## Emulator (`tests/emulators/o2c23t_emu.py`)

Written for these tests. Its line formats are the ones the Open2C23T client parses. Its reply rules follow the
OpenScope firmware and were learned from reading the firmware source (facts only, no firmware code):

- `$MODE` only on a real change, and `MODE:SETTINGS` is accepted.
- `GEN:?` → `$GEN` + `$GENMOD`. `GEN:DUTY` → `$GEN` + `$DUTY`. `GEN:SWEEP`/`GEN:FM` → `$GENMOD`, with range checks. The generator only runs outside DMM mode.
- `$DMMSTATE` carries the REL reference only while REL is on.
- `SCOPE:*` arguments are range-checked. Timebase and V/div change in steps only; the emulator has its own 1-2-5 ladders for them, which the driver never sees.
- `DMM:HOLD` and `DMM:REL` take an explicit `1` or `0` only.

Standalone: `python3 -I tests/emulators/o2c23t_emu.py transcript.log` prints the pty path on its first line. Importable: `proc, path = start(log)` / `stop(proc)`. It streams `$DMM` in DMM mode, and `$SCOPE` + `$WAVE` in scope mode (CH1: 1 V sine; CH2: 0.5 V square when enabled). Every received line goes to the transcript as `HH:MM:SS RX <line>`.

## Tests

`tests/test_o2c23t_driver.py`. An autouse guard aborts the run (`pytest.exit`) if the driver ever tries to open a non-`/dev/ttys*` path. Port listing is stubbed to raise, so tests never enumerate or open a real port. KEY/mode/gen writes only ever go to the emulator. The held-port test holds the emulator's pty from a second process.

```
$ .venv/bin/python -m pytest tests/test_o2c23t_driver.py -q -rA -p no:warnings
PASSED tests/test_o2c23t_driver.py::test_not_connected_and_ping
PASSED tests/test_o2c23t_driver.py::test_connect_status_shape
PASSED tests/test_o2c23t_driver.py::test_dmm_reading
PASSED tests/test_o2c23t_driver.py::test_mode_switch_confirmed
PASSED tests/test_o2c23t_driver.py::test_dmmset_func_hold_rel
PASSED tests/test_o2c23t_driver.py::test_scopeset_run_stop_single_auto
PASSED tests/test_o2c23t_driver.py::test_scopeset_tb_vdiv
PASSED tests/test_o2c23t_driver.py::test_scopeset_coup_ch_trig
PASSED tests/test_o2c23t_driver.py::test_scope_channels_volts_scaling
PASSED tests/test_o2c23t_driver.py::test_scope_needs_data
PASSED tests/test_o2c23t_driver.py::test_scope_csv_png_and_path_guards
PASSED tests/test_o2c23t_driver.py::test_gen_set_run_stop
PASSED tests/test_o2c23t_driver.py::test_gen_refusals_and_offset
PASSED tests/test_o2c23t_driver.py::test_gen_run_in_dmm_mode_reads_back_stopped
PASSED tests/test_o2c23t_driver.py::test_keys
PASSED tests/test_o2c23t_driver.py::test_query_and_no_raw
PASSED tests/test_o2c23t_driver.py::test_writes_are_serialized
PASSED tests/test_o2c23t_driver.py::test_held_port_refused_then_retry
PASSED tests/test_o2c23t_driver.py::test_driver_holds_port_exclusively
PASSED tests/test_o2c23t_driver.py::test_release_and_disconnect_event
PASSED tests/test_o2c23t_driver.py::test_explicit_port_must_be_2c23t
PASSED tests/test_o2c23t_driver.py::test_select_port_pure
PASSED tests/test_o2c23t_driver.py::test_parse_ioreg
PASSED tests/test_o2c23t_driver.py::test_scope_math_helpers
24 passed in 21.11s
```

The suite passed in 4 consecutive runs. Without `-p no:warnings`, pytest-asyncio prints one config deprecation warning (`asyncio_default_fixture_loop_scope` unset). There is no pytest config file here to set it.

## Untested: needs the real device

- **Auto-selection through a USB-over-network tool:** that pyserial `list_ports` reports VID/PID for such a node. The `ioreg` fallback is only tested against a hand-written sample.
- **`lsof` with another program holding the port** (for example Open2C23T Studio): that it sees the holder, and the name `ps` gives for `held_by`.
- **TIOCEXCL / flock on the real CDC node:** macOS ptys ignore TIOCEXCL, so the tests only prove the flock.
- **`$DMM` function names for every `dmmset func`:** for example, whether DCMA and ACMA frames report those names. `dmmset func` waits for that name.
- **Timing:** the 30 ms write gap and the 120/150 ms settle delays for single, hold and rel on real firmware. Also whether `$WAVE` frames arrive whole at 115200 over a USB-over-network link.
- **Unplug detection:** the `disconnected` event on a real unplug or a network drop.
