# Direct DPS-150 driver (`server/drivers/dps150.py`)

**Clean-room note.** This driver, its emulator (`tests/emulators/dps150_emu.py`) and its tests
(`tests/test_dps150_driver.py`) were written from the facts in `docs/PROTOCOLS.md` (DPS-150 section) and
Bench Journal's interface contract only. While writing them, no other DPS-150 implementation was read,
searched or consulted, including the GPL-3.0 DPS-150 Control app and any copy or patch of it. The house
style (layout, port-selection helpers, held-port check, test safety fixture) follows Bench Journal's own
MIT 2C23T driver (`server/drivers/o2c23t.py`, `tests/test_o2c23t_driver.py`); guard codes and messages follow
`server/guards.py`.

The driver talks to the FNIRSI DPS-150 over USB CDC-ACM (its micro-USB data port) so the server doesn't need
the DPS-150 Control app's socket. Its replies have the bridge's shape, so the server can swap the two
(`extras.make_backend`).

```python
from drivers.dps150 import DPS150Direct
drv = DPS150Direct(panel_free=True, on_event=cb)  # cb(dict), sync or async, called on the event loop
await drv.connect(port=None)       # auto-select by USB 2E3C:5740, or an explicit /dev/cu.* (ptys for tests)
drv.info()                         # {"mode":"direct","connected","port","panel_free","usb_id","emulator"}
await drv.call({"cmd": "status"})  # ping status set on off ovp ocp protect preset_save metering brightness volume
await drv.set_panel_free(False)
await drv.release()                # closes session + port; output left as it is
```

## Protocol use

- Frames `F1 CMD REG LEN DATA CHK` out and `F0 A1 REG LEN DATA CHK` in, where `CHK = (REG + LEN + ΣDATA) & 0xFF`.
  The parser resyncs on a stray byte and drops frames with a bad checksum.
- GET is `F1 A1 reg 01 00 chk`. SET (`B1`) carries a little-endian float32 or a u8. Session open/close is
  `C1 1/0`, and baud select `B0 05` is sent once, right after the first session opens at connect.
- Frames go out at least 50 ms apart. They are written from worker threads (`asyncio.to_thread`) under a
  thread lock, and a daemon reader thread parses replies and hands them to the event loop.
- A **status** is always a fresh read. The driver registers a waiter, sends `GET FF`, and uses the first
  139-byte dump that arrives after the request (wait 0.6 s, one retry, then `timeout`). Pushed telemetry
  (`C0/C3/C4/E2/E3/D9/DA`) only updates `drv.live` and is never used for status.
- The 139-byte dump is decoded at the offsets in PROTOCOLS.md (`parse_dump`, covered by a test built from
  the documented offsets). Mode 1 is CV and 0 is CC. Protection codes 0–6 map to OK, OVP, OCP, OPP, OTP, LVP and REP.
- **Writes are confirmed.** After a SET, the driver re-requests the dump every 0.5 s until the device
  reports the value (tolerance 0.5 mV/mA, which covers float32 rounding), with a 4 s limit. If the values
  never match, the driver returns `readback_mismatch`, naming each unconfirmed field with what was written
  and what was read. If no dump arrives at all, it returns `timeout`.

## Commands and replies

All replies are `{"ok":true,"cmd":…}` or `{"ok":false,"cmd":…,"error":…,"message":…}`, with numbers rounded to 4 decimals.

| cmd | does | reply |
|---|---|---|
| `ping` | nothing on the wire | `app:"bench-journal"`, `driver:"dps150-direct"`, + `info()` |
| `status` | fresh dump | `status:{vin vset iset vout iout pout mode output protection temp vmax imax ovp ocp opp otp lvp presets metering ah wh brightness volume model fw port emulator connected usb_id is_dps150_usb_id charging}` |
| `set {v?,i?}` | writes C1/C2 only, never the output | `vset iset output` |
| `on` | fresh dump; guards on the device's OWN setpoints; refuses if protection ≠ OK; DB=1; confirm | `vset iset output:"RUN" readback:"fresh device dump, same request"` |
| `off` | DB=0 immediately (not queued); confirm | `vset iset output:"STOP"` |
| `ovp/ocp {value}` | D1/D2; confirm | `ovp ocp` |
| `protect {which,value}` | D1–D5; confirm | `protections:{ovp ocp opp otp lvp}` |
| `preset_save {n,v,i}` | two preset registers (C5 + 2(n−1), +1); confirm | `presets:[{n,v,i}×6]` |
| `metering {on}` | D8; confirm | `metering ah wh` |
| `brightness/volume {value}` | D6/D7; confirm | `brightness volume` |

If `on` sees a protection trip while it is confirming, it answers `protection` and does not wait out the 4 s.

## Guards

They are checked before anything is sent, so a refused request writes nothing. Codes and messages match
`server/guards.py`, and a test compares the two.

- V > 20.0 → `guard_v` "V %.3f > 20.0 V: always refused". There is no override, in the driver or anywhere else.
- I > 5.1 → `guard_i` "I %.3f > 5.1 A refused", always.
- Negative, NaN, inf or non-numeric values → `range` "V must be ≥ 0" / "I must be ≥ 0".
- Outside the device's 0–30 V / 0–5.1 A → `limit`. The two guards above refuse first, so this is a second line only.
- Each protection threshold must be in (0, hi], with hi = OVP 32, OCP 5.5, OPP 160, OTP 100, LVP 30 → `range` "<which> must be in (0, <hi>]".
- Preset n outside 1..6 → `bad_request` "preset_save needs n = 1..6". Preset V/I go through the setpoint guards.
- Brightness must be an integer in 1..10 and volume in 0..10 → `range` "<what> must be in <lo>...<hi>". A non-integer value → `bad_request`.
- Commands while disconnected → `not_connected`. `off` is always allowed while connected.

