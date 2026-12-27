# Instrument protocols

Facts about the two instruments' USB protocols, as Bench Journal uses them. Bench Journal's drivers are written from
these facts; no code from the projects credited below is included.

## FNIRSI DPS-150 (programmable power supply)

**Credits.** The protocol was reverse-engineered and published by the community: cho45
([fnirsi-dps-150](https://github.com/cho45/fnirsi-dps-150), including `docs/FNIRSI_DPS-150_Protocol.md`),
philipp-iot ([fnirsi_protocol](https://philipp-iot.github.io/fnirsi_protocol/)), and the authors of
[xdevapp/dps-150](https://github.com/xdevapp/dps-150) (DPS-150 Control). Thanks to all of them.

### Transport
- USB CDC-ACM on the supply's **micro-USB** data port (its USB-C port is power only). USB VID:PID **2E3C:5740**.
  On macOS use the `/dev/cu.*` node (the `/dev/tty.*` node blocks on open).
- 115200 baud, 8N1, no flow control.

### Frames
```
[HDR] [CMD] [REG] [LEN] [DATA × LEN] [CHK]
HDR = 0xF1 host → device, 0xF0 device → host
CHK = (REG + LEN + sum(DATA)) mod 256        (HDR and CMD are not part of the sum)
floats are IEEE-754 float32, little-endian
```
| CMD | meaning |
|---|---|
| `A1` | GET (request). **Every** frame the device sends back (replies and telemetry) has CMD = A1 |
| `B1` | SET: write a register |
| `B0` | baud select: DATA = 1-based index into [9600, 19200, 38400, 57600, 115200] (115200 → 5) |
| `C1` | session: DATA = 1 open, 0 close |

A GET carries one data byte `00`: `F1 A1 <reg> 01 00 <chk>`.

### Registers
| reg (hex) | type | meaning | access |
|---|---|---|---|
| C0 | f32 | input voltage | telemetry |
| C1 | f32 | voltage setpoint | R/W |
| C2 | f32 | current setpoint (limit) | R/W |
| C3 | 3×f32 | measured output V, I, P | telemetry |
| C4 | f32 | temperature (°C) | telemetry |
| C5–D0 | 12×f32 | presets M1–M6 as V1, I1, V2, I2 … V6, I6 | R/W |
| D1 | f32 | OVP threshold (V) | R/W |
| D2 | f32 | OCP threshold (A) | R/W |
| D3 | f32 | OPP threshold (W) | R/W |
| D4 | f32 | OTP threshold (°C) | R/W |
| D5 | f32 | LVP threshold, low input voltage (V) | R/W |
| D6 | u8 | display brightness | R/W |
| D7 | u8 | beeper volume | R/W |
| D8 | u8 | Ah/Wh metering: 1 on, 0 off | W |
| D9 | f32 | capacity (Ah) | telemetry while output is on and metering is on |
| DA | f32 | energy (Wh) | same |
| DB | u8 | output: 1 on, 0 off | R/W, pushed on change |
| DC | u8 | protection state: 0 OK, 1 OVP, 2 OCP, 3 OPP, 4 OTP, 5 LVP, 6 REP | pushed |
| DD | u8 | regulation mode: 0 CC, 1 CV | pushed |
| DE | ASCII | model name | R |
| DF | ASCII | hardware version | R |
| E0 | ASCII | firmware version | R |
| E2 | f32 | maximum settable voltage (about Vin − 0.2 V) | telemetry |
| E3 | f32 | maximum settable current | telemetry |
| FF | 139 bytes | full state dump | R |

### Full dump (GET FF, LEN = 139)
| offset | type | field |
|---:|---|---|
| 0 | f32 | input voltage |
| 4, 8 | f32 | V setpoint, I setpoint |
| 12, 16, 20 | f32 | measured V, I, P |
| 24 | f32 | temperature |
| 28…75 | 12×f32 | presets M1–M6 (V, I pairs) |
| 76, 80, 84, 88, 92 | f32 | OVP, OCP, OPP, OTP, LVP |
| 96, 97 | u8 | brightness, volume |
| 98 | u8 | metering on (1) |
| 99, 103 | f32 | capacity Ah, energy Wh |
| 107 | u8 | output on (1) |
| 108 | u8 | protection code (as DC) |
| 109 | u8 | mode: 0 CC, 1 CV |
| 110 | u8 | unknown (1 on real units) |
| 111, 115 | f32 | max V, max I |
| 119…138 | 5×f32 | upper limits of the five thresholds |

### Session sequence
1. `F1 C1 00 01 01 02` — open the session.
2. `F1 B0 00 01 05 06` — 115200 baud.
3. GET DE, DF, E0 (model, hardware, firmware).
4. GET FF (full dump).
5. While the session is open the device pushes C0, C3, C4, E2, E3 about every 500 ms, and DB/DC/DD on change.
   Telemetry needs no acknowledgement.
6. `F1 C1 00 01 00 01` — close.

Observed behaviour:
- While a session is open the supply's own knob and buttons are locked. With no session at all it does not
  answer. Opening a session only for each exchange (open, send, wait about 0.25 s for the replies, close) keeps the
  front panel usable between exchanges ("panel-free"); its display shows a padlock briefly during each exchange.
- Pause about 50 ms between frames you send. After a SET, read the dump again to confirm the device holds the value.
- With the input unpowered, a battery on the output back-powers the supply (input ≈ 3.4 V, protection LVP).
- Not yet confirmed: whether writing D8 = 1 resets Ah/Wh, whether turning the knob pushes C1/C2 or only shows in the
  dump, the brightness/volume ranges (seen: 10 / 0), the exact meaning of protection code 6.

## FNIRSI 2C23T with OpenScope firmware (scope · DMM · generator)

**Credits.** OpenScope is the open firmware for the 2C23T.
[Open2C23T Studio](https://github.com/Daddelgreis74/Open2C23T-Oscilloscope) (MIT, © 2026 Daddelgreis74) is a desktop
and Android client for it. Bench Journal's 2C23T driver and its test emulator follow that client (its parsing,
its scaling and the commands it sends) and the OpenScope README. They contain no firmware code. A few facts about
how the device behaves were learned from reading the firmware source; they are marked **F** below. See
THIRD_PARTY_NOTICES.md. Thanks to both projects.

**Sources.** Every line and command below carries the place it is documented:

| Mark | Source |
|---|---|
| **C** | Open2C23T Studio's client code (MIT): `src/renderer/app.js`, `cdc_meta.js`, `scope_math.js`, `src/stream_watchdog.js`, `src/serial_ports.js`, and the Android client's `OpenScopeProtocol.kt` and `StudioViewModel.kt` |
| **R** | the OpenScope README (in the Open2C23T repository under `firmware/`) |
| **F** | a fact about the device's behaviour learned from reading the OpenScope firmware source (GPL-3.0). No firmware code is included in Bench Journal |

### Transport
- USB CDC-ACM, VID:PID **2E3C:5720** (C). 115200 8N1 (C). Commands are text lines ending in LF (C); trim the lines
  the device sends.
- Works through USB-over-network tools; the port then appears like a local one.
- A running scope streams continuously, about 15 times a second. The DMM, the generator and a paused scope send lines
  only when something changes or when asked (C).

### Device → host lines
| Line | Fields | Source |
|---|---|---|
| `$VER,<version>,<hw>` | firmware version, hardware revision | C, R |
| `$UPD,<state>,<error>,<bytes staged>,<expected size>` | update status; state 0 idle, 1 staging, 2 ready, 3 error, 4 applying. Bench Journal only reads it | C, R |
| `$MODE,<DMM\|SCOPE\|GEN>` | the mode the device is in | C |
| `$DMM,<func>,<value>,<unit>,<status>` | DMM reading. Value can be `OPEN`, `O.L` or `0.L`. Units: `V MV A MA UA OHM KOHM MOHM PF NF UF MF DEGC DEGF`. Status `OK`; after a function change `HOLD` with an empty value and unit until a valid reading arrives | C, R |
| `$DMMSTATE,<hold 0/1>,<rel 0/1>[,<ref>]` | reply to `DMM:?`; the reference only while REL is on | C |
| `$SCOPE,<tb>,<v1>,<v2>,<f1 Hz>,<vpp1 mV>,<f2 Hz>,<vpp2 mV>,<run>,<en1>,<en2>` | scope settings as labels, plus the device's own frequency and peak-to-peak readings | C |
| `$WAVE,<ch>,<hex bytes>` | one channel's trace, one byte per sample (raw counts, 128 = centre); 300 points | C, R |
| `$SCOPESTATE,<tb>,<vdiv1>,<vdiv2>,<coup1>,<coup2>,<en1>,<en2>,<trigMode>,<trigSrc>,<trigEdge>,<trigLevel>,<run>` | reply to `SCOPE:STATE?`: numbers and flags. The first three are the device's own position numbers for timebase and V/div; Bench Journal does not interpret them (it reads the labels in `$SCOPE`). Coupling 1 = DC. Trigger mode 0 auto, 1 normal, 2 single, 3 free. Source 1 or 2. Edge 0 rising, 1 falling. Level 0–255 | C |
| `$GEN,<run>,<freq Hz>,<wave>,<amp in tenths of a volt>` | generator state | C |
| `$GENMOD,<sweepMode>,<sweepMs>,<startHz>,<stopHz>,<fmMode>,<fmWave>,<fmHz>` | generator sweep and FM state | C |
| `$DUTY,<percent>` | reply to `GEN:DUTY:<n>` and `GEN:DUTY:?` | R, C |
| `$FREQ,<ch1>,<ch2>` | reply to `SCOPE:FREQ?`: the two frequency readouts as shown on the device, `--` when there is none | R |

**Labels (C).** `$SCOPE` reports the timebase as a number and a unit letter (`50N`, `1M`, `5S`: nano, micro, milli,
seconds per division) and V/div as `20M` or `1V` (millivolts or volts per division). The screen is 12 × 8 divisions.

**Scaling (C).** Raw count → millivolts: `mV = (raw − 128) × vdiv_mV × 754 / 20000` (one division ≈ 26.5 counts).
Sample interval: `12 × timebase / (samples − 1)`.

**Changing timebase and V/div (C).** The client changes them one step at a time (`SCOPE:TB:+` / `-`,
`SCOPE:CH<n>:+` / `-`) and reads the result from the labels in `$SCOPE`. Bench Journal does the same. To reach a
value such as 1 ms it steps until the label matches, and refuses a value the device does not offer at the point
where the stepping stops or jumps over it. It keeps no table of the device's settings and sets nothing by index.

### Host → device commands
| Command | Effect | Source |
|---|---|---|
| `VER?`, `UPD?` | identity, update state (read-only) | R, C |
| `MODE:DMM` / `MODE:SCOPE` / `MODE:GEN` | switch mode | C |
| `MODE:<FUNC>` | DMM function: `AUTO DCV ACV RES DIODE CAP CONT TEMP TEMPF DCA ACA DCMA ACMA LIVE` | C |
| `DMM:?` · `DMM:HOLD:1\|0` · `DMM:REL:1\|0` | DMM state, hold, relative | C |
| `SCOPE:STATE?` · `SCOPE:RUN` · `SCOPE:STOP` · `SCOPE:AUTO` | acquisition | C |
| `SCOPE:TB:+` / `-` · `SCOPE:CH1:+` / `-` · `SCOPE:CH2:+` / `-` | timebase and V/div, one step | C |
| `SCOPE:COUP:<ch>,<1 = DC>` · `SCOPE:CH:<ch>,<en>` | coupling, channel enable | C |
| `SCOPE:TRIG:<mode>,<src>,<edge>,<level>` | trigger (codes as in `$SCOPESTATE`) | C |
| `SCOPE:FREQ?` | frequency readouts | R |
| `GEN:?` · `GEN:RUN` · `GEN:STOP` | generator state, run, stop | C |
| `GEN:WAVE:<0–15>` | waveform: 0 sine, 1 square, 2 sawtooth, 3 half sine, 4 full wave, 5 stair up, 6 stair down, 7 exponential rise, 8 exponential fall, 9 DC, 10 multi-audio, 11 sinker pulse, 12 Lorentz, 13 triangle, 14 noise, 15 arbitrary | C |
| `GEN:FREQ:<1–2000000>` · `GEN:AMP:<1–33>` (tenths of a volt) · `GEN:DUTY:<1–99>` | frequency, amplitude, duty | C; `GEN:DUTY:?` R |
| `GEN:SWEEP:<mode 0–2>,<ms 1–9999>,<start Hz>,<stop Hz>` · `GEN:FM:<mode 0–1>,<wave 0–2>,<Hz 1–10>` | sweep, FM | C |
| `KEY:<name>` | press a front-panel key: `MENU OK UP DOWN LEFT RIGHT AUTO MOVE SAVE CH1 CH2 F2 F3 F4`; long presses `AUTO_LONG SAVE_LONG MOVE_LONG F2_LONG F3_LONG F4_LONG CH1_LONG` | R (form), C (names) |

On the device MOVE is also labelled F1, F2 CURSOR, F3 TRIGGER, F4 PRM/MEAS, and OK PLAY (C, R), so these names reach
every front-panel key.

### Behaviour notes (F)
- `$MODE` is sent only when the mode actually changes, so a `MODE:` command for the mode the device is already in
  gets no reply.
- The device takes one command per USB packet: send each line in its own write, with a short pause between lines.

### LCD capture
With control enabled, the direct driver sends one `SHOT` on the existing connection. The device
saves its own BMP. Only `$SHOT,OK` confirms a save. `$SHOT,ERR` may include a reason. No image
bytes travel in this serial response. The app never retries the write automatically.

### What Bench Journal does not do
- No manual DMM range and no generator offset. The client has no command for either, and Bench Journal knows none.
- No firmware update, flash or calibration commands.
