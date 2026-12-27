# benchctl — one CLI for the bench

`bin/benchctl` talks only to the Bench Journal server (`http://127.0.0.1:8787`; override with `--url` or
`BENCH_URL`). The server guards everything, so a refusal is the same whether it comes from the CLI, the UI or an
agent. Every action is logged in the session timeline under `--author` (default `agent`, or `BENCH_AUTHOR`).

```
benchctl [--json] [--author NAME] [--url URL] <group> <command> …
```

- `--json` prints the server's reply as one JSON line. Without it you get a short human line; refusals go to
  stderr as `refused: <code>: <message>`.
- Exit status: **0** ok · **1** refused or error · **2** usage · **3** server not reachable.
- Python 3 standard library only (runs under the macOS `/usr/bin/python3` too). Put it on your PATH with
  `ln -s "$PWD/bin/benchctl" /usr/local/bin/benchctl` or call it by path.

## status
```
benchctl status                       # DPS, 2C23T, microscope, session in four lines
```

## dps — DPS-150 power supply
```
benchctl dps status
benchctl dps set --v 5.10 --i 0.300          # setpoints only; never switches the output
benchctl dps presets                          # M1..M6 as the supply reports them
benchctl dps preset load 3                    # recall M3 into the setpoints (guarded `set`, output unchanged)
benchctl dps preset save 3 5.10 0.300         # write M3 (same 20 V / 5.1 A guards as set)
benchctl dps protections
benchctl dps protect ovp 13.5                 # ovp ≤32 V · ocp ≤5.5 A · opp ≤160 W · otp ≤100 °C · lvp ≤30 V
benchctl dps metering on|off                  # Ah/Wh counter (on resets it)
benchctl dps device brightness 6 | volume 0
benchctl dps on --yes-output-on               # two-step: fresh read-back + token, then ON; OFF again if it differs
benchctl dps off                              # always allowed
benchctl dps connect [--port /dev/cu.X] | release
benchctl dps link --backend direct|bridge [--auto on|off] [--panel-free on|off]
```
Guards (in the server, for every client): V > 20 V → `guard_v`, I > 5.1 A → `guard_i`,
negative/NaN → `range`, protections outside the window's ranges → `range`, OVP/OCP below the present setpoint while the
output is ON → `sanity`, ON refused with an active protection or a read-back above the guards. **`dps on` needs
`--yes-output-on`**; on a real supply it also prints a warning with the port and setpoints. Agents: never switch a real
supply on without the person at the bench saying so.

More than 20 V is always refused: there is no force option in `benchctl`, the API, the server or the driver.

## meter — 2C23T (OpenScope) scope / meter / generator
Writes need the control gate (`meter control on`), which is off at every server start. Timebase and V/div are changed in steps, the way
the Open2C23T client does it. A value the device does not offer is refused with the setting it stopped at; nothing is
set by index.
```
benchctl meter status
benchctl meter control on|off
benchctl meter mode dmm|scope|gen
benchctl meter dmm read
benchctl meter dmm func DCV|ACV|RES|CONT|DIODE|CAP|DCA|ACA|DCMA|ACMA|TEMP|TEMPF|AUTO
benchctl meter dmm hold 1|0|toggle
benchctl meter dmm rel 1|0|toggle
benchctl meter dmm range                      # → unsupported: the firmware ranges automatically
benchctl meter scope run|stop|single|auto
benchctl meter scope tb + | - | 1ms           # one step, or a value: the device is stepped until it reports it
benchctl meter scope vdiv 1 + | - | 500mV      # per channel; same
benchctl meter scope coup 1 ac|dc
benchctl meter scope ch 2 on|off
benchctl meter scope trig --mode auto|normal|single|free --src 1|2 --edge rise|fall --level 0..255
benchctl meter gen wave square | freq 2500 | amp 1.5 | duty 30 | run | stop   # no word: print the generator state
benchctl meter gen offset 0.5                 # → unsupported: no offset command in the firmware
benchctl meter capture [--label TEXT]         # CSV + PNG of the waveform into the session
benchctl meter connect [--port /dev/cu.usbmodemXXXX] | release
benchctl meter link --backend direct|bridge [--auto on|off]
benchctl meter scope measure                  # per-channel Vpp Vrms Vavg Vmax Vmin Freq Period Duty± Rise Fall (fw vs calc)
benchctl meter scope cursor set --cmode xy --x1 0.5ms --x2 1.5ms --y1 -1 --y2 2 [--ch 2]
benchctl meter scope cursor get | off
benchctl meter scope view --xrange 0.2ms..1.2ms | --yrange -2..2 --ch 1 | --fit | --reset   # display only
```

