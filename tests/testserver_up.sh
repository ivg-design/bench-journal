#!/bin/bash
# TEST ONLY: fresh Bench Journal test server on :8788 (BJ_TEST_PORT to change) (test state/sessions/report dirs), direct drivers connected
# to the pty emulators from emus_up.sh. Never touches a real port.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$HERE/.."; RUN="${BJ_TEST_RUN:-$HERE/run}"; PORT="${BJ_TEST_PORT:-8788}"
"$HERE/emus_down.sh" >/dev/null; "$HERE/emus_up.sh" >/dev/null || exit 1   # fresh emulator state every run
. "$RUN/emu.env"
[ -f "$RUN/server8788.pid" ] && kill "$(cat "$RUN/server8788.pid")" 2>/dev/null; sleep 1
# The port must be free. If another server holds it (a test server from another run folder, say), ours could not
# start and every test would silently talk to that one, with its old state.
BUSY="$(lsof -nP -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -1)"
if [ -n "$BUSY" ]; then
  echo "ABORT: port $PORT is in use by pid $BUSY ($(ps -o command= -p "$BUSY" | cut -c1-80)). Stop it first, or set BJ_TEST_PORT."; exit 1
fi
rm -rf "$RUN/state" "$RUN/sessions" "$RUN/docs-bench"
BJ_PORT=$PORT BJ_STATE_DIR="$RUN/state" BJ_SESSIONS_DIR="$RUN/sessions" BJ_REPORT_DIR="$RUN/docs-bench" \
  nohup "$ROOT/.venv/bin/python" "$ROOT/server/app.py" > "$RUN/server8788.log" 2>&1 & echo $! > "$RUN/server8788.pid"
for _ in $(seq 1 240); do curl -fs -m 1 http://127.0.0.1:$PORT/api/state -o /dev/null && break; sleep 0.25; done   # up to 60 s: a cold start on a slow machine
kill -0 "$(cat "$RUN/server8788.pid")" 2>/dev/null || { echo "ABORT: the test server did not start:"; tail -3 "$RUN/server8788.log"; exit 1; }
c() { curl -s -X POST -H 'Content-Type: application/json' -d "{\"port\":\"$2\",\"author\":\"test\"}" "http://127.0.0.1:$PORT/api/$1/link/connect" | python3 -c 'import sys,json;d=json.load(sys.stdin);print("'$1'", d.get("ok"), d.get("port") or (d.get("status") or {}).get("port"), d.get("error") or "")'; }
c dps "$DPS_PTY"; c o2 "$O2_PTY"
