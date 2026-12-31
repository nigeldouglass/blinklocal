#!/bin/sh
# Is the bridge installed, running and connected?
[ "$(id -u)" = 0 ] || { echo "Run this with sudo: the state folder is private." >&2; exit 1; }
[ -f /etc/systemd/system/blink-apple-home.service ] || { echo "Not installed: run sudo linux/install.sh"; exit 1; }
echo "Service: $(systemctl is-active blink-apple-home), starts with the computer: $(systemctl is-enabled blink-apple-home)"
BLINK_APPLE_HOME_STATE=/var/lib/blink-apple-home exec node /opt/blink-apple-home/src/status.js
