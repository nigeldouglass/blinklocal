# Shared by the install scripts: is there a Node and ffmpeg to run this?
# Sets NODE and FFMPEG, or explains what to do and stops.

need() {    # need <how to get Node> <how to get ffmpeg>
  NODE=$(command -v node || true)
  if [ -z "$NODE" ]; then
    echo "Node isn't installed. Version 22.12 or newer is needed." >&2
    echo "$1" >&2
    exit 1
  fi
  if ! "$NODE" -e 'const [a, b] = process.versions.node.split(".").map(Number); process.exit(a > 22 || (a === 22 && b >= 12) ? 0 : 1)'; then
    echo "Node $("$NODE" -v) is too old. Version 22.12 or newer is needed." >&2
    echo "$1" >&2
    exit 1
  fi
  if ! command -v npm >/dev/null; then
    echo "npm isn't installed. It normally comes with Node." >&2
    echo "$1" >&2
    exit 1
  fi
  FFMPEG=$(command -v ffmpeg || true)
  if [ -z "$FFMPEG" ]; then
    echo "ffmpeg isn't installed. Live view needs it." >&2
    echo "$2" >&2
    exit 1
  fi
  encoders=$("$FFMPEG" -hide_banner -encoders 2>/dev/null)
  case "$encoders" in
    *" aac_at "*|*" libfdk_aac "*|*" libopus "*) ;;
    *) echo "Note: this ffmpeg can't make the kinds of sound Apple Home plays, so live view will be silent." >&2 ;;
  esac
  echo "Node $("$NODE" -v) and ffmpeg are ready."
}
