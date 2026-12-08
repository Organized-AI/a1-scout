#!/bin/sh
# Install the A1 Scout agent on this Mac: the hf CLI in its own venv, and the three LaunchAgents with this Mac's paths.
#   sh agent/install-mac.sh                     (run from the repo; needs ~/.nvme-stash/scout.env first)
#   SCOUT_LAUNCH_VIA=auto|ssh|direct            how the LaunchAgents start Python (default auto, see below)
#   SCOUT_OMLX=1                                also run oMLX on the A1's MLX models while the A1 is mounted
#   sh agent/install-mac.sh --render-only DIR   write the LaunchAgent files to DIR and stop (tests; needs SCOUT_LAUNCH_VIA)
# The A1 can move between Macs: every Mac with the agent checks in, and the dashboard shows which one has the drive.
set -eu
RENDER_ONLY=""
if [ "${1:-}" = "--render-only" ]; then RENDER_ONLY="${2:?--render-only needs a folder}"; fi
REPO="$(cd "$(dirname "$0")/.." && pwd -P)"
STATE="$HOME/.nvme-stash"
# The LaunchAgents run on Apple's own Python when it's installed (Command Line Tools). macOS grants "read removable
# volumes" per Python binary, and a Homebrew upgrade swaps that binary and brings the prompt back; Apple's keeps its grant.
# That grant needs someone to approve a prompt on the Mac's screen. On Macs run without a screen, the LaunchAgents start
# Python through SSH to this Mac instead (with-disk-access.sh): Remote Login's Full Disk Access covers the A1, and
# nothing needs approving. SCOUT_LAUNCH_VIA=auto uses SSH when it works with your own key; ssh requires it; direct
# starts Python directly as before.
# Without the Command Line Tools /usr/bin/python3 is only an installer stub, so check before using it.
PY=""
if xcode-select -p >/dev/null 2>&1 && /usr/bin/python3 -c "import sys; sys.exit(sys.version_info < (3, 9))" 2>/dev/null; then
  PY=/usr/bin/python3
fi
[ -n "$PY" ] || PY="$(ls /opt/homebrew/bin/python3 /usr/local/bin/python3 2>/dev/null | head -1 || true)"
[ -n "$PY" ] || { echo "no Python 3.9+ found: install the Command Line Tools (xcode-select --install)"; exit 1; }
VIA="${SCOUT_LAUNCH_VIA:-auto}"
case "$VIA" in auto|ssh|direct) ;; *) echo "SCOUT_LAUNCH_VIA must be auto, ssh or direct"; exit 1 ;; esac
WRAP="$STATE/with-disk-access"
AGENTS="$HOME/Library/LaunchAgents"
if [ -n "$RENDER_ONLY" ]; then
  [ "$VIA" != auto ] || { echo "--render-only needs SCOUT_LAUNCH_VIA=ssh or direct"; exit 1; }
  AGENTS="$RENDER_ONLY"; mkdir -p "$AGENTS"
else
[ -f "$STATE/scout.env" ] || { echo "missing $STATE/scout.env (SCOUT_URL, SCOUT_TOKEN, A1_UUID)"; exit 1; }
mkdir -p "$STATE/venvs" "$STATE/tmp" "$AGENTS"
# The hf CLI gets its own venv. Some Homebrew Pythons can't build one (pyexpat linked to an older system libexpat breaks
# pip), so try each Python on the Mac until one gives a working pip; the agent itself only needs the standard library.
if [ ! -x "$STATE/venvs/hf/bin/hf" ]; then
  ok=""
  for cand in "$PY" /opt/homebrew/bin/python3.1[0-9] /usr/local/bin/python3 /usr/bin/python3; do
    [ -x "$cand" ] || continue
    "$cand" -c "import pyexpat, venv" 2>/dev/null || { echo "skipping $cand (broken pyexpat)"; continue; }
    rm -rf "$STATE/venvs/hf"
    if "$cand" -m venv "$STATE/venvs/hf" >/dev/null 2>&1 && "$STATE/venvs/hf/bin/python" -m pip install -q --upgrade "huggingface_hub[hf_xet]"; then
      ok="$cand"; break
    fi
    echo "venv with $cand failed, trying the next Python"
  done
  [ -n "$ok" ] || { echo "no Python on this Mac could build the hf venv"; exit 1; }
  echo "hf CLI installed with $ok"
