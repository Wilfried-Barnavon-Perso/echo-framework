#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : install-linux.sh
# VERSION : 6.59.3.1
# AUTEUR  : Wilfried BARNAVON
# ==============================================================================
# ROLE :
#   ECHO installation script for native Linux (Ubuntu/Debian).
#   Can be invoked directly from GitHub without prior cloning.
#   Uses the official Docker repository (docker-ce + docker-compose-plugin).
#
# USAGE :
#   curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-linux.sh | sudo bash
#   sudo bash <(curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-linux.sh) --branch dev
#
# OPTIONS :
#   --branch <name>   Git branch to deploy (default: main)
#
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.59.3.1: Removed duplicated gVisor runsc installation and runc fallback (centralized fail-closed in install-stack.sh).
# 6.55.10.1: Added apt-transport-https and non-blocking official gVisor APT runsc installation.
# 6.37.0.1: Switched all CLI prompts, logs, and usage documentation to English.
# 6.18.16.1: Mapping dynamique yq, contrôles RAM/disque, installation Docker non-destructive, paquets cron/rsync/psmisc, traçabilité linux: dans echo_deploy_script_version et garde WSL2 sans TTY.
# 5.231.39.1: Mise à jour des références vers echo-sync.sh, echo-update, echo-upgrade et echo-show-admin.

set -euo pipefail

# --- CONSTANTES ---
readonly SCRIPT_VERSION="6.59.3.1"
readonly GIT_REPO="https://github.com/Wilfried-Barnavon-Perso/echo-framework.git"
readonly ECHO_ROOT="/opt/ECHO"
readonly ECHO_SOURCE="$ECHO_ROOT/source"
readonly YQ_VERSION="v4.40.5"

# --- COULEURS ---
RED='\033[0;31m'; YELLOW='\033[1;33m'; GREEN='\033[0;32m'; CYAN='\033[0;36m'; NC='\033[0m'

# ==============================================================================
# FONCTIONS UTILITAIRES
# ==============================================================================

log_info()    { echo -e "${CYAN}ℹ️  $*${NC}"; }
log_ok()      { echo -e "${GREEN}✅ $*${NC}"; }
log_warn()    { echo -e "${YELLOW}⚠️  $*${NC}"; }
log_error()   { echo -e "${RED}❌ ERROR: $*${NC}" >&2; exit 1; }
log_section() { echo -e "\n${CYAN}━━━ $* ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"; }

_resolve_yq_arch() {
    local deb_arch
    deb_arch="$(dpkg --print-architecture)"
    case "$deb_arch" in
        amd64) echo "amd64" ;;
        arm64) echo "arm64" ;;
        armhf|arm) echo "arm" ;;
        i386|386) echo "386" ;;
        *) log_error "Unsupported architecture for yq: $deb_arch" ;;
    esac
}

# ==============================================================================
# 0. PARSING DES ARGUMENTS
# ==============================================================================
TARGET_BRANCH="main"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --branch)
            TARGET_BRANCH="${2:-main}"
            shift 2
            ;;
        --branch=*)
            TARGET_BRANCH="${1#*=}"
            shift
            ;;
        *)
            shift
            ;;
    esac
done

# ==============================================================================
# 1. PRE-FLIGHT CHECKS
# ==============================================================================
log_section "PRE-FLIGHT"

# Vérification root
if [ "$EUID" -ne 0 ]; then
    log_error "This script must be run as root (sudo)."
fi

# Détection distrib : Ubuntu ou Debian uniquement
if [ -f /etc/os-release ]; then
    # shellcheck source=/dev/null
    source /etc/os-release
    DISTRIB_ID="${ID:-unknown}"
    DISTRIB_NAME="${PRETTY_NAME:-$DISTRIB_ID}"
else
    log_error "Unable to detect Linux distribution (/etc/os-release missing)."
fi

if [[ "$DISTRIB_ID" != "ubuntu" && "$DISTRIB_ID" != "debian" ]]; then
    log_error "Unsupported distribution: '$DISTRIB_ID'. This script supports Ubuntu and Debian only."
fi

# Avertissement WSL2 : ce script est pour Linux natif
if grep -qiE "(microsoft|wsl)" /proc/version 2>/dev/null; then
    log_warn "WSL2 environment detected."
    log_warn "For WSL2, use install-wsl2.sh instead."
    echo ""
    confirm=""
    if [ -t 0 ]; then
        read -r -p "Continue on WSL2 anyway? [y/N] " confirm
    elif [ -e /dev/tty ] && (exec < /dev/tty) 2>/dev/null; then
        read -r -p "Continue on WSL2 anyway? [y/N] " confirm < /dev/tty
    else
        log_error "WSL2 environment detected in non-interactive mode. Use install-wsl2.sh."
    fi
    [[ "$confirm" =~ ^[Yy]$ ]] || exit 0
