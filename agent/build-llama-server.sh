#!/usr/bin/env bash
# Build llama-server from the A1's llama.cpp-systemone copy, offline, into ~/.nvme-stash/bin.
#
#     agent/build-llama-server.sh            # Metal on macOS, CPU on linux-arm64 (the Pi 5)
#
# The source is copied off the A1 first (the A1 is exFAT: no build output there, and its AppleDouble ._ files are
# skipped). Every CMake option that would reach the network is off: no prebuilt web UI from the Hub, no OpenSSL,
# no llguidance, no KleidiAI fetch. On macOS the configure and build also run under a no-network sandbox.
# The commit and flags are recorded in <stash>/manifests/llama-server-build-<machine>.json, the only write on the A1.
set -euo pipefail

STASH="${A1_STASH:-/Volumes/A1/stash}"
SRC="$STASH/code/llama.cpp-systemone"
[ -d "$SRC" ] && [ -f "$SRC.commit" ] || { echo "no source at $SRC (is the A1 mounted?)" >&2; exit 2; }
for tool in cmake rsync python3; do
  command -v "$tool" >/dev/null || { echo "$tool is missing (Debian: apt install cmake rsync build-essential)" >&2; exit 2; }
done
COMMIT="$(tr -d '[:space:]' < "$SRC.commit")"
SHORT="${COMMIT:0:7}"
BUILD_ROOT="$HOME/.nvme-stash/build"
WORK="$BUILD_ROOT/llama.cpp-systemone-$SHORT"
BIN="$HOME/.nvme-stash/bin"
OS="$(uname -s)"
ARCH="$(uname -m)"

mkdir -p "$BUILD_ROOT" "$BIN"
rsync -a --delete --exclude '._*' --exclude '.DS_Store' --exclude 'build/' "$SRC/" "$WORK/src/"
chmod -R u+rwX "$WORK/src"

FLAGS=(
  -DCMAKE_BUILD_TYPE=Release
  -DBUILD_SHARED_LIBS=OFF
  -DLLAMA_BUILD_COMMON=ON -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_APP=OFF
  -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF
  -DLLAMA_OPENSSL=OFF -DLLAMA_LLGUIDANCE=OFF -DGGML_CPU_KLEIDIAI=OFF
  -DLLAMA_BUILD_NUMBER=0 -DLLAMA_BUILD_COMMIT="$SHORT"
)
if [ "$OS" = Darwin ]; then
  FLAGS+=(-DGGML_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON)
  BACKEND=metal
  JOBS="$(sysctl -n hw.ncpu)"
  # no network for configure or build: anything that tries to fetch fails loudly instead of quietly downloading
  OFFLINE=(sandbox-exec -p '(version 1)(allow default)(deny network-outbound (remote ip))')
else
  FLAGS+=(-DGGML_METAL=OFF -DGGML_NATIVE=ON)
  BACKEND=cpu
  JOBS="$(nproc)"
  OFFLINE=()
  if unshare -rn true 2>/dev/null; then
    OFFLINE=(unshare -rn)
  else
    echo "warning: cannot sandbox the network here (unprivileged user namespaces are off); every CMake option that" >&2
    echo "         fetches is still off, but nothing enforces it. Unplug the network for a provably offline build." >&2
  fi
fi

T0=$(date +%s)
"${OFFLINE[@]}" cmake -S "$WORK/src" -B "$WORK/build" "${FLAGS[@]}" > "$WORK/configure.log" 2>&1 \
  || { tail -30 "$WORK/configure.log" >&2; exit 1; }
"${OFFLINE[@]}" cmake --build "$WORK/build" --target llama-server -j "$JOBS" > "$WORK/build.log" 2>&1 \
  || { tail -40 "$WORK/build.log" >&2; exit 1; }
SECS=$(( $(date +%s) - T0 ))

install -m 0755 "$WORK/build/bin/llama-server" "$BIN/llama-server"
VERSION="$("$BIN/llama-server" --version 2>&1 | tr '\n' ' ' | sed 's/"/\\"/g' | cut -c1-300)"
SHA="$( (sha256sum "$BIN/llama-server" 2>/dev/null || shasum -a 256 "$BIN/llama-server") | cut -d' ' -f1)"
MACHINE="${BENCH_MACHINE:-$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import bench; print(bench.machine_id({}))' "$(dirname "$0")")}"

{
  printf '{\n'
  printf '  "binary": "llama-server",\n'
  printf '  "installed": "%s",\n' "$BIN/llama-server"
  printf '  "sha256": "%s",\n' "$SHA"
  printf '  "source": "code/llama.cpp-systemone",\n'
  printf '  "commit": "%s",\n' "$COMMIT"
  printf '  "machine": "%s",\n' "$MACHINE"
  printf '  "os": "%s", "arch": "%s", "backend": "%s",\n' "$OS" "$ARCH" "$BACKEND"
  printf '  "compiler": "%s",\n' "$( (cc --version 2>&1 || true) | head -1 | sed 's/"/\\"/g')"
  printf '  "cmake": "%s",\n' "$(cmake --version | head -1)"
  printf '  "flags": ['; sep=""; for f in "${FLAGS[@]}"; do printf '%s"%s"' "$sep" "$f"; sep=", "; done; printf '],\n'
  printf '  "offline": "%s",\n' "${OFFLINE[*]:-none}"
  printf '  "build_dir": "%s",\n' "$WORK/build"
  printf '  "build_seconds": %s,\n' "$SECS"
  printf '  "version": "%s",\n' "$VERSION"
  printf '  "built": "%s"\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '}\n'
} > "$WORK/build-manifest.json"
python3 -m json.tool "$WORK/build-manifest.json" > /dev/null
cp "$WORK/build-manifest.json" "$STASH/manifests/llama-server-build-$MACHINE.json"
echo "llama-server ($BACKEND, $SHORT) -> $BIN/llama-server in ${SECS}s; manifest: $STASH/manifests/llama-server-build-$MACHINE.json"