## scope — microscope
The camera runs in a Bench Journal window (browser or desktop app); these commands ask that window.
```
benchctl scope snapshot [--label TEXT]        # two PNGs (clean + overlays burned in) into the session
benchctl scope record start|stop
benchctl scope camera start|stop [--shell tauri|browser]
benchctl scope frame [--with-overlays] -o now.png   # current frame + size + active calibration (not saved to the session)
benchctl scope overlay add KIND --points "x,y x,y …" [--units norm|px|mm] [--color attention|amber|cyan|green|white|violet|#rrggbb]
                           [--stroke 2] [--label TEXT] [--text TEXT] [--blink] [--ttl SECONDS] [--number N] [--focus]
benchctl scope overlay list [--only AUTHOR]   # with measurements in mm when calibrated
benchctl scope overlay measurements
benchctl scope overlay move ID --dx 10 --dy 0 [--units px]
benchctl scope overlay update ID [--label …] [--text …] [--color …] [--stroke N] [--points …] [--ttl …] [--blink]
benchctl scope overlay delete ID
benchctl scope overlay clear [--only AUTHOR | --agents]
benchctl scope point --x 0.42 --y 0.31 [--units norm|px|mm] [--label TEXT] [--ttl 12] [--number N]
benchctl scope follow on|off                  # agents' points bring the microscope to Focus
```
KIND: `arrow line caliper rect circle ellipse angle polygon path pin crosshair text` (points: 2 for arrow/line/caliper/rect,
circle = centre + rim point, ellipse = centre + corner, angle = A, vertex, B, pin/crosshair/text = 1, polygon/path ≥ 2).
Coordinates: `norm` (0..1 of the frame), `px` (pixels of the current frame), `mm` (from the image's top-left, only with an
active calibration that matches the camera and resolution — otherwise refused). Shapes are stored in image coordinates and
stay attached to the image under zoom, pan, rotate and flip. Every overlay is tagged with its author (shown in the legend
and on hover) and logged in the timeline with its measurement.

## marker / chart — the DPS, DMM and scope charts
```
benchctl marker add dps|dmm [--t now | now-30s | 14:05:12 | EPOCH] [--label TEXT]
benchctl marker add scope --t 1.25ms [--label TEXT]      # time within the current frame
benchctl marker list
benchctl marker delta D1 D2                   # Δt, ΔV/ΔI/ΔP, Δvalue, ΔCH1/CH2, 1/Δt on the scope (ids or names)
benchctl marker level dps 5.0 [--label TEXT]  # horizontal cursor line
benchctl marker delete ID
benchctl chart window dps|dmm 10s|1m|5m|15m|session
benchctl chart y dps 0 8 [--trace V|A|W]  |  benchctl chart y dmm auto
benchctl chart hold dps on|off
benchctl chart reset scope
benchctl chart annotate dps --range now-60s..now-20s --label "warm-up"
benchctl chart export dps [--window 5m | --t0 … --t1 …] [--label TEXT]   # PNG + CSV into the session
benchctl chart cursor dps set --cmode x --x1 now-30s --x2 now   |  chart cursor dmm get  |  chart cursor dps off
benchctl chart view dps --xrange now-2m..now | --yrange 0..6 --ch V | --fit | --reset-view
```
Times: `now`, `now-30s`, `now-2m`, `14:05:12`, an epoch, or on the scope a time within the frame (`1.25ms`, `250us`).
Cursors and views are shared with the UI: what you set shows in every open window, and the readout comes back.

