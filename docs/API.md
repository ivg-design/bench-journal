# HTTP and WebSocket API

The server listens on **127.0.0.1:8787** only (`BJ_PORT` changes it). JSON in, JSON out. `benchctl`
([CLI.md](CLI.md)) wraps all of this; use the API directly when you need something the CLI doesn't print.

## Conventions
Send a JSON object with finite numbers. Use JSON booleans for switches. Invalid JSON returns 400.

- Send a short lower-case `author` in the body or in `X-Author` to identify an API client. The timeline records
  `api:<author>`. Overlays and markers use up to 24 characters. Window requests carry `X-Bench-UI: 1` and
  use the configured name for annotations. These labels identify the caller by convention and provide no authentication.
- **Replies:** `{"ok": true, …}` or `{"ok": false, "error": "<code>", "message": "<plain text>"}` with a 4xx status.
  Guard refusals use the codes in [the DPS section](#dps-150).
- **Sessions:** anything that has to be saved while no session runs starts one named `quick`.
- **Origin guard:** a request with a foreign `Origin`, or a `Host` other than 127.0.0.1/localhost, gets 403.
- **Times:** epoch seconds (float) unless a field says otherwise; scope times are seconds within the frame.

## State and journal
| Method & path | Body / query | Does |
|---|---|---|
| GET `/api/state` | `?history=1` adds recent chart data | instruments, links, session, sync, user name, version |
| GET `/api/events` | `?id=SESSION&limit=500` | oldest first, last 500 by default, `limit=0` for all |
| GET `/api/sessions` | | session folders under the active project or the default session root |
| POST `/api/session/start` | `{name, checklist?: "instruments"}` | start, or 409 `session_running` if another session is active |
| POST `/api/session/resume` | `{id}` | reopen a stopped local session in the active project with its checklist, markers and event sequence. Returns 409 if another session is running or the journal cannot be resumed |
| POST `/api/session/stop` | `{force?: bool}` | stop after recording and scope capture have finished |
| POST `/api/session/export` | `{id?}` | `report.md` + `report.html` into the report folder |
| POST `/api/note` | `{text}` | timeline note |
| POST `/api/marker` | `{label}` | timeline marker |
| POST `/api/events/remove` | `{session_id, started_ts, seq}` | remove a note or marker added from the Journal window |
| POST `/api/events/restore` | `{session_id, started_ts, seq}` | undo the latest removal in the active session |
| GET `/api/clients` | | open windows (browser / desktop) and what they show |
| GET `/files/{session}/{path}` | | a file from a session folder |

Omit `checklist` to use the configured default. The optional `"instruments"` value selects the bundled
[instrument procedure](../checklist/instrument-checks.md) for this session. It sends no control commands.
Unknown selections return 400 `bad_checklist`.

Session IDs for events, file reads and exports resolve within the active project. New session events include
`session_id` and a one-based `seq`. The `session_start` and `session_resume` events also record
`data.app_version`. Older journals can lack these fields. A project export goes into its
`reports/` directory. Finish recording before stopping a session. A 409 `capture_active` requires waiting
for the capture. Use `{"force":true}` only to recover from an orphaned recording after a 409 `recording_active`.
The server closes the file with the chunks it has received, so the video may be incomplete.

Use the active session's `id` and `started_ts` from `/api/state` and the entry's `seq` from `/api/events`.
Removing an entry leaves a gap in the sequence. Undo restores the same number and time.
The active session's `/api/events` response includes `timeline.undo` (`{seq, type}` or `null`).
Only entries with `source: "ui"` and type `note` or `marker` are eligible. Chart markers have separate controls.

## DPS-150
| Method & path | Body | Does |
|---|---|---|
| POST `/api/dps/set` | `{v?, i?, label?}` | setpoints; never switches the output |
| POST `/api/dps/prepare_on` | | step 1 of ON: fresh read-back, returns `token` (valid 30 s) and the setpoints it will switch on with |
| POST `/api/dps/on` | `{token}` | step 2: ON if nothing changed since step 1; read back again, OFF at once if it differs |
| POST `/api/dps/off` | | always allowed, never queued |
| POST `/api/dps/protect` | `{which: ovp\|ocp\|opp\|otp\|lvp, value}` | protection threshold |
| POST `/api/dps/preset/save` | `{n: 1–6, v, i}` | write preset M*n* |
| POST `/api/dps/metering` | `{on: bool}` | Ah/Wh counter |
| POST `/api/dps/device` | `{what: brightness\|volume, value}` | display / beeper |

Refusal codes: `guard_v` (V > 20 V; there is no force path in Bench Journal), `guard_i` (I > 5.1 A), `range`
(negative, NaN or outside the protection ranges OVP ≤ 32 V, OCP ≤ 5.5 A, OPP ≤ 160 W, OTP ≤ 100 °C, LVP ≤ 30 V),
`sanity` (OVP/OCP below the present setpoint with the output on), `limit` (above the supply's own maximum),
`protection` (a protection is active), `no_readback` (setpoints could not be read back), `no_confirmation`
(missing, expired or cancelled ON token), `changed` (setpoints or port changed), `superseded` (OFF or a link
change cancelled a pending operation) and `readback_differs` (ON could not be verified and OFF was requested).
Check the response for OFF confirmation. An unconfirmed OFF leaves output state unknown.

## 2C23T (scope · meter · generator)
Writes need the control gate, which is **off at every server start**.

| Method & path | Body | Does |
|---|---|---|
| POST `/api/o2/control` | `{enabled: bool}` | the control gate |
| POST `/api/o2/mode` | `{mode: dmm\|scope\|gen}` | switch mode |
| POST `/api/o2/dmm` | `{what: func\|hold\|rel, value}` | DMM function (`DCV ACV RES DIODE CAP CONT TEMP TEMPF DCA ACA DCMA ACMA AUTO`), hold, relative |
| POST `/api/o2/scope` | `{what, ch?, value?, mode?, src?, edge?, level?}` | `run stop single auto tb vdiv coup ch trig`. For `tb` and `vdiv`, `value` is `+` or `-` (one step) or a value with its unit (`1ms`, `500mV`): the device is stepped until it reports that setting, and the reply has `sent`, `steps` and `value`. Nothing is set by index |
| POST `/api/o2/gen` | `{action: wave\|freq\|amp\|duty\|sweep\|fm\|run\|stop\|state, value?, values?}` | generator |
| POST `/api/o2/screen` | `{}` | Direct or Bench PC connection and control required. Sends one `SHOT`, leaves the serial port open and returns `saved_on_device`, `timestamp`, `time_source`, plus `device_file` and a session `png` path if imported. On Bench PC, `no_storage` means no request was sent. A null path means there is no Journal copy. Check the drive after a timeout before attempting another shot. |
| POST `/api/o2/capture` | `{label?}` | waveform CSV + PNG into the session |
| GET `/api/o2/measure` | | per-channel measurements: `vpp vrms vavg vmax vmin freq period duty_pos duty_neg rise fall`, each tagged `fw` (device) or `calc` (computed from the frame), `null` when not measurable |

An `o2_screen` event includes the host's ISO 8601 `data.timestamp` with offset and
`data.time_source` of `requested` for Save LCD or `observed` for an unsolicited save
confirmation during an active session. Event `t` and `ts` retain journal write time.
The PNG text fields `Creation Time`, `Timestamp source` and `Source` carry the host
timestamp, its origin and the firmware filename. The device does not provide a shutter time.

For a direct generator sweep, send `values: [mode, ms, startHz, stopHz]`. FM takes `values: [mode, wave, Hz]`.
The `state` query works with control off.

## Instrument links
| Method & path | Body | Does |
|---|---|---|
| POST `/api/{dps\|o2}/link/connect` | `{port?}` | open the port (picked by USB VID:PID when no port is given) |
| POST `/api/{dps\|o2}/link/release` | | close it, so another program can use the instrument |
| POST `/api/{dps\|o2}/link/settings` | `{backend?: direct\|bridge\|bench, auto_connect?: bool, panel_free?: bool}` | Only the 2C23T supports `bench`. It uses the [local SSH profile](BENCH-PC.md). Connect with an empty body after switching. |

Errors: `no_device`, `ambiguous` (with `candidates`), `held` (another process has the port, with `port`),
`not_dps150` / `not_2c23t`.

## Charts (DPS, DMM, scope)
| Method & path | Body / query | Does |
|---|---|---|
| POST `/api/chart/marker` | `{chart, t, label?}` | marker; returns the values at `t` |
| DELETE `/api/chart/marker/{id}` | | remove |
| GET `/api/chart/marks` | | markers, levels and annotations of all charts (each carries its `chart`) |
| GET `/api/chart/delta` | `?a=ID&b=ID` | Δt, Δ of every trace, 1/Δt |
| POST `/api/chart/level` | `{chart, y, scale?, label?}` | horizontal line at `y` on scale `scale` (default `y`) |
| POST `/api/chart/annotate` | `{chart, t0, t1, label}` | shaded range |
| GET/POST `/api/chart/cursor` | `{chart, mode: off\|x\|y\|xy, x1?, x2?, y1?, y2?, ych?}` | cursors; returns Δt, 1/Δt, ΔY and the traces' values at X1/X2 |
| POST `/api/chart/view` | `{chart, xrange?, yrange?, ch?, auto?, reset?, window?, y?, trace?, hold?}` | the displayed range, time window, Y limits and hold (never the instrument's settings) |
| POST `/api/chart/export` | `{chart, window? \| t0, t1, label?}` | PNG + CSV into the session |
| GET `/api/history` | `?chart=dps\|dmm&t0=&t1=&full=1` | By default, returns up to 4,000 samples. `?chart=dmm&full=1` returns every logged reading from the active session within the optional inclusive Unix-second bounds `t0` and `t1`. It returns an empty array if no session is active or no readings match. DMM rows contain `[unixSeconds, value, unit, function, overload, status]`. |

## Microscope
The camera runs in a Bench Journal window; these endpoints ask that window. Without one they fail with `no_camera_tab`
(no window has the live microscope), `no_frame` (the camera is not live) or `no_window` (no window at all).

| Method & path | Body | Does |
|---|---|---|
| POST `/api/camera` | `{action: start\|stop, shell?}` | start or stop the camera in a window |
| POST `/api/snapshot` | `{label?}` | two PNGs at full resolution: clean, and with overlays + scale bar |
| POST `/api/record` | `{action: start\|stop}` | microscope video |
| POST `/api/rec/start` | `{kind?, mime?, layout?}` | begin a window upload and get a `rec` ID |
| POST `/api/rec/chunk?rec=ID&seq=N` | binary video bytes | start at zero, wait for each acknowledgement, 409 for out-of-order chunks |
| POST `/api/rec/stop` | `{rec, seconds?}` | close after the final chunk has been acknowledged |
| POST `/api/scope/frame` | `{with_overlays?, format?}` | the current frame as PNG (not saved); size, camera and calibration in `X-Frame-Meta` |
| GET `/api/scope/overlays` | | overlays with measurements, the active calibration and any calibration warning |
| POST `/api/scope/overlays` | `{kind, points, units?: norm\|px\|mm, color?, stroke?, label?, text?, number?, blink?, ttl?, locked?}` | add |
| PATCH `/api/scope/overlays/{id}` | any of the fields above, `visible` | edit |
| DELETE `/api/scope/overlays/{id}` | `?force=1` for a locked one | remove (logged as "*who* removed *author*'s *kind*") |
| POST `/api/scope/overlays/clear` | `{author_filter?, agents_only?, include_locked?}` | clear |
| POST `/api/scope/point` | `{x, y, units?, label?, ttl?, number?}` | point at something (a blinking pin; with *follow agent* on, windows switch to the microscope) |
| GET `/api/scope/calibrations` · POST `/api/scope/calibration/use` `{id \| null}` · DELETE `/api/scope/calibrations/{id}` | | list, select, delete calibrations. POST `/api/scope/calibrations` is the original one-length calibration, kept for older clients |
| POST `/api/scope/calibrate/grid` · `/ruler` · `/two-point` | see [CALIBRATION.md](CALIBRATION.md#api) | calibrate on the live frame (grid, ruler ticks, two points or a preset) |
| POST `/api/scope/calibration/check` · `/correct` · `/recompute` · `/save`, GET `/api/scope/calibration/presets` · `/api/scope/calibration/{id}` | see [CALIBRATION.md](CALIBRATION.md#api) | check against a known length, apply a correction as a new calibration, recompute stored measurements |

Kinds: `arrow line caliper rect circle ellipse angle polygon path pin crosshair text`. Points are stored normalized
(0..1 of the frame) so they stay on the part under zoom, pan, rotate and flip; `mm` input needs a calibration that
matches the camera and resolution, otherwise it is refused. Colours: `attention amber cyan green white violet` or `#rrggbb`.

## Window and composite
| Method & path | Body | Does |
|---|---|---|
| POST `/api/ui` | `{follow_agent?, focus?: all\|dps\|o2\|cam\|comp, popout?, close?}` | drive the open windows (`popout` with `close` closes that pop-out) |
| GET/POST `/api/view/layout` | `{main, pips: [{src, corner, w}], label?, show?}` | composite layout |
| GET/POST `/api/view/preset/{list\|save\|use\|default\|delete}` | `{name, default?}` | composite presets |
| POST `/api/view/composite` | `{action: snapshot\|record_start\|record_stop, preset?, label?, clean_video?}` | 1920×1080 composite PNG or 30 fps video, rendered by an open window |
| GET `/api/view/stats` | | frame rate per window rendering the composite |
| POST `/api/shell/screenshot` | `{path, window?}` | PNG under the home directory, window `main` (default), `dps`, `o2` or `cam` |

## Projects and sync
| Method & path | Body | Does |
|---|---|---|
| GET `/api/project` | | active project, its remote (never with credentials) and sync state |
| POST `/api/project/create` | `{name, layout?: "separate" \| "shared"}` | create a repository on `main` (default) or a shared worktree on `projects/<slug>`. Project details include `layout` and `branch`. Link each branch individually for GitHub sync |
| POST `/api/project/use` | `{slug \| null}` | switch project (`null`: sessions go to the sessions folder root) |
| GET `/api/sync/status`, POST `/api/sync/now\|pause\|resume` | | sync control |
| POST `/api/sync/config` | `{interval?, include?: {category: bool}, videos?}` | what and how often; refuses any credential field |
| POST `/api/sync/credential`, `/api/sync/create`, `/api/sync/link`, `/api/sync/device`, DELETE `/api/sync/credential` | | **window only** (`ui_only` otherwise): token entry, GitHub sign-in, repository creation and linking. A credential field sent to `/api/sync/config` is refused with `no_credentials_here` |
| GET `/api/sync/gh` | | whether the `gh` CLI is installed and logged in, and as whom (never the token) |

Categories: `session events csv checklist images scope reports videos` (videos off by default; via Git LFS).

## Checklist
| Method & path | Body | Does |
|---|---|---|
| GET `/api/checklist` | | definition + this session's state |
| POST `/api/checklist/step` | `{step, done?, verdict?, note?}` | tick, verdict, note |
| POST `/api/checklist/reading` | `{step, check, source: live \| manual, value?, unit?}` | record a reading. `source` defaults to `live`, which takes the value from the instrument named in the step; send `source: "manual"` with `value` to type one in |

Keychain projects share one token. Removing the `gh` choice only disconnects it from the current project.
A 409 `keychain` means a save or removal failed. Check the credential status before retrying.

## WebSocket `/ws`
Pushes `state`, instrument samples, `event` (each timeline event), `timeline_changed` (removal or undo with
`session_id`, `seq`, `timeline`, `counts` and the `restored` event on undo), `overlays`, `chart_marks`, `chart_cursor`,
`view_layout`, `sync` (project details), `sync_progress` (project slug, status, last commit and last push)
and requests to the windows (`snapshot_request`, `comp_request`, …). A client that only listens can ignore message
types it doesn't know.
