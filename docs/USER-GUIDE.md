# User guide

## Connecting the instruments
On each main-window launch, the status button beside the server dot shows **Idle** or a count such as
**1 linked**. Open it for instrument links, reading age and available output and meter status. The check
uses the server's current data. It sends no device commands and leaves the physical checklist untouched.

Click the **Disconnected** or **Released** badge for connection options. **Connect** finds the instrument by its USB ID (DPS-150 `2E3C:5740`, 2C23T
`2E3C:5720`) and opens its port. If another program holds the port, the panel says so and waits. Close that program
and press **Retry**. **⏏ Release** frees the port for another program. **Auto-connect** (off by default) connects
whenever the instrument appears. For the DPS-150, connect its **micro-USB** data port (the USB-C port is power only).

When a link drops, the badge changes in place. The 2C23T keeps its panel open and labels the last
scope frame. Use **DMM** or **Oscilloscope** to review available data without switching the device.
Time charts stop advancing while disconnected. Zoom, pan, cursors and the session window still work.
A reconnect follows the reported device mode again. The last frame stays in memory only. Use **Capture**
before releasing the port to save the waveform in the session.

If your scope plugs into a Linux computer, [set up the Bench PC link](BENCH-PC.md). Select
**Bench PC** in the disconnected badge and connect. This keeps USB storage on the bench PC
and uses SSH for measurements and LCD imports. **Local USB** returns to the Mac's USB ports.

**Save LCD** in the 2C23T header saves a screenshot of the actual device display. Use a direct or Bench PC
connection and enable **control** because the firmware writes an image to its own drive.
Bench Journal keeps the port open. In Bench PC mode the scope drive stays unmounted and
import takes about ten seconds. With local USB, when macOS exposes a single new image on the matching
mounted drive, the app previews it and saves a PNG in the Journal. Otherwise, a confirmed save
remains on the instrument. Check the drive before repeating a timed-out request.
Use **Capture** on the scope for waveform data and a plotted PNG.

During an active session you can also save from the 2C23T front panel with control off.
Keep the direct or Bench PC link connected. When the scope announces a successful save,
Bench Journal checks for one new image and adds it to the Journal. Let one import finish
before taking another. If it cannot identify the new file, it logs the save without a picture.

LCD filenames and PNG metadata include the local date, time, UTC offset and original BMP
name. **Requested** means the Mac time just before Bench Journal asked for the save.
**Save observed** means the Mac time when the scope confirmed a front-panel save.
The Journal shows that time even if import takes several seconds. The scope does not supply
a capture clock. Screenshots taken while disconnected have no recoverable time from the file alone.

## Layout
Four views, from the header or the keys:

- **All** (`0` or `Esc`): every instrument fits the window with no scrolling (checked at 1440×900, 1728×1117 and 2560 wide).
- **Focus** (`1` DPS, `2` 2C23T, `3` microscope): one instrument fills the available width. Switch using the
  top bar or the number keys. Press `0` or `Esc` to return to All.
- **Composite** (`4`): one 1920×1080 picture with a main source and picture-in-picture tiles, for recording.

The **Journal** drawer (`J`) holds the timeline, the checklist and **Project & sync**. It slides over the instruments
and never pushes them off screen. In the desktop app, **⧉** pops an instrument out into its own window; the camera
moves with it, since it is never opened twice.

## DPS-150
The panel shows output V, I and P, input voltage, temperature, CV/CC, output and protection state, with a chart.
- **Setpoints:** the coarse and fine steppers (`« ‹ › »`; ↑/↓ coarse, ⌥↑/↓ fine) stage a value (shown amber)
  until **Apply** or Enter.
- **Output ON…** opens a confirm dialog with freshly read-back setpoints. **OUTPUT OFF** is always enabled.
- **Presets M1–M6:** click loads one into V/I; ⌥-click saves V/I into it.
- **Other controls:** OVP, OCP, OPP, OTP and LVP, the Ah/Wh counter, display brightness and beeper.
- **Guards:** above 20 V or above 5.1 A is refused, and so are protection values outside the supply's ranges.

## 2C23T (OpenScope firmware)
Press **2** to focus the 2C23T. The panel shows the mode reported by the instrument, including when
**Control** is off. A change on the device also brings the panel back from another focused instrument
or Composite unless a recording is active or the 2C23T has its own window. In **All**, the panel changes
in place. On connection the panel waits for a mode announcement or a meter or scope reading. Some
firmware only announces a mode after you change it on the device.

