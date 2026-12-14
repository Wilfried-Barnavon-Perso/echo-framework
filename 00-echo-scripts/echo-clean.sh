#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-clean.sh
# VERSION : 6.37.0.1
# ROLE   : System cleanup and dynamic Docker cache management
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.37.0.1: Switched all CLI output messages to English.
# 6.18.16.1: Garde systemd autour de journalctl et tolérance sur drop_caches.
# 5.239.1.1: Ajout de la purge quotidienne du Page Cache noyau (sync && drop_caches=1) en fin de maintenance.
# 5.231.39.1: Renommage de clean-echo.sh en echo-clean.sh et alignement du fichier de log.
# 5.226.18.0: Alignement sur le versioning global ECHO.

LOG_FILE="/var/log/echo-clean.log"
exec > >(tee -a "$LOG_FILE") 2>&1

echo "=================================================="
echo "🧹 Starting system maintenance: $(date)"

# 1. Nettoyage APT
echo "-> Cleaning APT..."
apt-get clean
apt-get autoremove --purge -y

# 2. Nettoyage Journald
echo "-> Compressing logs..."
if command -v journalctl >/dev/null 2>&1 && [ "$(ps -p 1 -o comm= 2>/dev/null)" = "systemd" ]; then
    journalctl --vacuum-size=100M
else
    echo "   (Journald inactive outside systemd, step skipped)"
fi

# 3. Évaluation Disque & Docker Prune
DISK_USAGE=$(df / | awk 'NR==2 {print $5}' | sed 's/%//')

# Purge inconditionnelle des images orphelines (dangling) et du build cache orphelin
# Cette étape ne supprime aucune image nommée, mais libère instantanément les déchets de build.
echo "-> Unconditional cleanup of dangling images (<none>:<none>)..."
docker image prune -f

if [ "$DISK_USAGE" -ge 90 ]; then
    echo "🚨 CRITICAL ALERT ($DISK_USAGE%): System survival at risk."
    echo "-> MAXIMUM Docker purge (no retention window)..."
    docker system prune -af
elif [ "$DISK_USAGE" -ge 85 ]; then
    echo "⚠️ DISK ALERT ($DISK_USAGE%): Low disk space."
    echo "-> EMERGENCY Docker purge (no retention, volumes preserved)..."
    docker system prune -af
else
    echo "✅ Disk space healthy ($DISK_USAGE%)."
    echo "-> ROUTINE Docker purge (retention: 7 days)..."
    docker system prune -af --filter "until=168h"
    docker buildx prune -f --filter "until=168h"
fi

# 4. Purge du Page Cache Linux (évince les pages fichiers en RAM après les I/O lourds)
echo "-> Purging kernel Page Cache (drop_caches=1)..."
sync && (echo 1 > /proc/sys/vm/drop_caches 2>/dev/null || true)

echo "✅ Maintenance complete."
