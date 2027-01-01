#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-sync.sh
# VERSION : 7.0.0.1
# AUTEUR : Wilfried BARNAVON
# ==============================================================================
# ROLE : 
# 1. SYNCHRONISATION DU CODE SOURCE (GitHub -> Local Source)
# 2. DÉPLOIEMENT DES FICHIERS (Local Source -> /opt/ECHO/...)
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Fetch et clone Git shallow (--depth 1) ciblés sur TARGET_BRANCH avec refspec explicite.
# 6.68.13.1: Préservation de sandbox-resolv.conf lors de la synchronisation 01-config (rsync --exclude et fallback).
# 6.48.1.1: Préparation de $ECHO_ROOT/vendor-assets et pré-synchronisation best-effort via echo_assets.py.
# 6.38.2.1: Synchronisation du code source 29-desktop-agent vers /opt/ECHO/desktop-agent pour cross-compilation BuildKit.
# 6.37.0.1: Switched all CLI output and error messages to English.

# --- 0. INITIALISATION CORE ---
ECHO_ROOT="/opt/ECHO"
GLOBALS_FILE="$ECHO_ROOT/echo-scripts/echo-globals.sh"

# Si le fichier global existe (déploiements futurs), on le source
if [ -f "$GLOBALS_FILE" ]; then
    source "$GLOBALS_FILE"
else
    # Configuration par défaut pour le premier déploiement
    export ECHO_ROOT="/opt/ECHO"
    export ECHO_SCRIPTS="$ECHO_ROOT/echo-scripts"
    export ECHO_CONFIG="$ECHO_ROOT/config"
    export ECHO_SOURCE="$ECHO_ROOT/source"
    export ECHO_SECRETS="$ECHO_ROOT/.secrets"
    export ECHO_ENV_FILE="$ECHO_SECRETS/.env"
    export ECHO_ENV_SYMLINK="$ECHO_ROOT/.env"
    export ECHO_VERSION_FILE="$ECHO_ROOT/ECHO_VERSION"
    export ECHO_BRANCH_FILE="$ECHO_ROOT/ECHO_BRANCH"
fi

GIT_REPO="https://github.com/Wilfried-Barnavon-Perso/echo-framework.git"
SRC_DIR="$ECHO_SOURCE"
BRANCH_FILE="$ECHO_BRANCH_FILE"

if [ "$EUID" -ne 0 ]; then echo "❌ Run as root (sudo)."; exit 1; fi

# --- SELF RUN (Protection) ---
CURRENT_SCRIPT=$(readlink -f "$0"); TMP_SCRIPT="/tmp/${CURRENT_SCRIPT##*/}"
MY_OWN_ORIGIN="$ECHO_SCRIPTS/${CURRENT_SCRIPT##*/}"

if [[ "$CURRENT_SCRIPT" != "/tmp/"* ]]; then
    # S'assurer que le dossier script existe pour la copie
    mkdir -p "$ECHO_SCRIPTS"
    cp "$CURRENT_SCRIPT" "$TMP_SCRIPT"; chmod +x "$TMP_SCRIPT"
    exec "$TMP_SCRIPT" "$@"; exit 0
fi


# --- 1. DÉTERMINATION BRANCHE CIBLE ---
TARGET_BRANCH="main"
if [ -f "$BRANCH_FILE" ]; then 
    TARGET_BRANCH=$(cat "$BRANCH_FILE" | tr -d '[:space:]')
fi

# Parsing Arguments
LOCAL_ONLY="false"
for arg in "$@"; do
    if [ "$arg" == "--local-only" ]; then
        LOCAL_ONLY="true"
    fi
done

# --- CAPTURE ETAT ACTUEL (AVANT SYNC) ---
OLD_VERSION="None (initial install)"
if [ -f "$ECHO_VERSION_FILE" ]; then
    OLD_VERSION=$(cat "$ECHO_VERSION_FILE" | tr -d '\r\n')
fi

OLD_DESC="No local history"
if [ -d "$SRC_DIR/.git" ]; then
    OLD_DESC=$(git -C "$SRC_DIR" log -1 --pretty=format:"%s" 2>/dev/null || echo "History unavailable")
fi

if [ "$LOCAL_ONLY" == "true" ]; then
    echo "🔄 [SYNC] 1/2 LOCAL-ONLY mode detected. Git sync skipped."
    echo "   📂 Using sources from: $SRC_DIR"