To change the hardware mode or settings from the app, turn on **Control**. It starts off each time the
server starts. The mode buttons send commands to the instrument. Following the device leaves control off.
- **DMM:** a function grid (DCV, ACV, Ω, continuity, diode, capacitance, DCA, ACA, DCmA, ACmA, °C, °F, Auto), plus
  Hold, Rel and min/avg/max. Some firmware sends changes only. **Last received** marks an older reading.
  **HOLD/REL unknown** means the meter has not confirmed those switches over USB.
- **Continuity:** the strip above the DMM plot records open and closed transitions even when the combined
  diode and continuity mode switches units. The app labels a valid overload as Open and a valid reading
  from 0 up to, but excluding, 50 Ω as Closed. A voltage alone cannot establish contact.
  The timeline keeps scrolling when the tips lift. OPEN leaves a gap in the numeric trace.
  The continuity strip stays in place when you zoom or pan beyond a recorded contact.
- **Meter history:** Ω, kΩ and MΩ share one resistance scale. Different quantities use separate colored
  axes. The left axis follows the latest quantity in view. Y inputs and cursors use its base unit.
  The journal and markers keep the units sent by the meter. For earlier readings choose the **session**
  window, then zoom into the period of interest. Shorter windows scroll past older samples as usual.
- **Scope:**
  - **Acquisition**, **Timebase** and **Trigger** sit above the graph.
  - **CH1** and **CH2** each group the channel switch, device V/div and AC/DC coupling with the
    channel's measurements. Turn on **control** to change device settings. The **Display** buttons
    change the scale for just that trace, and **Zero** moves its zero line. Both work with control off.
    Channel panels sit below the graph in tall windows and beside it in shorter desktop windows.
  - **Timebase and V/div:** the − and + buttons change them one step at a time. Picking a value from the list
    steps the device there. The list is a plain 1-2-5 series; a value the device does not have is refused with
    the setting it stopped at.
  - The **12 × 8 grid** has five ticks per division. The top arrow marks the midpoint of the captured
    record. Each numbered tag marks that channel's zero volts. The default spacing follows the full
    OpenScope display. If you moved a trace on the instrument, match it with the channel’s
    **Zero** slider. The USB waveform stream omits those custom positions.
  - **Trigger** shows the level on the source channel when reported. Some firmware, including
    v2026.12.10, omits extended status. In that case the app marks the trigger unavailable and disables
    the controls that require extended status. Use the device screen to check trigger and coupling.
  - **Measurements:** per channel: Vpp, Vrms, Vavg, Vmax, Vmin, frequency, period, duty ±, rise and fall. Each value
    is tagged **fw** (from the device) or **calc** (computed from the frame), and shows "—" when it can't be
    measured. With raw samples available, the app skips calculated timing for traces spanning fewer than
    three ADC counts. Firmware Vpp can cover a longer record than the 300 visible points.
    In All view the measurements are compact rows.
- **Signal generator:** the header shows the output state, waveform, frequency, amplitude setting,
  duty cycle and calculated period. The preview draws ideal square, sine, triangle, sawtooth and DC
  shapes from the settings. Use the oscilloscope to measure the actual signal. A missing readback
  shows as unknown. If the instrument reports a running generator in another mode, the header
  keeps **Stop generator** available with control enabled.
- **Capture:** saves the waveform as CSV + PNG into the session.
- **Not offered:** a manual DMM range (the firmware auto-ranges) and a generator offset (no command for it).

## Charts (DPS, DMM, scope)
- **Window:** 10 s, 1 min, 5 min, 15 min or the whole session.
- **Y axis:** auto or manual per trace. On the scope, each channel has its own **Display** V/div.
- In **Zoom** (**View** on time charts), use the X and Y −/+ buttons or drag each zoom slider independently. The sliders run from
  1× to 50× with stops every 5×. X changes the time span and Y changes the vertical scale.
  The separate position slider and mini-map move through the record. Wheel zooms X, Shift-wheel
  zooms Y and Shift-drag pans horizontally. **Hold Space and drag** inside the plot to move it in
  both directions. This works at 1× and while disconnected. **Reset** restores both axes. These controls leave acquisition settings
  and cursor values unchanged.
- **Hold:** ⏸ or `H` freezes the view while logging continues.
- **Markers:** click in ⌖ mode, or hover and press `M`. Each one records its values. The strip shows the last two
  markers' Δt, ΔV, ΔI, ΔP (1/Δt on the scope).