## Sessions (panel-free)

- `panel_free=True` (the default): the driver opens the protocol session (`C1 01`) only for each exchange
  and closes it (`C1 00`) afterwards, so the supply's knob and buttons work between exchanges.
- Sessions are reference-counted, so an `off` that runs during another command's exchange shares its open
  session and the session closes after the last user. A status exchange takes about 0.15–0.3 s, short enough
  for the server's ~2 Hz poll.
- `panel_free=False` holds one session for the whole connection. Pushed telemetry and pushed DB/DC changes
  then arrive continuously. `set_panel_free` switches between the two modes live.
- `release()` closes the session and the port. It does not touch the output.

## Events

- `{"type":"protection","value":"OVP",…}` is emitted when the protection state becomes non-OK. It is
  detected from a dump or a pushed `DC`, and includes vout, iout, vset, iset and output when it comes from a dump.
- `{"type":"output","value":"RUN"|"STOP"}` is emitted when the output changes without the driver asking:
  a front-panel press, or a trip. A change that matches the driver's own on/off within 5 s is not an event.
- `{"type":"lost","message":…}` is emitted on a read or write I/O error. The driver then reports itself
  disconnected. `{"type":"connected","port"}` is emitted after connecting.

In panel-free mode, a change made on the panel shows up at the next exchange, which is the server's next status poll.

## Port selection and held ports

- `pick_dps150_port([(device, vid, pid)])` is a pure function. It returns `("one", path)`, `("none", None)` or
  `("ambiguous", [paths])` and counts only `2E3C:5740` ports on `/dev/cu.*` names.
- `list_serial_ports()` uses pyserial `list_ports`, which reads IOKit and opens nothing. Its fallback is
  `ioreg -l -w0 -r -c IOUSBHostDevice` (`parse_ioreg`).
- An explicit port must be a listed `2E3C:5740` `/dev/cu.*` port, otherwise the driver returns `not_dps150`.
  `/dev/ttys*` ptys are the exception: they are accepted as emulators (`emulator:true`, `usb_id:null`).
- Before opening, the driver runs `lsof -t` on the port and its `/dev/tty.*` twin. If another process holds
  either, it returns `{"error":"held","message":"held by <name> (pid N); close it or press Retry","held_by":{"pid","name"},"port"}` and never opens the port.
- The port is opened at 115200 8N1 with no flow control, with pyserial `exclusive=True` (flock) plus `TIOCEXCL`.

## Emulator (`tests/emulators/dps150_emu.py`)

`python3 -I dps150_emu.py [transcript.log] [--load OHMS]` prints the pty path on its first stdout line.
`start_emulator(transcript=None, load_ohms=10.0)` returns `(path, emu)` and runs the emulator in a thread
of the calling process, so tests can read its state directly. The emulator:

- implements the device side of the protocol: it answers every GET (including the 139-byte dump and
  "DPS-150" / "V1.0" / "V1.2 (pty-emu)") and applies SETs.
- does not answer and ignores SETs while no session is open.
- simulates a resistive load: CV until the current limit, then CC.
- pushes C0/C3/C4/E2/E3 every 500 ms while a session is open, D9/DA while metering and on, and DB/DC/DD whenever they change.
- trips OVP, OCP and OPP on the measured output and switches the output off.
- locks the front panel (`panel_output()` returns False) while a session is open.
- has test helpers `dial`, `set_load`, `set_protection` and `state`, and test flags `ignore_sets` (True or a set of registers) and `mute`.
- writes every RX and TX frame to the transcript as hex.

## Tests

`tests/test_dps150_driver.py` uses pytest-asyncio and runs against the pty emulator only. An autouse
fixture aborts the run (`pytest.exit`, code 99) if the driver's `_open` or pyserial's `Serial.open` is
about to open anything other than `/dev/ttys*`. Port listing is stubbed to raise.

The tests cover:

- documented frame bytes and the dump offsets
- the connect sequence and the exact status shape, and that status is a fresh dump
- set with read-back, and that set never touches the output
- every setpoint guard, with nothing sent for a refused request, and parity with `server/guards.py`
- protect ranges and writes, presets, brightness, volume and metering
- on and off, CV→CC
- on refused for an active protection and for a >20 V or >5.1 A setpoint dialled on the device
- off answered in under 1.5 s while a `set` is stuck waiting for confirmation
- `readback_mismatch` and `timeout`
- OVP, OCP and OPP trips → events
- a front-panel output change → event
- a pushed change → event
- the lost event
- panel-free open/close per call, and panel_free False keeping one session
- release leaving the output on
- the pure port-selection function, `parse_ioreg`, and no_device / ambiguous / not_dps150 without opening anything
- the held-port refusal (a second process holds the pty) followed by Retry
- the exclusive lock
- the standalone emulator printing its pty

Not covered, because there is no hardware here: a real DPS-150. The facts PROTOCOLS.md lists as
unconfirmed (whether D8 = 1 resets Ah/Wh, knob pushes, the brightness/volume ranges, protection code 6)
are modelled conservatively, and none of the driver's behaviour depends on them.

### Test output

```
$ .venv/bin/python -m pytest tests/test_dps150_driver.py -q -p no:cacheprovider
.....................................................                    [100%]
53 passed in 63.04s (0:01:03)
```

Slowest tests: `test_readback_mismatch` takes 7.4 s and `test_timeout_when_the_device_says_nothing` 5.6 s,
because both run into the deliberate 4 s confirm limit, and `test_off_is_not_queued_behind_a_stuck_command`
takes 3.9 s. Each connect takes about 0.8 s, mostly `lsof`.