else
    echo "🔄 [SYNC] 1/2 GitHub Sync (Branch: $TARGET_BRANCH)..."

    # --- LOGIQUE GIT ROBUSTE ---
    if [ ! -d "$SRC_DIR/.git" ]; then
        # Scénario A : Clonage Initial ou Initialisation Git d'un dossier existant
        if [ -d "$SRC_DIR" ] && [ "$(ls -A "$SRC_DIR" 2>/dev/null)" ]; then
            echo "   📂 Missing .git repo in non-empty directory. Initializing local Git..."
            cd "$SRC_DIR" || exit
            git init
            git remote add origin "$GIT_REPO"
            git fetch --depth 1 origin "+refs/heads/${TARGET_BRANCH}:refs/remotes/origin/${TARGET_BRANCH}"
            
            if git rev-parse --verify "origin/$TARGET_BRANCH" >/dev/null 2>&1; then
                git checkout -f -B "$TARGET_BRANCH" "origin/$TARGET_BRANCH"
                git reset --hard "origin/$TARGET_BRANCH"
                git branch --set-upstream-to="origin/$TARGET_BRANCH" "$TARGET_BRANCH" 2>/dev/null || true
            else
                echo "❌ ERROR: Branch '$TARGET_BRANCH' does not exist on remote repository."
                exit 1
            fi
        else
            echo "   🆕 Repository not found. Performing clean clone..."
            mkdir -p "$ECHO_ROOT"
            git clone --depth 1 --single-branch --branch "$TARGET_BRANCH" "$GIT_REPO" "$SRC_DIR"
            if [ $? -ne 0 ]; then echo "❌ Critical error: Unable to clone repository."; exit 1; fi
            
            cd "$SRC_DIR" || exit
            if git rev-parse --verify "origin/$TARGET_BRANCH" > /dev/null 2>&1; then
                # reset --hard : ignore les fichiers modifiés localement lors du clone (ex: .gitignore)
                git checkout -B "$TARGET_BRANCH" "origin/$TARGET_BRANCH"
                git reset --hard "origin/$TARGET_BRANCH"
            else
                echo "❌ ERROR: Branch '$TARGET_BRANCH' does not exist."
                exit 1
            fi
        fi
    else
        # Scénario B : Mise à jour (Reset Hard pour intégrité totale)
        echo "   📥 Aligning with remote repository..."
        cd "$SRC_DIR" || exit
        git fetch --depth 1 origin "+refs/heads/${TARGET_BRANCH}:refs/remotes/origin/${TARGET_BRANCH}"
        git reset --hard HEAD
        git clean -fd
        
        if git rev-parse --verify "origin/$TARGET_BRANCH" >/dev/null 2>&1; then
            git checkout -B "$TARGET_BRANCH" "origin/$TARGET_BRANCH"
            git reset --hard "origin/$TARGET_BRANCH"
        else
            echo "❌ ERROR: Remote branch '$TARGET_BRANCH' not found."
            exit 1
        fi
    fi
fi

# Auto-relance si echo-sync.sh a évolué côté Git (avant le déploiement et l'écrasement d'ECHO_VERSION)
NEW_SYNC_SRC="$SRC_DIR/00-echo-scripts/echo-sync.sh"
if [ "$LOCAL_ONLY" != "true" ] && [ -f "$NEW_SYNC_SRC" ] && ! diff -q "$NEW_SYNC_SRC" "$CURRENT_SCRIPT" >/dev/null 2>&1; then
    echo "   🔁 New version of echo-sync.sh detected: re-launching before deployment..."
    cp "$NEW_SYNC_SRC" "$TMP_SCRIPT"
    sed -i '1s/^\xEF\xBB\xBF//; s/\r$//' "$TMP_SCRIPT"
    chmod +x "$TMP_SCRIPT"
    exec "$TMP_SCRIPT" --local-only
    exit 0
fi

# --- CAPTURE NOUVEL ETAT (APRES SYNC) ---
NEW_VERSION="Unknown"
if [ -f "$SRC_DIR/VERSION" ]; then
    NEW_VERSION=$(cat "$SRC_DIR/VERSION" | tr -d '\r\n')
fi

NEW_DESC="No local history"
if [ -d "$SRC_DIR/.git" ]; then
    NEW_DESC=$(git -C "$SRC_DIR" log -1 --pretty=format:"%s" 2>/dev/null || echo "History unavailable")
fi

# --- AFFICHAGE VISUEL DES VERSIONS ---
echo ""
echo "############################################################"
echo "📌 SYNCHRONIZATION PLAN"
echo "############################################################"
echo "🔻 Previous version: $OLD_VERSION"
echo "   > $OLD_DESC"
echo ""
echo "🔺 New version     : $NEW_VERSION"
echo "   > $NEW_DESC"
echo "############################################################"
echo ""

