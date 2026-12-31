#!/bin/sh
# Runs the bridge in this window, to try it out. Ctrl+C stops it.
#   ./start.sh setup      ask for the app's address and token
#   ./start.sh            run
#   ./start.sh --forget-homes
set -eu
cd "$(dirname "$0")"
. ./check.sh
need "See README.md." "See README.md."
[ -d node_modules ] || npm ci --omit=dev --ignore-scripts --no-audit --no-fund
if [ "${1:-}" = setup ]; then exec "$NODE" src/setup.js; fi
exec "$NODE" src/main.js "$@"
