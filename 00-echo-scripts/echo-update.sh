#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-update.sh
# VERSION : 7.0.0.2
# AUTEUR : Wilfried BARNAVON
# ==============================================================================
# ROLE : MISE À JOUR RAPIDE (CODE ONLY) + HOT RELOAD
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.2: Appel compute_echo_detected_origins avant echo_compose up -d pour préserver ECHO_DETECTED_ORIGINS (CORS).
# 7.0.0.1: Détection empreinte Compose/.secrets/.env pré/post-sync et réconciliation ciblée docker compose up -d --no-build.
# 6.68.13.1: Rechargement de echo-globals.sh, appel ensure_sandbox_resolv_conf() et remontée stricte des erreurs docker restart.
# 6.37.0.1: Switched all CLI output and error messages to English.
# 6.18.16.1: Suppression des variables Compose inutilisées (DOCKER_COMPOSE_CMD, COMPOSE_FILE).

# --- INITIALISATION : CORE ECHO GLOBALS ---
ECHO_ROOT="/opt/ECHO"
GLOBALS_FILE="$ECHO_ROOT/echo-scripts/echo-globals.sh"
if [ -f "$GLOBALS_FILE" ]; then
    source "$GLOBALS_FILE"
else
    echo "❌ CRITICAL: Global file not found ($GLOBALS_FILE)."
    exit 1
fi
# ------------------------------------------

SYNC_SCRIPT="$ECHO_SCRIPTS/echo-sync.sh"
export COMPOSE_PROJECT_NAME="echo"

if [ "$EUID" -ne 0 ]; then echo "❌ Run as root (sudo)."; exit 1; fi

# --- SELF RUN (Protection) ---
CURRENT_SCRIPT=$(readlink -f "$0"); TMP_SCRIPT="/tmp/${CURRENT_SCRIPT##*/}"
MY_OWN_ORIGIN="$ECHO_SCRIPTS/${CURRENT_SCRIPT##*/}"
if [[ "$CURRENT_SCRIPT" != "/tmp/"* ]]; then
    cp "$CURRENT_SCRIPT" "$TMP_SCRIPT"; chmod +x "$TMP_SCRIPT"
    exec "$TMP_SCRIPT" "$@"; exit 0
fi


compute_compose_env_hash() {
    local f hash_input=""
    for f in "$ECHO_CONFIG/stack-echo.yml" "$ECHO_CONFIG/bunkerweb-stack.yml" "$ECHO_ENV_FILE"; do
        if [ -f "$f" ]; then
            hash_input+=$(sha256sum "$f" 2>/dev/null | awk '{print $1}')
        fi
        hash_input+="|"
    done
    printf '%s' "$hash_input"
}

if [ -z "${_ECHO_UPDATE_PRE_HASH+x}" ]; then
    export _ECHO_UPDATE_PRE_HASH="$(compute_compose_env_hash)"
fi

echo "🚀 STARTING QUICK UPDATE..."

# --- 1. SYNC & DEPLOY (Centralisé) ---
if [ -f "$SYNC_SCRIPT" ]; then
    /bin/bash "$SYNC_SCRIPT" || exit 1
else
    echo "⚠️  Sync script not found ($SYNC_SCRIPT). Corrupted installation?"
    exit 1
fi

# RELANCE DU SCRIPT SI MIS A JOUR
if [ -f "$MY_OWN_ORIGIN" ] && ! diff "$MY_OWN_ORIGIN" "$CURRENT_SCRIPT" > /dev/null 2>&1 ; then
    exec "$MY_OWN_ORIGIN" "$@"; exit 0
fi

# --- 2. HOT RELOAD ---
# Reload globals synced by echo-sync.sh so newly deployed helpers are available immediately
if [ -f "$GLOBALS_FILE" ]; then
    source "$GLOBALS_FILE"
fi
if declare -F ensure_sandbox_resolv_conf >/dev/null 2>&1; then
    ensure_sandbox_resolv_conf
fi

POST_HASH="$(compute_compose_env_hash)"
if [ "$POST_HASH" != "$_ECHO_UPDATE_PRE_HASH" ]; then
    echo "🔄 [UPDATE] Compose manifest or .secrets/.env changed: reconciling containers..."
    if ! init_echo_compose_cmd; then
        exit 1
    fi
    if declare -F compute_echo_detected_origins >/dev/null 2>&1; then
        compute_echo_detected_origins
    fi
    build_echo_compose_args
    if ! echo_compose "${ECHO_COMPOSE_ARGS[@]}" up -d --no-build --remove-orphans; then
        echo "   ❌ Compose reconciliation failed (new image or build may be required). Run: echo-upgrade"
        exit 1
    fi
    echo "   ✅ Compose state reconciled."
fi

echo "⚡ [UPDATE] Restarting Python services..."
CONTAINERS_TO_RELOAD=$(docker ps \
    --filter "label=echo.hot-reload=true" \
    --format "{{.Names}}")
if [ -n "$CONTAINERS_TO_RELOAD" ]; then
    FAILED_RELOAD=""
    for container_name in $CONTAINERS_TO_RELOAD; do
        if ! docker restart "$container_name" >/dev/null; then
            FAILED_RELOAD="$FAILED_RELOAD $container_name"
        fi
    done
    if [ -n "$FAILED_RELOAD" ]; then
        echo "   ❌ Failed to reload:$FAILED_RELOAD"
        echo "   ℹ️  If echo-coding-worker (gVisor) failed to restart, recreate it with: echo-upgrade"
        exit 1
    fi
    FORMATTED_LIST=$(echo "$CONTAINERS_TO_RELOAD" | tr '\n' ' ')
    echo "   ✅ Reloaded services: $FORMATTED_LIST"
else
    echo "   ⚠️  No service labeled echo.hot-reload=true found."
fi

echo "✨ UPDATE COMPLETE."
