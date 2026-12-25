#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-logs.sh
# VERSION : 6.54.1.1
# AUTEUR : Wilfried BARNAVON
# ==============================================================================
# ROLE : Suivre les journaux (logs) en temps réel de la stack ou d'un service
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.54.1.1: Support flag --pretty pour formatage lisible des logs JSON stdout.
# 6.37.0.1: Switched all CLI output and error messages to English.
# 6.18.15.1: Alignement sur init_echo_compose_cmd, build_echo_compose_args et echo_compose.
# 5.231.42.1: Passage explicite de --env-file "$ECHO_ENV_FILE" à docker compose pour supprimer les warnings de variables non définies.
# 5.231.39.1: Renommage de logs-echo.sh en echo-logs.sh.

ECHO_ROOT="/opt/ECHO"
GLOBALS_FILE="$ECHO_ROOT/echo-scripts/echo-globals.sh"
if [ -f "$GLOBALS_FILE" ]; then
    source "$GLOBALS_FILE"
else
    echo "❌ CRITICAL: Global file not found ($GLOBALS_FILE)." >&2
    exit 1
fi

export COMPOSE_PROJECT_NAME="echo"
init_echo_compose_cmd || exit 1
build_echo_compose_args

PRETTY=0
if [ "${1:-}" = "--pretty" ]; then
    PRETTY=1
    shift
fi

run_logs() {
    if [ $# -eq 0 ]; then
        echo "📜 Streaming logs for the entire ECHO stack (Ctrl+C to exit)..."
        echo_compose "${ECHO_COMPOSE_ARGS[@]}" logs -f --tail=100
    else
        echo "📜 Streaming logs for: $* (Ctrl+C to exit)..."
        echo_compose "${ECHO_COMPOSE_ARGS[@]}" logs -f --tail=100 "$@"
    fi
}

if [ "$PRETTY" -eq 1 ]; then
    if command -v jq >/dev/null 2>&1; then
        run_logs "$@" | jq -Rr 'fromjson? // .'
    else
        echo "⚠️  WARNING: 'jq' is not installed; streaming raw logs." >&2
        run_logs "$@"
    fi
else
    run_logs "$@"
fi
