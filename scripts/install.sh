#!/bin/bash
# Install Bench Journal: the Python environment, the desktop app (/Applications/Bench Journal.app) and the LaunchAgent
# that runs the server at login (127.0.0.1:8787 only).
#
#   --build         rebuild the desktop app even if a build exists
#   --server-only   no desktop app: the server only (use http://127.0.0.1:8787 in a browser)
#   --desktop-link  also put a link to the app in ~/Desktop/Bench
#   PYTHON=/path/to/python3.x              the interpreter for the environment (3.12 or newer)
#   BJ_APP_BUNDLE="/path/Bench Journal.app"  install this prebuilt app instead of building one
#   BJ_LAUNCH_WRAPPER=/path/to/executable    start the server through this executable (your own signed launcher).
#                                            Not set: a wrapper already in the LaunchAgent file is kept. Empty: none.
#
# Safe to re-run, and quiet when nothing changed: the app is left alone if it is the same build, and the LaunchAgent
# is only registered again when the content of its file changes (otherwise the server is just restarted).
#
# Login Items. macOS lists a background item under the name of the app that contains its program. The LaunchAgent
# therefore runs a small launcher inside the app (Contents/MacOS/bench-journal-server), which starts the server, so
# the item reads "Bench Journal". The label and that path never change; a new one would add a row and a notification.
# Without the app (--server-only) the agent runs Python directly and is listed as "python".
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL=com.ivgdesign.bench-journal
DOMAIN="gui/$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/bench-journal.log"
APPDIR="/Applications/Bench Journal.app"
LAUNCHER="$APPDIR/Contents/MacOS/bench-journal-server"
MARK="$APPDIR/Contents/Resources/bench-journal-build.sha256"     # which build the installed app came from
BUILD=0; LINK=0; SERVER_ONLY=0
for a in "$@"; do case "$a" in --build) BUILD=1;; --desktop-link) LINK=1;; --server-only) SERVER_ONLY=1;; *) echo "unknown option $a"; exit 2;; esac; done
PY="${PYTHON:-$(command -v python3.13 || command -v python3.12 || command -v python3)}"
if [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; fi
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 12))' || { echo "need Python 3.12 or newer (also check the existing .venv)"; exit 1; }

# Restarting the server ends all in-memory sessions and disconnects instruments.
if state="$(curl -fsS --max-time 2 http://127.0.0.1:8787/api/state 2>/dev/null)"; then
  printf '%s' "$state" | "$PY" -c 'import json, sys
s = json.load(sys.stdin)
if s["session"] or s["recording"] or any(s[k]["connected"] for k in ("dps", "o2")):
    sys.exit("Finish the session and release both instruments before restarting the server.")'
fi

echo "== Python environment"
[ -x "$ROOT/.venv/bin/python" ] || "$PY" -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install -q -r "$ROOT/requirements.lock"

# A resource-only update must invalidate the marker too.
build_id() {
  shasum -a 256 "$1/Contents/MacOS/bench-journal" "$1/Contents/Resources/icon.icns" "$1/Contents/Info.plist" \
    "$ROOT/scripts/bench-journal-server" "$ROOT/desktop/src-tauri/Entitlements.plist" \
    | cut -d' ' -f1 | shasum -a 256 | cut -d' ' -f1
}

# Finish and verify a sibling copy first. A failed copy or signature leaves the working app in place.
install_bundle() (
  set -e
  source="$1"; want="$2"
  stage="$(mktemp -d "$(dirname "$APPDIR")/.bench-journal.XXXXXXXX")"
  new="$stage/Bench Journal.app"
  trap 'if [ -d "$stage/previous.app" ] && [ ! -e "$APPDIR" ]; then mv "$stage/previous.app" "$APPDIR"; fi
        if [ ! -d "$stage/previous.app" ]; then rm -rf "$stage"; else echo "Previous copy kept in $stage"; fi' EXIT
  if [ "$(plutil -extract CFBundleIdentifier raw "$source/Contents/Info.plist")" != "$LABEL" ]; then
    echo "Wrong app bundle: $source"; exit 1
  fi
  if [ -e "$APPDIR" ] && [ "$(plutil -extract CFBundleIdentifier raw "$APPDIR/Contents/Info.plist")" != "$LABEL" ]; then
    echo "Unrecognized app at $APPDIR, leaving it in place"; exit 1
  fi
  ditto "$source" "$new"
  install -m 755 "$ROOT/scripts/bench-journal-server" "$new/Contents/MacOS/bench-journal-server"
  printf '%s\n' "$want" > "$new/Contents/Resources/bench-journal-build.sha256"
  codesign --force --deep --sign - --options runtime --entitlements "$ROOT/desktop/src-tauri/Entitlements.plist" "$new"
  codesign --verify --deep --strict "$new"
  if [ -e "$APPDIR" ]; then
    if pgrep -f "^$APPDIR/Contents/MacOS/bench-journal( |$)" >/dev/null; then
      echo "Quit Bench Journal before replacing the app."; exit 1
    fi
    mv "$APPDIR" "$stage/previous.app"
  fi
  mv "$new" "$APPDIR"
  rm -rf "$stage/previous.app"
)