- **Cursors:** X, Y or XY pairs with drag handles that snap to the trace. The readout is editable: type a value.
  Keyboard: Tab selects a cursor, arrows move it 1 px, Shift+arrows 10 px.
- **Levels and annotations:** horizontal level lines; shaded range annotations from agents.
- **Export:** ⤓ saves the visible window as PNG + CSV into the session.

## Microscope
- **Camera:** device and resolution pickers. The live view has digital zoom (slider or wheel), pan, rotate 90°, flip,
  freeze and crosshair/grid guides. The camera starts again by itself if it was on last time; add `?autocam=0` to
  the address to open the window without starting it.
- **Drawing tools:** line `l`, caliper `c`, rectangle `r` (W×H), circle `o` (Ø), angle `a`, text `t`, select `s`,
  eraser `e`, calibrate `k`. The keys work while the pointer is over the microscope or it is the focused panel.
- **More keys:** `f` freezes the image, Space takes a snapshot. To pan: hold Space or Alt and drag, or drag with
  the middle button.
- **Agents:** an agent can add arrows, ellipses, polygons, paths, numbered pins, crosshairs and text, grab the
  current frame, and point at something with a blinking pin. With **follow agent** switched on (in the Overlays
  box), a pointer from an agent brings the microscope to Focus. See the [agent guide](AGENT-GUIDE.md).
- **Overlays stay on the part:** they are stored in image coordinates, so they follow zoom, pan, rotate and flip.
  Each one shows its author and is logged in the timeline with its measurement.
- **Editing:**
  - **Right-click** an overlay (or Ctrl-click, or a two-finger click) for Delete, Edit label, Colour, Lock, Hide,
    Copy value and Add to journal.
  - **On empty image:** Clear all, Clear agent marks, Hide overlays.
  - **Select:** click; Shift-click or drag a box selects several, then press Delete.
  - **Eraser:** removes whatever it crosses, but never a locked overlay.
  - **List:** the overlay list has eye and trash buttons.
  - **Undo/redo:** ⌘Z / ⇧⌘Z, 100 steps; one eraser stroke is one step.
  - Agents' overlays can be removed like your own; the timeline records who removed whose.
- **Calibration** (`K`, or click the chip): see [CALIBRATION.md](CALIBRATION.md).
  - **Methods:** a grid target (most accurate; also handles a tilted camera and lens distortion), a ruler whose
    ticks are found automatically, two points with a loupe and edge snap, or a rough preset such as a header
    pitch or a coin.
  - **Results:** every mm value carries an uncertainty. **Check** compares the calibration with a known length
    and offers a correction, which is only applied when you say so.
  - **Profiles:** keep one calibration per optics setting and pick it from the list.
  - **Safeguards:** the chip in the header always names the active calibration. If the camera or resolution
    doesn't match it, the app shows pixels and a warning. Two cameras with the same label and resolution
    can look identical to the app. Check a known length after swapping cameras or changing optical zoom.
    Digital zoom leaves calibration unchanged.
- **Snapshot** (camera icon in the microscope header) saves two PNGs at full camera resolution, one clean and one with overlays and the scale bar. Every
  measurement goes into the timeline.
- **REC** under the red dot in the header starts recording. Click **STOP** to finish. The desktop app and Chrome use MP4 (H.264). Other browsers use WebM.

## Composite
Pick a main source (scope, microscope, DPS or DMM) and up to three picture-in-picture tiles. Drag a tile to move it
(it snaps to corners) and drag its corner handle to resize; the toolbar sets corners and sizes. Presets keep layouts. Three are included:
- "Scope + microscope PiP + DPS"
- "Microscope + DPS"
- "DPS + DMM + microscope"

