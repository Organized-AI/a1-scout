#!/bin/bash
# oMLX serving the A1's MLX models on 127.0.0.1:8000, for as long as the A1 is mounted.
# Started by the com.organizedai.omlx-a1 LaunchAgent (install-mac.sh with SCOUT_OMLX=1), which starts it again whenever
# the A1's models folder exists. This script stops the server itself when the A1 goes away, so no server is left
# pointing at a missing drive.
set -u
MOUNT="${A1_MOUNT:-/Volumes/A1}"
MODELS="$MOUNT/stash/models/mlx"
CACHE="$MOUNT/omlx-cache"
PORT="${OMLX_PORT:-8000}"
OMLX="${OMLX_BIN:-$HOME/.local/bin/omlx}"
say() { echo "$(date '+%Y-%m-%dT%H:%M:%S') omlx-a1: $*"; }
[ -x "$OMLX" ] || { say "no oMLX at $OMLX"; exit 1; }
[ -d "$MODELS" ] || { say "A1 models folder $MODELS not found; not starting"; exit 0; }
# One server on the port: stop an oMLX left from an earlier start (another session or a re-plug). Anything else on the
# port is left alone and this start fails instead.
for pid in $(/usr/sbin/lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null); do
  if ps -o command= -p "$pid" | grep -qi omlx; then say "stopping the earlier oMLX (pid $pid)"; kill "$pid"; fi
done
sleep 2
"$OMLX" serve --model-dir "$MODELS" --host 127.0.0.1 --port "$PORT" \
  --paged-ssd-cache-dir "$CACHE" --paged-ssd-cache-max-size "${OMLX_CACHE_MAX:-50GB}" &
server=$!
trap 'kill "$server" 2>/dev/null; wait "$server"; exit 0' TERM INT HUP
say "serving $MODELS on 127.0.0.1:$PORT (pid $server)"
while kill -0 "$server" 2>/dev/null; do
  if [ ! -d "$MODELS" ]; then say "A1 gone; stopping oMLX"; kill "$server"; wait "$server"; exit 0; fi
  sleep 10
done
wait "$server"
