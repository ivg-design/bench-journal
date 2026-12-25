# Agent guide

Bench Journal is built so that an AI agent (or a script) can look at the bench, point at things and keep notes next
to the person at the bench. Use `benchctl` ([CLI.md](CLI.md)) or the HTTP API ([API.md](API.md)).

## Ground rules
- **Say who you are.** Pass `--author NAME` (or set `BENCH_AUTHOR`). Short and lower-case, e.g. `agent`, `reviewer`.
  Your name goes on every overlay, marker and timeline entry, and your overlays get their own colour.
- **Reading is free; writing is the person's call.** Prefer status, measurements, frames and markers. Change
  instrument settings only when asked.
- **Never switch a real supply on by yourself.** `dps on` needs `--yes-output-on` and goes through a fresh read-back
  and a 30 s confirmation token. Only use it when the person at the bench has said so. Check `benchctl dps status`:
  it says whether the link is an emulator.
- **Accept refusals.** A guard refusal (`guard_v`, `guard_i`, `range`, `sanity`, …) is final. Report it; don't look for
  another way to the same result. There is no force option anywhere in Bench Journal.
- **2C23T writes need the control gate**, which the person turns on (`meter control on`). It is off at every server start.
- **Credentials are not yours.** GitHub tokens and repository setup happen in the app's window only; the API refuses
  them from agents and never returns a token.

## Looking
```sh
benchctl status                                  # everything in four lines
benchctl --json status                           # the same as JSON
benchctl meter scope measure                     # Vpp, Vrms, freq, duty, rise/fall per channel (fw vs calc)
benchctl meter dmm read
benchctl scope frame -o now.png                  # the microscope's current frame (+ size and calibration)
benchctl scope frame --with-overlays -o marked.png
benchctl scope overlay measurements              # every overlay's measurement, in mm when calibrated
benchctl session events --limit 40               # what happened recently
```

## Pointing things out
```sh
benchctl scope point --x 0.42 --y 0.31 --label "cold joint?" --ttl 20     # a blinking pin
benchctl scope overlay add arrow --points "0.62,0.22 0.52,0.36" --color attention --label "bridge" --blink
benchctl scope overlay add circle --points "0.47,0.42 0.50,0.42" --label "check this pad"
benchctl scope overlay add rect --points "1.0,1.0 3.5,2.0" --units mm      # needs a matching calibration
benchctl scope follow on                          # (the person's choice) your points bring the microscope to Focus
benchctl marker add dps --t now-30s --label "current step"
benchctl chart annotate dps --range now-60s..now-20s --label "warm-up"
benchctl meter scope cursor set --cmode x --x1 0.5ms --x2 1.5ms           # shared with the UI
```
Coordinates are normalized (0..1 of the frame) by default; `--units px` uses the frame's pixels, `--units mm` needs
a calibration that matches the camera and resolution (otherwise it is refused, never guessed). Use `--ttl` for
temporary pointers so you don't leave clutter; the person can remove any of your overlays, and the timeline records
it.

## Recording what you found
```sh
benchctl note "ripple 38 mV p-p at 5.10 V, within the 50 mV limit"
benchctl snapshot --label "after rework"          # two PNGs + every measurement into the session
benchctl snapshot --composite --preset "Scope + microscope PiP + DPS"
benchctl checklist show
benchctl checklist reading B3 v33 --live          # takes the value from the instrument the step names
```
Notes are cheap: write down what you measured and why you think it matters. The session report collects them with
the plots and images.

## Exit codes
`0` ok · `1` refused or error (the message says which guard and why) · `2` usage · `3` server not reachable.
With `--json` every reply is one JSON line with `ok`, and `error`/`message` when refused.