**Snapshot** saves the 1920×1080 picture together with each source's own files. **Record** writes a 30 fps video
(15 fps if the machine can't keep up; the toolbar shows the rate). Right-click over the microscope edits overlays
here too.

## Sessions and reports
**Start session** creates `~/Bench Sessions/YYYY-MM-DD_HHMM_<name>/` containing:
- `session.json` and `events.jsonl` (the timeline);
- `dps.csv` (about 2 Hz) and `dmm.csv` (each received direct meter reading);
- `markers.json` and `checklist.json`;
- folders `images/`, `scope/`, `charts/` and `video/`.

Stop video recording and let scope captures finish before stopping the session. Stop the current session
before starting another or changing projects. Inside a project, sessions and reports live under its folder.
Use `benchctl session resume ID` to continue a stopped journal in the current project.

The Journal timeline and live DMM and DPS charts use the computer's local 24-hour clock. Hover over
a timeline time to see its recorded date, offset and elapsed time. The header shows session duration.

While a session is running, open **Journal → Timeline** and select **Remove** next to a note or marker
you added there. **Undo** restores it at its original time. You can undo up to 100 removals, newest first,
until the session ends. Device activity, automatic notes and agent entries stay in the journal.
Export again to update an existing report. Earlier Git commits keep their original contents.

Anything saved with no session running starts one named `quick`. **Export** writes `report.md` and `report.html`
(plots, images, the timeline with overlays, markers and measurements, and the checklist) into the report folder
(default `~/Bench Sessions/reports/`; set `report_dir` in config.json).

## Checklist

With no session open, select **Journal → Checklist → Start instrument checks** to run the
[bench procedure](../checklist/instrument-checks.md). Check which project is active first. The procedure
uses your usual journal storage and sync settings. It needs no camera. Open each section, select a step title
to read its instructions, then use **Take reading** for a connected instrument or type the value in the
displayed unit and select **Save**. Press Enter to save a note. Record a verdict and tick the step when done.

Live readings for this procedure check mode and freshness. Use the indicated DMM function with HOLD and
REL off. DPS setpoints require STOP and output readings require the specified CV or CC mode. When a value is
refused, check the panel and record any discrepancy. Stop the session to return to your default checklist.

The checklist in the Journal drawer is bound to the running session. Each step cites a source document and line
range. Readings can be typed in or taken live from the DPS or the DMM. Each one is judged pass or fail against the
limits in the checklist file; suggested supply settings are copy-only, so the checklist never writes to the supply.

Limits include their endpoints unless the check specifies `exclusive_min` or `exclusive_max`. A relative
check needs the reference reading first.

The bundled example is `checklist/example-first-power-up.json`. For your own:
1. Copy the example and its source document.
2. Edit them.
3. Put the JSON in `~/Library/Application Support/Bench Journal/checklists/` (the first `*.json` there is used), or
   set `"checklist": "/path/to/file.json"` in config.json.

## Projects and GitHub sync
Open **Journal → Project & sync → New project**, enter a name and choose the storage layout before clicking **Create**.

- **Separate repository per project** is the default. Each folder has its own Git repository on `main`.
- **Shared repository · branch per project** gives each project a separate folder and an independent
  branch. For example, “Meter checks” uses `projects/meter-checks`. Git must support `worktree add --orphan`.
  Create a private GitHub repository for the first project or link an existing one. For each additional
  shared project, link that same repository to publish its branch. Other projects stay local until linked.
  Everyone with read access to the repository can see its published branches.

Stop the current session before switching projects. The drawer shows the active folder and branch.

- **Commits:** automatic, after a short debounce, and immediately on session stop, snapshots and checklist verdicts.
- **Sync to GitHub:** you need a credential, and there are two ways:
  - Use the GitHub CLI's login (`gh auth login`).
  - Paste a fine-grained token with Contents read/write access to the repository.

  A third button, sign-in with GitHub's device code, appears only if you set an OAuth app client id (with device
  flow enabled) as `oauth_client_id` in config.json. Bench Journal ships without one.

  Projects using a Keychain token share one entry. Replacing or removing the token affects all of them.
  The drawer shows only its last four characters. Removing the `gh` login from a project leaves the shared
  token and the CLI's login intact.
- **Remote:** create a new repository (**private** unless you confirm public) or link an existing one.
- **Status:** the header chip shows synced, pending, offline or diverged.
- **Diverged remote:** sync stops and shows what happened. It never force-pushes.
- **Content:** choose what to sync (session, events, CSV, checklist, images, scope, reports). Videos are off by
  default and go through Git LFS when on. Excluding a category removes its tracked files from the next
  commit. Local files and earlier commits keep their copies. Check reports separately for embedded images.

## Configuration
`~/Library/Application Support/Bench Journal/config.json`, every key optional:
```json
{ "user_name": "sam", "sessions_dir": "~/Bench Sessions", "report_dir": "~/Documents/bench-reports",
  "checklist": "~/Documents/my-checklist.json" }
```
Restart the server after editing it: `launchctl kickstart -k gui/$(id -u)/com.ivgdesign.bench-journal`.
