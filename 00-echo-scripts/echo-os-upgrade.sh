#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-os-upgrade.sh
# VERSION : 6.37.0.1
# AUTEUR : Wilfried BARNAVON
# ==============================================================================
# ROLE : MISE À NIVEAU DU SYSTÈME HÔTE (UBUNTU) VIA APT + MAINTENANCE ECHO
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Switched all CLI prompts and output messages to English ([y/N], [Y/n]).
# 6.18.16.1: Garde fuser sur verrous APT et redirection WSL2 vers wsl --shutdown sans appel reboot.
# 6.5.0.1: Création initiale du script de mise à niveau OS sécurisée avec flush Docker et détection reboot noyau.

# --- JOURNALISATION ---
LOG_FILE="/var/log/echo-os-upgrade.log"
exec > >(tee -a "$LOG_FILE") 2>&1

echo "=================================================="
echo "🚀 Starting system upgrade: $(date)"

# --- INITIALISATION : CORE ECHO GLOBALS ---
ECHO_ROOT="/opt/ECHO"
GLOBALS_FILE="$ECHO_ROOT/echo-scripts/echo-globals.sh"
if [ -f "$GLOBALS_FILE" ]; then
    source "$GLOBALS_FILE"
else
    echo "❌ CRITICAL: Global file not found ($GLOBALS_FILE)."
    exit 1
fi

if [ "$EUID" -ne 0 ]; then
    echo "❌ Root execution required (sudo)."
    exit 1
fi

# --- PROTECTION AUTO-RUN (/tmp) ---
CURRENT_SCRIPT=$(readlink -f "$0")
TMP_SCRIPT="/tmp/${CURRENT_SCRIPT##*/}"
MY_OWN_ORIGIN="$ECHO_SCRIPTS/${CURRENT_SCRIPT##*/}"
if [[ "$CURRENT_SCRIPT" != "/tmp/"* ]]; then
    cp "$CURRENT_SCRIPT" "$TMP_SCRIPT"
    chmod +x "$TMP_SCRIPT"
    exec "$TMP_SCRIPT" "$@"
    exit 0
fi

# --- GESTION DES ARGUMENTS ---
ASSUME_YES=false
for arg in "$@"; do
    case "$arg" in
        -y|--yes)
            ASSUME_YES=true
            ;;
    esac
done

if [ "$ASSUME_YES" = false ]; then
    echo "⚠️  This operation will:"
    echo "    1. Temporarily stop Docker containers to preserve databases"
    echo "    2. Upgrade Ubuntu VM packages via apt dist-upgrade"
    echo "    3. Purge old kernels and temporary files via echo-clean.sh"
    echo "    4. Reboot the machine if a new kernel is detected, or restart the stack"
    echo ""
    read -p "Confirm system upgrade? [y/N]: " CONFIRM
    if [[ ! "$CONFIRM" =~ ^[Yy]$ ]]; then
        echo "❌ Operation cancelled."
        exit 0
    fi
fi

# --- 1. ATTENTE ACTIVE DES VERROUS APT ---
echo "⏳ Checking and waiting for APT locks..."
MAX_WAIT=120
WAIT_COUNT=0
if command -v fuser >/dev/null 2>&1; then
    while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
        echo "   APT lock active (another process running). Waiting 5s ($WAIT_COUNT/$MAX_WAIT)..."
        sleep 5
        WAIT_COUNT=$((WAIT_COUNT + 5))
        if [ "$WAIT_COUNT" -ge "$MAX_WAIT" ]; then
            echo "❌ TIMEOUT: APT locks are still active. Aborting."
            exit 1
        fi
    done
    echo "   ✅ APT locks available."
else
    echo "   ⚠️  fuser not found, skipping APT lock check."
fi

# --- 2. ARRÊT PROPRE DES CONTENEURS DOCKER ---
ACTIVE_CONTAINERS=$(docker ps -q 2>/dev/null || true)
if [ -n "$ACTIVE_CONTAINERS" ]; then
    echo "📦 Gracefully stopping containers to seal databases (SQLite WAL, PostgreSQL, Qdrant)..."
    docker stop $ACTIVE_CONTAINERS
    echo "   ✅ Containers stopped successfully."
else
    echo "ℹ️  No running containers."
fi

# --- 3. MISE À NIVEAU DU SYSTÈME (APT) ---
echo "🔄 Updating package list..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y

echo "📦 Applying system upgrades (dist-upgrade)..."
apt-get dist-upgrade -y \
    -o Dpkg::Options::="--force-confdef" \
    -o Dpkg::Options::="--force-confold"

# --- 4. PURGE ET MAINTENANCE ECHO ---
echo "🧹 Purging obsolete packages..."
apt-get autoremove --purge -y
apt-get clean

CLEAN_SCRIPT="$ECHO_SCRIPTS/echo-clean.sh"
if [ -f "$CLEAN_SCRIPT" ]; then
    echo "🧹 Running ECHO system maintenance (echo-clean.sh)..."
    bash "$CLEAN_SCRIPT"
fi

# --- 5. GESTION DU REDÉMARRAGE ET RELANCE ---
if [ -f /var/run/reboot-required ]; then
    echo ""
    echo "🚨 REBOOT REQUIRED: A new Linux kernel or critical system component was installed."
    if is_wsl2; then
        echo "⚠️  WSL2 environment detected: to apply the system/kernel update, run 'wsl --shutdown' from PowerShell on the Windows host after restart."
    elif [ "$ASSUME_YES" = false ]; then
        read -p "Do you want to reboot the VM now? [Y/n]: " REBOOT_CONFIRM
        if [[ ! "$REBOOT_CONFIRM" =~ ^[Nn]$ ]]; then
            echo "🔄 Rebooting machine..."
            reboot
            exit 0
        else
            echo "⚠️  Reboot skipped. Remember to run 'sudo reboot' as soon as possible."
        fi
    else
        echo "⚠️  Non-interactive mode: automatic reboot skipped. Run 'sudo reboot' as soon as possible."
    fi
fi

INSTALL_SCRIPT="$ECHO_SCRIPTS/install-stack.sh"
if [ -f "$INSTALL_SCRIPT" ]; then
    echo "🚀 Restarting ECHO application stack..."
    bash "$INSTALL_SCRIPT"
fi

PS_SCRIPT="$ECHO_SCRIPTS/echo-ps.sh"
if [ -f "$PS_SCRIPT" ]; then
    echo "📊 ECHO service status:"
    bash "$PS_SCRIPT"
fi

echo "✨ System upgrade complete: $(date)"