fi

# Contrôles matériels pré-vol (RAM et espace disque)
if [ -r /proc/meminfo ]; then
    MEM_TOTAL_KB=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
    MEM_TOTAL_MB=$(( ${MEM_TOTAL_KB:-0} / 1024 ))
    if [ "$MEM_TOTAL_MB" -gt 0 ] && [ "$MEM_TOTAL_MB" -lt 7500 ]; then
        log_warn "Detected RAM: ${MEM_TOTAL_MB} MB (< 7500 MB). The ECHO V6 echo-webui build (Vite --max-old-space-size=6144) will rely on the 4 GB /swapfile created by install-stack.sh (8 GB RAM recommended)."
    fi
fi

DISK_CHECK_PATH="/opt"
[ -d "$DISK_CHECK_PATH" ] || DISK_CHECK_PATH="/"
DISK_AVAIL_MB=$(df -Pm "$DISK_CHECK_PATH" 2>/dev/null | awk 'NR==2 {print $4}' || echo 0)
if [[ "$DISK_AVAIL_MB" =~ ^[0-9]+$ ]] && [ "$DISK_AVAIL_MB" -gt 0 ]; then
    if [ "$DISK_AVAIL_MB" -lt 10240 ]; then
        log_error "Insufficient disk space on $DISK_CHECK_PATH: ${DISK_AVAIL_MB} MB available (< 10 GB minimum required)."
    elif [ "$DISK_AVAIL_MB" -lt 20480 ]; then
        log_warn "Low disk space on $DISK_CHECK_PATH: ${DISK_AVAIL_MB} MB available (< 20 GB recommended)."
    fi
fi

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║         ECHO FRAMEWORK — LINUX INSTALLER             ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════════════╝${NC}"
echo -e "   Distribution  : ${GREEN}${DISTRIB_NAME}${NC}"
echo -e "   Target branch : ${GREEN}$TARGET_BRANCH${NC}"
echo -e "   Destination   : ${GREEN}$ECHO_ROOT${NC}"
echo ""

# ==============================================================================
# 2. SYSTEM DEPENDENCIES
# ==============================================================================
log_section "SYSTEM DEPENDENCIES"

log_info "Updating package lists..."
apt-get update -qq

log_info "Installing prerequisites (HTTPS transport, GPG, utilities)..."
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    apt-transport-https \
    ca-certificates \
    curl \
    gnupg \
    git \
    unzip \
    jq \
    chrony \
    cron \
    rsync \
    psmisc

# --- Installation Docker Engine + Compose V2 (non-destructive) ---
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    log_ok "Docker Engine and Compose V2 already present ($(docker --version)) — keeping existing installation."
elif dpkg-query -W -f='${Status}' docker.io 2>/dev/null | grep -q "install ok installed"; then
    log_info "Ubuntu/Debian docker.io package detected — adding native Compose V2 and Buildx plugins without stopping the daemon..."
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker-compose-v2 docker-buildx 2>/dev/null \
        || DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker-compose-plugin docker-buildx-plugin
    log_ok "Docker installed: $(docker --version)"
    log_ok "Compose installed: $(docker compose version)"
else
    # --- Ajout du dépôt officiel Docker ---
    log_info "Adding official Docker repository..."

    # Détection de l'architecture et du code de distrib
    ARCH="$(dpkg --print-architecture)"
    DISTRIB_CODENAME="${VERSION_CODENAME:-$(lsb_release -cs 2>/dev/null || echo noble)}"

    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/${DISTRIB_ID}/gpg" \
        -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc

    echo "deb [arch=${ARCH} signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/${DISTRIB_ID} ${DISTRIB_CODENAME} stable" \
        > /etc/apt/sources.list.d/docker.list

    apt-get update -qq
    log_ok "Docker repository added."

    # --- Installation Docker Engine + Compose Plugin ---
    log_info "Installing Docker CE + docker-compose-plugin..."
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        docker-ce \
        docker-ce-cli \
        containerd.io \
        docker-buildx-plugin \
        docker-compose-plugin

    log_ok "Docker installed: $(docker --version)"
    log_ok "Compose installed: $(docker compose version)"
fi

# Installation de yq (absent des dépôts apt standards)
if ! command -v yq &>/dev/null; then
    YQ_ARCH="$(_resolve_yq_arch)"
    YQ_URL="https://github.com/mikefarah/yq/releases/download/${YQ_VERSION}/yq_linux_${YQ_ARCH}"
    log_info "Installing yq $YQ_VERSION ($YQ_ARCH)..."
    curl -fsSL "$YQ_URL" -o /usr/local/bin/yq
    chmod +x /usr/local/bin/yq
    log_ok "yq installed: $(yq --version)"
