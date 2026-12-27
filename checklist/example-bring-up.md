# Example board bring-up procedure

This is a generic example that the bundled checklist (example-first-power-up.json) cites line by line.
Replace it with your own procedure: put your checklist JSON in ~/Library/Application Support/Bench Journal/checklists/.

1. Inspect the board under the microscope: solder bridges, missing or rotated parts, flux residue.
2. With the board unpowered, measure the resistance from VIN to GND: it must be above 1 kΩ (1000 Ω, no short).
3. Measure the resistance from the 3.3 V rail to GND: it must be above 500 Ω.
4. Set the bench supply to 5.00 V with a 0.10 A current limit, output off, and connect the board.
5. Switch the output on. The input current must settle under 50 mA; switch off at once if the supply goes into CC.
6. Measure the 3.3 V rail with the meter: 3.20–3.40 V.
7. Scope the 3.3 V rail: ripple under 50 mV peak-to-peak at 1 ms/div.
8. Note the idle current and the temperature of the regulator after 2 minutes.
