#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-globals.sh
# VERSION : 7.0.0.3
# AUTEUR : Wilfried BARNAVON
# ROLE : Centralisation des constantes de chemins pour le framework ECHO
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.3: Boucle bornée sans SIGPIPE et validation stricte de longueur dans generate_secret().
# 7.0.0.2: Ajout WEBUI_SECRET_KEY (64 chars) dans ensure_echo_secrets() (fail-closed echo_server V7).
# 7.0.0.1: Backfill ECHO_MAX_USERS="0" dans ensure_echo_secrets() (défaut illimité V7).
# 6.68.23.1: Alignement ECHO_DOCKER_WORKER et ECHO_DOCKER_BROWSER sur docker-coding-worker et docker-browser-worker.
# 6.68.13.1: Factorisation SSOT de ensure_sandbox_resolv_conf() avec auto-réparation si répertoire.

# Racine principale du framework
export ECHO_ROOT="/opt/ECHO"

# Sous-répertoires structurels
export ECHO_SCRIPTS="$ECHO_ROOT/echo-scripts"
export ECHO_CONFIG="$ECHO_ROOT/config"
export ECHO_SOURCE="$ECHO_ROOT/source"
export ECHO_IMAGES="$ECHO_ROOT/echo-images"

# Stockage et Environnement
export ECHO_SECRETS="$ECHO_ROOT/.secrets"
export ECHO_ENV_FILE="$ECHO_SECRETS/.env"
export ECHO_ENV_SYMLINK="$ECHO_ROOT/.env"
export ECHO_VERSION_FILE="$ECHO_ROOT/ECHO_VERSION"

# Ressources Injectées (Open WebUI)
export ECHO_OWUI_LIBS="$ECHO_ROOT/owui-libs"
export ECHO_OWUI_TOOLS="$ECHO_ROOT/owui-tools"
export ECHO_OWUI_FILTERS="$ECHO_ROOT/owui-filters"
export ECHO_OWUI_PIPES="$ECHO_ROOT/owui-pipes"
export ECHO_OWUI_ACTIONS="$ECHO_ROOT/owui-actions"
export ECHO_OWUI_EVENTS="$ECHO_ROOT/owui-events"

# Dossiers Docker (Build Contexts)
export ECHO_DOCKER_WEBUI="$ECHO_ROOT/docker-echo-webui"
export ECHO_DOCKER_ADMIN="$ECHO_ROOT/docker-admin-manager"
export ECHO_DOCKER_USER="$ECHO_ROOT/docker-user-manager"
export ECHO_DOCKER_WORKER="$ECHO_ROOT/docker-coding-worker"
export ECHO_DOCKER_BROWSER="$ECHO_ROOT/docker-browser-worker"
export ECHO_DOCKER_EMBEDDING="$ECHO_ROOT/docker-embedding-worker"
export ECHO_DOCKER_CLIENT="$ECHO_ROOT/docker-client"
export ECHO_DOCKER_SOCKET_PROXY="$ECHO_ROOT/docker-socket-proxy"

# Fichiers de contrôle
export ECHO_BRANCH_FILE="$ECHO_ROOT/ECHO_BRANCH"
export ECHO_DEPLOY_VER_FILE="$ECHO_ROOT/echo_deploy_script_version"

# Comptes Systèmes
export ECHO_ADMIN_EMAIL="admin@echo.local"

# --- NETWORKING (SOUS-RÉSEAUX IP) ---
export ECHO_NET_BW_UNIVERSE_PREFIX="10.20.30"
export ECHO_NET_MAIN_PREFIX="10.20.40"
export ECHO_NET_SANDBOX_PREFIX="10.20.50"
export ECHO_NET_CLIENT_PREFIX="10.20.60"
export ECHO_NET_AM_DOCKER_PREFIX="10.20.70"

# --- GESTION CENTRALISÉE DES SECRETS (.secrets/.env) ---
ensure_echo_env_layout() {
    local secrets_env="$ECHO_ROOT/.secrets/.env"
    local root_symlink="$ECHO_ROOT/.env"
    export ECHO_SECRETS="$ECHO_ROOT/.secrets"
    export ECHO_ENV_FILE="$secrets_env"
    export ECHO_ENV_SYMLINK="$root_symlink"
    mkdir -p "$ECHO_SECRETS"
    chmod 700 "$ECHO_SECRETS"
    if [ -d "$root_symlink" ] && [ ! -L "$root_symlink" ]; then
        rm -rf "$root_symlink"
    fi
    if [ -f "$root_symlink" ] && [ ! -L "$root_symlink" ] && ! [ "$root_symlink" -ef "$secrets_env" ]; then
        if [ ! -s "$secrets_env" ]; then
            mv -f "$root_symlink" "$secrets_env"
        else
            rm -f "$root_symlink"
        fi
    fi
    (umask 077 && touch "$secrets_env")
    chmod 600 "$secrets_env"
    ln -sfn ".secrets/.env" "$root_symlink"
}

