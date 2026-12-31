#!/bin/sh
# Installs the bridge on a Raspberry Pi (64-bit Raspberry Pi OS) or other
# Debian-like Linux, without Docker. Run it again after an update.
#   sudo linux/install.sh [path to the app's ca.pem]
#
# The program goes to /opt/blink-apple-home, the pairing and settings to
# /var/lib/blink-apple-home, and it runs as a user that can do nothing else.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
name=blink-apple-home
program=/opt/$name
state=/var/lib/$name

[ "$(uname -s)" = Linux ] || { echo "This is for Linux. See README.md." >&2; exit 1; }
[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
# A 64-bit kernel can have a 32-bit system on top, which Node no longer supports.
[ "$(getconf LONG_BIT)" = 64 ] || { echo "This is a 32-bit system. Install the 64-bit Raspberry Pi OS first: Node no longer has a 32-bit version." >&2; exit 1; }
. "$here/check.sh"
need "Raspberry Pi OS has an older one. Install the current long-term version from nodejs.org/en/download (choose Linux and your package manager), so that 'sudo node -v' shows it, then run this again." \
  "Install it with: sudo apt install ffmpeg"
case "$NODE" in /home/*|/root/*)
  echo "Node is in $NODE, inside somebody's home folder, where the service can't use it (nvm does this). Install Node for the whole computer." >&2; exit 1 ;;
esac

id "$name" >/dev/null 2>&1 || useradd --system --user-group --home-dir "$state" --no-create-home --shell /usr/sbin/nologin "$name"
install -d -m 700 -o "$name" -g "$name" "$state"
chown -R "$name:$name" "$state"      # a folder moved here from another computer
if [ -n "${1:-}" ]; then install -m 600 -o "$name" -g "$name" "$1" "$state/app-ca.pem"; fi

rm -rf "$program.new"
install -d -m 755 "$program.new"
cp -R "$here/src" "$here/package.json" "$here/package-lock.json" "$program.new/"
(cd "$program.new" && npm ci --omit=dev --ignore-scripts --no-audit --no-fund)
chown -R root:root "$program.new"
chmod -R u+rwX,go+rX,go-w "$program.new"

if [ ! -f "$state/config.json" ]; then
  as() { setpriv --reuid="$name" --regid="$name" --clear-groups env HOME="$state" BLINK_APPLE_HOME_STATE="$state" "$@"; }
  cd "$program.new"
  if [ -t 0 ]; then as "$NODE" src/setup.js; else as "$NODE" src/setup.js --app "${APP:?set APP to the address of the app}" --ca "$state/app-ca.pem"; fi
  cd /
fi
systemctl stop "$name" 2>/dev/null || true
rm -rf "$program"
mv "$program.new" "$program"
sed "s|@NODE@|$NODE|; s|@FFMPEG@|$FFMPEG|" "$here/linux/$name.service" > "/etc/systemd/system/$name.service"
systemctl daemon-reload
systemctl enable --now "$name"
echo "Installed. Check it with: sudo linux/status.sh"
echo "The pairing is in $state. Add that folder to your backups."
