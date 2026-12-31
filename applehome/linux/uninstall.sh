#!/bin/sh
# Stops the bridge and removes the service and program. The state folder,
# with the pairing, stays where it is.
set -eu
[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
systemctl disable --now blink-apple-home 2>/dev/null || true
rm -f /etc/systemd/system/blink-apple-home.service
systemctl daemon-reload
rm -rf /opt/blink-apple-home
echo "Removed. Your pairing is still in /var/lib/blink-apple-home, owned by the user blink-apple-home."
echo "If you are finished with it: remove the bridge in Apple Home, cancel the token in Settings, Apple Home, then delete that folder and the user (sudo userdel blink-apple-home)."