generate_secret() {
    local key=$1
    local length=$2
    if [[ ! "$length" =~ ^[1-9][0-9]*$ ]]; then
        echo "❌ CRITICAL: Invalid secret length '$length' for $key." >&2
        return 1
    fi
    local target_env="${ENV_FILE:-$ECHO_ENV_FILE}"
    [ "$target_env" = "$ECHO_ENV_SYMLINK" ] && target_env="$ECHO_ENV_FILE"
    mkdir -p "$(dirname "$target_env")"
    (umask 077 && touch "$target_env")
    chmod 600 "$target_env"
    if ! grep -qE "^${key}=(\"[^\"]*[^\"[:space:]][^\"]*\"|'[^']*[^'[:space:]][^']*'|[^\"'[:space:]]+)[[:space:]]*$" "$target_env" 2>/dev/null; then
        local secret="" chunk=""
        while [ "${#secret}" -lt "$length" ]; do
            chunk=$(dd if=/dev/urandom bs=256 count=1 2>/dev/null | LC_ALL=C tr -dc 'A-Za-z0-9')
            secret+="$chunk"
        done
        secret="${secret:0:$length}"
        if [ "${#secret}" -ne "$length" ]; then
            echo "❌ CRITICAL: Failed to generate ${length}-char secret for $key." >&2
            return 1
        fi
        sed -i "/^${key}=/d" "$target_env" 2>/dev/null || true
        echo "${key}=${secret}" >> "$target_env"
        echo "   🔑 Generating secret: $key"
    fi
}

ensure_echo_secrets() {
    ensure_echo_env_layout
    generate_secret "BW_DB_PASSWORD" 24
    generate_secret "SEARXNG_SECRET" 64
    generate_secret "ECHO_SSO_SECRET" 32
    generate_secret "N8N_ENCRYPTION_KEY" 64
    generate_secret "ECHO_VAULT_ENCRYPTION_KEY" 64
    generate_secret "ECHO_AUTH_ENCRYPTION_KEY" 64
    generate_secret "ECHO_BACKUP_ENCRYPTION_KEY" 64
    generate_secret "ECHO_AUDIT_HMAC_KEY" 64
    generate_secret "BW_API_TOKEN" 64
    generate_secret "WEBUI_SECRET_KEY" 64

    # Migration one-shot éventuelle (.owui-admin-secret -> ECHO_ADMIN_PASSWORD) puis purge du reliquat V5
    local target_env="${ENV_FILE:-$ECHO_ENV_FILE}"
    [ "$target_env" = "$ECHO_ENV_SYMLINK" ] && target_env="$ECHO_ENV_FILE"
    local admin_secret_file="$ECHO_SECRETS/.owui-admin-secret"
    if [ -s "$admin_secret_file" ] && ! grep -qE "^ECHO_ADMIN_PASSWORD=(\"[^\"]*[^\"[:space:]][^\"]*\"|'[^']*[^'[:space:]][^']*'|[^\"'[:space:]]+)[[:space:]]*$" "$target_env" 2>/dev/null; then
        local existing_admin_pwd
        existing_admin_pwd=$(tr -d '[:space:]' < "$admin_secret_file")
        sed -i "/^ECHO_ADMIN_PASSWORD=/d" "$target_env" 2>/dev/null || true
        echo "ECHO_ADMIN_PASSWORD=${existing_admin_pwd}" >> "$target_env"
    else
        generate_secret "ECHO_ADMIN_PASSWORD" 16
    fi
    rm -f "$admin_secret_file" 2>/dev/null || true

    if ! grep -qE '^OTEL_EXPORTER_OTLP_ENDPOINT=' "$target_env" 2>/dev/null; then
        echo 'OTEL_EXPORTER_OTLP_ENDPOINT=""' >> "$target_env"
    fi
    if ! grep -qE '^ECHO_LOG_FORMAT=' "$target_env" 2>/dev/null; then
        echo 'ECHO_LOG_FORMAT="json"' >> "$target_env"
    fi
    if ! grep -qE '^ECHO_MAX_USERS=' "$target_env" 2>/dev/null; then
        echo 'ECHO_MAX_USERS="0"' >> "$target_env"
    fi
}

# --- DÉTECTION ENVIRONNEMENT & MOTEUR DOCKER COMPOSE (SSOT) ---
is_wsl2() {
    grep -qiE "(microsoft|wsl)" /proc/version 2>/dev/null
}

is_systemd_active() {
    [ "$(ps -p 1 -o comm= 2>/dev/null)" = "systemd" ]
}

has_active_echo_domain() {
    local target_env="${1:-${ENV_FILE:-$ECHO_ENV_FILE}}"
    [ -f "$target_env" ] && [ -r "$target_env" ] || return 1
    local domain_val
    domain_val=$(grep -E '^ECHO_DOMAIN=' "$target_env" 2>/dev/null | tail -n 1 | cut -d '=' -f2- | tr -d "\"'[:space:]" || true)
    [ -n "$domain_val" ]
}

