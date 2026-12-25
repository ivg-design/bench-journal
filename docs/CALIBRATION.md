# Calibration math (`server/calib.py`)

Pure Python (numpy, scipy, OpenCV). No web code. Records are JSON-serializable dicts.

## Coordinates and models

- All points are **source pixels** of the stream's native W×H frame. The convention follows OpenCV: x right, y down, pixel centres on integers. Zoom, pan, flip and rotate in the UI are display-only and never reach this module.
- **scale** `{"kind":"scale","mm_per_px_x":sx,"mm_per_px_y":sy,"rotation_deg":θ}`: `mm = R(θ)·diag(sx,sy)·p`. The scale applies along the image axes first, then the rotation. Translation is discarded, so px (0,0) maps to mm (0,0). Grid calibrations report θ reduced to (−45°, 45°].
- **plane** `{"kind":"plane","H":3×3}`: a homography from source px to mm on the bench plane.
- **distortion** `{"k1","k2","cx","cy","f"}` is applied first. It is the OpenCV radial model on `n = (p − c)/f`: observed = ideal·(1 + k1 r² + k2 r⁴). `undistort_points` inverts it by fixed-point iteration. When `detect_grid` estimates it, c is the frame centre and f = hypot(W,H)/2, so r ≈ 1 in the corners.
- Every function that takes `cal` accepts either a full record or a bare model.

## Methods

- **Grid** (`detect_grid`). Checker: `findChessboardCornersSB` (classic detector as fallback), then `cornerSubPix` with a window of 30 % of the square size. On its own, SB was 0.23 px rms off on the test image; after the refinement it was 0.03 px. Dots: `findCirclesGrid` (symmetric) tried dark-on-light and then inverted. Each dot is then refined to an intensity-weighted centroid above half level, inside 0.45 × the local spacing. The world frame is given the image's handedness, so the rotation sign is stable and `rectify` never mirrors. Fitting: `fit_scale` is Levenberg–Marquardt on (θ, sx, sy), with translation solved in closed form. `fit_plane` uses `cv2.findHomography` (least squares + LM, optional RANSAC). With `distortion=True`, k1 and k2 are fitted jointly with the model by direct least squares on the mm residuals (the plane fit works in f-normalised coordinates).
- **Ruler** (`detect_ruler`):
  1. Sample a band along p1→p2: bilinear `cv2.remap`, 0.5 px along the line, averaged across the band.
  2. Remove a quadratic trend.
  3. Find the period as the smallest autocorrelation peak that is at least 50 % of the strongest. This avoids locking onto the 5×/10× long-tick period.
  4. Refine the period with a fine DFT and a parabolic log-peak fit.
  5. Fold the profile at that period to get polarity and phase.
  6. Locate each tick by a half-level centroid, then fit tick index against position by least squares (3 passes). The robust 3σ (MAD) rejection and an amplitude gate (≥ 40 % of the 90th percentile) drop noise where the line runs past the ruler.
  7. Locate the ticks again in the two half-bands. The shift between them gives the tick tilt β against the drawn line, and the pitch is corrected as `period = period_along_line · cos β`. A line drawn a few degrees off the ruler axis therefore still measures the true pitch.
- **combine_ruler**: each run measures `s(α) = √(sx²cos²α + sy²sin²α)`. Two runs are solved for sx and sy as a 2×2 system rather than assigned by name. It warns when the two scales differ by more than 0.5 % (both are kept), when the runs are not about 90° apart, or when a run's spread is above 5 %.
- **two_point**: mm/px is the mean over the picks, and the spread is the sample standard deviation (ddof = 1). `edge_snap` takes |d/ds| of a profile 3 px wide along the direction (±8 px). Among local maxima at least 50 % of the strongest it picks the one nearest the point, then refines it with a parabola. The point stays where it is if the contrast is below `min_contrast`.

## Uncertainty (1σ)

```
u = sqrt( (e_cal · L)^2 + Σ_i (pick_px · s_i)^2 )
e_cal = cal["rel_err"] if set, else rms_um / 1000 / spacing_mm   (spacing = target.pitch_mm or target.length_mm)
L     = measured length in mm
s_i   = local mm-per-px along segment i (Jacobian of px_to_mm at the segment midpoint)
pick_px = 1 (±1 px per picked length; one term per segment for paths and polygons)
```

The picking term is constant in mm, so the relative uncertainty grows as the length shrinks. A circle's diameter uses 2·s, because the radius is picked once. An angle gets `uncertainty_deg = deg(√((1/La)² + (1/Lb)²))`, where La and Lb are the arm lengths in px. Note that `rms_um / spacing` treats the per-point residual as a scale error. That overstates the error of a fit over many points, so it is conservative. Set `rel_err` to override it.

