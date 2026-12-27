#!/bin/bash
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"; RUN="${BJ_TEST_RUN:-$HERE/run}"
for f in dps_emu o2_emu; do bash "$HERE/stop_test_process.sh" "$RUN/$f.pid" "$RUN/${f}_rx.log"; done
echo "emulators down"