# --- 2. DÉPLOIEMENT FICHIERS ---
echo "📂 [SYNC] 2/2 Deploying files to $ECHO_ROOT..."

# Pré-synchronisation immédiate de echo-globals.sh pour éviter la pollution ECHO_ENV_FILE=/opt/ECHO/.env pré-6.23
if [ -f "$SRC_DIR/00-echo-scripts/echo-globals.sh" ]; then
    mkdir -p "$ECHO_SCRIPTS"
    cp -f "$SRC_DIR/00-echo-scripts/echo-globals.sh" "$ECHO_SCRIPTS/echo-globals.sh"
    sed -i '1s/^\xEF\xBB\xBF//; s/\r$//' "$ECHO_SCRIPTS/echo-globals.sh"
    chmod +x "$ECHO_SCRIPTS/echo-globals.sh"
    source "$ECHO_SCRIPTS/echo-globals.sh"
fi

if declare -F ensure_echo_env_layout >/dev/null 2>&1; then
    ensure_echo_env_layout
    [ -s "$ECHO_ENV_FILE" ] && declare -F ensure_echo_secrets >/dev/null 2>&1 && ensure_echo_secrets
else
    SECRETS_ENV_TARGET="$ECHO_ROOT/.secrets/.env"
    mkdir -p "$ECHO_ROOT/.secrets"
    chmod 700 "$ECHO_ROOT/.secrets"
    [ -d "$ECHO_ROOT/.env" ] && [ ! -L "$ECHO_ROOT/.env" ] && rm -rf "$ECHO_ROOT/.env"
    if [ -f "$ECHO_ROOT/.env" ] && [ ! -L "$ECHO_ROOT/.env" ] && ! [ "$ECHO_ROOT/.env" -ef "$SECRETS_ENV_TARGET" ]; then
        if [ ! -s "$SECRETS_ENV_TARGET" ]; then
            mv -f "$ECHO_ROOT/.env" "$SECRETS_ENV_TARGET"
        else
            rm -f "$ECHO_ROOT/.env"
        fi
    fi
    (umask 077 && touch "$SECRETS_ENV_TARGET")
    chmod 600 "$SECRETS_ENV_TARGET"
    ln -sfn ".secrets/.env" "$ECHO_ROOT/.env"
fi

# Table d'état : chemins déjà purgés dans ce run (évite la double suppression)
_HEALED_PATHS=""

