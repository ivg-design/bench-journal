#!/bin/bash
# benchctl against the test server (:8788) whose direct drivers are on the pty emulators. Never a real port.
HERE="$(cd "$(dirname "$0")" && pwd)"; RUN="${BJ_TEST_RUN:-$HERE/run}"; mkdir -p "$RUN"
export BENCH_URL=http://127.0.0.1:8788 BENCH_AUTHOR=agent
B="$(cd "$(dirname "$0")/.." && pwd)/bin/benchctl"
S=$(curl -s $BENCH_URL/api/state | python3 -c 'import sys,json;d=json.load(sys.stdin);print(d["dps"].get("status",{}).get("port",""),d["dps"].get("status",{}).get("emulator"),d["o2"].get("status",{}).get("port",""))')
echo "PRECHECK (ports, emulator): $S"
case "$S" in /dev/ttys*" True /dev/ttys"*) ;; *) echo "ABORT: not on the emulators"; exit 1;; esac
node "$HERE/hold_page.mjs" "$BENCH_URL/?autocam=1" 150 > "$RUN/hold.out" 2>&1 & HOLD=$!
for _ in $(seq 1 60); do curl -s $BENCH_URL/api/state | grep -q '"camera_tabs": 1' && break; sleep 0.5; done
run() { echo; echo "\$ benchctl $*"; "$B" "$@"; echo "[exit $?]"; }
run status
run session start benchctl transcript
run dps set --v 5.10 --i 0.300
run dps set --v 25
run dps set --i 5.2
run dps presets
run dps preset save 3 5.10 0.300
run dps preset save 2 24 1
run dps preset load 3
run dps protect opp 40
run dps protect otp 150
run dps protections
run dps metering on
run dps device volume 0
run dps on
run dps on --yes-output-on
run --json dps status
run dps off
run meter scope run
run meter control on
run meter dmm func RES
run meter dmm rel toggle
run meter dmm rel 0
run meter dmm range
run meter dmm func DCV
run meter dmm read
run meter mode scope
run meter scope tb 1ms
run meter scope tb +
run meter scope vdiv 1 1v
run meter scope ch 2 on
run meter scope coup 1 ac
run meter scope trig --mode normal --src 1 --edge rise --level 140
run meter scope trig --level 300
run meter scope single
run meter scope run
run meter capture --label "1 kHz test tone"
run meter gen wave square
run meter gen freq 2500
run meter gen amp 5
run meter gen offset 0.5
run scope cal add --points "100,100 1100,100" --units px --length 10 --unit mm --optics "test 100 px/mm"
run scope cal list
run scope overlay add arrow --points "0.62,0.22 0.52,0.36" --color attention --label "cold joint?" --blink
run scope overlay add circle --points "960,540 1010,540" --units px --label "via"
run scope overlay add line --points "2,2 7,2" --units mm --label "5 mm ruler"
run scope overlay add pin --points "0.3,0.7" --number 1 --label "TP1" --ttl 30
run scope overlay add blob --points "0,0"
run --author agent-b scope overlay add polygon --points "0.7,0.6 0.8,0.58 0.83,0.7 0.72,0.74" --color cyan --label "flux"
run scope overlay list
run scope point --x 0.4 --y 0.5 --label "look here"
run scope frame --with-overlays -o "$RUN/benchctl-frame.png"
run scope snapshot --label "with agent marks"
run scope overlay clear --only agent-b
run scope overlay list
run marker add dps --label "before load"
run marker add dmm --t now-5s
run marker add scope --t 0.5ms --label "edge A"
run marker add scope --t 1.5ms --label "edge B"
run marker list
run marker delta S1 S2
run marker level dps 5.1 --label "target"
run chart window dps 5m
run chart y dps 0 8 --trace V
run chart hold dmm on
run chart annotate dps --range now-30s..now-10s --label "warm-up"
run chart export dps --window 1m
run note "benchctl transcript: all good on the emulators"
# calibration: a second page whose fake camera plays a synthetic frame at a known 30 px/mm (newest camera wins)
"$HERE/../.venv/bin/python" "$HERE/make_calib_video.py" "$RUN/calib.y4m" > "$RUN/calib.json"
(cd "$RUN" && BJ_FAKE_VIDEO=calib.y4m exec node "$HERE/hold_page.mjs" "$BENCH_URL/?autocam=1" 90) > "$RUN/hold2.out" 2>&1 & HOLD2=$!   # relative path: it becomes the camera label
for _ in $(seq 1 60); do curl -s $BENCH_URL/api/state | grep -q '"w": 1280' && break; sleep 0.5; done
run scope calibration presets
run scope calibrate grid --pattern checker --cols 9 --rows 6 --pitch 1.0 --name "checker 1 mm"
run scope calibrate grid --pattern checker --cols 9 --rows 6 --pitch 1.0 --plane --distortion --name "checker plane"
run scope calibrate grid --pattern dots --cols 9 --rows 6 --pitch 1.0
run scope calibrate ruler --p1 325,470 --p2 955,470 --pitch 1.0 --name "ruler 1 mm"
run scope calibrate two-point --p1 703,200 --p2 997,200 --length 10 --snap --repeat "699,230 1002,230" --name "bar 10 mm"
run scope calibrate two-point --p1 700,170 --p2 1000,170 --preset card_85_60
run scope calibrate two-point --p1 700,170
run scope calibration list
CAL=$("$B" --json scope calibration list | python3 -c 'import sys,json; d=json.load(sys.stdin); print(next(c["id"] for c in d["items"] if c["name"]=="checker 1 mm"))')
run scope calibration use "$CAL"
run scope overlay add line --points "100,600 1100,650" --units px --label "M1"
run scope calibration check --p1 700.3,200 --p2 1000.3,200 --true 10
run scope calibration check --p1 700.3,200 --p2 1000.3,200 --true 10.4
run scope calibration show "$CAL"
BAR=$("$B" --json scope calibration list | python3 -c 'import sys,json; d=json.load(sys.stdin); print(next(c["id"] for c in d["items"] if c["name"]=="bar 10 mm"))')
run scope calibration use "$BAR"
run scope calibration recompute --all
run scope overlay list
run scope calibration correct "$BAR" --factor 1.002
run scope cal list
run scope calibration none
run scope calibration delete "$BAR"
run scope calibration use cal_nope
run scope calibrate
kill $HOLD2 2>/dev/null
run checklist reading B1 iset --live
run checklist reading A2 vin_gnd --value 4700
run checklist verdict A2 pass
run session events --limit 12
run session export
run session stop
BENCH_URL=http://127.0.0.1:9 run status
kill $HOLD 2>/dev/null
