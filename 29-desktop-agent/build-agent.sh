#!/usr/bin/env bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

FFMPEG_ZIP_URL="https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip"
FFMPEG_ZIP_SHA256="04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4"

VER="$(tr -d ' \t\r\n' < "$SCRIPT_DIR/AGENT_VERSION")"
if [ -z "$VER" ]; then
    echo "AGENT_VERSION is empty" >&2
    exit 1
fi

DIST_DIR="$SCRIPT_DIR/dist"
mkdir -p "$DIST_DIR"

FFMPEG_DIR="$SCRIPT_DIR/internal/ffmpegbin"
FFMPEG_GZ="$FFMPEG_DIR/ffmpeg.exe.gz"
FFMPEG_GZ_TMP="$FFMPEG_DIR/ffmpeg.exe.gz.tmp"
FFMPEG_STAMP="$FFMPEG_DIR/.ffmpeg.stamp"

NEED_PREP=1
if [ -s "$FFMPEG_GZ" ] && [ -f "$FFMPEG_STAMP" ]; then
    EXISTING_STAMP="$(tr -d ' \t\r\n' < "$FFMPEG_STAMP")"
    if [ "$EXISTING_STAMP" = "$FFMPEG_ZIP_SHA256" ]; then
        NEED_PREP=0
    fi
fi

if [ "$NEED_PREP" -eq 1 ]; then
    CACHE_DIR="$DIST_DIR/.cache"
    mkdir -p "$CACHE_DIR"
    ZIP_PATH="$CACHE_DIR/ffmpeg-7.1.1-essentials_build.zip"

    if [ ! -f "$ZIP_PATH" ] || ! echo "${FFMPEG_ZIP_SHA256}  ${ZIP_PATH}" | sha256sum -c - >/dev/null 2>&1; then
        rm -f "$ZIP_PATH" "${ZIP_PATH}.tmp"
        echo "Downloading FFmpeg 7.1.1 essentials..."
        curl -fsSL "$FFMPEG_ZIP_URL" -o "${ZIP_PATH}.tmp"
        mv -f "${ZIP_PATH}.tmp" "$ZIP_PATH"
    fi

    if ! echo "${FFMPEG_ZIP_SHA256}  ${ZIP_PATH}" | sha256sum -c -; then
        rm -f "$ZIP_PATH"
        echo "FFmpeg zip SHA-256 verification failed" >&2
        exit 1
    fi

    ENTRY_COUNT="$(unzip -Z1 "$ZIP_PATH" | grep -E -c '/bin/ffmpeg\.exe$' || true)"
    if [ "$ENTRY_COUNT" -ne 1 ]; then
        echo "Expected unique */bin/ffmpeg.exe entry in $ZIP_PATH, found $ENTRY_COUNT" >&2
        exit 1
    fi
    ENTRY="$(unzip -Z1 "$ZIP_PATH" | grep -E '/bin/ffmpeg\.exe$')"

    rm -f "$FFMPEG_GZ_TMP"
    unzip -p "$ZIP_PATH" "$ENTRY" | gzip -9 > "$FFMPEG_GZ_TMP"
    if [ ! -s "$FFMPEG_GZ_TMP" ]; then
        rm -f "$FFMPEG_GZ_TMP"
        echo "Failed to compress ffmpeg.exe.gz.tmp" >&2
        exit 1
    fi
    mv -f "$FFMPEG_GZ_TMP" "$FFMPEG_GZ"
    printf "%s" "$FFMPEG_ZIP_SHA256" > "$FFMPEG_STAMP"
fi

BUILD_DATE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
OUT_EXE="$DIST_DIR/EchoDesktopAgent-Setup.exe"
CGO_ENABLED=0 GOOS=windows GOARCH=amd64 \
    go build -tags embed_ffmpeg -trimpath \
    -ldflags="-s -w -H=windowsgui -X echo-desktop-agent/internal/config.AgentVersion=${VER} -X echo-desktop-agent/internal/config.AgentBuildDate=${BUILD_DATE}" \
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
