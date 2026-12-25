#!/bin/bash
# Remove the LaunchAgent and the desktop app. Sessions in ~/Bench Sessions and exported reports are kept.
LABEL=com.ivgdesign.bench-journal
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "stopped $LABEL" || echo "$LABEL was not loaded"
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist" && echo "removed plist"
[ -L "$HOME/Desktop/Bench/Bench Journal.app" ] && rm -f "$HOME/Desktop/Bench/Bench Journal.app" && echo "removed Desktop/Bench link"
pkill -f "/Applications/Bench Journal.app/Contents/MacOS/" 2>/dev/null && sleep 2; rm -rf "/Applications/Bench Journal.app" && echo "removed /Applications/Bench Journal.app"
echo "kept: ~/Bench Sessions, ~/Library/Application Support/Bench Journal (config, settings, calibrations, checklists), ~/Library/Logs/bench-journal.log, the code and its .venv"
