#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : install-stack.sh (VERSION COMPOSE STANDARDISÉE)
# VERSION : 6.61.0.1
# AUTEUR  : Wilfried BARNAVON
# ==============================================================================
# ROLE : PROVISIONING ET LANCEMENT VIA DOCKER COMPOSE (ARCHITECTURE STANDALONE)
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.0.1: Added ensure_sandbox_resolv_conf() to generate gVisor-safe resolv.conf excluding loopback DNS.
# 6.59.3.2: Enforced fail-closed gVisor (runsc) installation/registration/verification, removed runc fallback and ECHO_CODING_RUNTIME; clarified failure message.
# 6.56.1.1: Support du réseau interne isolé echo-am-docker (10.20.70.0/24, bridge br-echo-docker, --internal) dans ensure_network().
# 6.56.0.1: Switched gVisor runsc overlay2 from all:self to root:self to keep echo-webui-data shared across runsc/runc.
# 6.55.10.1: Added ensure_gvisor_runtime(), daemon.json runsc registration via jq, and sync_coding_runtime_env() (ECHO_CODING_RUNTIME).

set -e # Arrêt en cas d'erreur critique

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

# --- ETAPE 0 : GESTION VERSION & ENV ---
REPO_ROOT="$(dirname "$(dirname "$(readlink -f "$0")")")"
SOURCE_VERSION_FILE="$REPO_ROOT/VERSION"
SYSTEM_VERSION_FILE="$ECHO_VERSION_FILE"
COMPOSE_FILE="$ECHO_CONFIG/stack-echo.yml"

export COMPOSE_PROJECT_NAME="echo"

# Mise à jour du fichier de version système si une nouvelle source existe
if [ -f "$SOURCE_VERSION_FILE" ]; then
    cp -f "$SOURCE_VERSION_FILE" "$SYSTEM_VERSION_FILE"
    chmod 644 "$SYSTEM_VERSION_FILE"
fi

ECHO_VERSION="unknown"
if [ -f "$SYSTEM_VERSION_FILE" ]; then
    ECHO_VERSION=$(cat "$SYSTEM_VERSION_FILE")
fi

BRANCH_FILE="$ECHO_BRANCH_FILE"
TARGET_BRANCH="main"
if [ -f "$BRANCH_FILE" ]; then
    TARGET_BRANCH=$(cat "$BRANCH_FILE" | tr -d '[:space:]')
fi

# Détection automatique du moteur Compose (V1 vs V2)
init_echo_compose_cmd

echo "🚀 ECHO FRAMEWORK [COMPOSE LAUNCHER] v$ECHO_VERSION (Branch: $TARGET_BRANCH)"
echo "   Compose Engine: $DOCKER_COMPOSE_CMD"
echo "==========================================================="

# --- TOOLBOX ---
wait_for_docker() {
    echo "⏳ Waiting for Docker daemon..."
    until docker info > /dev/null 2>&1; do
        sleep 2
        echo -n "."
    done
    echo " OK."
}

ensure_volume() {
    local vol_name=$1
    vol_name=$(echo "$vol_name" | tr -d ': ')
    if [ -z "$vol_name" ]; then return; fi
    if docker volume inspect "$vol_name" >/dev/null 2>&1; then
        echo "   ✅ Volume '$vol_name' already exists."
    else
        echo "   🆕 Creating volume '$vol_name'..."
        docker volume create "$vol_name"
    fi
}

