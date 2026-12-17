#!/usr/bin/env bash
# Owner-run privileged firewall rules for LOCAL_BARE_METAL_LAN. The SUT runs ufw
# (enabled, default deny), so the Mac generator can reach only SSH today.
#
# Scope: allow the Mac generator (address in LBM_GENERATOR_IP) to reach the listed TCP
# ports on the SUT's LAN address, and make Docker-published ports obey the same
# source restriction. UFW does not filter Docker-published ports, so the DOCKER-USER
# chain is used. DNAT rewrites the destination before DOCKER-USER runs, so the
# rules match the conntrack original destination. Rules are not persistent across
# reboot; re-apply after a reboot.
#
#   sudo bash scripts/local-lan/sut-firewall-rules.sh apply     # add rules
#   sudo bash scripts/local-lan/sut-firewall-rules.sh remove    # remove rules
#
# Ports: 18901-18902 are the network-readiness assessment (host processes, UFW).
# 18090 is the Ruxbase diagnostic API published on the LAN address (DOCKER-USER).
# Add further platform ports only when that platform is reviewed (see the design).
set -euo pipefail

# Operator-supplied; never committed. Example: export LBM_GENERATOR_IP=<mac-lan-ip>
MAC_IP="${LBM_GENERATOR_IP:?set LBM_GENERATOR_IP to the Mac generator LAN address}"
SUT_IP="${LBM_SUT_IP:?set LBM_SUT_IP to the SUT LAN address}"
LAN_IF="${LBM_SUT_IF:?set LBM_SUT_IF to the SUT LAN interface name}"
ASSESS_PORTS="18901:18902"
PUBLISHED_PORTS="18090"
ACTION="${1:-}"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo bash $0 apply|remove" >&2
  exit 1
fi

accept_rule() {
  # $1 = -I or -D, $2 = port
  iptables "$1" DOCKER-USER -i "$LAN_IF" -s "$MAC_IP" -p tcp \
    -m conntrack --ctstate NEW --ctorigdst "$SUT_IP" --ctorigdstport "$2" \
    -m comment --comment "lbm-accept-mac-$2" -j ACCEPT
}

drop_rule() {
  # $1 = -I or -D
  iptables "$1" DOCKER-USER -i "$LAN_IF" -p tcp \
    -m conntrack --ctstate NEW --ctorigdst "$SUT_IP" \
    -m comment --comment "lbm-drop-lan-published" -j DROP
}

apply() {
  ufw allow from "$MAC_IP" to any port "$ASSESS_PORTS" proto tcp comment 'lbm-assess-from-mac'
  # Insert DROP first, then the Mac ACCEPT rules above it, so the chain reads:
  # Mac -> published ports ACCEPT, every other LAN source to published ports DROP.
  drop_rule -I
  for port in $PUBLISHED_PORTS; do accept_rule -I "$port"; done
  iptables -L DOCKER-USER -n -v --line-numbers
}

remove() {
  ufw delete allow from "$MAC_IP" to any port "$ASSESS_PORTS" proto tcp || true
  for port in $PUBLISHED_PORTS; do accept_rule -D "$port" || true; done
  drop_rule -D || true
  echo "removed; verify with: sudo ufw status numbered and sudo iptables -L DOCKER-USER -n"
}

case "$ACTION" in
  apply) apply ;;
  remove) remove ;;
  *) echo "usage: sudo bash $0 apply|remove" >&2; exit 2 ;;
esac
