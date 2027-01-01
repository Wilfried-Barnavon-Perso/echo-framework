#!/bin/bash
# Test fonctionnel automatisé hors-production pour 00-echo-scripts/echo-firewall.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
TARGET_SCRIPT="$REPO_ROOT/00-echo-scripts/echo-firewall.sh"

TMP_BIN="$(mktemp -d)"
trap 'rm -rf "$TMP_BIN"' EXIT

# --- Mock docker ---
cat > "$TMP_BIN/docker" <<'EOF'
#!/bin/bash
cmd="${1:-}"
shift || true

if [ "$cmd" = "network" ] && [ "${1:-}" = "inspect" ]; then
    shift
    fmt=""
    if [ "${1:-}" = "-f" ]; then
        fmt="$2"
        shift 2
    fi
    net="${1:-}"
    if [[ "$fmt" == *"com.docker.network.bridge.name"* ]]; then
        case "$net" in
            echo-network) echo "br-echo-net" ;;
            echo-sandbox) echo "br-echo-sandbox" ;;
            echo-client)  echo "br-echo-client" ;;
            echo-am-docker) echo "br-echo-docker" ;;
            bw-universe)  echo "<no value>" ;;
            bw-docker)    echo "<no value>" ;;
            *)            echo "" ;;
        esac
        exit 0
    elif [[ "$fmt" == *"{{.Id}}"* ]]; then
        case "$net" in
            bw-universe) echo "abcdef1234567890fedcba0987654321abcdef1234567890fedcba0987654321" ;;
            bw-docker)   echo "11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff" ;;
            *)           echo "" ;;
        esac
        exit 0
    fi
    exit 1
elif [ "$cmd" = "inspect" ]; then
    fmt=""
    type_flag=""
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --type=*) type_flag="$1"; shift ;;
            -f)       fmt="$2"; shift 2 ;;
            *)        break ;;
        esac
    done
    if [ "$type_flag" != "--type=container" ]; then
        exit 1
    fi
    container="${1:-}"
    case "$container|$fmt" in
        *'echo-admin-manager'*'echo-network'*) echo "10.20.40.20" ;;
        *'echo-webui'*'echo-network'*)         echo "10.20.40.100" ;;
        *'bunkerweb'*'bw-universe'*)           echo "10.20.30.2" ;;
        *'bunkerweb'*'echo-network'*)          echo "10.20.40.200" ;;
        *'echo-webui'*'echo-sandbox'*)         echo "10.20.50.100" ;;
        *'echo-coding-worker'*'echo-sandbox'*) echo "10.20.50.21" ;;
        *'echo-webui'*'echo-client'*)          echo "10.20.60.100" ;;
        *'echo-client'*'echo-client'*)         echo "${MOCK_ECHO_CLIENT_IP:-10.20.60.28}" ;;
        *'echo-admin-manager'*'echo-am-docker'*) echo "10.20.70.20" ;;
        *'echo-socket-proxy'*'echo-am-docker'*)  echo "10.20.70.31" ;;
        *)                                     echo "" ;;
    esac
    exit 0
fi
exit 1
EOF
chmod +x "$TMP_BIN/docker"

export PATH="$TMP_BIN:$PATH"

PASS_COUNT=0
FAIL_COUNT=0

