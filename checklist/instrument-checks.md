# Bench Journal instrument checks

Use **Journal → Checklist → Start instrument checks** while no session is running. The CLI equivalent is
`bin/benchctl session instruments`. Either starts a journal using this procedure for one session only.
The checklist never connects instruments, changes settings or switches outputs. Keep the microscope off.
Check the project selection first. An active project may sync the journal and exported images.

These are low-voltage functional checks. The windows below are proposed screening limits for this procedure.
They do not certify accuracy or replace the instrument manuals. A green reading covers only that value.
Record the step verdict separately. Use **Skip** with a reason for a missing fixture or unsupported feature.
If a value fails, save the evidence, stop the output and resolve the cause before continuing that test.

## Setup

**T1 · Isolate the bench.** Leave boards, mains circuits and other supplies disconnected. Inspect leads and
insulation. Start with both outputs physically off and test leads detached. Use the device manuals and rated
power adapters. Keep the physical controls within reach. A missing reply is an unknown state. If indicated
output, protection or wiring is unexpected, switch off at the instrument and disconnect its power if necessary.
Never use a current jack, a short circuit or a live circuit for a resistance or continuity check in this procedure.

**T2 · Establish identity.** Close competing instrument apps. Connect the 2C23T running OpenScope and the DPS-150
in Direct mode. Confirm the physical device labels, firmware and ports. A simulator badge invalidates a physical
result. Record firmware, connection route and original settings in the notes. Verify the DPS reads STOP and the
generator is stopped. Leave 2C23T control off until you need to change mode. Verify every change on the panel.

## Multimeters

**M1 · Resistance.** With the leads off the circuit, select DMM resistance. Black goes to COM and red to the
voltage/resistance jack. Disable HOLD and REL. Read a loose, unpowered 1 kΩ ±1% resistor. Take a live reading
in the checklist. Screen for 970–1030 Ω. Lift one lead and verify the overload indication replaces the reading.
For continuity, disconnect, select continuity and compare open probes with the probe tips touching each other.
Disconnect again before changing function. Repeat on other meters and note the readings and meter IDs.

**M2 · DC voltage.** Select DC volts with HOLD and REL off. Use a fresh, isolated 1.5 V alkaline cell in a holder.
Connect black to negative and red to positive. Check polarity, units and the panel against the app. Take a live
reading. A fresh cell should screen at 1.45–1.65 V. Disconnect. A cell outside this window needs an independent
check before drawing conclusions about the meter. Toggle HOLD and back with the leads disconnected and verify
the control state on the instrument.

**M3 · Cross-check.** With the first meter detached, measure that same cell using another battery-powered meter
in DC volts. Record its reading. Compare against M2 within 0.05 V. Repeat for any additional meters in the notes.
Without a second meter, skip M3. Remove both DMM leads before using the generator or scope.

## Signal generator and oscilloscope

**G1 · Configure stopped.** Leave the DPS off. With the generator stopped, choose a square wave, 1000 Hz, 1.0 V
amplitude setting and 50% duty. Disable sweep and FM. Confirm those settings on the device. Changing a field
should leave the output stopped. Do not infer physical amplitude or offset from the setting alone.

**S1 · Channel 1.** Use the 2C23T generator as a source only if the installed firmware supports output in Scope
mode. With output off, connect CH1 to the generator output, tip to signal and clip to return. Match probe and
channel at 1×. Use DC coupling, rising auto trigger on CH1, 500 mV/div and 200 µs/div as starting points.
Run the generator and scope. If changing mode stops output, use a known isolated low-voltage 1 kHz square
source for the scope and an independent scope for generator checks. Mark unavailable measurements skipped.
Record the source. Capture a stable, unclipped CH1 trace. Check 950–1050 Hz, 0.95–1.05 ms between rising edges
and 45–55% positive duty. Compare the panel, app and cursors. Record Vpp and the capture name.

**S2 · Channel 2.** Stop the source before wiring. Connect CH2 to the same signal, using the very same return for
both clips. The grounds are common. Never attach clips to different potentials. Match probe factors and coupling.
Enable both channels and restart the source. Check CH2 at 950–1050 Hz. Verify both edges align and the amplitudes
agree at the same scale. Stop and resume acquisition. Capture both channels, then turn off the source.

**G2 · Change and stop.** With output stopped, change the generator to 2000 Hz. Observe the output on a scope.
Check 1900–2100 Hz and roughly half the previous period. Switch to a sine wave with output stopped and verify
the shape after restarting. Stop again. Check the physical output stops on a running scope and that the app
reports stopped. A frozen trace or a settings read-back alone cannot confirm this. Disconnect the probes.

## DPS-150

**P1 · OFF and confirmation.** Leave the terminals unloaded. Use only the micro-USB data connection to the host
and a separate suitable power input. With output OFF, set 3.00 V and 0.050 A. Read back both settings and
check the physical panel. Open Output ON and cancel. Verify STOP. Keep all protections enabled. A mismatch,
active protection or missing confirmation ends this section. Only a person present should authorize output.

**P2 · No load.** Use an independent battery-operated meter with USB detached, in DC volts, black in COM and
red in the voltage jack. The 2C23T may serve as that meter only after release, USB removal and removal of scope
and generator cables. With DPS OFF, clip across the terminals with matching polarity. Confirm 3.00 V and
0.050 A again. Manually turn ON, check CV and compare the live and independent readings at 2.90–3.10 V.
Turn OFF and verify STOP and a return to near zero on the independent meter before touching any wiring.
If no independent meter is available, leave the supply off and skip P2–P4.

**P3 · Loaded voltage.** Optional. Use a verified 100 Ω ±1% resistor rated at least 0.5 W. With output OFF and
zero verified, attach the resistor across the output in parallel with the voltmeter. Confirm 3.00 V and 0.050 A,
then manually enable. Expect CV, 2.90–3.10 V and 27–33 mA. Nominal dissipation is 0.09 W. Verify against the
independent meter. Turn OFF, check STOP and verify near zero externally.

**P4 · Current limit.** Optional, after P3 passes. Keep the same resistor and voltmeter. With output OFF, keep
3.00 V and lower the limit to 0.020 A. Confirm both before manually enabling. Expect CC, 18–22 mA and
1.80–2.20 V across the load. Nominal dissipation is 0.04 W. Check the independent meter. Turn OFF and verify
STOP and near zero externally. Never test the limit by shorting the output.

## Finish

**T3 · Close and export.** Confirm both outputs off physically. Disconnect fixtures. Restore recorded settings
only while stopped and leave outputs off. Disable 2C23T control. Release both links. Mark every step pass, fail
or skip, with notes for exceptions. Stop the session and export. Check the saved journal, meter and DPS rows,
scope PNG and CSV files and report against the steps performed. The next ordinary session uses your usual checklist.

## Equipment references

See the [FNIRSI 2C23T specifications](https://www.fnirsi.com/products/2c23t) and the
[manufacturer's 2C23T manual](https://www.fnirsi.com/pages/manuals-firmwares?category=oscilloscope-multimeter),
particularly the probe interface, signal generator measurement and common-ground notices. For power supply
capabilities see the [FNIRSI DPS-150 specifications](https://www.fnirsi.com/products/dps-150). The
[driver notes](../docs/DRIVER-2C23T.md) describe the OpenScope-specific communication requirements.