if [ "$SERVER_ONLY" = 0 ]; then
  echo "== desktop app → $APPDIR"
  BUNDLE="${BJ_APP_BUNDLE:-$ROOT/desktop/src-tauri/target/release/bundle/macos/Bench Journal.app}"
  if [ -n "${BJ_APP_BUNDLE:-}" ] && [ ! -d "$BUNDLE" ]; then echo "App bundle not found: $BUNDLE"; exit 1; fi
  if [ "$BUILD" = 1 ] && [ -n "${BJ_APP_BUNDLE:-}" ]; then echo "Choose --build or BJ_APP_BUNDLE"; exit 2; fi
  if [ "$BUILD" = 1 ] || { [ ! -d "$BUNDLE" ] && [ ! -d "$APPDIR" ]; }; then
    if command -v cargo >/dev/null || [ -x "$HOME/.cargo/bin/cargo" ]; then
      (cd "$ROOT/desktop" && export PATH="/opt/homebrew/bin:$HOME/.cargo/bin:$PATH" && { [ -x node_modules/.bin/tauri ] || npm ci; } && npx tauri build --bundles app) || { echo "the desktop app did not build"; exit 1; }
    else
      if [ "$BUILD" = 1 ]; then echo "Rust is required for --build"; exit 1; fi
      echo "no Rust toolchain (https://rustup.rs): skipping the desktop app. Install the app from a release, then run this again."
    fi
  fi
  if [ -d "$BUNDLE" ]; then
    want="$(build_id "$BUNDLE")"
    if [ "$want" = "$(cat "$MARK" 2>/dev/null || true)" ] && [ -x "$LAUNCHER" ] && codesign --verify --deep --strict "$APPDIR" 2>/dev/null; then
      echo "the installed app is this build already: left as it is"
    else
      install_bundle "$BUNDLE" "$want"
      echo "app installed, launcher added, signed (ad hoc)"
    fi
  elif [ -d "$APPDIR" ] && [ ! -x "$LAUNCHER" ]; then      # an app from a release DMG: it only lacks the launcher
    install_bundle "$APPDIR" "$(build_id "$APPDIR")"
    echo "launcher added to the installed app, signed (ad hoc)"
  fi
  if [ "$LINK" = 1 ] && [ -d "$APPDIR" ]; then
    mkdir -p "$HOME/Desktop/Bench"
    dest="$HOME/Desktop/Bench/Bench Journal.app"
    if [ -e "$dest" ] && [ ! -L "$dest" ]; then echo "Left existing $dest alone"; else ln -sfn "$APPDIR" "$dest"; fi
  fi
fi

echo "== LaunchAgent $LABEL"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$HOME/Bench Sessions"
# The file's content is decided by scripts/agent_plist.py (it never talks to launchd). It is compared by content and
# written only when it has to change; a wrapper in front of the program is kept (see BJ_LAUNCH_WRAPPER above).
AGENT_LAUNCHER=""
if [ -x "$LAUNCHER" ]; then AGENT_LAUNCHER="$LAUNCHER"; else echo "(no desktop app: the server will be listed as \"python\" in Login Items)"; fi
DECISION="$("$ROOT/.venv/bin/python" "$ROOT/scripts/agent_plist.py" --plist "$PLIST" --label "$LABEL" --root "$ROOT" --log "$LOG" --launcher "$AGENT_LAUNCHER")" \
  || { echo "the LaunchAgent file was not touched"; exit 1; }
echo "$DECISION" | sed -n '2p'
if [ "$(echo "$DECISION" | sed -n '1p')" = unchanged ] && launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  echo "unchanged: restarting the server only"
  launchctl kickstart -k "$DOMAIN/$LABEL"
else
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  sleep 1
  launchctl enable "$DOMAIN/$LABEL"
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "registered (macOS shows one \"background item added\" notification)"
fi

echo "== health"
for _ in $(seq 1 60); do curl -fsS -m 1 http://127.0.0.1:8787/api/state -o /dev/null 2>/dev/null && break; sleep 0.25; done
curl -fsS -m 2 http://127.0.0.1:8787/api/state | "$ROOT/.venv/bin/python" -c 'import sys,json;d=json.load(sys.stdin);print("server ok, version",d["version"],"| DPS connected:",d["dps"]["connected"],"| 2C23T connected:",d["o2"]["connected"])'
launchctl print "$DOMAIN/$LABEL" | grep -E "^[[:space:]]*(state|pid|program) =" | head -3 || true
echo "installed. Open $APPDIR (or http://127.0.0.1:8787). CLI: $ROOT/bin/benchctl"
