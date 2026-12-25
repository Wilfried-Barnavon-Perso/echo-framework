#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : install-wsl2.sh
# VERSION : 6.59.3.1
# AUTEUR  : Wilfried BARNAVON
# ==============================================================================
# ROLE :
#   ECHO installation script for WSL2 (Windows Subsystem for Linux 2).
#   Installs native Docker Engine inside WSL2 (not Docker Desktop).
#   Can be invoked directly from GitHub without prior cloning.
#   Uses the official Docker repository (docker-ce + docker-compose-plugin).
#
# USAGE :
#   curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-wsl2.sh | sudo bash
#   sudo bash <(curl -fsSL https://raw.githubusercontent.com/Wilfried-Barnavon-Perso/echo-framework/main/install-wsl2.sh) --branch dev
#
# OPTIONS :
#   --branch <name>   Git branch to deploy (default: main)
#
# WSL2 PREREQUISITES :
#   - WSL2 enabled on the Windows host (wsl --install)
#   - Ubuntu 22.04+ distribution recommended
#   - To enable systemd in WSL2, add to /etc/wsl.conf:
#       [boot]
#       systemd=true
#     then restart WSL2: wsl --shutdown (from PowerShell)
#
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.59.3.1: Removed duplicated gVisor runsc installation and runc fallback (centralized fail-closed in install-stack.sh).
# 6.55.10.1: Added apt-transport-https and non-blocking official gVisor APT runsc installation.
# 6.37.0.1: Switched all CLI prompts, logs, and usage documentation to English.
# 6.18.16.1: Mapping dynamique yq, détection Docker Desktop scopée par distribution, contrôles RAM+Swap/disque, installation Docker non-destructive hors PATH Windows et traçabilité wsl2: dans echo_deploy_script_version.
# 5.231.39.1: Mise à jour des références vers echo-sync.sh, echo-update, echo-upgrade et echo-show-admin.

set -euo pipefail

# --- CONSTANTES ---
readonly SCRIPT_VERSION="6.59.3.1"
readonly GIT_REPO="https://github.com/Wilfried-Barnavon-Perso/echo-framework.git"
readonly ECHO_ROOT="/opt/ECHO"
readonly ECHO_SOURCE="$ECHO_ROOT/source"
readonly YQ_VERSION="v4.40.5"

# --- COULEURS ---
RED='\033[0;31m'; YELLOW='\033[1;33m'; GREEN='\033[0;32m'; CYAN='\033[0;36m'; BLUE='\033[0;34m'; NC='\033[0m'

# ==============================================================================
# FONCTIONS UTILITAIRES
# ==============================================================================

log_info()    { echo -e "${CYAN}ℹ️  $*${NC}"; }
log_ok()      { echo -e "${GREEN}✅ $*${NC}"; }
log_warn()    { echo -e "${YELLOW}⚠️  $*${NC}"; }
log_error()   { echo -e "${RED}❌ ERROR: $*${NC}" >&2; exit 1; }
log_section() { echo -e "\n${BLUE}━━━ $* ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"; }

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

