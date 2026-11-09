#!/usr/bin/env bash
#
# test_nftables_netns.sh — prove the :8200 firewall LOGIC without the front-end PC and without
# touching the live host's firewall.
#
# WHY A NAMESPACE: the real question ("does an allowed source reach :8200 while everyone else
# is dropped?") needs two hosts. We do not have the front-end PC. A network namespace gives us a
# second host on the same box.
#
# WHERE THE RULES LIVE: entirely INSIDE the namespace. `nft` is only ever invoked via
# `ip netns exec`, so the host's ruleset is never read, written, or flushed. There is no path
# from this script to the live host's firewall, and therefore no path to an SSH lockout. The
# host only ever holds one end of a veth pair carrying 10.77.0.0/24 (an otherwise-unused range
# on this box), and that is torn down on exit.
#
# WHAT IT PROVES: the rule CONSTRUCT used by deploy/nftables/alis-orch.nft —
#   iif lo accept / ct established accept / ip saddr <front-end> accept / dport 8200 drop
# It does NOT prove the production ruleset against the front-end PC's real address; that value is
# FILL_AT_DEPLOY and can only be tested on deployment.
#
# Run:  sudo scripts/test_nftables_netns.sh
set -uo pipefail

NS=alis-fwtest
VETH_H=veth-fwh
VETH_N=veth-fwn
SERVER=10.77.0.2        # stands in for the Spark's :8200
ALLOWED=10.77.0.1       # stands in for the front-end BFF
DENIED=10.77.0.3        # stands in for any other host on the office LAN
PORT=8200

PASS=1
check() {
    local label="$1" ok="$2" detail="${3:-}"
    [ "$ok" = "1" ] || PASS=0
    printf '  [%s] %s%s\n' "$([ "$ok" = 1 ] && echo PASS || echo FAIL)" "$label" \
        "$([ -n "$detail" ] && echo " — $detail")"
}

cleanup() {
    ip netns pids "$NS" 2>/dev/null | xargs -r kill 2>/dev/null
    ip netns del "$NS" 2>/dev/null
    ip link del "$VETH_H" 2>/dev/null    # usually already gone with its peer
    true
}
trap cleanup EXIT

if [ "$(id -u)" -ne 0 ]; then
    echo "must run as root (sudo) — creates a network namespace"; exit 2
fi

echo "=== test_nftables_netns — :8200 firewall logic, isolated ==="
echo "    all nft rules live INSIDE netns '$NS'; the host firewall is never touched"
echo

cleanup   # clear any leftovers from a previous run

# ── build the rig ───────────────────────────────────────────────────────────
ip netns add "$NS" || { echo "FATAL: could not create netns"; exit 1; }
ip link add "$VETH_H" type veth peer name "$VETH_N" || { echo "FATAL: veth"; exit 1; }
ip link set "$VETH_N" netns "$NS"

ip addr add "$ALLOWED/24" dev "$VETH_H"
ip addr add "$DENIED/24" dev "$VETH_H"       # second source address on the same link
ip link set "$VETH_H" up

ip netns exec "$NS" ip addr add "$SERVER/24" dev "$VETH_N"
ip netns exec "$NS" ip link set "$VETH_N" up
ip netns exec "$NS" ip link set lo up

# a stand-in listener on the namespace's :8200
ip netns exec "$NS" python3 -m http.server "$PORT" --bind "$SERVER" >/dev/null 2>&1 &
sleep 1

probe() {  # probe <source-ip> -> prints http code; "000" on timeout/drop
    # NOTE: curl already writes %{http_code} as "000" when the connection never completes, and
    # exits non-zero. Do NOT add `|| echo 000` — that concatenates a second "000" onto curl's
    # own, yielding "000000" and a false FAIL on the drop case.
    local code
    code=$(curl -s -o /dev/null -w '%{http_code}' --interface "$1" --max-time 3 \
           "http://$SERVER:$PORT/" 2>/dev/null)
    echo "${code:-000}"
}

# ── baseline: with NO firewall, BOTH sources must reach it ──────────────────
# Without this, a "drop" below could be a broken rig rather than a working rule.
echo "[1] baseline — no firewall yet, both sources must connect"
b_allowed=$(probe "$ALLOWED"); b_denied=$(probe "$DENIED")
check "allowed-source reaches :8200 (rig works)" "$([ "$b_allowed" = "200" ] && echo 1 || echo 0)" "http=$b_allowed"
check "other-source reaches :8200 (rig works, nothing blocking yet)" "$([ "$b_denied" = "200" ] && echo 1 || echo 0)" "http=$b_denied"
echo

# ── apply the rule INSIDE the namespace ─────────────────────────────────────
echo "[2] apply the rule construct inside the namespace"
ip netns exec "$NS" nft -f - <<EOF
table inet alis_fwtest {
    chain input {
        type filter hook input priority filter; policy accept;
        iif "lo" tcp dport $PORT accept
        ct state established,related tcp dport $PORT accept
        ip saddr $ALLOWED tcp dport $PORT accept
        tcp dport $PORT counter drop
    }
}
EOF
rc=$?
check "ruleset loads inside netns" "$([ $rc -eq 0 ] && echo 1 || echo 0)" "rc=$rc"
ip netns exec "$NS" nft list table inet alis_fwtest >/dev/null 2>&1
check "rule is live inside netns" "$([ $? -eq 0 ] && echo 1 || echo 0)"
echo

# ── the actual proof ────────────────────────────────────────────────────────
echo "[3] enforcement"
a=$(probe "$ALLOWED")
d=$(probe "$DENIED")
check "ALLOWED source ($ALLOWED) still reaches :8200" "$([ "$a" = "200" ] && echo 1 || echo 0)" "http=$a"
check "DENIED source ($DENIED) is DROPPED" "$([ "$d" = "000" ] && echo 1 || echo 0)" \
      "http=$d (000 = no response; a drop is silent by design, so the client sees a TIMEOUT)"
echo

echo "[4] the drop is counted (attribution, not a silent void)"
counter=$(ip netns exec "$NS" nft list table inet alis_fwtest 2>/dev/null | grep -oE "packets [0-9]+" | tail -1)
check "drop rule shows a non-zero packet counter" \
      "$(echo "$counter" | grep -qE "packets [1-9]" && echo 1 || echo 0)" "$counter"
echo

# ── prove the host was untouched ────────────────────────────────────────────
echo "[5] the live host firewall was never touched"
host_has=$(nft list tables 2>/dev/null | grep -c "alis")
check "no 'alis' table on the LIVE host" "$([ "$host_has" = "0" ] && echo 1 || echo 0)" \
      "found $host_has"
ssh_up=$(ss -tln | grep -c ":22 ")
check "sshd still listening on the host" "$([ "$ssh_up" -ge 1 ] && echo 1 || echo 0)"
echo

echo "=== test_nftables_netns: $([ $PASS = 1 ] && echo PASS || echo FAIL) ==="
exit $((1 - PASS))
