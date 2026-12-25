#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : enable-bunkerweb.sh
# VERSION : 6.56.1.1
# AUTEUR : Wilfried BARNAVON (ECHO Framework)
# ==============================================================================
# ROLE : Activation de la couche de sécurité BunkerWeb (Secure Edge).
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.56.1.1: Création préventive du réseau interne isolé echo-am-docker (10.20.70.0/24, bridge br-echo-docker, --internal).
# 6.37.0.2: Switched all CLI prompts and output messages to English (preserving TZ=${EXISTING_TZ:-${HOST_TZ:-UTC}}).
# 6.37.0.1: Préservation du TZ existant ou détection depuis /etc/timezone avec repli UTC.
# 6.28.0.1: Création préventive du réseau echo-client (10.20.60.0/24, bridge déterministe br-echo-client).
# 6.27.0.1: Attribution des noms de bridges déterministes (br-echo-net, br-echo-sandbox) et réapplication du pare-feu echo-firewall.sh start.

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

export COMPOSE_PROJECT_NAME="echo"

CONFIG_DIR="$ECHO_CONFIG"
ENV_FILE="$ECHO_ENV_FILE"
BW_STACK_FILE="$CONFIG_DIR/bunkerweb-stack.yml"
ECHO_STACK_FILE="$CONFIG_DIR/stack-echo.yml"

# Détection automatique du moteur Compose (V2 prioritaire)
init_echo_compose_cmd

# Vérification root
if [ "$EUID" -ne 0 ]; then echo "❌ Run as root (sudo)."; exit 1; fi

clear
echo "=================================================="
echo "🛡️  ECHO SECURE EDGE (SSO/MFA)"
echo "=================================================="
echo ""

# --- 1. CONFIGURATION DOMAINE ---
DOMAIN=""
while [[ "$#" -gt 0 ]]; do
    case $1 in
        --domain) DOMAIN="$2"; shift ;;
        *) echo "Unknown parameter: $1"; exit 1 ;;
    esac
    shift
done

if [ -z "$DOMAIN" ]; then
    DEFAULT_DOMAIN=""
    if [ -f "$ENV_FILE" ]; then
        DEFAULT_DOMAIN=$(grep "^ECHO_DOMAIN=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d '=' -f2- | tr -d "\"'[:space:]" || true)
    fi

    echo "Target architecture:"
    echo " - AI     : https://ui.DOMAIN"
    echo " - Profile: https://my.DOMAIN"
    echo " - Admin  : https://am.DOMAIN"
    echo " - Auth   : https://auth.DOMAIN"
    echo ""
    read -r -p "Enter your root domain [${DEFAULT_DOMAIN:-your-domain.public}]: " INPUT_DOMAIN
    DOMAIN="${INPUT_DOMAIN:-${DEFAULT_DOMAIN:-your-domain.public}}"
fi

# Validation basique du format du domaine (évite les injections dans .env)
if ! echo "$DOMAIN" | grep -qE '^[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*$'; then
    echo "❌ Invalid domain format: '$DOMAIN'"
    echo "   Expected: e.g. your-domain.public, my-domain.com"
    exit 1
fi

echo "🚀 Configuring for: $DOMAIN"

# --- 2. IDEMPOTENCE : Détection BunkerWeb déjà actif ---
BW_RUNNING=$(docker ps --filter "name=bunkerweb" --filter "status=running" --format "{{.Names}}" 2>/dev/null | head -1 || true)
CURRENT_DOMAIN=""
if [ -f "$ENV_FILE" ]; then
    CURRENT_DOMAIN=$(grep "^ECHO_DOMAIN=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d '=' -f2- | tr -d "\"'[:space:]" || true)
fi

if [ -n "$BW_RUNNING" ] && [ "$CURRENT_DOMAIN" = "$DOMAIN" ]; then
    echo ""
    echo "ℹ️  BunkerWeb is already active for domain '$DOMAIN'."
    echo "   No restart needed."
    echo ""
    read -r -p "Force full reconfiguration? [y/N]: " FORCE
    if [[ ! "$FORCE" =~ ^[Yy]$ ]]; then
        ensure_echo_secrets
        echo "✅ Secrets verified (ECHO V6 declarative bootstrap is handled at echo-webui startup)."
        exit 0
    fi
fi

# --- 3. DÉTECTION CORS & IP ---
echo "🌍 Computing local CORS origins..."
compute_echo_detected_origins "$ECHO_STACK_FILE"

