#!/bin/sh
# Install the a1-box Hermes plugin on this Mac: copy it into Hermes' plugins and enable it.
#   sh integrations/hermes/install-a1-box.sh
# Hermes loads it in its next fresh session or after a gateway restart.
set -eu
SRC="$(cd "$(dirname "$0")/a1-box" && pwd -P)"
HH="${HERMES_HOME:-$HOME/.hermes}"
DST="$HH/plugins/a1-box"
mkdir -p "$DST"
rsync -a --delete --exclude __pycache__ "$SRC/" "$DST/"
HERMES="${HERMES_BIN:-$HH/hermes-agent/venv/bin/hermes}"
if [ -x "$HERMES" ]; then "$HERMES" plugins enable a1-box || true; else echo "enable it with: hermes plugins enable a1-box"; fi
echo "a1-box installed at $DST"
