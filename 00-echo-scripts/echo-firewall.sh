#!/bin/bash
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
# ==============================================================================
# SCRIPT : echo-firewall.sh
# VERSION : 7.0.0.1
# AUTEUR  : Wilfried BARNAVON
# ==============================================================================
# ROLE : PARE-FEU NETFILTER DYNAMIQUE (ECHO-INPUT, ECHO-DOCKER) & SERVICE SYSTEMD
# ==============================================================================
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Délégation systemctl restart/stop hors INVOCATION_ID pour synchroniser l'état active (exited) de echo-firewall.service.
# 6.56.1.1: Isolation Netfilter de br-echo-docker (echo-admin-manager:20 -> echo-socket-proxy:31 port 2375, sans sortie WAN).
# 6.37.0.1: Switched all CLI usage, error, and status messages to English.
# 6.29.0.1: Typage docker inspect --type=container et validation IPv4 stricte dans resolve_container_ip.
# 6.28.0.1: Isolation Netfilter de br-echo-client dans ECHO-INPUT et ECHO-DOCKER (echo-webui:100 -> echo-client:28 port 5000, sortie WAN autorisée).

set -euo pipefail

# --- INITIALISATION : CORE ECHO GLOBALS ---
GLOBALS_FILE="/opt/ECHO/echo-scripts/echo-globals.sh"
if [ ! -f "$GLOBALS_FILE" ]; then
    GLOBALS_FILE="$(dirname "$(readlink -f "$0")")/echo-globals.sh"
fi
if [ -f "$GLOBALS_FILE" ]; then
    # shellcheck source=/dev/null
    source "$GLOBALS_FILE"
else
    echo "❌ CRITICAL: Global file not found ($GLOBALS_FILE)." >&2
    exit 1
fi
# ------------------------------------------

DRY_RUN_MODE=""

usage() {
    cat <<'EOF'
Usage: echo-firewall.sh <start|stop|restart|status|--print-rules> [--mode=edge|standard]

Commands:
  start           Enable ECHO-INPUT / ECHO-DOCKER chains and install echo-firewall.service
  stop            Detach and delete ECHO-INPUT and ECHO-DOCKER chains
  restart         Run stop then start
  status          Display bridge-nf-call-iptables, systemd, and Netfilter chain status
  --print-rules   Print iptables-restore ruleset to stdout (dry-run; optional --mode=edge|standard)
EOF
}

write_file_if_changed() {
    local target_path="$1"
    local expected_content="$2"
    local mode="${3:-644}"
    local current_content=""

    if [ -f "$target_path" ]; then
        current_content=$(cat "$target_path" 2>/dev/null || true)
    fi
    if [ "$current_content" != "$expected_content" ]; then
        mkdir -p "$(dirname "$target_path")"
        printf '%s\n' "$expected_content" > "$target_path"
        chmod "$mode" "$target_path"
        return 0
    fi
    return 1
}

ensure_kernel_bridge_netfilter() {
    modprobe br_netfilter 2>/dev/null || true
    write_file_if_changed "/etc/modules-load.d/echo-br_netfilter.conf" "br_netfilter" 644 || true

    sysctl -w net.bridge.bridge-nf-call-iptables=1 >/dev/null 2>&1 || true
    write_file_if_changed "/etc/sysctl.d/99-echo-firewall.conf" "net.bridge.bridge-nf-call-iptables = 1" 644 || true
}

resolve_bridge_if() {
    local net="$1"
    local br=""

    if ! command -v docker >/dev/null 2>&1; then
        printf '%s' ""
        return 0
    fi

    br=$(docker network inspect -f '{{index .Options "com.docker.network.bridge.name"}}' "$net" 2>/dev/null || true)
    br="${br//$'\r'/}"
    br="${br//$'\n'/}"

    if [ -z "$br" ] || [ "$br" = "<no value>" ]; then
        local net_id=""
        net_id=$(docker network inspect -f '{{.Id}}' "$net" 2>/dev/null || true)
        net_id="${net_id//$'\r'/}"
        net_id="${net_id//$'\n'/}"
        if [ -n "$net_id" ] && [ "$net_id" != "<no value>" ]; then
            br="br-${net_id:0:12}"
        else
            br=""
        fi
    fi

    printf '%s' "$br"
}