# --- 4. MISE À JOUR .ENV ---
echo "📝 Updating centralized environment file ($ENV_FILE)..."

touch "$ENV_FILE" && chmod 600 "$ENV_FILE"

update_env() {
    local key=$1
    local value=$2
    if grep -q "^$key=" "$ENV_FILE" 2>/dev/null; then
        sed -i "s|^$key=.*|$key=\"$value\"|" "$ENV_FILE"
    else
        echo "$key=\"$value\"" >> "$ENV_FILE"
    fi
}

update_env "ECHO_DOMAIN" "$DOMAIN"
EXISTING_TZ=$(grep -E '^TZ=' "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d '=' -f2- | tr -d "\"'[:space:]" || true)
HOST_TZ=$(cat /etc/timezone 2>/dev/null | tr -d '[:space:]' || true)
update_env "TZ" "${EXISTING_TZ:-${HOST_TZ:-UTC}}"
update_env "ECHO_DETECTED_ORIGINS" "$ECHO_DETECTED_ORIGINS"
update_env "ECHO_JWT_EXPIRES_IN" "-1"

# Génération des secrets si absents
ensure_echo_secrets

export ECHO_DETECTED_ORIGINS="$ECHO_DETECTED_ORIGINS"

# --- 5. LANCEMENT UNIFIÉ ---
echo "🐳 Restarting infrastructure..."

# Création préventive des réseaux IPAM et du répertoire BunkerWeb (bind mount bw-data)
docker network create --subnet="${ECHO_NET_MAIN_PREFIX}.0/24" -o com.docker.network.bridge.name=br-echo-net echo-network 2>/dev/null || true
docker network create --subnet="${ECHO_NET_SANDBOX_PREFIX}.0/24" -o com.docker.network.bridge.name=br-echo-sandbox echo-sandbox 2>/dev/null || true
docker network create --subnet="${ECHO_NET_CLIENT_PREFIX}.0/24" -o com.docker.network.bridge.name=br-echo-client echo-client 2>/dev/null || true
docker network create --internal --subnet="${ECHO_NET_AM_DOCKER_PREFIX}.0/24" -o com.docker.network.bridge.name=br-echo-docker echo-am-docker 2>/dev/null || true
mkdir -p "$ECHO_ROOT/bunkerweb"

if ! docker image inspect echo-python-base:latest >/dev/null 2>&1; then
    echo "🏗️ Building shared base image (echo-python-base)..."
    docker build -t echo-python-base:latest "$ECHO_ROOT/docker-python-base"
fi

# Arrêt propre (ciblé sur le projet echo)
export COMPOSE_DOCKER_CLI_BUILD=1
export DOCKER_BUILDKIT=1
export COMPOSE_PARALLEL_LIMIT=2
echo_compose --env-file "$ENV_FILE" -f "$BW_STACK_FILE" -f "$ECHO_STACK_FILE" down --remove-orphans

# Lancement (sans --quiet pour voir les erreurs critiques)
echo_compose \
    --env-file "$ENV_FILE" \
    -f "$BW_STACK_FILE" \
    -f "$ECHO_STACK_FILE" \
    up -d --build --remove-orphans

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
    echo "🛡️  Updating ECHO firewall (Secure Edge mode)..."
    "$ECHO_SCRIPTS/echo-firewall.sh" start
fi

# --- 8. FEEDBACK ÉTAT POST-DÉPLOIEMENT ---
echo ""
echo "📊 Container status:"
echo_compose --env-file "$ENV_FILE" \
    -f "$BW_STACK_FILE" -f "$ECHO_STACK_FILE" \
    ps --format "table {{.Name}}\t{{.Status}}" 2>/dev/null || docker ps --format "table {{.Names}}\t{{.Status}}" --filter "label=bunkerweb.INSTANCE=yes" || true

echo ""
echo "✅ SETUP COMPLETE!"
echo "-----------------------------------------------------------"
echo "🤖 AI UI     : https://ui.$DOMAIN"
echo "👤 PROFILE   : https://my.$DOMAIN"
echo "🔧 ADMIN     : https://am.$DOMAIN"
echo "🔐 AUTH      : https://auth.$DOMAIN"
echo "-----------------------------------------------------------"
echo "⏳ The WAF will request your SSL certificates (1-2 min)."
echo "-----------------------------------------------------------"
