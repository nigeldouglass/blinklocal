#!/bin/sh
# The bridge in Docker on Linux.
#   ./docker.sh setup      ask for the app's address and token
#   ./docker.sh start      build if needed, and start (also after an update)
#   ./docker.sh stop | status | logs | forget-homes
set -eu
cd "$(dirname "$0")"

compose() { docker compose -f compose.yml "$@"; }

settings() {
  # Kept from an earlier set-up, so that the pairing isn't left behind.
  [ -f .env ] && grep -q '^BRIDGE_STATE=' .env && return
  if [ -n "${BRIDGE_STATE:-}" ]; then state=$BRIDGE_STATE
  elif [ -d ../data ]; then state=$(cd .. && pwd)/data/applehome-bridge
  else state=$(pwd)/state; fi
  uid=${SUDO_UID:-$(id -u)} gid=${SUDO_GID:-$(id -g)}
  # Root would work, but the bridge doesn't need it: 1000 is the first person on most Linux computers.
  [ "$uid" = 0 ] && uid=1000 gid=1000
  umask 077
  printf 'BRIDGE_STATE=%s\nBRIDGE_UID=%s\nBRIDGE_GID=%s\n' "$state" "$uid" "$gid" > .env
}

folder() {
  state=$(sed -n 's/^BRIDGE_STATE=//p' .env)
  owner=$(sed -n 's/^BRIDGE_UID=//p' .env):$(sed -n 's/^BRIDGE_GID=//p' .env)
  mkdir -p "$state" && chmod 700 "$state" || { echo "$state can't be made by you. Run this again with sudo." >&2; exit 1; }
  if [ "$(id -u)" = 0 ]; then chown -R "$owner" "$state"; fi
}

case "${1:-}" in
  setup)
    if [ "$(uname -s)" != Linux ]; then
      echo "This route is for Linux. On a Mac, Docker can't reach the home network the way Apple Home needs: use mac/install.sh." >&2
      exit 1
    fi
    settings; folder
    ca=${2:-../data/certs/ca.pem}
    if [ -f "$ca" ]; then
      cp "$ca" "$state/app-ca.pem"
      if [ "$(id -u)" = 0 ]; then chown "$owner" "$state/app-ca.pem"; fi
    elif [ -n "${2:-}" ]; then echo "$ca was not found." >&2; exit 1; fi
    compose build
    if [ -t 0 ]; then compose run --rm bridge node src/setup.js
    else compose run --rm -T bridge node src/setup.js --app "${APP:?set APP to the address of the app}" --ca /state/app-ca.pem; fi
    echo "State folder: $state"
    echo "Now run: ./docker.sh start" ;;
  start) [ -f .env ] || { echo "Run ./docker.sh setup first." >&2; exit 1; }
    compose up -d --build ;;
  stop) compose down ;;
  status) compose ps; compose exec bridge node src/status.js ;;
  logs) compose logs --tail 100 ;;
  forget-homes) compose down; compose run --rm bridge node src/main.js --forget-homes ;;
  *) sed -n '2,6s/^# \{0,1\}//p' "$0"; exit 1 ;;
esac
