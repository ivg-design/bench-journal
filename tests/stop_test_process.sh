#!/bin/bash
# PID files can outlive a test. Match the executable's arguments before sending any signal.
set -eu
file="$1"; expected="$2"
[ -f "$file" ] || exit 0
pid="$(cat "$file")"
if [[ "$pid" =~ ^[1-9][0-9]*$ ]]; then
  command_line="$(ps -p "$pid" -o command= 2>/dev/null || true)"
  if [[ "$command_line" == *"$expected"* ]]; then
    kill "$pid" 2>/dev/null || true
  fi
fi
rm -f "$file"
