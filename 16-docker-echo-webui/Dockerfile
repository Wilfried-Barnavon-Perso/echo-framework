# syntax=docker/dockerfile:1
ARG USE_SLIM=false
ARG USE_PERMISSION_HARDENING=false

ARG BUILD_HASH=dev-build
ARG BUILD_CHANNEL=unknown
# Override at your own risk - non-root configurations are untested
ARG UID=0
ARG GID=0

######## ECHO-UI V7 frontend ########
FROM --platform=$BUILDPLATFORM node:22-alpine AS build
ARG BUILD_HASH
ARG BUILD_CHANNEL
ARG USE_SLIM

# Set Node.js options (heap limit for full SPA + Zone A build)
ENV NODE_OPTIONS="--max-old-space-size=4096"

WORKDIR /app

# to store git revision in build
RUN apk add --no-cache git

COPY package.json package-lock.json ./
# the frontend build never uses onnxruntime-node's CUDA binaries
RUN --mount=type=cache,target=/root/.npm \
    ONNXRUNTIME_NODE_INSTALL_CUDA=skip npm ci --no-audit --no-fund

COPY scripts ./scripts
COPY src ./src
COPY static ./static
COPY postcss.config.js svelte.config.js tailwind.config.js tsconfig.json vite.config.ts UI_VERSION CHANGELOG.md ./
ENV APP_BUILD_HASH=${BUILD_HASH}
ENV APP_BUILD_CHANNEL=${BUILD_CHANNEL}
RUN node --max-old-space-size=4096 node_modules/vite/bin/vite.js build && \
    if [ "$USE_SLIM" = "true" ]; then find build -type f -name '*.map' -delete; fi

######## ECHO Desktop Agent (Windows x64 cross-compile, CGO_ENABLED=0) ########
FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS desktop-agent-build
WORKDIR /src
RUN apk add --no-cache curl unzip
RUN --mount=type=cache,target=/tmp/ffmpeg-cache \
    FFMPEG_ZIP_URL="https://github.com/GyanD/codexffmpeg/releases/download/7.1.1/ffmpeg-7.1.1-essentials_build.zip" && \
    FFMPEG_ZIP_SHA256="04861d3339c5ebe38b56c19a15cf2c0cc97f5de4fa8910e4d47e5e6404e4a2d4" && \
    ZIP_PATH="/tmp/ffmpeg-cache/ffmpeg-7.1.1-essentials_build.zip" && \
    GZ_CACHE="/tmp/ffmpeg-cache/ffmpeg-${FFMPEG_ZIP_SHA256}.exe.gz" && \
    if [ ! -s "${GZ_CACHE}" ]; then \
        if [ ! -f "${ZIP_PATH}" ] || ! echo "${FFMPEG_ZIP_SHA256}  ${ZIP_PATH}" | sha256sum -c - >/dev/null 2>&1; then \
            rm -f "${ZIP_PATH}" "${ZIP_PATH}.tmp" && \
            curl -fsSL "${FFMPEG_ZIP_URL}" -o "${ZIP_PATH}.tmp" && \
            mv -f "${ZIP_PATH}.tmp" "${ZIP_PATH}"; \
        fi && \
        echo "${FFMPEG_ZIP_SHA256}  ${ZIP_PATH}" | sha256sum -c - && \
        ENTRY="$(unzip -Z1 "${ZIP_PATH}" | grep -E '/bin/ffmpeg\.exe$' | head -n 1)" && \
        test -n "${ENTRY}" && \
        unzip -p "${ZIP_PATH}" "${ENTRY}" | gzip -9 > "${GZ_CACHE}.tmp" && \
        test -s "${GZ_CACHE}.tmp" && \
        mv -f "${GZ_CACHE}.tmp" "${GZ_CACHE}"; \
    fi && \
    mkdir -p /opt/ffmpegbin && \
    cp "${GZ_CACHE}" /opt/ffmpegbin/ffmpeg.exe.gz
COPY --from=desktop_agent go.mod go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod \
    go mod download
