#!/bin/sh
# Installs the bridge as a launch agent: it starts when you log in and is
# restarted if it stops. Run it again after an update.
#   mac/install.sh [--dry-run]     --dry-run shows the file and stops
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
label=local.blink.apple-home
target=$HOME/Library/LaunchAgents/$label.plist

[ "$(uname -s)" = Darwin ] || { echo "This is for a Mac. See README.md." >&2; exit 1; }
[ "$(id -u)" != 0 ] || { echo "Run this as yourself, without sudo." >&2; exit 1; }
. "$here/check.sh"
need "Install it with: brew install node" "Install it with: brew install ffmpeg"

if [ -n "${BLINK_APPLE_HOME_STATE:-}" ]; then state=$BLINK_APPLE_HOME_STATE
elif [ -f "$target" ]; then
  state=$(/usr/libexec/PlistBuddy -c 'Print :EnvironmentVariables:BLINK_APPLE_HOME_STATE' "$target")
else state=$(cd "$here" && "$NODE" --input-type=module -e 'import { stateFolder } from "./src/state.js"; console.log(stateFolder());'); fi
export BLINK_APPLE_HOME_STATE="$state"

safe() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/[\\|&]/\\&/g'; }
plist() {
  sed -e "s|@NODE@|$(safe "$NODE")|; s|@FFMPEG@|$(safe "$FFMPEG")|; s|@FOLDER@|$(safe "$here")|; s|@STATE@|$(safe "$state")|" \
    "$here/mac/$label.plist"
}
if [ "${1:-}" = --dry-run ]; then plist; exit; fi

(cd "$here" && npm ci --omit=dev --ignore-scripts --no-audit --no-fund)
[ -f "$state/config.json" ] || "$NODE" "$here/src/setup.js"
mkdir -p "$state/logs" "$HOME/Library/LaunchAgents"
chmod 700 "$state" "$state/logs"
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null && sleep 3 || true
plist > "$target"
plutil -lint -s "$target"
launchctl bootstrap "gui/$(id -u)" "$target"
echo "Installed. Check it with mac/status.sh in a few seconds."
echo "If macOS asks whether node may find devices on your network or accept connections, allow it."