assert_contains() {
    local haystack="$1"
    local needle="$2"
    local label="$3"
    if grep -Fq -- "$needle" <<< "$haystack"; then
        echo "[PASS] $label"
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "[FAIL] $label (attendu: '$needle')" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

assert_not_contains() {
    local haystack="$1"
    local needle="$2"
    local label="$3"
    if ! grep -Fq -- "$needle" <<< "$haystack"; then
        echo "[PASS] $label"
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "[FAIL] $label (interdit mais present: '$needle')" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

assert_order() {
    local haystack="$1"
    local first="$2"
    local second="$3"
    local label="$4"
    local line1 line2
    line1=$(grep -nFm1 -- "$first" <<< "$haystack" | cut -d: -f1 || true)
    line2=$(grep -nFm1 -- "$second" <<< "$haystack" | cut -d: -f1 || true)
    if [ -n "$line1" ] && [ -n "$line2" ] && [ "$line1" -lt "$line2" ]; then
        echo "[PASS] $label (L$line1 < L$line2)"
        PASS_COUNT=$((PASS_COUNT + 1))
    else
        echo "[FAIL] $label (ordre attendu '$first' avant '$second', lignes: '${line1:-none}' vs '${line2:-none}')" >&2
        FAIL_COUNT=$((FAIL_COUNT + 1))
    fi
}

echo "=== 1. Dry-run --mode=edge ==="
RULES_EDGE=$(bash "$TARGET_SCRIPT" --print-rules --mode=edge)

assert_contains "$RULES_EDGE" "*filter" "edge: entete *filter"
assert_contains "$RULES_EDGE" "COMMIT" "edge: pied COMMIT"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER ! -i br-+ -d 10.20.30.2 -p tcp -m multiport --dports 8080,8443 -j ACCEPT" "edge: bunkerweb bw-universe 8080,8443"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER ! -i br-+ -d 10.20.40.200 -p tcp -m multiport --dports 8080,8443 -j ACCEPT" "edge: bunkerweb echo-network 8080,8443"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER ! -i br-+ -d 10.20.40.100 -p tcp --dport 8020:8024 -j ACCEPT" "edge: echo-webui MCP 8020:8024"
assert_not_contains "$RULES_EDGE" "--dport 3000" "edge: pas d'ouverture 3000"
assert_not_contains "$RULES_EDGE" "--dport 3001" "edge: pas d'ouverture 3001"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER ! -i br-+ -o br-+ -j DROP" "edge: drop externe vers bridges"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER ! -i br-+ -o docker0 -j DROP" "edge: drop externe vers docker0"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -d 169.254.0.0/16 -j DROP" "edge: garde globale anti-metadata 169.254.0.0/16"
assert_order "$RULES_EDGE" "8020:8024 -j ACCEPT" "-A ECHO-DOCKER ! -i br-+ -o br-+ -j DROP" "edge: ACCEPT 8020:8024 avant DROP externe"

echo "=== 2. Dry-run --mode=standard ==="
RULES_STD=$(bash "$TARGET_SCRIPT" --print-rules --mode=standard)

assert_contains "$RULES_STD" "-A ECHO-DOCKER ! -i br-+ -d 10.20.40.100 -p tcp --dport 8080 -j ACCEPT" "standard: echo-webui 8080"
assert_contains "$RULES_STD" "-A ECHO-DOCKER ! -i br-+ -d 10.20.40.100 -p tcp --dport 8020:8024 -j ACCEPT" "standard: echo-webui MCP 8020:8024"
assert_contains "$RULES_STD" "-A ECHO-DOCKER ! -i br-+ -d 10.20.40.20 -p tcp --dport 3001 -j ACCEPT" "standard: echo-admin-manager 3001"
assert_contains "$RULES_STD" "-A ECHO-DOCKER ! -i br-+ -o br-+ -j DROP" "standard: drop externe vers bridges"
assert_order "$RULES_STD" "--dport 3001 -j ACCEPT" "-A ECHO-DOCKER ! -i br-+ -o br-+ -j DROP" "standard: ACCEPT 3001 avant DROP externe"

echo "=== 3. Cloisonnement br-echo-sandbox & bridges dynamiques ==="
assert_contains "$RULES_EDGE" "-A ECHO-INPUT -i br-abcdef123456 -j DROP" "bw-universe bridge resolu via Id (br-abcdef123456)"
assert_contains "$RULES_EDGE" "-A ECHO-INPUT -i br-112233445566 -j DROP" "bw-docker bridge resolu via Id (br-112233445566)"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -s 10.20.50.100 -d 10.20.50.21 -p tcp --dport 5000 -j ACCEPT" "sandbox: .100 -> .21:5000"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -s 10.20.50.21 -d 10.20.50.100 -p tcp --dport 8080 -j ACCEPT" "sandbox: .21 -> .100:8080"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -d 169.254.0.0/16 -j DROP" "sandbox: block link-local 169.254.0.0/16"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -d 127.0.0.0/8 -j DROP" "sandbox: block loopback 127.0.0.0/8"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -o docker0 -j DROP" "sandbox: block docker0"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox ! -o br-+ -j ACCEPT" "sandbox: allow egress non-bridge"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -j DROP" "sandbox: final DROP"
assert_order "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox ! -o br-+ -j ACCEPT" "-A ECHO-DOCKER -i br-echo-sandbox -j DROP" "sandbox: egress avant final DROP"
assert_order "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-sandbox -o docker0 -j DROP" "-A ECHO-DOCKER -i br-echo-sandbox ! -o br-+ -j ACCEPT" "sandbox: block docker0 avant allow egress"

echo "=== 3b. Cloisonnement br-echo-client ==="
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -s 10.20.60.100 -d 10.20.60.28 -p tcp --dport 5000 -j ACCEPT" "client: .100 -> .28:5000"
assert_not_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -s 10.20.60.28 -d 10.20.60.100 -p tcp --dport 8080 -j ACCEPT" "client: pas de flux retour .28 -> .100:8080"
if ! grep -Eq -- "^-A ECHO-DOCKER -i br-echo-client .*--dport 8080\\b" <<< "$RULES_EDGE"; then
    echo "[PASS] client: aucun flux vers 8080 sur br-echo-client"
    PASS_COUNT=$((PASS_COUNT + 1))
else
    echo "[FAIL] client: flux 8080 interdit mais present sur br-echo-client" >&2
    FAIL_COUNT=$((FAIL_COUNT + 1))
fi
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -d 169.254.0.0/16 -j DROP" "client: block link-local 169.254.0.0/16"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -d 127.0.0.0/8 -j DROP" "client: block loopback 127.0.0.0/8"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -o docker0 -j DROP" "client: block docker0"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client ! -o br-+ -j ACCEPT" "client: allow egress non-bridge"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -j DROP" "client: final DROP"
assert_order "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client -o docker0 -j DROP" "-A ECHO-DOCKER -i br-echo-client ! -o br-+ -j ACCEPT" "client: block docker0 avant allow egress"
assert_order "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-client ! -o br-+ -j ACCEPT" "-A ECHO-DOCKER -i br-echo-client -j DROP" "client: egress avant final DROP"

echo "=== 3c. Cloisonnement br-echo-docker ==="
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-docker -s 10.20.70.20 -d 10.20.70.31 -p tcp --dport 2375 -j ACCEPT" "am-docker: .20 -> .31:2375"
assert_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-docker -j DROP" "am-docker: final DROP"
assert_order "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-docker -s 10.20.70.20 -d 10.20.70.31 -p tcp --dport 2375 -j ACCEPT" "-A ECHO-DOCKER -i br-echo-docker -j DROP" "am-docker: ACCEPT avant final DROP"
assert_not_contains "$RULES_EDGE" "-A ECHO-DOCKER -i br-echo-docker ! -o br-+ -j ACCEPT" "am-docker: aucune sortie WAN"

echo "=== 4. Chaine ECHO-INPUT ==="
assert_contains "$RULES_STD" "-A ECHO-INPUT -i lo -j ACCEPT" "ECHO-INPUT: lo ACCEPT"
assert_contains "$RULES_STD" "-A ECHO-INPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT" "ECHO-INPUT: ESTABLISHED,RELATED ACCEPT"
assert_contains "$RULES_STD" "-A ECHO-INPUT -p icmp -m limit --limit 10/sec --limit-burst 20 -j ACCEPT" "ECHO-INPUT: icmp rate-limited ACCEPT"
assert_contains "$RULES_STD" "-A ECHO-INPUT -i docker0 -j DROP" "ECHO-INPUT: drop docker0"
assert_contains "$RULES_STD" "-A ECHO-INPUT -i br-echo-sandbox -j DROP" "ECHO-INPUT: drop br-echo-sandbox"
assert_contains "$RULES_STD" "-A ECHO-INPUT -i br-echo-client -j DROP" "ECHO-INPUT: drop br-echo-client"
assert_contains "$RULES_STD" "-A ECHO-INPUT -i br-echo-docker -j DROP" "ECHO-INPUT: drop br-echo-docker"
assert_contains "$RULES_STD" "-A ECHO-INPUT -i br-echo-net -s 10.20.40.20 -p tcp --dport 22 -j ACCEPT" "ECHO-INPUT: exception echo-admin-manager -> 22"
assert_contains "$RULES_STD" "-A ECHO-INPUT -i br-echo-net -j DROP" "ECHO-INPUT: drop br-echo-net apres exception"
assert_order "$RULES_STD" "-A ECHO-INPUT -i br-echo-net -s 10.20.40.20 -p tcp --dport 22 -j ACCEPT" "-A ECHO-INPUT -i br-echo-net -j DROP" "ECHO-INPUT: exception SSH avant DROP br-echo-net"
assert_contains "$RULES_STD" "-A ECHO-INPUT ! -i br-+ -p tcp --dport 22 -j ACCEPT" "ECHO-INPUT: SSH externe 22"
assert_contains "$RULES_STD" "-A ECHO-INPUT ! -i br-+ -p udp --dport 68 -j ACCEPT" "ECHO-INPUT: DHCP externe 68"
assert_contains "$RULES_STD" "-A ECHO-INPUT -j DROP" "ECHO-INPUT: DROP final"
assert_order "$RULES_STD" "-A ECHO-INPUT ! -i br-+ -p udp --dport 68 -j ACCEPT" "-A ECHO-INPUT -j DROP" "ECHO-INPUT: DHCP avant DROP final"

echo "=== 5. CLI --help, erreurs d'arguments et verification root ==="
if bash "$TARGET_SCRIPT" --help >/dev/null 2>&1; then
    echo "[PASS] --help retourne 0"
    PASS_COUNT=$((PASS_COUNT + 1))
else
    echo "[FAIL] --help devrait retourner 0" >&2
    FAIL_COUNT=$((FAIL_COUNT + 1))
fi

set +e
err_arg=$(bash "$TARGET_SCRIPT" --unknown-flag 2>&1)
rc_arg=$?
set -e
if [ "$rc_arg" -ne 0 ]; then
    echo "[PASS] argument invalide retourne != 0 (rc=$rc_arg)"
    PASS_COUNT=$((PASS_COUNT + 1))
else
    echo "[FAIL] argument invalide devrait retourner != 0" >&2
    FAIL_COUNT=$((FAIL_COUNT + 1))
fi

set +e
err_mode=$(bash "$TARGET_SCRIPT" start --mode=edge 2>&1)
rc_mode=$?
set -e
if [ "$rc_mode" -ne 0 ]; then
    echo "[PASS] --mode avec start retourne != 0 (rc=$rc_mode)"
    PASS_COUNT=$((PASS_COUNT + 1))
else
    echo "[FAIL] --mode avec start devrait retourner != 0" >&2
    FAIL_COUNT=$((FAIL_COUNT + 1))
fi

set +e
err_root=$(bash "$TARGET_SCRIPT" start 2>&1)
rc_root=$?
set -e
if [ "$rc_root" -ne 0 ] && grep -Fq "Root execution required" <<< "$err_root"; then
    echo "[PASS] start sans root retourne != 0 (rc=$rc_root) avec message root"
    PASS_COUNT=$((PASS_COUNT + 1))
else
    echo "[FAIL] start sans root attendu rc!=0 et message root, obtenu rc=$rc_root err='$err_root'" >&2
    FAIL_COUNT=$((FAIL_COUNT + 1))
fi

echo "=== 6. Verification unite systemd ensure_systemd_service ==="
UNIT_BLOCK=$(sed -n '/^ensure_systemd_service()/,/^}/p' "$TARGET_SCRIPT")
assert_contains "$UNIT_BLOCK" "After=network-online.target docker.service" "systemd: After=network-online.target docker.service"
assert_contains "$UNIT_BLOCK" "Requires=docker.service" "systemd: Requires=docker.service"
assert_contains "$UNIT_BLOCK" "PartOf=docker.service" "systemd: PartOf=docker.service"
assert_contains "$UNIT_BLOCK" "ExecStart=/opt/ECHO/echo-scripts/echo-firewall.sh start" "systemd: ExecStart"
assert_contains "$UNIT_BLOCK" "ExecStop=/opt/ECHO/echo-scripts/echo-firewall.sh stop" "systemd: ExecStop"

START_BLOCK=$(sed -n '/^start_firewall()/,/^}/p' "$TARGET_SCRIPT")
STOP_BLOCK=$(sed -n '/^stop_firewall()/,/^}/p' "$TARGET_SCRIPT")
assert_contains "$START_BLOCK" "INVOCATION_ID" "start_firewall: garde INVOCATION_ID"
assert_contains "$START_BLOCK" "systemctl restart echo-firewall.service" "start_firewall: delegation systemctl restart"
assert_contains "$STOP_BLOCK" "INVOCATION_ID" "stop_firewall: garde INVOCATION_ID"
assert_contains "$STOP_BLOCK" "systemctl stop echo-firewall.service" "stop_firewall: delegation systemctl stop"

echo "=== 7. Fallback IP invalide (docker inspect --type=container) ==="
RULES_INVALID_IP=$(MOCK_ECHO_CLIENT_IP="invalid IP" bash "$TARGET_SCRIPT" --print-rules --mode=edge)
assert_contains "$RULES_INVALID_IP" "-A ECHO-DOCKER -i br-echo-client -s 10.20.60.100 -d 10.20.60.28 -p tcp --dport 5000 -j ACCEPT" "invalid IP: fallback vers 10.20.60.28"
assert_not_contains "$RULES_INVALID_IP" "invalid IP" "invalid IP: jamais present dans les regles"

echo ""
echo "RESULTAT: PASS=$PASS_COUNT FAIL=$FAIL_COUNT"
if [ "$FAIL_COUNT" -ne 0 ]; then
    exit 1
fi