else
    log_ok "yq already present: $(yq --version)"
fi

# ==============================================================================
# 3. DOCKER
# ==============================================================================
log_section "DOCKER"

systemctl enable --now docker
systemctl enable --now cron 2>/dev/null || true
log_ok "Docker service active."

# ==============================================================================
# 4. REPO CLONE / UPDATE
# ==============================================================================
log_section "ECHO SOURCES (Branch: $TARGET_BRANCH)"

mkdir -p "$ECHO_ROOT"

if [ -d "$ECHO_SOURCE/.git" ]; then
    # --- MODE MISE À JOUR (idempotent) ---
    log_warn "Existing installation detected in $ECHO_SOURCE."
    log_info "Updating to branch $TARGET_BRANCH..."
    cd "$ECHO_SOURCE"
    git fetch origin
    git checkout "$TARGET_BRANCH" 2>/dev/null || git checkout -b "$TARGET_BRANCH" "origin/$TARGET_BRANCH"
    git reset --hard "origin/$TARGET_BRANCH"
    log_ok "Sources updated."
else
    # --- MODE INSTALLATION INITIALE ---
    log_info "Cloning ECHO repository (branch: $TARGET_BRANCH)..."
    if [ -d "$ECHO_SOURCE" ] && [ "$(ls -A "$ECHO_SOURCE" 2>/dev/null)" ]; then
        log_warn "Directory $ECHO_SOURCE is non-empty without .git — cleaning up..."
        rm -rf "$ECHO_SOURCE"
    fi
    git clone --branch "$TARGET_BRANCH" "$GIT_REPO" "$ECHO_SOURCE"
    log_ok "Clone completed."
fi

# Écriture du fichier de branche (requis par echo-sync.sh)
echo "$TARGET_BRANCH" > "$ECHO_ROOT/ECHO_BRANCH"
chmod 644 "$ECHO_ROOT/ECHO_BRANCH"
log_info "Recorded branch: $TARGET_BRANCH"

# Traçabilité du script de déploiement (lu par echo-version.sh)
rm -f "$ECHO_ROOT/echo_deploy_script_version"
printf 'linux:%s\n' "$SCRIPT_VERSION" > "$ECHO_ROOT/echo_deploy_script_version"
chmod 444 "$ECHO_ROOT/echo_deploy_script_version"

# ==============================================================================
# 5. SYNCHRONIZATION & STACK INSTALLATION
# ==============================================================================
log_section "FILE SYNCHRONIZATION"

chmod +x "$ECHO_SOURCE/00-echo-scripts/echo-sync.sh"
"$ECHO_SOURCE/00-echo-scripts/echo-sync.sh" --local-only

log_section "DOCKER STACK INSTALLATION"

bash "$ECHO_ROOT/echo-scripts/install-stack.sh" 2>&1 | tee "$ECHO_ROOT/install.log"

# ==============================================================================
# 6. FIN
# ==============================================================================
HOST_IP=$(hostname -I 2>/dev/null | awk '{print $1}')

echo ""
echo -e "${GREEN}╔══════════════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║      ✅  ECHO FRAMEWORK DEPLOYED SUCCESSFULLY        ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════════════════════╝${NC}"
echo ""
echo -e "   🌐 Web UI           : ${CYAN}http://${HOST_IP}:3000${NC}"
echo -e "   🔧 Admin Manager    : ${CYAN}http://${HOST_IP}:3001${NC}"
echo -e "   🔑 PKCE Auth (SSH)  : ${CYAN}ports 8020–8024 exposed${NC}"
echo ""
echo -e "   📋 Useful commands:"
echo -e "      ${YELLOW}echo-version${NC}     → Display deployed versions"
echo -e "      ${YELLOW}echo-ps${NC}          → Status of ECHO Docker containers"
echo -e "      ${YELLOW}echo-logs${NC}        → View service logs"
echo -e "      ${YELLOW}echo-update${NC}      → Quick code update"
echo -e "      ${YELLOW}echo-upgrade${NC}     → Major upgrade (rebuild)"
echo -e "      ${YELLOW}echo-os-upgrade${NC}  → Ubuntu/Debian system update (APT)"
echo -e "      ${YELLOW}echo-show-admin${NC}  → Display credentials"
echo -e "      ${YELLOW}enable-bunkerweb${NC} → Enable secure public access"
echo ""
echo -e "   📄 Installation log: $ECHO_ROOT/install.log"
echo ""