ensure_network() {
    local net_name=$1
    net_name=$(echo "$net_name" | tr -d ': ')
    if [ -z "$net_name" ]; then return; fi
    
    local expected_subnet=""
    local bridge_name=""
    local is_internal="false"
    if [ "$net_name" = "echo-network" ]; then
        expected_subnet="${ECHO_NET_MAIN_PREFIX}.0/24"
        bridge_name="br-echo-net"
    elif [ "$net_name" = "echo-sandbox" ]; then
        expected_subnet="${ECHO_NET_SANDBOX_PREFIX}.0/24"
        bridge_name="br-echo-sandbox"
    elif [ "$net_name" = "echo-client" ]; then
        expected_subnet="${ECHO_NET_CLIENT_PREFIX}.0/24"
        bridge_name="br-echo-client"
    elif [ "$net_name" = "echo-am-docker" ]; then
        expected_subnet="${ECHO_NET_AM_DOCKER_PREFIX}.0/24"
        bridge_name="br-echo-docker"
        is_internal="true"
    fi

    local net_opts=()
    if [ "$is_internal" = "true" ]; then
        net_opts+=(--internal)
    fi
    if [ -n "$expected_subnet" ]; then
        net_opts+=(--subnet="$expected_subnet")
    fi
    if [ -n "$bridge_name" ]; then
        net_opts+=(-o "com.docker.network.bridge.name=$bridge_name")
    fi

    if docker network inspect "$net_name" >/dev/null 2>&1; then
        if [ -n "$expected_subnet" ]; then
            local current_subnet
            current_subnet=$(docker network inspect "$net_name" -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 2>/dev/null)
            if [ "$current_subnet" != "$expected_subnet" ]; then
                echo "   ⚠️  Incorrect subnet on '$net_name' ($current_subnet). Forcing recreation..."
                # Déconnexion des conteneurs pour permettre la suppression
                for container in $(docker network inspect "$net_name" -f '{{range $k, $v := .Containers}}{{$k}} {{end}}' 2>/dev/null); do
                    docker network disconnect -f "$net_name" "$container" 2>/dev/null || true
                done
                docker network rm "$net_name" >/dev/null 2>&1 || true
                docker network create "${net_opts[@]}" "$net_name"
                return
            fi
        fi
        echo "   ✅ Network '$net_name' detected."
    else
        echo "   🆕 Creating network '$net_name'..."
        docker network create "${net_opts[@]}" "$net_name"
    fi
}

ensure_gvisor_runtime() {
    echo "🛡️  Checking gVisor runtime (runsc)..."
    if command -v runsc >/dev/null 2>&1; then
        echo "   ✅ gVisor (runsc) already installed."
        return 0
    fi
    if ! command -v apt-get >/dev/null 2>&1; then
        echo "   ❌ CRITICAL: apt-get not found and gVisor (runsc) is not installed. Refusing to start without gVisor isolation."
        exit 1
    fi

    echo "   📦 Installing gVisor (runsc) from official repository..."
    if (
        set -euo pipefail
        DEBIAN_FRONTEND=noninteractive apt-get update -qq &&
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
            apt-transport-https ca-certificates curl gnupg &&
        install -m 0755 -d /usr/share/keyrings &&
        curl -fsSL https://gvisor.dev/archive.key \
            | gpg --dearmor --yes -o /usr/share/keyrings/gvisor-archive-keyring.gpg &&
        echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" \
            > /etc/apt/sources.list.d/gvisor.list &&
        apt-get update -qq &&
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends runsc
    ); then
        echo "   ✅ gVisor (runsc) installed."
    else
        echo "   ❌ CRITICAL: gVisor (runsc) installation failed. Refusing to start without gVisor isolation."
        exit 1
    fi
    return 0
}

verify_gvisor_runtime() {
    if docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q '"runsc"'; then
        echo "🛡️  gVisor runtime (runsc) verified in Docker daemon."
        return 0
    fi
    echo "❌ CRITICAL: gVisor runtime (runsc) is not active in Docker daemon. Refusing to start echo-coding-worker without gVisor."
    exit 1
}

ensure_sandbox_resolv_conf() {
    local target="$ECHO_CONFIG/sandbox-resolv.conf"
    local src="/etc/resolv.conf"
    if [ -r /run/systemd/resolve/resolv.conf ]; then
        src="/run/systemd/resolve/resolv.conf"
    fi

    local tmp
    tmp=$(mktemp)
    {
        echo "# Generated by install-stack.sh for echo-coding-worker (gVisor cannot reach Docker embedded DNS 127.0.0.11)"
        local ns_lines=""
        if [ -r "$src" ]; then
            ns_lines=$(awk '/^[[:space:]]*nameserver[[:space:]]+/ { ip=$2; sub(/\r$/, "", ip); if (ip != "" && ip !~ /^127\./ && ip != "::1") print "nameserver " ip }' "$src" 2>/dev/null || true)
        fi
        if [ -n "$ns_lines" ]; then
            printf '%s\n' "$ns_lines"
        else
            echo "nameserver 1.1.1.1"
            echo "nameserver 9.9.9.9"
        fi
        echo "options edns0 ndots:0"
    } > "$tmp"

    mkdir -p "$(dirname "$target")"
    if [ -f "$target" ] && cmp -s "$tmp" "$target"; then
        rm -f "$tmp"
        chmod 644 "$target"
        echo "   ✅ Sandbox resolv.conf already compliant ($target)."
    else
        mv "$tmp" "$target"
        chmod 644 "$target"
        echo "   ✅ Sandbox resolv.conf updated ($target)."
    fi
}