## Accuracy on synthetic images (from `pytest -s`)

| test | setup | result |
|---|---|---|
| ruler, horizontal line | 23.37 px / 0.1 mm, image turned 3°, blur σ 1.2, noise σ 8/255 | mm/px error 0.005 %, tilt found 2.90°, ticks ≤ 0.07 px from true, spread 0.10 % |
| ruler, line on axis | same image | 0.001 %, ticks ≤ 0.05 px |
| ruler, fine pitch | 6.13 px period, line 3× longer than the ruler | 0.02 %, exactly 35 of 35 ticks |
| checker 9×6 | 41.2 px/mm, 7°, k1 = −0.06, blur 0.8, noise 3 | scale error 0.002 %, θ = −7.0006°, rms 0.67 µm (max 1.3), k1 = −0.0598. Without the lens model: rms 16.6 µm |
| dots 9×7 | same | scale error 0.015 %, θ = −6.9998°, rms 0.52 µm, k1 = −0.0601. Without the lens model: 18.8 µm |
| perspective | 10 mm checker, strong oblique homography | worst plane distance error 0.014 % (scale model: 15.4 %), rms 11.8 µm vs 3112 µm |
| rectify | plane cal → 0.2 mm/px top-down view, re-detected | 0.19999 / 0.19999 mm/px, θ −0.0006° |
| edge_snap | step at x = 100.3, blur 1, noise 2 | 100.313 from either side |

## Test output

```
$ .venv/bin/python -m pytest tests/test_calib.py -q -p no:cacheprovider
...................                                                      [100%]
19 passed in 10.29s
```

---

# How to calibrate

A calibration turns image pixels into millimetres on the bench plane. It belongs to one camera at one source
resolution. Digital zoom, pan, flip and rotate in the app never change it, because measurements are made in source
pixels. The microscope's own zoom ring is invisible to software, so give each calibration a name ("0.7× ring",
"4.5× ring") and pick the matching one from the profiles list when you change the optics.

Open the panel with **⇹** in the tool bar, the **K** key, **Calibrate…** in the side panel, or a click on the
calibration chip. The panel floats over the image, so you can keep drawing on the image while it is open. Drag it by its title to
move it off the target (double-click the title to put it back); it remembers where you left it. While you drag a
pick, the panel fades so you can see what is under it. It has five tabs:

| tab | what you need | what you do | accuracy you can expect |
|---|---|---|---|
| **Grid** | a printed or glass checkerboard (count the *inner* corners: squares − 1) or a dot grid of known pitch | show the whole target with a light border around it, set cols / rows / pitch, press **Detect** | best: ≈ 0.01–0.1 % scale, separate X/Y scale and rotation. With **plane** the camera may look at the board at an angle; **lens distortion** also fits barrel / pincushion |
| **Ruler** | a stage micrometer or steel rule with regular ticks | drag a line along the tick marks, set the pitch, press **Measure ticks**. Each detected tick is drawn on the image. **2nd run ⟂**: drag a second line on a perpendicular ruler for separate X and Y scales | ≈ 0.01–0.1 %; the line may run a few degrees off the ruler axis and past its ends |
| **Two-point** | any feature of known length (a gauge block, a part you measured with calipers) | drag across it edge to edge (the **loupe** magnifies the image next to the cursor). **Repeat +** then drag again to add picks and see their spread. **Edge snap** moves each end onto the nearest edge along the line, to a fraction of a pixel. Type the length, **Save** | ±1 px per end: 0.2 % over 1000 px, 2 % over 100 px. Use long lengths and repeats |
| **Preset** | a known object: header pitch, IC pitch, ID card, coins | as two-point, with the length taken from the list | **rough**: real parts vary by 0.1–1 %. The calibration is flagged rough everywhere |
| **Check** | something of known length | drag across it with the calibration you want to test, type the true length, press **Check** | gives pass/fail and the error % against a tolerance (default ±1 %) |

Which method to use: a grid when you have one, especially for a new camera setup or anything tilted. Use a ruler
for a quick and still accurate scale. Use two points when nothing better is under the lens, with snap and repeats.
Use a preset only to get roughly right sizes. After every new calibration, check it once on something else of known
length.

A failed **Check** offers a correction factor (true / measured) and a button to apply it. Applying it makes a *new*
calibration ("… corrected"); the old one stays. Nothing is ever corrected silently. If the error is within the
picking uncertainty, the panel says so: pick again before you correct anything.

## Uncertainty

Every measurement in mm carries a 1σ uncertainty (see *Uncertainty* above). It has two parts. The calibration's
relative error (`rel_err`, shown as ±% in the chip) grows with the length. The picking error of ±1 px per segment
is the same at any length, so short lengths are relatively less certain. The overlay list and `scope overlay list`
show both, e.g. `5.000 mm ± 4.1 µm`. The label on the image shows the value only.

