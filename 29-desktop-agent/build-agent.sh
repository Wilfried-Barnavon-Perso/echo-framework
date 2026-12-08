#!/usr/bin/env bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

VER="$(tr -d ' \t\r\n' < "$SCRIPT_DIR/AGENT_VERSION")"
if [ -z "$VER" ]; then
    echo "AGENT_VERSION is empty" >&2
    exit 1
fi

DIST_DIR="$SCRIPT_DIR/dist"
mkdir -p "$DIST_DIR"

OUT_EXE="$DIST_DIR/EchoDesktopAgent-Setup.exe"
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 \
    go build -trimpath \
    -ldflags="-s -w -H=windowsgui -X echo-desktop-agent/internal/config.AgentVersion=${VER}" \
    -o "$OUT_EXE" ./cmd/echo-desktop-agent

SHA256="$(sha256sum "$OUT_EXE" | awk '{print $1}')"
printf "%s  EchoDesktopAgent-Setup.exe\n" "$SHA256" > "$DIST_DIR/EchoDesktopAgent-Setup.exe.sha256"

SIZE_BYTES="$(wc -c < "$OUT_EXE" | tr -d ' ')"
BUILT_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

cat > "$DIST_DIR/manifest.json" <<EOF
{
  "version": "${VER}",
  "filename": "EchoDesktopAgent-Setup.exe",
  "sha256": "${SHA256}",
  "size_bytes": ${SIZE_BYTES},
  "platform": "windows-x64",
  "built_at": "${BUILT_AT}"
}
EOF

echo "Built ${OUT_EXE} (v${VER}, ${SIZE_BYTES} bytes, sha256=${SHA256})"