sync_resource() {
    local src="$1"; local dest="$2"; local exclude_name="${3:-}"
    [ -e "$src" ] || return 0

    if [ -d "$src" ]; then
        mkdir -p "$dest"
        if command -v rsync >/dev/null 2>&1; then
            if [ -n "$exclude_name" ]; then
                rsync -a --delete --exclude="/$exclude_name" "$src/" "$dest/"
            else
                rsync -a --delete "$src/" "$dest/"
            fi
        else
            if [ -n "$exclude_name" ]; then
                find "$dest" -mindepth 1 -maxdepth 1 ! -name "$exclude_name" -exec rm -rf {} +
            else
                rm -rf "$dest"/*
            fi
            cp -rf "$src"/. "$dest"/
        fi
    elif [ -f "$src" ]; then
        # Self-Healing : si Docker a créé un dossier à la place du fichier attendu
        if [ -d "$dest" ]; then
            # Ne supprimer ce chemin qu'une seule fois par run (sécurité anti-double purge)
            if ! echo "$_HEALED_PATHS" | grep -qF "|$dest|"; then
                rm -rf "$dest"
                _HEALED_PATHS="$_HEALED_PATHS|$dest|"
            fi
        fi
        mkdir -p "$(dirname "$dest")" 2>/dev/null || true
        cp -f "$src" "$dest"
    fi
}

# Distribution des Ressources

echo "   🧹 Pre-purging application subsystems to remove stale files..."
find "$ECHO_ROOT" -maxdepth 1 -type d \( -name "owui-*" -o -name "docker-*" -o -name "desktop-agent" \) -exec rm -rf {} +

echo "   🔄 Dynamically synchronizing components (auto-routing)..."
for dir in "$SRC_DIR"/*; do
    [ -d "$dir" ] || continue
    base=$(basename "$dir")
    
    # Dossiers d'infrastructures
    if [[ "$base" == "00-echo-scripts" ]]; then
        sync_resource "$dir" "$ECHO_SCRIPTS"
    elif [[ "$base" == "01-config" ]]; then
        sync_resource "$dir" "$ECHO_CONFIG" "sandbox-resolv.conf"
    elif [[ "$base" == "_assets" ]]; then
        sync_resource "$dir/images" "$ECHO_ROOT/echo-images"
    elif [[ "$base" == "29-desktop-agent" ]]; then
        sync_resource "$dir" "$ECHO_ROOT/desktop-agent"
        
    # Routage dynamique pour tout dossier 'XX-owui-*' ou 'XX-docker-*'
    elif [[ "$base" =~ ^[0-9]+-(owui|docker)-.* ]]; then
        dest_name=$(echo "$base" | sed -E 's/^[0-9]+-//')
        sync_resource "$dir" "$ECHO_ROOT/$dest_name"
    # Routage pour docker-python-base s'il n'a plus de numéro (suite au renommage)
    elif [[ "$base" =~ ^(owui|docker)-.* ]]; then
        sync_resource "$dir" "$ECHO_ROOT/$base"
    fi
done

# Lien symboliques
echo "   🔗 Creating global symlinks..."
find /usr/local/bin -maxdepth 1 -xtype l -lname "$ECHO_SCRIPTS/*" -delete
if [ -d /etc/cron.daily ]; then find /etc/cron.daily -maxdepth 1 -xtype l -lname "$ECHO_SCRIPTS/*" -delete; fi
for script_path in "$ECHO_SCRIPTS"/*.sh; do
    [ -e "$script_path" ] || continue
    script_name=$(basename "$script_path" .sh)
    ln -sf "$script_path" "/usr/local/bin/$script_name"
done

ln -sf "$ECHO_SCRIPTS/echo-upgrade.sh" /usr/local/bin/echo-rebuild

# Versioning
if [ -f "$SRC_DIR/VERSION" ]; then 
    cp "$SRC_DIR/VERSION" "$ECHO_VERSION_FILE"
    chmod 644 "$ECHO_VERSION_FILE"
fi

# Nettoyage et Permissions
echo "   🧹 Cleaning Windows line endings/BOM (preserving Docker cache)..."
# Liste des dossiers à nettoyer (tous les dossiers de prod sous ECHO_ROOT + SRC_DIR pour éviter la recopie)
PROD_DIRS="$SRC_DIR $ECHO_SCRIPTS $ECHO_CONFIG $ECHO_ROOT/owui-* $ECHO_ROOT/docker-* $ECHO_ROOT/desktop-agent"

find $PROD_DIRS -type f \( -name "*.sh" -o -name "*.py" -o -name "*.yml" -o -name "*.md" -o -name "VERSION" -o -name "UI_VERSION" -o -name "Dockerfile" -o -name "requirements.txt" -o -name "*.go" -o -name "go.mod" -o -name "go.sum" -o -name "AGENT_VERSION" \) -exec bash -c '
for f; do
    if grep -q $'\''\r'\'' "$f" 2>/dev/null || head -c 3 "$f" | grep -q $'\''\xEF\xBB\xBF'\'' 2>/dev/null; then
        sed -i '\''1s/^\xEF\xBB\xBF//; s/\r$//'\'' "$f"
    fi
done
' _ {} +
chmod +x "$ECHO_SCRIPTS"/*.sh

# RELANCE DU SCRIPT SI MIS A JOUR
if [ -f "$MY_OWN_ORIGIN" ] && ! diff "$MY_OWN_ORIGIN" "$CURRENT_SCRIPT" > /dev/null 2>&1 ; then
    exec "$MY_OWN_ORIGIN" "$@"; exit 0
fi

# Préparation et pré-synchronisation best-effort du dépôt local vendor-assets
mkdir -p "$ECHO_ROOT/vendor-assets"
if command -v python3 >/dev/null 2>&1 && [ -f "$ECHO_ROOT/owui-libs/echo_assets.py" ]; then
    echo "   📦 Pre-syncing local vendor assets mirror..."
    python3 "$ECHO_ROOT/owui-libs/echo_assets.py" --base-dir "$ECHO_ROOT/vendor-assets" sync || \
        echo "   ⚠️ Vendor assets pre-sync incomplete (echo-webui will retry at startup)."
fi

# Lecture Version Finale
FINAL_VERSION="unknown"
if [ -f "$ECHO_VERSION_FILE" ]; then FINAL_VERSION=$(cat "$ECHO_VERSION_FILE"); fi

echo "✅ [SYNC] Source code deployed successfully ($FINAL_VERSION) in $ECHO_ROOT."
