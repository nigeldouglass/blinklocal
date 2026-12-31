#!/bin/sh
# Is the bridge installed, running and connected?
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
label=local.blink.apple-home
target=$HOME/Library/LaunchAgents/$label.plist
if [ -f "$target" ]; then
  BLINK_APPLE_HOME_STATE=$(/usr/libexec/PlistBuddy -c 'Print :EnvironmentVariables:BLINK_APPLE_HOME_STATE' "$target")
  export BLINK_APPLE_HOME_STATE
  launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 && echo "Installed and loaded" || echo "Installed, but not loaded: run mac/install.sh"
else echo "Not installed: run mac/install.sh"; fi
node "$here/src/status.js"
