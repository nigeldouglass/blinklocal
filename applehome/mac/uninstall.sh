#!/bin/sh
# Stops the bridge and removes the launch agent. The state folder, with
# the pairing, stays where it is.
set -eu
label=local.blink.apple-home
target=$HOME/Library/LaunchAgents/$label.plist
state=
[ ! -f "$target" ] || state=$(/usr/libexec/PlistBuddy -c 'Print :EnvironmentVariables:BLINK_APPLE_HOME_STATE' "$target")
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
rm -f "$target"
echo "Removed.${state:+ Your pairing is still in $state}"
echo "If you are finished with it: remove the bridge in Apple Home, cancel the token in Settings, Apple Home, then delete that folder."
