#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-set-otel-exp.sh
# VERSION : 6.54.1.1
# AUTEUR : Wilfried BARNAVON
# ROLE : Configure or disable the OpenTelemetry OTLP exporter endpoint
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.54.1.1: Création du script de configuration OTLP (OTEL_EXPORTER_OTLP_ENDPOINT) et redémarrage ciblé.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GLOBALS_FILE="/opt/ECHO/echo-scripts/echo-globals.sh"
if [ ! -f "$GLOBALS_FILE" ]; then
    GLOBALS_FILE="$SCRIPT_DIR/echo-globals.sh"
fi

if [ -f "$GLOBALS_FILE" ]; then
    # shellcheck source=echo-globals.sh
    source "$GLOBALS_FILE"
else
    echo "❌ CRITICAL: Global file not found ($GLOBALS_FILE)." >&2
    exit 1
fi

show_usage() {
    cat <<'EOF'
Usage: echo-set-otel-exp.sh [OPTIONS] [<url>]

Configure or disable the OpenTelemetry OTLP exporter endpoint (OTEL_EXPORTER_OTLP_ENDPOINT).

Options:
  --status       Show the current OTEL_EXPORTER_OTLP_ENDPOINT configuration and exit
  --disable      Disable OTLP export by setting OTEL_EXPORTER_OTLP_ENDPOINT=""
  --no-restart   Update the environment file without recreating echo-webui
  -h, --help     Show this help message and exit

Arguments:
  <url>          OTLP endpoint URL matching ^https?://[^[:space:]"']+$ or "" to disable.
                 If omitted (without --status or --disable), runs in interactive mode.
EOF
}

resolve_target_env() {
    if [ -z "${ENV_FILE:-}" ]; then
        ensure_echo_env_layout
        target_env="$ECHO_ENV_FILE"
    else
        local default_env="${ECHO_ENV_FILE:-$ECHO_ROOT/.secrets/.env}"
        local default_symlink="${ECHO_ENV_SYMLINK:-$ECHO_ROOT/.env}"
        target_env="$ENV_FILE"
        if [ "$target_env" = "$default_symlink" ] || { [ -L "$target_env" ] && [ "$target_env" -ef "$default_env" ]; }; then
            target_env="$default_env"
        fi
        mkdir -p "$(dirname "$target_env")"
        if [ ! -f "$target_env" ]; then
            (umask 077 && touch "$target_env")
            chmod 600 "$target_env"
        fi
    fi
}

get_current_otel_endpoint() {
    local raw=""
    if [ -f "$target_env" ]; then
        raw=$(grep -E '^OTEL_EXPORTER_OTLP_ENDPOINT=' "$target_env" 2>/dev/null | tail -n 1 | cut -d '=' -f 2-)
    fi
    raw="${raw%$'\r'}"
    raw="${raw#\"}"
    raw="${raw%\"}"
    raw="${raw#\'}"
    raw="${raw%\'}"
    printf '%s' "$raw"
}

validate_otel_url() {
    local url="$1"
    local url_regex='^https?://[^[:space:]"'\'']+$'
    if [ -n "$url" ] && ! [[ "$url" =~ $url_regex ]]; then
        echo "❌ Error: Invalid OTLP endpoint URL '$url'. Expected empty string or http(s)://..." >&2
        exit 1
    fi
}

update_otel_env() {
    local val="$1"
    local env_dir tmp_file
    env_dir="$(dirname "$target_env")"
    tmp_file="$(umask 077 && mktemp "${env_dir}/.env.otel.XXXXXX")" || exit 1
    if [ -f "$target_env" ]; then
        grep -vE '^OTEL_EXPORTER_OTLP_ENDPOINT=' "$target_env" > "$tmp_file" || true
    fi
    printf 'OTEL_EXPORTER_OTLP_ENDPOINT="%s"\n' "$val" >> "$tmp_file"
    chmod 600 "$tmp_file"
    mv -f "$tmp_file" "$target_env"
    chmod 600 "$target_env"
}

ACTION="set"
NO_RESTART=0
HAS_ARG=0
NEW_URL=""

while [ $# -gt 0 ]; do
    case "$1" in
        -h|--help)
            show_usage
            exit 0
            ;;
        --status)
            ACTION="status"
            shift
            ;;
        --disable)
            if [ "$ACTION" = "status" ]; then
                echo "❌ Error: --status and --disable cannot be combined." >&2
                exit 1
            fi
            ACTION="disable"
            NEW_URL=""
            shift
            ;;
        --no-restart)
            NO_RESTART=1
            shift
            ;;
        --)
            shift
            if [ $# -gt 1 ]; then
                echo "❌ Error: Too many arguments." >&2
                exit 1
            elif [ $# -eq 1 ]; then
                if [ "$HAS_ARG" -eq 1 ]; then
                    echo "❌ Error: Too many arguments." >&2
                    exit 1
                fi
                NEW_URL="$1"
                HAS_ARG=1
            fi
            break
            ;;
        -*)
            echo "❌ Error: Unknown option '$1'. Use --help for usage." >&2
            exit 1
            ;;
        *)
            if [ "$HAS_ARG" -eq 1 ]; then
                echo "❌ Error: Too many arguments." >&2
                exit 1
            fi
            NEW_URL="$1"
            HAS_ARG=1
            shift
            ;;
    esac
done

if [ "$ACTION" = "status" ] && [ "$HAS_ARG" -eq 1 ]; then
    echo "❌ Error: --status does not accept a URL argument." >&2
    exit 1
fi

if [ "$ACTION" = "disable" ] && [ "$HAS_ARG" -eq 1 ]; then
    echo "❌ Error: --disable does not accept a URL argument." >&2
    exit 1
fi

target_env=""
resolve_target_env
current_url="$(get_current_otel_endpoint)"

if [ "$ACTION" = "status" ]; then
    if [ -z "$current_url" ]; then
        echo "OTEL_EXPORTER_OTLP_ENDPOINT: DISABLED (empty)"
    else
        echo "OTEL_EXPORTER_OTLP_ENDPOINT: $current_url"
    fi
    exit 0
fi

if [ "$ACTION" = "set" ] && [ "$HAS_ARG" -eq 0 ]; then
    if [ -z "$current_url" ]; then
        echo "Current OTLP endpoint: DISABLED (empty)"
    else
        echo "Current OTLP endpoint: $current_url"
    fi
    read -r -p "Enter OTLP endpoint URL (empty to disable): " NEW_URL
fi

validate_otel_url "$NEW_URL"
update_otel_env "$NEW_URL"

if [ -z "$NEW_URL" ]; then
    echo "✅ OTEL_EXPORTER_OTLP_ENDPOINT disabled in $target_env."
else
    echo "✅ OTEL_EXPORTER_OTLP_ENDPOINT set to '$NEW_URL' in $target_env."
fi

if [ "$NO_RESTART" -eq 0 ]; then
    export COMPOSE_PROJECT_NAME="echo"
    init_echo_compose_cmd || exit 1
    build_echo_compose_args
    echo "🔄 Recreating echo-webui to apply changes..."
    echo_compose "${ECHO_COMPOSE_ARGS[@]}" up -d --no-deps --force-recreate echo-webui
fi
