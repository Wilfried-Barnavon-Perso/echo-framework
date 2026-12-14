#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : disable-bunkerweb.sh
# VERSION : 6.37.0.1
# AUTEUR : Wilfried BARNAVON (ECHO Framework)
# ==============================================================================
# ROLE : Désactivation de la couche de sécurité BunkerWeb (Secure Edge)
#        et retour au mode d'accès local direct (HTTP).
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Switched all CLI prompts and output messages to English.
# 6.27.0.1: Réapplication du pare-feu echo-firewall.sh start lors du retour en mode local.
# 6.18.15.1: Réparation détection Compose V2 et extraction port/CORS via compute_echo_detected_origins.
# 6.5.3.1: Renommage du service et conteneur echo-open-webui vers echo-webui.
# 6.0.0.1: Retrait de l'appel à config-owui.sh au profit du bootstrap déclaratif lifespan.

set -euo pipefail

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

# Sécurisation du CWD pour éviter les erreurs "getwd: no such file or directory" 
# si le script supprime le répertoire depuis lequel il a été lancé (ex: --purge)
cd "$ECHO_ROOT" || { echo "❌ Unable to access $ECHO_ROOT"; exit 1; }

export COMPOSE_PROJECT_NAME="echo"

CONFIG_DIR="$ECHO_CONFIG"
ENV_FILE="$ECHO_ENV_FILE"
BW_STACK_FILE="$CONFIG_DIR/bunkerweb-stack.yml"
ECHO_STACK_FILE="$CONFIG_DIR/stack-echo.yml"

# Détection automatique du moteur Compose (V2 prioritaire)
init_echo_compose_cmd

if [ "$EUID" -ne 0 ]; then echo "❌ Run as root (sudo)."; exit 1; fi

PURGE_MODE=false
if [[ "${1:-}" == "--purge" ]]; then
    PURGE_MODE=true
fi

echo "=================================================="
echo "🔓 ECHO SECURITY DISABLE"
echo "=================================================="
echo "This script will disable the WAF and HTTPS."
if [ "$PURGE_MODE" = true ]; then
    echo "⚠️  PURGE MODE ENABLED: The WAF database and cache (Let's Encrypt) will be destroyed."
fi
echo "ℹ️  Local Mode: The ECHO Auth portal (MFA/SSO) will not be active (no internet exposure)."
echo "Your applications will only be accessible LOCALLY (HTTP)."
echo ""

# --- 1. IDEMPOTENCE : Vérification que BunkerWeb tourne ---
BW_RUNNING=$(docker ps --filter "name=bunkerweb" --filter "status=running" --format "{{.Names}}" 2>/dev/null | head -1 || true)
if [ -z "$BW_RUNNING" ]; then
    echo "ℹ️  BunkerWeb is not active. Nothing to disable."
    echo ""
    # Vérifie si ECHO tourne quand même en mode local
    OWUI_RUNNING=$(docker ps --filter "name=echo-webui" --filter "status=running" --format "{{.Names}}" 2>/dev/null | head -1 || true)
    if [ -n "$OWUI_RUNNING" ]; then
        echo "✅ ECHO is already running in local mode."
    else
        echo "⚠️  ECHO does not appear to be running. Run install-stack.sh."
    fi
    exit 0
fi

read -r -p "Confirm disabling? [y/N]: " CONFIRM
if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then echo "Cancelled."; exit 0; fi

# --- 2. DÉTECTION CORS & IP (Maintien de l'accès local) ---
echo "🌍 Computing local CORS origins..."
compute_echo_detected_origins "$ECHO_STACK_FILE"

