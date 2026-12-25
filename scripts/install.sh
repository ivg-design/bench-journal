#!/bin/bash
# Install Bench Journal: the Python environment, the desktop app (/Applications/Bench Journal.app) and the LaunchAgent
# that runs the server at login (127.0.0.1:8787 only).
#
#   --build         rebuild the desktop app even if a build exists
#   --server-only   no desktop app: the server only (use http://127.0.0.1:8787 in a browser)
#   --desktop-link  also put a link to the app in ~/Desktop/Bench
#   PYTHON=/path/to/python3.x              the interpreter for the environment (3.11 or newer)
#   BJ_APP_BUNDLE="/path/Bench Journal.app"  install this prebuilt app instead of building one
#
# Safe to re-run, and quiet when nothing changed: the app is left alone if it is the same build, and the LaunchAgent
# is only registered again when its file changes (otherwise the server is just restarted).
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
PY="${PYTHON:-$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3)}"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "need Python 3.11 or newer (set PYTHON=)"; exit 1; }

echo "== Python environment"
[ -x "$ROOT/.venv/bin/python" ] || "$PY" -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/pip" install -q -r "$ROOT/requirements.lock"

# Add the launcher to the installed app and sign the app again (ad hoc). The app's identifier, hardened runtime and
# camera / microphone entitlements stay as built. $1: the sha256 that names the build.
finish_app() {
  install -m 755 "$ROOT/scripts/bench-journal-server" "$LAUNCHER"
  printf '%s\n' "$1" > "$MARK"
  codesign --force --deep --sign - --options runtime --entitlements "$ROOT/desktop/src-tauri/Entitlements.plist" "$APPDIR" 2>/dev/null
  codesign --verify --deep --strict "$APPDIR"
}
build_id() { shasum -a 256 "$1/Contents/MacOS/bench-journal" | cut -d' ' -f1; }

if [ "$SERVER_ONLY" = 0 ]; then
  echo "== desktop app → $APPDIR"
  BUNDLE="${BJ_APP_BUNDLE:-$ROOT/desktop/src-tauri/target/release/bundle/macos/Bench Journal.app}"
  if [ "$BUILD" = 1 ] || { [ ! -d "$BUNDLE" ] && [ ! -d "$APPDIR" ]; }; then
    if command -v cargo >/dev/null || [ -x "$HOME/.cargo/bin/cargo" ]; then
      (cd "$ROOT/desktop" && export PATH="/opt/homebrew/bin:$HOME/.cargo/bin:$PATH" && { [ -d node_modules ] || npm ci; } && npx tauri build --bundles app) || { echo "the desktop app did not build"; exit 1; }
    else
      echo "no Rust toolchain (https://rustup.rs): skipping the desktop app. Install the app from a release, then run this again."
    fi
  fi
  if [ -d "$BUNDLE" ]; then
    want="$(build_id "$BUNDLE")"
    if [ "$want" = "$(cat "$MARK" 2>/dev/null || true)" ] && [ -x "$LAUNCHER" ] && codesign --verify --deep --strict "$APPDIR" 2>/dev/null; then
      echo "the installed app is this build already: left as it is"
    else
      # close a running copy (a plain signal: no AppleScript, so no automation prompt)
      pkill -f "$APPDIR/Contents/MacOS/bench-journal\$" 2>/dev/null && sleep 2 || true
      rm -rf "$APPDIR"
      ditto "$BUNDLE" "$APPDIR"
      finish_app "$want" || { echo "the app could not be signed: stopping before the LaunchAgent is touched"; exit 1; }
      echo "app installed, launcher added, signed (ad hoc)"
    fi
  elif [ -d "$APPDIR" ] && [ ! -x "$LAUNCHER" ]; then      # an app from a release DMG: it only lacks the launcher
    finish_app "$(build_id "$APPDIR")" || { echo "the app could not be signed: stopping before the LaunchAgent is touched"; exit 1; }
    echo "launcher added to the installed app, signed (ad hoc)"
  fi
  if [ "$LINK" = 1 ] && [ -d "$APPDIR" ]; then
    mkdir -p "$HOME/Desktop/Bench"; rm -f "$HOME/Desktop/Bench/Bench Journal.app"; ln -s "$APPDIR" "$HOME/Desktop/Bench/Bench Journal.app"
  fi
fi

echo "== LaunchAgent $LABEL"
for old in "$HOME"/Library/LaunchAgents/*bench-journal*.plist; do       # agents of earlier builds, under other labels
  [ -e "$old" ] || continue
  lbl="$(basename "$old" .plist)"; [ "$lbl" = "$LABEL" ] && continue
  launchctl bootout "$DOMAIN/$lbl" 2>/dev/null || true; rm -f "$old"; echo "removed $lbl"
done
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs" "$HOME/Bench Sessions"
if [ -x "$LAUNCHER" ]; then
  PROGRAM="    <string>$LAUNCHER</string>
    <string>$ROOT/.venv/bin/python</string>
    <string>$ROOT/server/app.py</string>"
  ASSOC="  <key>AssociatedBundleIdentifiers</key>
  <array><string>$LABEL</string></array>
"
else
  PROGRAM="    <string>$ROOT/.venv/bin/python</string>
    <string>$ROOT/server/app.py</string>"
  ASSOC=""
  echo "(no desktop app: the server will be listed as \"python\" in Login Items)"
fi
NEW="$(mktemp)"
cat > "$NEW" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
$PROGRAM
  </array>
${ASSOC}  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PL
plutil -lint "$NEW" >/dev/null
if [ -f "$PLIST" ] && cmp -s "$NEW" "$PLIST" && launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  rm -f "$NEW"
  echo "unchanged: restarting the server only"
  launchctl kickstart -k "$DOMAIN/$LABEL"
else
  mv "$NEW" "$PLIST"; chmod 644 "$PLIST"
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  sleep 1
  launchctl bootstrap "$DOMAIN" "$PLIST"
  launchctl enable "$DOMAIN/$LABEL"
  echo "registered (macOS shows one \"background item added\" notification)"
fi

echo "== health"
for _ in $(seq 1 60); do curl -fsS -m 1 http://127.0.0.1:8787/api/state -o /dev/null 2>/dev/null && break; sleep 0.25; done
curl -fsS -m 2 http://127.0.0.1:8787/api/state | "$ROOT/.venv/bin/python" -c 'import sys,json;d=json.load(sys.stdin);print("server ok, version",d["version"],"| DPS connected:",d["dps"]["connected"],"| 2C23T connected:",d["o2"]["connected"])'
launchctl print "$DOMAIN/$LABEL" | grep -E "^[[:space:]]*(state|pid|program) =" | head -3 || true
echo "installed. Open $APPDIR (or http://127.0.0.1:8787). CLI: $ROOT/bin/benchctl"