fi
if [ "$VIA" != direct ]; then
  if /usr/bin/ssh -n -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new "$(id -un)@127.0.0.1" true 2>/dev/null; then
    VIA=ssh
  elif [ "$VIA" = ssh ]; then
    echo "SCOUT_LAUNCH_VIA=ssh, but SSH to this Mac with your own key failed. Turn on Remote Login with \"Allow full disk"
    echo "access for remote users\", and add your public key to ~/.ssh/authorized_keys."; exit 1
  else
    VIA=direct
  fi
fi
fi
if [ "$VIA" = ssh ]; then
  [ -n "$RENDER_ONLY" ] || install -m 0755 "$REPO/agent/with-disk-access.sh" "$WRAP"
  RUN="<string>$WRAP</string><string>$PY</string>"
else
  RUN="<string>$PY</string>"
fi
PATHS="$STATE/venvs/hf/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
for name in heartbeat mount weekly; do
  src="$REPO/agent/com.organizedai.a1-scout.$name.plist"
  dst="$AGENTS/com.organizedai.a1-scout.$name.plist"
  # The repo path goes in last, so the home-folder swap can't rewrite a repo that lives under another folder.
  sed -e "s#<string>/opt/homebrew/bin/python3</string>#$RUN#" -e "s#/Users/supabowl/nvme-stash/a1-scout#@A1_SCOUT_REPO@#g" \
      -e "s#/Users/supabowl#$HOME#g" -e "s#@A1_SCOUT_REPO@#$REPO#g" \
      -e "s#<string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>#<string>$PATHS</string>#" "$src" > "$dst"
  [ -z "$RENDER_ONLY" ] || continue
  launchctl bootout "gui/$(id -u)/com.organizedai.a1-scout.$name" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$dst"
done
# oMLX on the A1 (opt in): serves the A1's MLX models on 127.0.0.1:8000 while the A1 is mounted.
if [ "${SCOUT_OMLX:-}" = 1 ]; then
  [ -n "$RENDER_ONLY" ] || [ -x "$HOME/.local/bin/omlx" ] || { echo "SCOUT_OMLX=1, but no oMLX at ~/.local/bin/omlx"; exit 1; }
  if [ "$VIA" = ssh ]; then ORUN="<string>$WRAP</string><string>/bin/bash</string>"; else ORUN="<string>/bin/bash</string>"; fi
  dst="$AGENTS/com.organizedai.omlx-a1.plist"
  sed -e "s#<string>/bin/bash</string>#$ORUN#" -e "s#/Users/supabowl#$HOME#g" \
      -e "s#<string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>#<string>$PATHS</string>#" \
      "$REPO/agent/com.organizedai.omlx-a1.plist" > "$dst"
  if [ -z "$RENDER_ONLY" ]; then
    install -m 0755 "$REPO/agent/omlx-a1-serve.sh" "$STATE/omlx-a1-serve.sh"
    mkdir -p "$HOME/.omlx/logs"
    launchctl bootout "gui/$(id -u)/com.organizedai.omlx-a1" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$dst"
  fi
fi
[ -z "$RENDER_ONLY" ] || { echo "rendered to $RENDER_ONLY ($VIA)"; exit 0; }
echo "installed for $(scutil --get ComputerName) with $PY; hf: $STATE/venvs/hf/bin/hf"
if [ "$VIA" = ssh ]; then echo "LaunchAgents start Python over SSH to this Mac (Remote Login's Full Disk Access reads the A1)"
else echo "LaunchAgents start Python directly: approve the removable-volume prompt once on this Mac's screen"; fi
"$STATE/venvs/hf/bin/hf" auth whoami 2>/dev/null || echo "not signed in to Hugging Face yet: run  $STATE/venvs/hf/bin/hf auth login  (gated repos need it)"
