#!/bin/bash
# TEST ONLY: start the two pty emulators for the direct drivers and write their ptys to tests/run/emu.env.
# Never touches a real port. Stop with emus_down.sh.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; RUN="${BJ_TEST_RUN:-$HERE/run}"; mkdir -p "$RUN"
PY="$HERE/../.venv/bin/python"
start() { # name script
  "$PY" -I "$HERE/emulators/$2" "$RUN/$1_rx.log" > "$RUN/$1.out" 2>&1 & echo $! > "$RUN/$1.pid"
  for _ in $(seq 1 150); do [ -s "$RUN/$1.out" ] && break; sleep 0.1; done
  P="$(head -1 "$RUN/$1.out")"; [[ "$P" =~ ^/dev/ttys[0-9]+$ ]] || { echo "ABORT: $1 emulator gave no pty"; exit 1; }
  echo "$P"
}
DPS_PTY=$(start dps_emu dps150_emu.py) || exit 1
O2_PTY=$(start o2_emu o2c23t_emu.py) || exit 1
printf 'DPS_PTY=%s\nO2_PTY=%s\n' "$DPS_PTY" "$O2_PTY" > "$RUN/emu.env"
cat "$RUN/emu.env"