`rel_err` per method: grid and ruler use the rms residual divided by the pitch (conservative). Two-point uses
`sqrt((spread² + (√2/L_px)²) / n)`. A preset adds its 0.5 % object tolerance in quadrature. A migrated legacy
calibration uses `√2 / ref_px`.

## The chip and the warnings

The chip in the microscope header reads `CAL <name> · <µm/px or mm/px> · ±<rel_err> % · <age>`. It turns amber
(⚠) when:

- **rough**: a preset, or a calibration migrated from an older version (it kept only one drawn length);
- **poor fit**: the relative error is above 1 %;
- **old**: it is more than 7 days old. Check it again (the optics may have moved);
- **⚠ active calibration … — sizes are NOT shown**: it does not fit the live camera. Possible causes are another
  camera, another resolution, or another aspect ratio (which means a different sensor crop). Every size is then shown
  in px only, and mm coordinates from agents are refused. Pick a matching profile (● in the list means it fits the live
  camera, ○ means it does not) or calibrate again.

An overlay drawn on another camera, or at another aspect ratio, is shown in px only with a ⚠. Its points do not lie
on the plane that the live calibration describes. After a change of resolution on the same camera, overlays keep
their place, because points are stored normalized.

Two prompts appear at the bottom of the image. Neither blocks anything; **Later** hides a prompt until the next
change:

- when a session starts and the active calibration is older than 7 days ("re-check it");
- when the camera resolution changes ("re-check" or "calibrate / pick a profile").

In the browser, a scale model (X/Y scale + rotation, without lens distortion) is measured live, with the same
numbers as the server. For a plane model or a lens-distortion model, the browser shows the server's value. While you
drag such a shape it shows `px …` until you release it. It never shows a mm number it cannot compute exactly. The
scale bar is drawn only for scale models.

## Storage and migration

Calibrations are stored in `<config dir>/calibrations.json` (`{"version": 2, "items": [...], "active": id}`). Records
from older versions (`{px_per_mm, w, h, camera, optics}`) are migrated when the file is loaded, with every old field
kept: they become scale models with sx = sy = 1/px_per_mm and θ = 0, method `legacy`, flagged rough. The original file
is copied once to `calibrations.json.v1.bak` before the migrated form is written.

## API

All endpoints are on the local server. Points can be `norm` (0..1, the default for the API) or `px` (source
pixels): pass `units`. Every calibrate / use / check / correct / delete / recompute call is a timeline event, with
`author` from the body (or `X-Author`; the default is `agent`). Calibrating auto-starts a session like other
recorded actions. Errors are `{ok: false, error, message}`: 400 bad input, 404 unknown id, 409 no camera / no usable
calibration / incompatible, 422 target not found or fit refused, 504 the camera window did not send a frame.

| method + path | body / query | returns |
|---|---|---|
| `POST /api/scope/calibrate/grid` | `pattern` checker\|dots, `cols`, `rows`, `pitch_mm`, `model` scale\|plane, `distortion`, `name?`, `max_rms_pct?` (default 5), `save?` | `calibration`, `rms_um`, `max_um`, `rms_pct`, `points` (norm) + `points_px` for drawing, `warnings`. The grid is detected on the live frame, in an executor. Refused with 422 `not_found` or `rms_too_high` (the refusal still carries the points and the suggestion to use plane / distortion) |
| `POST /api/scope/calibrate/ruler` | `p1`, `p2`, `units`, `pitch_mm`, `band_px?` (12), `p1b`/`p2b?` for a second perpendicular run, `name?`, `save?` | `calibration`, `runs[]` (`ticks` norm, `ticks_px`, `n_ticks`, `spread_pct`, `tilt_deg`, `angle_deg`, `mm_per_px`), `mm_per_px`, `spread_pct`, `warnings`. A run with spread > 10 % is refused |
| `POST /api/scope/calibrate/two-point` | `p1`, `p2`, `units`, `length_mm` (or `length` + `unit` mm\|um) **or** `preset`, `repeats?` `[[p1,p2], …]`, `snap?`, `name?`, `save?` | `calibration` (presets: `target.rough`, flag `rough`), `n`, `mm_per_px`, `spread_pct`, `values`, `pairs` / `pairs_px` (after snapping), `snapped`, `warnings` |
| `POST /api/scope/calibration/save` | `pending_id`, `name?` | stores a result made with `save: false` (kept 10 min) |
| `GET /api/scope/calibration/presets` | | `items[]` `{name, mm, label, rough: true}` |
| `GET /api/scope/calibration/{id}` | `?residuals=1` | the record with `flags`, `age_days`, `compatible` + reason for the live camera, `active`, `last_check`, `checks` |
| `POST /api/scope/calibration/check` | `id?` (default: the active one if it fits), `p1`, `p2`, `units`, `true_mm`, `tol_pct?` (1) | `pass`, `error_pct`, `measured_mm`, `uncertainty_mm`, `correction_factor`, `within_uncertainty`, `suggestion`. Never applied. Stored as `last_check` |
| `POST /api/scope/calibration/correct` | `id`, `factor` (0.8–1.25), `name?` | a new calibration with every length × factor (`corrected_from`), made active |
| `POST /api/scope/calibration/recompute` | `ids: [overlay ids]` or `all: true`, `calibration_id?` (default active) | `changes[]` with `before`/`after`, `values`, `previous_values`, `previous_calibration_id`; `errors[]` for overlays from another camera / resolution. The overlays keep `previous_values` |
| `GET /api/scope/calibrations` | | `items`, `active`, `resolved` (null on a mismatch), `warning`, `frame` |
| `POST /api/scope/calibrations` | `points` + `units` (or `px_length`), `length`, `unit`, `optics` | the original one-length calibration (now a two-point record) |
| `POST /api/scope/calibration/use` | `id` or null | `active`, `resolved`, `warning`, `flags` |
| `DELETE /api/scope/calibrations/{id}` | | `deleted` |