ensure_docker_autosafety() {
    echo "🛡️  Checking Docker Autosafety (log rotation and cleanup)..."
    if ! command -v jq >/dev/null 2>&1; then
        echo "   ❌ CRITICAL: jq is required to register gVisor (runsc) in /etc/docker/daemon.json."
        exit 1
    fi

    local daemon_file="/etc/docker/daemon.json"
    mkdir -p /etc/docker
    
    if [ ! -f "$daemon_file" ]; then
        echo '{}' > "$daemon_file"
    fi

    # Injection idempotente avec jq (préserve le reste, force les logs à 10m et runsc)
    local runsc_bin
    runsc_bin=$(command -v runsc 2>/dev/null || true)
    if [ -z "$runsc_bin" ]; then
        echo "   ❌ CRITICAL: runsc binary not found in PATH."
        exit 1
    fi
    local temp_file=$(mktemp)
    local jq_ok=false
    if jq --arg runsc_bin "$runsc_bin" \
        '. + { "log-driver": "json-file", "log-opts": ((.["log-opts"] // {}) + { "max-size": "10m", "max-file": "3" }), "runtimes": ((.runtimes // {}) + { "runsc": { "path": $runsc_bin, "runtimeArgs": ["--platform=systrap", "--overlay2=root:self"] } }) }' \
        "$daemon_file" > "$temp_file"; then
        jq_ok=true
    fi

    if [ "$jq_ok" = true ]; then
        if ! cmp -s "$daemon_file" "$temp_file"; then
            echo "   🔄 Updating Docker daemon policy (logs 10 MB / runsc)..."
            cat "$temp_file" > "$daemon_file"
            restart_docker_daemon_and_wait
        else
            echo "   ✅ Docker daemon policy already compliant (logs 10 MB / runsc)."
        fi
    else
        rm -f "$temp_file"
        echo "   ❌ CRITICAL: jq failed while updating /etc/docker/daemon.json for gVisor (runsc)."
        exit 1
    fi
    rm -f "$temp_file"

    # --- Ajout du Cron de Nettoyage Centralisé (Idempotent) ---
    local cron_target="/etc/cron.daily/echo-clean"
    echo "   🔄 Configuring centralized maintenance (echo-clean)..."
    if [ -f "$ECHO_SCRIPTS/echo-clean.sh" ]; then
        # Le script a été copié physiquement ici par echo-sync.sh
        # Nous l'injectons dans le moteur cron pour l'exécution automatique chaque nuit
        mkdir -p /etc/cron.daily
        ln -sf "$ECHO_SCRIPTS/echo-clean.sh" "$cron_target"
        echo "   ✅ Daily cron configured ($cron_target)."
    else
        echo "   ⚠️ echo-clean.sh not found, maintenance skipped."
    fi
}

ensure_swap_and_vm_tuning() {
    echo "🧠 Checking Swap and kernel memory tuning..."
    if is_wsl2; then
        echo "   ℹ️  WSL2 detected: swap managed by Windows host (.wslconfig), skipping /swapfile creation."
    elif [ -z "$(swapon --show --noheadings 2>/dev/null)" ]; then
        if [ ! -f /swapfile ]; then
            echo "   🆕 No active swap detected. Creating /swapfile (4 GB)..."
            : > /swapfile
            chattr +C /swapfile 2>/dev/null || true
            fallocate -l 4G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=4096 status=none
            chmod 600 /swapfile
            mkswap /swapfile >/dev/null
        fi
        swapon /swapfile 2>/dev/null || true
        [ -f /etc/fstab ] || touch /etc/fstab
        grep -q "/swapfile" /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
    else
        echo "   ✅ Existing swap active ($(swapon --show=NAME,SIZE --noheadings | tr '\n' ' '))."
    fi
    sysctl -w vm.swappiness=25 >/dev/null 2>&1 || true
    mkdir -p /etc/sysctl.d
    echo "vm.swappiness=25" > /etc/sysctl.d/99-echo-vm.conf
}

