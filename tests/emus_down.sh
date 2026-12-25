#!/bin/bash
RUN="${BJ_TEST_RUN:-$(cd "$(dirname "$0")" && pwd)/run}"
for f in dps_emu o2_emu; do [ -f "$RUN/$f.pid" ] && { kill "$(cat "$RUN/$f.pid")" 2>/dev/null; rm -f "$RUN/$f.pid"; }; done; echo "emulators down"
