#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-update.sh
# VERSION : 6.68.13.1
# AUTEUR : Wilfried BARNAVON
# ==============================================================================
# ROLE : MISE À JOUR RAPIDE (CODE ONLY) + HOT RELOAD
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.13.1: Rechargement de echo-globals.sh, appel ensure_sandbox_resolv_conf() et remontée stricte des erreurs docker restart.
# 6.37.0.1: Switched all CLI output and error messages to English.
# 6.18.16.1: Suppression des variables Compose inutilisées (DOCKER_COMPOSE_CMD, COMPOSE_FILE).
# 6.0.0.1: Retrait de l'appel post-restart à config-owui.sh.
# 5.231.42.1: Passage explicite de --env-file "$ECHO_ENV_FILE" à docker compose lors de la vérification du conteneur echo-open-webui.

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
