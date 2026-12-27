#!/bin/bash
# Remove the LaunchAgent and the desktop app. Sessions in ~/Bench Sessions and exported reports are kept.
set -eu
LABEL=com.ivgdesign.bench-journal
APPDIR="/Applications/Bench Journal.app"
if pgrep -f "^$APPDIR/Contents/MacOS/bench-journal( |$)" >/dev/null; then
  echo "Quit Bench Journal before removing it."; exit 1
fi
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "stopped $LABEL" || echo "$LABEL was not loaded"
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist" && echo "removed plist"
[ -L "$HOME/Desktop/Bench/Bench Journal.app" ] && rm -f "$HOME/Desktop/Bench/Bench Journal.app" && echo "removed Desktop/Bench link"
if [ -d "$APPDIR" ] && [ "$(plutil -extract CFBundleIdentifier raw "$APPDIR/Contents/Info.plist")" = "$LABEL" ]; then
  rm -rf "$APPDIR"; echo "removed $APPDIR"
fi
echo "kept: ~/Bench Sessions, ~/Library/Application Support/Bench Journal (config, settings, calibrations, checklists), ~/Library/Logs/bench-journal.log, the code and its .venv"