## Microscope calibration
Points are source pixels by default (`--units norm` for 0..1 of the frame). The camera must be live in a Bench
Journal window. Methods, accuracy and the meaning of the warnings are in [CALIBRATION.md](CALIBRATION.md).
```
benchctl scope calibrate grid --pattern checker|dots --cols 9 --rows 6 --pitch 1.0 [--plane] [--distortion] [--name N]
benchctl scope calibrate ruler --p1 x,y --p2 x,y --pitch 0.1 [--p1b x,y --p2b x,y] [--band PX] [--name N]
benchctl scope calibrate two-point --p1 x,y --p2 x,y (--length MM [--unit um] | --preset NAME) [--repeat "x,y x,y" …] [--snap] [--name N]
benchctl scope calibration list | presets | show ID | use ID | none | delete ID
benchctl scope calibration check --p1 x,y --p2 x,y --true MM [--id ID] [--tol PCT]    # exit 1 when it fails
benchctl scope calibration correct ID --factor F        # a new calibration; the old one is kept
benchctl scope calibration recompute [--all | --ids ov_1,ov_2] [--id CAL]              # previous values are kept
```
- `grid`: checker counts **inner** corners (squares − 1). `--plane` for a camera that looks at an angle,
  `--distortion` to fit the lens too. A poor fit is refused.
- `two-point --preset` (header pitch, IC pitch, ID card, coins) is marked **rough**.
- `check` never changes a calibration. It prints the correction factor; apply it yourself with `correct`.
- A calibration belongs to one camera at one resolution. When it does not fit the live camera, sizes come back in
  pixels with a warning, never as a wrong mm value.
- `benchctl scope cal …` is the same group under its old name (`scope cal add --points … --length L` still works).

## view — composite (picture-in-picture)
```
benchctl view layout get
benchctl view layout set --main scope --pip microscope:br:30%,dps:tr [--label TEXT] [--show]
benchctl view preset list | save NAME [--default] | use NAME | default NAME | delete NAME
benchctl view stats                           # fps per window rendering the composite
benchctl snapshot --composite [--preset NAME] [--label TEXT]       # 1920×1080 PNG + the sources' own files
benchctl record start|stop --composite [--preset NAME] [--clean-video] [--label TEXT]
benchctl snapshot [--label TEXT]  ·  benchctl record start|stop    # microscope only
```
Sources: `scope`, `microscope`, `dps`, `dmm`. A pip is `SRC[:CORNER[:WIDTH%[:opNN]]]`, corners `tl tr bl br`, `opNN`
its opacity in percent.
The composite renders in an open Bench Journal window; with none open, snapshot/record are refused.

## project / sync
```
benchctl project create NAME [--layout separate|shared]
benchctl project create "Meter checks" --layout shared
benchctl project list | use SLUG|none | info
benchctl sync status | now | pause | resume
benchctl sync config [--interval 60] [--include images,scope] [--exclude csv] [--videos on|off]
```
The default layout gives the project its own repository on `main`. The shared example creates a worktree on
`projects/meter-checks`. Link the same GitHub repository separately for each shared project you want to publish.
Sessions live in the active project folder. Commits are automatic (debounced,
immediate on session stop, snapshots and checklist verdicts); pushing needs a GitHub remote, which is set up in the
app's **Project & sync** tab. **Credentials can't be set or shown from the CLI**; `sync config` refuses them.

## note / session / checklist
```
benchctl note "ripple fine at 5.10 V"
benchctl session instruments [NAME]            # one-session instrument checklist, no device writes
benchctl session resume ID                    # stopped session in the active project
benchctl session start bring-up 1 | stop | export [ID] | list | events [--limit 40]
benchctl checklist show
benchctl checklist reading A2 vin_gnd --value 4700 [--unit Ω]
benchctl checklist reading B1 iset --live      # take the live instrument value
benchctl checklist tick B1 [--undo] | verdict B1 pass|fail|skip|clear | note B1 text…
```
Step and check ids come from the active checklist (`checklist show`); the bundled example is
`checklist/example-first-power-up.json`.
