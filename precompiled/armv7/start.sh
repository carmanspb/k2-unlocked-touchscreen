#!/bin/sh
# The distribution service manager owns lifecycle; do not stop vendor services.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CONF=${1:-/etc/k2-unlocked/touchscreen.cfg}
PYTHON=${K2_SCREEN_PYTHON:-python3}
[ -r "$CONF" ] || { echo "Touchscreen configuration is required" >&2; exit 1; }
"$PYTHON" "$ROOT/backend/service.py" --config "$CONF" &
SERVICE_PID=$!
trap 'kill "$SERVICE_PID" 2>/dev/null || true' EXIT HUP INT TERM
"$PYTHON" "$ROOT/launch.py" --config "$CONF" --root "$ROOT"