ensure_systemd_resolved_tuning() {
    echo "🌐 Checking systemd-resolved DNS serve-stale tuning..."
    if ! command -v systemctl >/dev/null 2>&1 || ! is_systemd_active; then
        echo "   ℹ️  Systemd not active, skipping systemd-resolved tuning."
        return
    fi
    if ! systemctl is-active --quiet systemd-resolved; then
        echo "   ℹ️  systemd-resolved not active, skipping DNS tuning."
        return
    fi

    # StaleRetentionSec requires systemd >= 254 (RFC 8767 serve-stale)
    local sd_ver
    sd_ver=$(systemctl --version 2>/dev/null | awk 'NR==1{print $2}')
    if [ -z "$sd_ver" ] || ! [[ "$sd_ver" =~ ^[0-9]+$ ]] || [ "$sd_ver" -lt 254 ]; then
        echo "   ℹ️  systemd ${sd_ver:-unknown} (< 254): StaleRetentionSec unsupported, skipping."
        return
    fi

    local dropin_dir="/etc/systemd/resolved.conf.d"
    local dropin_file="$dropin_dir/99-echo-dns.conf"
    local temp_file
    mkdir -p "$dropin_dir"
    temp_file=$(mktemp)
    printf '[Resolve]\nStaleRetentionSec=3600\n' > "$temp_file"
    if ! [ -f "$dropin_file" ] || ! cmp -s "$dropin_file" "$temp_file"; then
        install -m 644 "$temp_file" "$dropin_file"
        systemctl reload-or-restart systemd-resolved
        echo "   ✅ Enabled StaleRetentionSec=3600 ($dropin_file)."
    else
        echo "   ✅ systemd-resolved serve-stale already configured."
    fi
    rm -f "$temp_file"
}

# Purge les conteneurs temporaires Compose (<12hex>_echo-*) laissés en état Created après un run avorté
cleanup_compose_staging_containers() {
    local orphan_containers
    orphan_containers=$(docker ps -a --filter "status=created" --format "{{.Names}}" 2>/dev/null | grep -E '^[0-9a-f]{12}_echo-' || true)
    if [ -n "$orphan_containers" ]; then
        echo "🧹 Cleaning up temporary Compose containers in Created state..."
        echo "$orphan_containers" | xargs -r docker rm -f >/dev/null 2>&1 || true
    fi
}