_is_docker_desktop_integrated() {
    local sock_path="${ECHO_TEST_DOCKER_SOCK:-/var/run/docker.sock}"
    local bin_path="${ECHO_TEST_DOCKER_BIN:-/usr/bin/docker}"
    local sock_target="" bin_target=""
    if [ -e "$sock_path" ] || [ -L "$sock_path" ]; then
        sock_target=$(readlink -f "$sock_path" 2>/dev/null || true)
    fi
    if [ -e "$bin_path" ] || [ -L "$bin_path" ]; then
        bin_target=$(readlink -f "$bin_path" 2>/dev/null || true)
    fi
    if [[ "$sock_target" == *"/docker-desktop"* ]] || [[ "$bin_target" == *"/docker-desktop"* ]]; then
        return 0
    fi
    if [ -x "$bin_path" ] && "$bin_path" info --format '{{.OperatingSystem}}' 2>/dev/null | grep -qi "Docker Desktop"; then
        return 0
    fi
    return 1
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

# Vérification WSL2 (obligatoire pour ce script)
if ! grep -qiE "(microsoft|wsl)" /proc/version 2>/dev/null; then
    log_error "This script is intended for WSL2 only. For native Linux, use install-linux.sh."
fi

# Détection bloquante de l'intégration Docker Desktop WSL2 sur cette distribution
if _is_docker_desktop_integrated; then
    log_error "Docker Desktop WSL2 integration detected on this distribution. Disable it in Docker Desktop (Settings -> Resources -> WSL Integration) and run 'wsl --shutdown', or use a dedicated WSL2 distribution before re-running install-wsl2.sh."
fi

# Contrôles matériels pré-vol WSL2 (RAM + Swap et espace disque)
if [ -r /proc/meminfo ]; then
    MEM_TOTAL_KB=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
    SWAP_TOTAL_KB=$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
    MEM_TOTAL_MB=$(( ${MEM_TOTAL_KB:-0} / 1024 ))
    SWAP_TOTAL_MB=$(( ${SWAP_TOTAL_KB:-0} / 1024 ))
    TOTAL_VM_MB=$((MEM_TOTAL_MB + SWAP_TOTAL_MB))
    if [ "$MEM_TOTAL_MB" -gt 0 ] && [ "$MEM_TOTAL_MB" -lt 7500 ]; then
        log_warn "Detected WSL2 RAM: ${MEM_TOTAL_MB} MB (< 7500 MB) | Swap: ${SWAP_TOTAL_MB} MB."
        log_warn "The ECHO V6 echo-webui build uses Vite (--max-old-space-size=6144). In case of OOM, configure %UserProfile%\\.wslconfig:"
        echo -e "      ${YELLOW}[wsl2]${NC}"
        echo -e "      ${YELLOW}memory=8GB${NC}"
        echo -e "      ${YELLOW}swap=4GB${NC}"
        echo -e "   then run ${YELLOW}wsl --shutdown${NC} from PowerShell."
        if [ "$TOTAL_VM_MB" -lt 6800 ]; then
            log_warn "Critical total RAM+Swap memory (${TOTAL_VM_MB} MB < 6800 MB): high OOM risk during build."
            confirm_mem=""
            if [ -t 0 ]; then
                read -r -p "Continue despite limited memory? [y/N] " confirm_mem
                [[ "$confirm_mem" =~ ^[Yy]$ ]] || exit 0
            elif [ -e /dev/tty ] && (exec < /dev/tty) 2>/dev/null; then
                read -r -p "Continue despite limited memory? [y/N] " confirm_mem < /dev/tty
                [[ "$confirm_mem" =~ ^[Yy]$ ]] || exit 0
            fi
        fi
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

# Détection distrib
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

# Détection systemd (Ubuntu 22.04+ avec [boot] systemd=true dans /etc/wsl.conf)
SYSTEMD_ACTIVE=false
if [ "$(ps -p 1 -o comm= 2>/dev/null)" = "systemd" ]; then
    SYSTEMD_ACTIVE=true
fi

echo ""
echo -e "${BLUE}╔══════════════════════════════════════════════════════╗${NC}"
echo -e "${BLUE}║          ECHO FRAMEWORK — WSL2 INSTALLER             ║${NC}"
echo -e "${BLUE}╚══════════════════════════════════════════════════════╝${NC}"
echo -e "   Distribution   : ${GREEN}${DISTRIB_NAME}${NC}"
echo -e "   Target branch  : ${GREEN}$TARGET_BRANCH${NC}"
echo -e "   Destination    : ${GREEN}$ECHO_ROOT${NC}"
echo -e "   Systemd active : ${GREEN}$SYSTEMD_ACTIVE${NC}"
echo ""

# Avertissement si systemd absent
if [ "$SYSTEMD_ACTIVE" = "false" ]; then
    log_warn "Systemd is not active. Docker will be started via 'service docker start'."
    log_warn "To enable systemd permanently in WSL2, add to /etc/wsl.conf:"
    echo -e "      ${YELLOW}[boot]${NC}"
    echo -e "      ${YELLOW}systemd=true${NC}"
    echo -e "   then run ${YELLOW}wsl --shutdown${NC} from PowerShell and restart WSL2."
    echo ""
fi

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
    cron \
    rsync \
    psmisc
# Note : chrony non installé en WSL2 (synchro temps assurée par l'hôte Windows)

# --- Installation Docker Engine + Compose V2 (non-destructive, isolée du PATH Windows) ---
_LINUX_DOCKER_BIN=""
if [ -x /usr/bin/docker ]; then
    _LINUX_DOCKER_BIN="/usr/bin/docker"
elif [ -x /usr/local/bin/docker ]; then
    _LINUX_DOCKER_BIN="/usr/local/bin/docker"
fi

if [ -n "$_LINUX_DOCKER_BIN" ] && "$_LINUX_DOCKER_BIN" compose version >/dev/null 2>&1; then
    log_ok "Docker Engine and Compose V2 already present ($("$_LINUX_DOCKER_BIN" --version)) — keeping existing installation."
elif dpkg-query -W -f='${Status}' docker.io 2>/dev/null | grep -q "install ok installed"; then
    log_info "Ubuntu/Debian docker.io package detected — adding native Compose V2 and Buildx plugins without stopping the daemon..."
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker-compose-v2 docker-buildx 2>/dev/null \
        || DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends docker-compose-plugin docker-buildx-plugin
    log_ok "Docker installed: $(docker --version)"
    log_ok "Compose installed: $(docker compose version)"
else
    # --- Ajout du dépôt officiel Docker ---
    log_info "Adding official Docker repository..."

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
# 3. DOCKER (avec gestion spécifique WSL2)
# ==============================================================================
log_section "DOCKER (WSL2)"

_start_docker_wsl2() {
    if [ "$SYSTEMD_ACTIVE" = "true" ]; then
        # Systemd disponible → comportement identique à Linux natif
        systemctl enable --now docker
        systemctl enable --now cron 2>/dev/null || true
        log_ok "Docker enabled via systemd."
    else
        # Fallback : démarrage manuel (WSL2 sans systemd)
        log_info "Starting Docker daemon (service mode)..."
        if service docker status > /dev/null 2>&1; then
            log_ok "Docker is already running."
        else
            service docker start || {
                log_warn "Service startup failed. Retrying with nohup dockerd..."
                nohup dockerd > /var/log/dockerd.log 2>&1 &
                sleep 4
            }
        fi

        # Attente que le démon réponde (max 20 secondes)
        local retries=10
        while ! docker info > /dev/null 2>&1; do
            retries=$((retries - 1))
            [ $retries -eq 0 ] && log_error "Docker daemon is not responding. Check /var/log/dockerd.log"
            sleep 2
        done

        service cron start >/dev/null 2>&1 || true

        log_warn "Docker will need to be restarted on next WSL2 boot: sudo service docker start"
        log_warn "→ Tip: Enable systemd in /etc/wsl.conf to avoid this."
    fi

    log_ok "Docker: $(docker --version)"
}

_start_docker_wsl2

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
printf 'wsl2:%s\n' "$SCRIPT_VERSION" > "$ECHO_ROOT/echo_deploy_script_version"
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
WSL_IP=$(hostname -I 2>/dev/null | awk '{print $1}')

echo ""
echo -e "${GREEN}╔══════════════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║   ✅  ECHO FRAMEWORK DEPLOYED SUCCESSFULLY (WSL2)    ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════════════════════╝${NC}"
echo ""
echo -e "   🌐 Web UI (WSL2)     : ${CYAN}http://${WSL_IP}:3000${NC}"
echo -e "   🖥️  Web UI (Windows)  : ${CYAN}http://localhost:3000${NC}"
echo -e "   🔧 Admin Manager     : ${CYAN}http://localhost:3001${NC}"
echo -e "   🔑 PKCE Auth (SSH)   : ${CYAN}ports 8020–8024 exposed${NC}"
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

if [ "$SYSTEMD_ACTIVE" = "false" ]; then
    echo -e "   ${YELLOW}⚠️  WSL2 without systemd reminder:${NC}"
    echo -e "      On next WSL2 startup, restart Docker:"
    echo -e "      ${YELLOW}sudo service docker start${NC}"
    echo ""
fi

echo -e "   📄 Installation log: $ECHO_ROOT/install.log"
echo ""