resolve_container_ip() {
    local container="$1"
    local net="$2"
    local fallback_ip="$3"
    local ip=""

    if command -v docker >/dev/null 2>&1; then
        ip=$(docker inspect --type=container -f "{{with index .NetworkSettings.Networks \"$net\"}}{{.IPAddress}}{{end}}" "$container" 2>/dev/null || true)
        ip="${ip//$'\r'/}"
        ip="${ip//$'\n'/}"
    fi

    if [[ ! "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; then
        ip="$fallback_ip"
    fi

    printf '%s' "$ip"
}

is_edge_mode() {
    if [ "$DRY_RUN_MODE" = "edge" ]; then
        return 0
    elif [ "$DRY_RUN_MODE" = "standard" ]; then
        return 1
    fi
    has_active_echo_domain "$ECHO_ENV_FILE"
}

build_iptables_rules() {
    local main_prefix="${ECHO_NET_MAIN_PREFIX:-10.20.40}"
    local sandbox_prefix="${ECHO_NET_SANDBOX_PREFIX:-10.20.50}"
    local client_prefix="${ECHO_NET_CLIENT_PREFIX:-10.20.60}"
    local am_docker_prefix="${ECHO_NET_AM_DOCKER_PREFIX:-10.20.70}"
    local bw_universe_prefix="${ECHO_NET_BW_UNIVERSE_PREFIX:-10.20.30}"

    local BR_MAIN BR_SANDBOX BR_CLIENT BR_AM_DOCKER BR_BW_UNIVERSE BR_BW_DOCKER
    BR_MAIN=$(resolve_bridge_if "echo-network")
    BR_SANDBOX=$(resolve_bridge_if "echo-sandbox")
    BR_CLIENT=$(resolve_bridge_if "echo-client")
    BR_AM_DOCKER=$(resolve_bridge_if "echo-am-docker")
    BR_BW_UNIVERSE=$(resolve_bridge_if "bw-universe")
    BR_BW_DOCKER=$(resolve_bridge_if "bw-docker")

    local IP_ADMIN_MAIN IP_WEBUI_MAIN IP_BW_UNIVERSE IP_BW_MAIN IP_WEBUI_SANDBOX IP_CODING_SANDBOX IP_WEBUI_CLIENT IP_CLIENT_WORKER IP_ADMIN_AM IP_PROXY_AM
    IP_ADMIN_MAIN=$(resolve_container_ip "echo-admin-manager" "echo-network" "${main_prefix}.20")
    IP_WEBUI_MAIN=$(resolve_container_ip "echo-webui" "echo-network" "${main_prefix}.100")
    IP_BW_UNIVERSE=$(resolve_container_ip "bunkerweb" "bw-universe" "${bw_universe_prefix}.2")
    IP_BW_MAIN=$(resolve_container_ip "bunkerweb" "echo-network" "${main_prefix}.200")
    IP_WEBUI_SANDBOX=$(resolve_container_ip "echo-webui" "echo-sandbox" "${sandbox_prefix}.100")
    IP_CODING_SANDBOX=$(resolve_container_ip "echo-coding-worker" "echo-sandbox" "${sandbox_prefix}.21")
    IP_WEBUI_CLIENT=$(resolve_container_ip "echo-webui" "echo-client" "${client_prefix}.100")
    IP_CLIENT_WORKER=$(resolve_container_ip "echo-client" "echo-client" "${client_prefix}.28")
    IP_ADMIN_AM=$(resolve_container_ip "echo-admin-manager" "echo-am-docker" "${am_docker_prefix}.20")
    IP_PROXY_AM=$(resolve_container_ip "echo-socket-proxy" "echo-am-docker" "${am_docker_prefix}.31")

    echo "*filter"
    echo ":ECHO-INPUT - [0:0]"
    echo ":ECHO-DOCKER - [0:0]"
    echo "-F ECHO-INPUT"
    echo "-F ECHO-DOCKER"

    # --- ECHO-INPUT ---
    echo "-A ECHO-INPUT -i lo -j ACCEPT"
    echo "-A ECHO-INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"
    echo "-A ECHO-INPUT -p icmp -m limit --limit 10/sec --limit-burst 20 -j ACCEPT"

    local br
    for br in "$BR_SANDBOX" "$BR_CLIENT" "$BR_AM_DOCKER" "$BR_BW_UNIVERSE" "$BR_BW_DOCKER"; do
        if [ -n "$br" ]; then
            echo "-A ECHO-INPUT -i $br -j DROP"
        fi
    done

    if [ -n "$BR_MAIN" ]; then
        echo "-A ECHO-INPUT -i $BR_MAIN -s $IP_ADMIN_MAIN -p tcp --dport 22 -j ACCEPT"
        echo "-A ECHO-INPUT -i $BR_MAIN -j DROP"
    fi

    echo "-A ECHO-INPUT -i docker0 -j DROP"
    echo "-A ECHO-INPUT ! -i br-+ -p tcp --dport 22 -j ACCEPT"
    echo "-A ECHO-INPUT ! -i br-+ -p udp --dport 68 -j ACCEPT"
    echo "-A ECHO-INPUT -j DROP"

    # --- ECHO-DOCKER ---
    echo "-A ECHO-DOCKER -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT"

    if is_edge_mode; then
        echo "-A ECHO-DOCKER ! -i br-+ -d $IP_BW_UNIVERSE -p tcp -m multiport --dports 8080,8443 -j ACCEPT"
        echo "-A ECHO-DOCKER ! -i br-+ -d $IP_BW_MAIN -p tcp -m multiport --dports 8080,8443 -j ACCEPT"
        echo "-A ECHO-DOCKER ! -i br-+ -d $IP_WEBUI_MAIN -p tcp --dport 8020:8024 -j ACCEPT"
    else
        echo "-A ECHO-DOCKER ! -i br-+ -d $IP_WEBUI_MAIN -p tcp --dport 8080 -j ACCEPT"
        echo "-A ECHO-DOCKER ! -i br-+ -d $IP_WEBUI_MAIN -p tcp --dport 8020:8024 -j ACCEPT"
        echo "-A ECHO-DOCKER ! -i br-+ -d $IP_ADMIN_MAIN -p tcp --dport 3001 -j ACCEPT"
    fi

    # Fermeture par défaut de l'entrée externe vers tous les bridges Docker
    echo "-A ECHO-DOCKER ! -i br-+ -o br-+ -j DROP"
    echo "-A ECHO-DOCKER ! -i br-+ -o docker0 -j DROP"

    # Cloisonnement br-echo-sandbox : liste blanche stricte puis DROP global
    if [ -n "$BR_SANDBOX" ]; then
        echo "-A ECHO-DOCKER -i $BR_SANDBOX -s $IP_WEBUI_SANDBOX -d $IP_CODING_SANDBOX -p tcp --dport 5000 -j ACCEPT"
        echo "-A ECHO-DOCKER -i $BR_SANDBOX -s $IP_CODING_SANDBOX -d $IP_WEBUI_SANDBOX -p tcp --dport 8080 -j ACCEPT"
        echo "-A ECHO-DOCKER -i $BR_SANDBOX -d 169.254.0.0/16 -j DROP"
        echo "-A ECHO-DOCKER -i $BR_SANDBOX -d 127.0.0.0/8 -j DROP"
        echo "-A ECHO-DOCKER -i $BR_SANDBOX -o docker0 -j DROP"
        echo "-A ECHO-DOCKER -i $BR_SANDBOX ! -o br-+ -j ACCEPT"
        echo "-A ECHO-DOCKER -i $BR_SANDBOX -j DROP"
    fi

    # Cloisonnement br-echo-client : liste blanche stricte puis DROP global
    if [ -n "$BR_CLIENT" ]; then
        echo "-A ECHO-DOCKER -i $BR_CLIENT -s $IP_WEBUI_CLIENT -d $IP_CLIENT_WORKER -p tcp --dport 5000 -j ACCEPT"
        echo "-A ECHO-DOCKER -i $BR_CLIENT -d 169.254.0.0/16 -j DROP"
        echo "-A ECHO-DOCKER -i $BR_CLIENT -d 127.0.0.0/8 -j DROP"
        echo "-A ECHO-DOCKER -i $BR_CLIENT -o docker0 -j DROP"
        echo "-A ECHO-DOCKER -i $BR_CLIENT ! -o br-+ -j ACCEPT"
        echo "-A ECHO-DOCKER -i $BR_CLIENT -j DROP"
    fi

    # Cloisonnement br-echo-docker : liste blanche stricte sans sortie WAN
    if [ -n "$BR_AM_DOCKER" ]; then
        echo "-A ECHO-DOCKER -i $BR_AM_DOCKER -s $IP_ADMIN_AM -d $IP_PROXY_AM -p tcp --dport 2375 -j ACCEPT"
        echo "-A ECHO-DOCKER -i $BR_AM_DOCKER -j DROP"
    fi

    # Garde globale anti-metadata
    echo "-A ECHO-DOCKER -d 169.254.0.0/16 -j DROP"
    echo "-A ECHO-DOCKER -j RETURN"
    echo "COMMIT"
}

ensure_hook_pos1() {
    local parent="$1"
    local target="$2"

    iptables -L "$parent" -n >/dev/null 2>&1 || iptables -N "$parent"

    local first_rule count
    first_rule=$(iptables -S "$parent" 2>/dev/null | grep -E "^-A ${parent} " | head -n 1 || true)
    count=$(iptables -S "$parent" 2>/dev/null | grep -cE "^-A ${parent} -j ${target}$" || true)

    if [ "$first_rule" = "-A ${parent} -j ${target}" ] && [ "$count" -eq 1 ]; then
        return 0
    fi

    while iptables -D "$parent" -j "$target" 2>/dev/null; do :; done
    iptables -I "$parent" 1 -j "$target"
}

detach_and_delete_chain() {
    local parent="$1"
    local target="$2"

    while iptables -D "$parent" -j "$target" 2>/dev/null; do :; done
    if iptables -L "$target" -n >/dev/null 2>&1; then
        iptables -F "$target" 2>/dev/null || true
        iptables -X "$target" 2>/dev/null || true
    fi
}

ensure_systemd_service() {
    if ! is_systemd_active || ! command -v systemctl >/dev/null 2>&1; then
        return 0
    fi

    local service_path="/etc/systemd/system/echo-firewall.service"
    local unit_content
    unit_content="[Unit]
Description=ECHO Netfilter Firewall (ECHO-INPUT & ECHO-DOCKER)
After=network-online.target docker.service
Wants=network-online.target
Requires=docker.service
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/opt/ECHO/echo-scripts/echo-firewall.sh start
ExecStop=/opt/ECHO/echo-scripts/echo-firewall.sh stop
ExecReload=/opt/ECHO/echo-scripts/echo-firewall.sh restart

[Install]
WantedBy=multi-user.target"

    if write_file_if_changed "$service_path" "$unit_content" 644; then
        systemctl daemon-reload
    fi

    if ! systemctl is-enabled --quiet echo-firewall.service 2>/dev/null; then
        systemctl enable echo-firewall.service
    fi
}

start_firewall() {
    if ! command -v iptables >/dev/null 2>&1 || ! command -v iptables-restore >/dev/null 2>&1; then
        echo "❌ CRITICAL: iptables / iptables-restore not found." >&2
        return 1
    fi

    if [ -z "${INVOCATION_ID:-}" ] && is_systemd_active && command -v systemctl >/dev/null 2>&1; then
        ensure_systemd_service
        systemctl restart echo-firewall.service
        return 0
    fi

    ensure_kernel_bridge_netfilter
    build_iptables_rules | iptables-restore --noflush
    ensure_hook_pos1 "INPUT" "ECHO-INPUT"
    ensure_hook_pos1 "DOCKER-USER" "ECHO-DOCKER"
    ensure_systemd_service
}

stop_firewall() {
    if ! command -v iptables >/dev/null 2>&1; then
        echo "❌ CRITICAL: iptables not found." >&2
        return 1
    fi

    if [ -z "${INVOCATION_ID:-}" ] && is_systemd_active && command -v systemctl >/dev/null 2>&1 \
        && systemctl is-active --quiet echo-firewall.service 2>/dev/null; then
        systemctl stop echo-firewall.service
        return 0
    fi

    detach_and_delete_chain "INPUT" "ECHO-INPUT"
    detach_and_delete_chain "DOCKER-USER" "ECHO-DOCKER"
}

status_firewall() {
    echo "=== ECHO Firewall Status ==="
    local nf_call="unavailable"
    if [ -r /proc/sys/net/bridge/bridge-nf-call-iptables ]; then
        nf_call=$(cat /proc/sys/net/bridge/bridge-nf-call-iptables 2>/dev/null || echo "unknown")
    fi
    echo "net.bridge.bridge-nf-call-iptables = ${nf_call}"

    if is_systemd_active && command -v systemctl >/dev/null 2>&1; then
        local svc_enabled svc_active
        svc_enabled=$(systemctl is-enabled echo-firewall.service 2>/dev/null || echo "disabled")
        svc_active=$(systemctl is-active echo-firewall.service 2>/dev/null || echo "inactive")
        echo "systemd (echo-firewall.service): enabled=${svc_enabled}, active=${svc_active}"
    else
        echo "systemd (echo-firewall.service): unavailable (non-systemd environment)"
    fi

    echo ""
    echo "--- Hook INPUT ---"
    iptables -S INPUT 2>/dev/null | grep -E "ECHO-INPUT" || echo "(absent)"
    echo "--- Chain ECHO-INPUT ---"
    iptables -L ECHO-INPUT -n -v --line-numbers 2>/dev/null || echo "(absent)"

    echo ""
    echo "--- Hook DOCKER-USER ---"
    iptables -S DOCKER-USER 2>/dev/null | grep -E "ECHO-DOCKER" || echo "(absent)"
    echo "--- Chain ECHO-DOCKER ---"
    iptables -L ECHO-DOCKER -n -v --line-numbers 2>/dev/null || echo "(absent)"
}

main() {
    local action=""

    while [ "$#" -gt 0 ]; do
        case "$1" in
            start|stop|restart|status|--print-rules)
                if [ -n "$action" ]; then
                    echo "❌ Error: multiple actions not supported ('$action' and '$1')." >&2
                    usage >&2
                    return 1
                fi
                action="$1"
                ;;
            --mode=*)
                DRY_RUN_MODE="${1#--mode=}"
                ;;
            --mode)
                shift
                if [ "$#" -eq 0 ]; then
                    echo "❌ Error: --mode requires a value (edge|standard)." >&2
                    return 1
                fi
                DRY_RUN_MODE="$1"
                ;;
            -h|--help)
                usage
                return 0
                ;;
            *)
                echo "❌ Error: unknown argument '$1'." >&2
                usage >&2
                return 1
                ;;
        esac
        shift
    done

    if [ -z "$action" ]; then
        usage >&2
        return 1
    fi

    if [ -n "$DRY_RUN_MODE" ]; then
        if [ "$DRY_RUN_MODE" != "edge" ] && [ "$DRY_RUN_MODE" != "standard" ]; then
            echo "❌ Error: invalid --mode value ('$DRY_RUN_MODE', expected: edge|standard)." >&2
            return 1
        fi
        if [ "$action" != "--print-rules" ]; then
            echo "❌ Error: --mode is restricted to --print-rules dry-run." >&2
            return 1
        fi
    fi

    case "$action" in
        start|stop|restart|status)
            if [ "$EUID" -ne 0 ]; then
                echo "❌ Root execution required (sudo)." >&2
                return 1
            fi
            ;;
    esac

    case "$action" in
        start)
            start_firewall
            ;;
        stop)
            stop_firewall
            ;;
        restart)
            stop_firewall
            start_firewall
            ;;
        status)
            status_firewall
            ;;
        --print-rules)
            build_iptables_rules
            ;;
    esac
}

main "$@"