# --- 1. PRE-FLIGHT CHECKS ---
wait_for_docker
ensure_swap_and_vm_tuning
ensure_systemd_resolved_tuning
ensure_gvisor_runtime
ensure_sandbox_resolv_conf
ensure_docker_autosafety
verify_gvisor_runtime
chmod +x "$ECHO_SCRIPTS"/*.sh 2>/dev/null || true

if [ ! -f "$COMPOSE_FILE" ]; then
    echo "❌ CRITICAL: File $COMPOSE_FILE not found!"
    exit 1
fi

echo "📦 Checking base image update cycle (:latest)..."
PULL_FLAG=""
LAST_PULL_FILE="$ECHO_ROOT/.last_base_pull"

if [ ! -f "$LAST_PULL_FILE" ] || [ -n "$(find "$LAST_PULL_FILE" -mtime +30 -print -quit 2>/dev/null)" ]; then
    echo "📅 Monthly cycle (30 days). Forced base image update allowed."
    docker pull alpine:latest >/dev/null 2>&1
    docker pull n8nio/n8n:latest >/dev/null 2>&1
    PULL_FLAG="--pull"
    touch "$LAST_PULL_FILE"
else
    echo "⏳ Base images locked (monthly update interval not reached)."
fi

# --- 2. PROVISIONING RESSOURCES (AUTOMATIQUE) ---
echo "🏗️  Analyzing Docker Compose file for external resources..."

# 2.0 Gestion des Secrets Centralisés
ENV_FILE="$ECHO_ENV_FILE"
ensure_echo_secrets

# Configuration N8N Headless (Propriétaire)
if ! grep -q "^N8N_INSTANCE_OWNER_MANAGED_BY_ENV=" "$ENV_FILE"; then
    echo "N8N_INSTANCE_OWNER_MANAGED_BY_ENV=true" >> "$ENV_FILE"
    echo "N8N_INSTANCE_OWNER_EMAIL=system@echo.local" >> "$ENV_FILE"
    echo "N8N_INSTANCE_OWNER_FIRST_NAME=ECHO" >> "$ENV_FILE"
    echo "N8N_INSTANCE_OWNER_LAST_NAME=System" >> "$ENV_FILE"
    
    # Mot de passe généré aléatoirement pour sécuriser l'instance
    generate_secret "N8N_INSTANCE_OWNER_PASSWORD" 32
    
    echo "   👤 N8N Owner configuration injected into environment."
fi

# 2.1 Réseaux Externes
echo "🔍 Scanning external networks defined in $COMPOSE_FILE..."
NETWORKS_BLOCK=$(awk '/^networks:/{flag=1; next} /^[a-z]/{flag=0} flag' "$COMPOSE_FILE")
EXTERNAL_NETWORKS=$(echo "$NETWORKS_BLOCK" | grep -B 1 "external: true" | grep -v "external:" | grep -v "\-\-" | tr -d ': ')

if [ -z "$EXTERNAL_NETWORKS" ]; then
    echo "⚠️  No external networks detected."
else
    for net in $EXTERNAL_NETWORKS; do
        ensure_network "$net"
    done
fi

# 2.2 Volumes Externes
echo "🔍 Scanning external volumes defined in $COMPOSE_FILE..."
VOLUMES_BLOCK=$(awk '/^volumes:/{flag=1; next} /^[a-z]/{flag=0} flag' "$COMPOSE_FILE")
EXTERNAL_VOLUMES=$(echo "$VOLUMES_BLOCK" | grep -B 1 "external: true" | grep -v "external:" | grep -v "\-\-" | tr -d ': ')

if [ -z "$EXTERNAL_VOLUMES" ]; then
    echo "⚠️  No external volumes detected."
else
    for vol in $EXTERNAL_VOLUMES; do
        ensure_volume "$vol"
    done
fi

# --- 2.3 Détection Dynamique des Origines CORS ---
echo "🌍 Computing local CORS origins..."
compute_echo_detected_origins "$COMPOSE_FILE"
echo "   ✅ Detected port: $OWUI_PORT"
echo "   ✅ IP origins   : $ECHO_DETECTED_ORIGINS"


# --- 2.4 Point de montage modèle Gemma (provisionné automatiquement par le conteneur) ---
mkdir -p "$ECHO_ROOT/models"
mkdir -p "$ECHO_ROOT/vendor-assets"

# --- 2.5 Pré-construction de l'Image de Base ---
echo "🏗️ Building shared base image (echo-python-base)..."
docker build -t echo-python-base:latest "$ECHO_ROOT/docker-python-base"

# --- 3. LANCEMENT DOCKER COMPOSE ---
echo "🎼 Starting Stack via Docker Compose (Project: $COMPOSE_PROJECT_NAME)..."

BW_STACK_FILE="$ECHO_CONFIG/bunkerweb-stack.yml"
ENV_FILE="$ECHO_ENV_FILE"

export COMPOSE_DOCKER_CLI_BUILD=1
export DOCKER_BUILDKIT=1

export COMPOSE_PARALLEL_LIMIT=2

COMPOSE_ARGS=(--env-file "$ENV_FILE")
if [ -f "$BW_STACK_FILE" ] && has_active_echo_domain "$ENV_FILE"; then
    echo "🔒 SECURE EDGE mode detected. Launching full infrastructure (ECHO + BunkerWeb)..."
    COMPOSE_ARGS+=(-f "$BW_STACK_FILE" -f "$COMPOSE_FILE")
else
    echo "🔓 STANDARD (Local) mode detected."
    COMPOSE_ARGS+=(-f "$COMPOSE_FILE")
fi

echo "🎨 Pre-building echo-webui in isolation (V8 6 GB memory protection)..."
echo_compose "${COMPOSE_ARGS[@]}" build $PULL_FLAG echo-webui
echo_compose "${COMPOSE_ARGS[@]}" build $PULL_FLAG
cleanup_compose_staging_containers
echo_compose "${COMPOSE_ARGS[@]}" up -d --remove-orphans

if [ $? -eq 0 ]; then
    echo "✅ Docker Compose stack active."
else
    echo "❌ Error while starting Docker Compose."
    exit 1
fi

if [ -f "$ECHO_SCRIPTS/echo-firewall.sh" ]; then
    chmod +x "$ECHO_SCRIPTS/echo-firewall.sh"
    echo "🛡️  Enabling ECHO firewall (echo-firewall)..."
    "$ECHO_SCRIPTS/echo-firewall.sh" start
fi

echo "🧠 ECHO V6 declarative provisioning handled natively by echo-webui lifespan."

docker image prune -f >/dev/null 2>&1

echo "✅ DEPLOYMENT COMPLETE."
echo "-----------------------------------------------------------"
echo "🌐 LOCAL UI    : http://LOCAL-IP:3000"
echo "🔧 LOCAL ADMIN : http://LOCAL-IP:3001"
echo "🔑 CREDENTIALS : Run 'echo-show-admin'"
echo "-----------------------------------------------------------"
echo "🛡️  TO ENABLE SECURE PUBLIC ACCESS (BunkerWeb):"
echo "   Run command: enable-bunkerweb"
echo "-----------------------------------------------------------"