ECHO_COMPOSE_CMD=()
DOCKER_COMPOSE_CMD=""
init_echo_compose_cmd() {
    if docker compose version >/dev/null 2>&1; then
        ECHO_COMPOSE_CMD=("docker" "compose")
    elif command -v docker-compose >/dev/null 2>&1; then
        ECHO_COMPOSE_CMD=("docker-compose")
    else
        echo "❌ CRITICAL: Neither 'docker compose' (V2) nor 'docker-compose' (V1) is installed." >&2
        return 1
    fi
    DOCKER_COMPOSE_CMD="${ECHO_COMPOSE_CMD[*]}"
    export DOCKER_COMPOSE_CMD
}

echo_compose() {
    [ "${#ECHO_COMPOSE_CMD[@]}" -gt 0 ] || init_echo_compose_cmd
    "${ECHO_COMPOSE_CMD[@]}" "$@"
}

ECHO_COMPOSE_ARGS=()
build_echo_compose_args() {
    local target_env="${ENV_FILE:-$ECHO_ENV_FILE}"
    local bw_file="${BW_STACK_FILE:-$ECHO_CONFIG/bunkerweb-stack.yml}"
    local stack_file="${COMPOSE_FILE:-$ECHO_CONFIG/stack-echo.yml}"
    ECHO_COMPOSE_ARGS=()
    if [ -f "$target_env" ] && [ -r "$target_env" ]; then
        ECHO_COMPOSE_ARGS+=(--env-file "$target_env")
    fi
    if [ -f "$bw_file" ] && has_active_echo_domain "$target_env"; then
        ECHO_COMPOSE_ARGS+=(-f "$bw_file" -f "$stack_file")
    else
        ECHO_COMPOSE_ARGS+=(-f "$stack_file")
    fi
}

detect_echo_webui_port() {
    local compose_file="${1:-$ECHO_CONFIG/stack-echo.yml}"
    local port=""
    if [ -f "$compose_file" ]; then
        if command -v yq >/dev/null 2>&1; then
            port=$(yq '.services["echo-webui"].ports[0] // ""' "$compose_file" 2>/dev/null | tr -d "\"'[:space:]" | cut -d: -f1 || true)
        fi
        if [[ ! "$port" =~ ^[0-9]+$ ]]; then
            port=$(awk '
                /^  echo-webui:/ { in_svc=1; next }
                in_svc && /^  [a-zA-Z0-9_-]+:/ { in_svc=0 }
                in_svc && /^[[:space:]]*ports:/ { in_ports=1; next }
                in_ports && /^[[:space:]]*[a-zA-Z0-9_-]+:/ { in_ports=0 }
                in_ports && !/^[[:space:]]*#/ && match($0, /[0-9]+:[0-9]+/) {
                    s = substr($0, RSTART, RLENGTH)
                    sub(/:.*/, "", s)
                    print s
                    exit
                }
            ' "$compose_file" 2>/dev/null || true)
        fi
    fi
    [[ "$port" =~ ^[0-9]+$ ]] || port="3000"
    printf '%s' "$port"
}

compute_echo_detected_origins() {
    local compose_file="${1:-$ECHO_CONFIG/stack-echo.yml}"
    local owui_port
    owui_port=$(detect_echo_webui_port "$compose_file")
    local host_ips
    host_ips=$(hostname -I 2>/dev/null || ip -4 addr show 2>/dev/null | awk '/inet / && $2 !~ /^127\./ {sub(/\/.*/, "", $2); print $2}' || true)
    local origins=""
    local ip
    for ip in $host_ips; do
        if [ -z "$origins" ]; then
            origins="http://${ip}:${owui_port}"
        else
            origins="${origins};http://${ip}:${owui_port}"
        fi
    done
    export OWUI_PORT="$owui_port"
    export ECHO_DETECTED_ORIGINS="$origins"
}

restart_docker_daemon_and_wait() {
    if is_systemd_active && command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet docker; then
        systemctl restart docker
    elif command -v service >/dev/null 2>&1 && service docker status >/dev/null 2>&1; then
        service docker restart || true
    elif pgrep -x dockerd >/dev/null 2>&1; then
        pkill -TERM -x dockerd 2>/dev/null || true
        local w=0
        while pgrep -x dockerd >/dev/null 2>&1 && [ "$w" -lt 10 ]; do
            sleep 1
            w=$((w + 1))
        done
        nohup dockerd > /var/log/dockerd.log 2>&1 &
    fi
    local retries=30
    until docker info >/dev/null 2>&1; do
        retries=$((retries - 1))
        if [ "$retries" -le 0 ]; then
            echo "❌ CRITICAL: Docker daemon is not responding after restart." >&2
            return 1
        fi
        sleep 2
    done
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
        echo "# Generated by ECHO scripts for echo-coding-worker (gVisor cannot reach Docker embedded DNS 127.0.0.11)"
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
    # Self-healing if Docker created a directory instead of the expected file
    if [ -d "$target" ] && [ ! -L "$target" ]; then
        rm -rf "$target"
    fi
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
