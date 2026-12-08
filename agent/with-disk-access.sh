#!/bin/bash
# with-disk-access: run a program through SSH to this Mac itself, so a LaunchAgent can read the A1.
#
# macOS keeps launchd jobs out of removable volumes until someone approves a prompt on the Mac's screen, and that grant
# can't be given from the command line. Remote Login can carry Full Disk Access (System Settings > General > Sharing >
# Remote Login > "Allow full disk access for remote users"), so a program started over SSH to 127.0.0.1 can read the A1
# on a Mac that has no screen. install-mac.sh points Scout's LaunchAgents at this wrapper when SSH to this Mac works
# with the user's own key (SCOUT_LAUNCH_VIA=auto, the default; ssh forces it; direct turns it off).
#
#   with-disk-access <program> [args...]
# The program runs in $HOME with the caller's PATH. Its output comes back over SSH, so launchd's log paths still apply.
set -u
[ "$#" -ge 1 ] || { echo "usage: with-disk-access <program> [args...]" >&2; exit 64; }
remote="cd $(printf '%q' "$HOME") && exec /usr/bin/env PATH=$(printf '%q' "${PATH:-/usr/bin:/bin:/usr/sbin:/sbin}")"
for arg in "$@"; do remote="$remote $(printf '%q' "$arg")"; done
exec "${WITH_DISK_ACCESS_SSH:-/usr/bin/ssh}" -n -T -o BatchMode=yes -o ConnectTimeout=10 \
  -o ServerAliveInterval=30 -o ServerAliveCountMax=4 -o LogLevel=ERROR "$(/usr/bin/id -un)@127.0.0.1" "$remote"
