#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-upgrade.sh
# VERSION : 6.37.0.1
# AUTEUR : Wilfried BARNAVON
# ==============================================================================
# ROLE : MISE À NIVEAU MAJEURE (IMAGES DOCKER + CODE + RECREATION CONTAINERS)
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Switched all CLI prompts (CONFIRM/DESTROY), warnings, and logs to English.
# 6.25.0.1: Arrêt gracieux complet de la stack active avant echo-sync.sh et install-stack.sh lors d'un echo-upgrade.
# 6.22.1.1: Purge effective des secrets .secrets/.env lors d'un echo-rebuild en conservant ECHO_DOMAIN et TZ.
# 6.21.0.1: Export de CONFIRMED_YET avant auto-relance pour éviter la double confirmation interactive.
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

clear

if [[ "$0" == *"/echo-rebuild" || "$0" == "echo-rebuild" ]] ; then
    echo "⚠️  FULL ECHO STACK REBUILD"
    echo "    This operation will:"
    echo "    1. Stop all stack services"
    echo "    2. Delete ALL container volumes"
    echo "    3. Delete all built Docker images"
    echo "    4. Delete local secret files (Reset Auth)"
    echo ""
    read -p "Type 'CONFIRM' to initiate the destruction procedure: " CONFIRM
    [ "$CONFIRM" != "CONFIRM" ] && exit 1
    
    echo ""
    echo "🚨 CRITICAL WARNING 🚨"
    echo "You are about to PERMANENTLY erase all persistent data:"
    echo "- Conversation histories and Open WebUI SQLite database"
    echo "- N8N workflows and credentials"
    echo "- Vector database (RAG)"
    echo "- IdP secret files"
    echo "THIS ACTION CANNOT BE UNDONE."
    echo ""
    read -p "Type 'DESTROY' to confirm full erasure: " CONFIRM2
    [ "$CONFIRM2" != "DESTROY" ] && exit 1
    
    export CONFIRMED_YET="yes"
    docker stop $(docker ps -aq) > /dev/null 2>&1 && echo "Services stopped"
    docker rm $(docker ps -aq) > /dev/null 2>&1 && echo "Containers removed"
    docker volume rm $(docker volume ls -q) > /dev/null 2>&1 && echo "Active volumes removed"
    docker system prune -a --volumes -f > /dev/null 2>&1 && echo "Orphaned volumes and images removed"
    docker buildx prune -a -f > /dev/null 2>&1 && echo "Build cache purged"
    local_env_src="${ECHO_ENV_FILE:-$ECHO_SECRETS/.env}"
    [ -f "$local_env_src" ] || local_env_src="$ECHO_ROOT/.env"
    SAVED_DOMAIN=""
    SAVED_TZ=""
    if [ -f "$local_env_src" ]; then
        SAVED_DOMAIN=$(grep -E '^ECHO_DOMAIN=' "$local_env_src" 2>/dev/null | tail -n 1 | cut -d '=' -f2- | tr -d "\"'[:space:]" || true)
        SAVED_TZ=$(grep -E '^TZ=' "$local_env_src" 2>/dev/null | tail -n 1 | cut -d '=' -f2- | tr -d "\"'[:space:]" || true)
    fi
    rm -rf "$ECHO_SECRETS" "$ECHO_ROOT/.env" && echo "Secret files and .env removed"
    mkdir -p "$ECHO_SECRETS" && chmod 700 "$ECHO_SECRETS"
    (umask 077 && touch "$ECHO_SECRETS/.env") && chmod 600 "$ECHO_SECRETS/.env"
    [ -n "$SAVED_DOMAIN" ] && echo "ECHO_DOMAIN=\"$SAVED_DOMAIN\"" >> "$ECHO_SECRETS/.env"
    [ -n "$SAVED_TZ" ] && echo "TZ=\"$SAVED_TZ\"" >> "$ECHO_SECRETS/.env"
    ln -sfn ".secrets/.env" "$ECHO_ROOT/.env"
fi

# --- SELF RUN (Protection) ---
CURRENT_SCRIPT=$(readlink -f "$0"); TMP_SCRIPT="/tmp/${CURRENT_SCRIPT##*/}"
MY_OWN_ORIGIN="$ECHO_SCRIPTS/${CURRENT_SCRIPT##*/}"
if [[ "$CURRENT_SCRIPT" != "/tmp/"* ]]; then
    cp "$CURRENT_SCRIPT" "$TMP_SCRIPT"; chmod +x "$TMP_SCRIPT"
    exec "$TMP_SCRIPT" "$@"; exit 0
fi

# --- CONFIRMATION ---
BRANCH_FILE="$ECHO_BRANCH_FILE"
TARGET_BRANCH="main"
if [ -f "$BRANCH_FILE" ]; then TARGET_BRANCH=$(cat "$BRANCH_FILE" | tr -d '[:space:]'); fi

echo "⚠️  MAJOR UPGRADE via DOCKER COMPOSE"
echo "    This operation will:"
echo "    1. Gracefully stop the entire active stack (seal DBs & free RAM)"
echo "    2. Synchronize code and overwrite local modifications"
echo "    3. Rebuild images and cold-restart the entire stack"
echo "    Target branch: $TARGET_BRANCH"
echo ""
[ -v CONFIRMED_YET ] || { 
        read -p "Type 'CONFIRM': " CONFIRM
        [ "$CONFIRM" != "CONFIRM" ] && exit 1
        export CONFIRMED_YET="yes"
}

# --- 0. ARRÊT PROPRE DE LA STACK AVANT SYNC & BUILD ---
init_echo_compose_cmd
build_echo_compose_args
if [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" 2>/dev/null)" ] || [ -n "$(docker ps -q --filter "name=^echo-" 2>/dev/null)" ]; then
    echo "🛑 [UPGRADE] Gracefully stopping active stack before upgrade..."
    echo_compose "${ECHO_COMPOSE_ARGS[@]}" stop || true
    REMAINING_ECHO=$(docker ps -q --filter "name=^echo-" 2>/dev/null || true)
    [ -n "$REMAINING_ECHO" ] && docker stop $REMAINING_ECHO >/dev/null 2>&1 || true
    echo "   ✅ Stack stopped (databases sealed, resources freed for build)."
fi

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

# --- 2. DELEGATION AU LAUNCHER ---
# --- 3. REBUILD / RELAUNCH ---
echo "🚀 [UPGRADE] Relaunching stack (via install-stack.sh)..."
/bin/bash "$ECHO_SCRIPTS/install-stack.sh" || { echo "❌ UPGRADE FAILED."; exit 1; }

echo "✨ UPGRADE COMPLETE."