# --- 3. MISE À JOUR .ENV (Désactivation Domaine) ---
if [ -f "$ENV_FILE" ]; then
    echo "📝 Disabling domain in environment file..."
    sed -i "s|^ECHO_DOMAIN=.*|ECHO_DOMAIN=|" "$ENV_FILE"
    if grep -q "^ECHO_DETECTED_ORIGINS=" "$ENV_FILE"; then
        sed -i "s|^ECHO_DETECTED_ORIGINS=.*|ECHO_DETECTED_ORIGINS=\"$ECHO_DETECTED_ORIGINS\"|" "$ENV_FILE"
    else
        echo "ECHO_DETECTED_ORIGINS=\"$ECHO_DETECTED_ORIGINS\"" >> "$ENV_FILE"
    fi
    if grep -q "^ECHO_JWT_EXPIRES_IN=" "$ENV_FILE"; then
        sed -i "s|^ECHO_JWT_EXPIRES_IN=.*|ECHO_JWT_EXPIRES_IN=\"4w\"|" "$ENV_FILE"
    else
        echo "ECHO_JWT_EXPIRES_IN=\"4w\"" >> "$ENV_FILE"
    fi
fi

export ECHO_DETECTED_ORIGINS="$ECHO_DETECTED_ORIGINS"

# --- 4. ARRÊT CIBLÉ (Uniquement les conteneurs du projet ECHO) ---
echo "🛑 Stopping secure edge infrastructure (project: $COMPOSE_PROJECT_NAME)..."

# Création préventive du répertoire BunkerWeb (bind mount bw-data, requis par Compose)
mkdir -p "$ECHO_ROOT/bunkerweb"

# Arrêt propre via Compose (ciblé sur le projet echo, préserve les volumes)
echo_compose --env-file "$ENV_FILE" \
    -f "$BW_STACK_FILE" -f "$ECHO_STACK_FILE" \
    down --remove-orphans || true

if [ "$PURGE_MODE" = true ]; then
    echo "🧹 [PURGE] Removing WAF database volume (echo_bw-db-data)..."
    docker volume rm echo_bw-db-data 2>/dev/null || true

    echo "🧹 [PURGE] Removing all physical BunkerWeb cache..."
    rm -rf "$ECHO_ROOT/bunkerweb/"* 2>/dev/null || true
else
    echo "ℹ️  Keeping WAF database and Let's Encrypt cache (normal mode)."
fi

# Nettoyage préventif ciblé : uniquement les conteneurs ECHO restants
# (Filtre strict par label du projet Compose)
ECHO_CONTAINERS=$(docker ps -a \
    --filter "label=com.docker.compose.project=echo" \
    --format "{{.Names}}" 2>/dev/null || true)

if [ -n "$ECHO_CONTAINERS" ]; then
    echo "   ✅ (Remaining ECHO containers will be handled on restart)"
else
    echo "   ✅ No remaining ECHO containers."
fi

# --- 5. RELANCE EN MODE LOCAL ---
echo "🚀 Restarting in Local mode (without BunkerWeb)..."
echo_compose --env-file "$ENV_FILE" \
    -f "$ECHO_STACK_FILE" \
    up -d --remove-orphans

# --- 7. HOT RELOAD (Services Python avec code en bind mount) ---
echo "⚡ Hot Reloading Python services..."
CONTAINERS_TO_RELOAD=$(docker ps \
    --filter "label=echo.hot-reload=true" \
    --format "{{.Names}}" | tr '\n' ' ')
if [ -n "$CONTAINERS_TO_RELOAD" ]; then
    docker restart $CONTAINERS_TO_RELOAD
    echo "   ✅ Reloaded services: $CONTAINERS_TO_RELOAD"
else
    echo "   ⚠️  No service labeled echo.hot-reload=true found."
fi

if [ -f "$ECHO_SCRIPTS/echo-firewall.sh" ]; then
    chmod +x "$ECHO_SCRIPTS/echo-firewall.sh"
    echo "🛡️  Updating ECHO firewall (local mode)..."
    "$ECHO_SCRIPTS/echo-firewall.sh" start
fi

echo ""
echo "✅ SECURITY DISABLED."
echo "-----------------------------------------------------------"
echo "🌐 LOCAL UI    : http://LOCAL-IP:3000"
echo "🔧 LOCAL ADMIN : http://LOCAL-IP:3001"
echo "ℹ️  LOCAL AUTH  : Bypass (No MFA in local mode)"
echo "-----------------------------------------------------------"
echo "⚠️  HTTPS access is closed. WAF is off."
echo "-----------------------------------------------------------"
