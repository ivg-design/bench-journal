#!/bin/bash
# CI smoke test (macOS): server + both direct drivers on the pty emulators, a handful of benchctl commands,
# including guard refusals. Never touches a real port (the emulators' ptys are the only ports opened).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$HERE/.."
export BJ_TEST_RUN="${BJ_TEST_RUN:-$HERE/run-ci}" BJ_TEST_PORT="${BJ_TEST_PORT:-8790}"; export BENCH_URL=http://127.0.0.1:$BJ_TEST_PORT
B="$ROOT/bin/benchctl"; fails=0
trap '[ -f "$BJ_TEST_RUN/server8788.pid" ] && kill "$(cat "$BJ_TEST_RUN/server8788.pid")" 2>/dev/null; "$HERE/emus_down.sh" >/dev/null 2>&1' EXIT
"$HERE/testserver_up.sh" || exit 1
expect() { # want_exit cmd...
  local want=$1; shift; out=$("$B" "$@" 2>&1); got=$?
  if [ "$got" = "$want" ]; then echo "ok   [$got] benchctl $*"; else echo "FAIL [$got≠$want] benchctl $*"; echo "$out" | sed 's/^/     /'; fails=$((fails+1)); fi
}
sleep 2
expect 0 status
expect 0 dps set --v 5 --i 0.1
expect 1 dps set --v 25
expect 1 dps set --i 5.2
expect 1 dps on
expect 0 dps off
expect 0 meter dmm
expect 1 meter mode scope
expect 0 meter control on
expect 0 meter mode scope
for _ in $(seq 1 20); do "$B" meter scope measure >/dev/null 2>&1 && break; sleep 0.5; done
expect 0 meter scope measure
expect 0 session start "ci smoke"
expect 0 note "smoke note"
expect 0 marker add dps --label "smoke marker"
expect 0 session stop
echo "$fails failed"; exit $((fails > 0))