COPY --from=desktop_agent . .
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    cp /opt/ffmpegbin/ffmpeg.exe.gz /src/internal/ffmpegbin/ffmpeg.exe.gz && \
    AGENT_VER=$(tr -d '\r\n' < AGENT_VERSION 2>/dev/null || echo "6.41.10.1") && \
    BUILD_DATE=$(date -u +%Y-%m-%dT%H:%M:%SZ) && \
    mkdir -p /out && \
    CGO_ENABLED=0 GOOS=windows GOARCH=amd64 go build -tags embed_ffmpeg -trimpath \
        -ldflags="-s -w -H=windowsgui -X echo-desktop-agent/internal/config.AgentVersion=${AGENT_VER} -X echo-desktop-agent/internal/config.AgentBuildDate=${BUILD_DATE}" \
        -o /out/EchoDesktopAgent-Setup.exe ./cmd/echo-desktop-agent && \
    printf '{"version":"%s","filename":"EchoDesktopAgent-Setup.exe","platform":"windows-x64"}\n' "${AGENT_VER}" > /out/manifest.json

######## ECHO-UI V7 backend (echo_server, Python 3.14) ########
FROM python:3.14-slim-trixie AS base

ARG USE_PERMISSION_HARDENING
ARG UID
ARG GID

ENV PYTHONUNBUFFERED=1 \
    ENV=prod \
    PORT=8080 \
    WEBUI_SECRET_KEY="" \
    SCARF_NO_ANALYTICS=true \
    DO_NOT_TRACK=true \
    ANONYMIZED_TELEMETRY=false

WORKDIR /app/backend

ENV HOME=/root
RUN if [ $UID -ne 0 ]; then \
    if [ $GID -ne 0 ]; then \
    addgroup --gid $GID app; \
    fi; \
    adduser --uid $UID --gid $GID --home $HOME --disabled-password --no-create-home app; \
    fi

RUN chown -R $UID:$GID /app $HOME

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    curl jq ca-certificates git ffmpeg pandoc \
    && rm -rf /var/lib/apt/lists/*

COPY --chown=$UID:$GID ./backend/requirements.txt ./

ENV UV_LINK_MODE=copy

RUN --mount=from=ghcr.io/astral-sh/uv:0.12.10,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    set -e; \
    UV_CACHE_DIR=/root/.cache/uv \
    UV_CONCURRENT_DOWNLOADS=8 \
    UV_HTTP_TIMEOUT=120 \
    UV_HTTP_RETRIES=8 \
    uv pip install --system -r requirements.txt; \
    mkdir -p /app/backend/data; chown -R $UID:$GID /app/backend/data/; \
    if [ -d /app/backend/data/cache ]; then chmod -R a+rX /app/backend/data/cache; fi; \
    rm -rf /var/lib/apt/lists/*;

COPY --chown=$UID:$GID --from=build /app/build /app/build
COPY --chown=$UID:$GID --from=desktop-agent-build /out /app/static/desktop
COPY --chown=$UID:$GID CHANGELOG.md /app/CHANGELOG.md
COPY --chown=$UID:$GID package.json /app/package.json
COPY --chown=$UID:$GID UI_VERSION /app/UI_VERSION

COPY --chown=$UID:$GID ./backend .
RUN mkdir -p /app/backend/echo_server/static && \
    chgrp -R 0 /app/backend/echo_server/static && \
    chmod -R g=u /app/backend/echo_server/static

EXPOSE 8080

HEALTHCHECK CMD curl --silent --fail http://localhost:${PORT:-8080}/health | jq -ne 'input.status == true' || exit 1

RUN if [ "$USE_PERMISSION_HARDENING" = "true" ]; then \
    set -eux; \
    chgrp -R 0 /app /root || true; \
    chmod -R g+rwX /app /root || true; \
    find /app -type d -exec chmod g+s {} + || true; \
    find /root -type d -exec chmod g+s {} + || true; \
    fi

USER $UID:$GID

ARG BUILD_HASH
ENV WEBUI_BUILD_HASH=${BUILD_HASH}
ENV DOCKER=true

LABEL maintainer="Wilfried BARNAVON"
LABEL version="7.0.0.1"
LABEL description="ECHO-UI V7 (Apache License 2.0)"

CMD ["python3", "-m", "uvicorn", "echo_server.app:app", "--host", "0.0.0.0", "--port", "8080", "--forwarded-allow-ips", "*"]
