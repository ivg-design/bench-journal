#!/bin/bash
# Isolated server and both PTYs. Refuse stale PIDs, busy ports and real hardware.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$HERE/.."; RUN="${BJ_TEST_RUN:-$HERE/run}"; PORT="${BJ_TEST_PORT:-8788}"
[[ "$PORT" =~ ^[1-9][0-9]{3,4}$ && "$PORT" != 8787 ]] && (( PORT < 65536 )) || { echo "Invalid test port"; exit 1; }
mkdir -p "$RUN"
if [ -d "$RUN/state" ] || [ -d "$RUN/sessions" ] || [ -d "$RUN/docs-bench" ]; then
  [ -f "$RUN/.bench-test" ] || { echo "Choose an empty BJ_TEST_RUN directory"; exit 1; }
fi
touch "$RUN/.bench-test"
bash "$HERE/stop_test_process.sh" "$RUN/server8788.pid" "$ROOT/server/app.py"
"$HERE/emus_down.sh" >/dev/null
for _ in {1..20}; do
  if ! lsof -nP -t -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then break; fi
  sleep 0.1
done
if lsof -nP -t -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "ABORT: port $PORT is in use. Set BJ_TEST_PORT."; exit 1
fi
trap 'bash "$HERE/stop_test_process.sh" "$RUN/server8788.pid" "$ROOT/server/app.py"; "$HERE/emus_down.sh"' ERR
"$HERE/emus_up.sh" >/dev/null
. "$RUN/emu.env"
rm -rf "$RUN/state" "$RUN/sessions" "$RUN/docs-bench"
BJ_PORT="$PORT" BJ_STATE_DIR="$RUN/state" BJ_SESSIONS_DIR="$RUN/sessions" BJ_REPORT_DIR="$RUN/docs-bench" \
  PYTHONPATH="$HERE" PYTHON_KEYRING_BACKEND=fake_keyring.FileKeyring BJ_TEST_KEYRING_FILE="$RUN/fake-keychain.json" \
  nohup "$ROOT/.venv/bin/python" "$ROOT/server/app.py" > "$RUN/server8788.log" 2>&1 & echo $! > "$RUN/server8788.pid"
"$ROOT/.venv/bin/python" - "$PORT" "$RUN" "$DPS_PTY" "$O2_PTY" <<'PY'
import json, re, sys, time, urllib.request
from pathlib import Path

port, run, dps, o2 = sys.argv[1:]
url = f"http://127.0.0.1:{port}/api/"
def api(endpoint, payload=None):
    req = urllib.request.Request(url + endpoint, data=json.dumps(payload).encode() if payload else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=18) as f:
        return json.load(f)

for _ in range(240):
    try:
        state = api("state")
        break
    except OSError:
        time.sleep(0.25)
else:
    raise SystemExit("Test server did not start")
if Path(state["sessions_dir"]).resolve() != Path(run, "sessions").resolve():
    raise SystemExit("Unexpected server on test port")
for kind, path in (("dps", dps), ("o2", o2)):
    if not re.fullmatch(r"/dev/ttys[0-9]+", path) or state["link"][kind]["mode"] != "direct":
        raise SystemExit("Expected a direct driver and a PTY")
    result = api(kind + "/link/connect", {"port": path, "author": "test"})
    if not result.get("ok"):
        raise SystemExit(f"{kind}: {result}")
for _ in range(60):
    state = api("state")
    if all(state[k]["connected"] and state[k]["status"]["port"] == p and state["link"][k].get("emulator")
           for k, p in (("dps", dps), ("o2", o2))):
        print(f"Emulators ready on {port}: {dps}, {o2}")
        break
    time.sleep(0.25)
else:
    raise SystemExit("Emulators did not become ready")
PY