`GET /api/scope/overlays` (and the WebSocket `overlays` message) now also has `calibration_flags`. Each item adds:
`measure` (the dict, with `uncertainty_mm` and, for rect/ellipse, per-axis uncertainties), `uncertainty`
`{mm, deg, text}`, `measure_text_u`, `measured_with` (calibration id) and `measure_warning`. `measure_text` keeps its
old format. Overlays created while a calibration applies store `values` + `calibration_id`, which recompute keeps as
`previous_values`. After each calibration, a WebSocket `cal_viz` message carries the detected points / ticks / picks,
so every window can draw them (pop-out and Composite included).

## CLI

Points are source px by default (`--units norm` for 0..1). Exit codes: 0 ok, 1 refused (and a failed check),
2 usage, 3 server down. `--json` prints the server's reply. `--author` defaults to `agent`.

```
benchctl scope calibrate grid --pattern checker --cols 9 --rows 6 --pitch 1.0 [--plane] [--distortion] [--name N]
benchctl scope calibrate ruler --p1 x,y --p2 x,y --pitch 0.1 [--p1b x,y --p2b x,y] [--band PX] [--units px|norm] [--name N]
benchctl scope calibrate two-point --p1 x,y --p2 x,y (--length MM [--unit um] | --preset NAME) [--repeat "x,y x,y" ...] [--snap] [--name N]
benchctl scope calibration list | presets | use ID|none | none | show ID | delete ID
benchctl scope calibration check --p1 x,y --p2 x,y --true MM [--id ID] [--tol PCT]
benchctl scope calibration correct ID --factor F
benchctl scope calibration recompute [--all | --ids ov_1,ov_2] [--id CAL]
benchctl scope cal …            (alias; `scope cal add --points … --length L` still works)
```

Example (from `tests/benchctl_transcript.sh`, on a synthetic frame drawn at 30 px/mm = 33.333 µm/px):

```
$ benchctl scope calibrate grid --pattern checker --cols 9 --rows 6 --pitch 1.0 --name "checker 1 mm"
calibration cal_3f9ce6 checker 1 mm: 33.3336 µm/px ±0.07 %  54 points, rms 0.7123 µm (max 1.5149)
$ benchctl scope calibrate ruler --p1 325,470 --p2 955,470 --pitch 1.0 --name "ruler 1 mm"
calibration cal_f364d6 ruler 1 mm: 33.3331 µm/px ±0.01 %  run 1: 21 ticks, spread 0.013 %, tilt -0.00°
$ benchctl scope calibration check --p1 700.3,200 --p2 1000.3,200 --true 10.4
FAIL  measured 9.9999 mm ± 34.1 µm vs 10.4 mm true: error -3.847 % (tol ±1.0 %)
  scale × 1.04001 would make this length read 10.4 mm. Not applied: …
```

## Tests

- `tests/test_calib_api.py`: every endpoint against the real app (aiohttp test client). A fake camera client joins
  over `/ws` and answers frame requests with synthetic checkerboard / ruler / edge PNGs. Also covered: legacy
  migration, the camera / resolution / aspect guard, overlays from another camera, recompute keeping previous
  values, check pass / fail, the presets' rough flag, and uncertainty on measurements.
- `tests/e2e_calib.mjs`: headless Chrome whose fake camera plays `tests/make_calib_video.py`'s frame. Covers
  two-point with the loupe, snap and repeats; ruler (ticks drawn); grid; the chip; Check; profile switching; plane
  model; resolution mismatch; the re-check prompts; Composite.
