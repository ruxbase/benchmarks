#!/usr/bin/env bash
# Owner-run firewall containment for LOCAL_BARE_METAL_LAN on the SUT (Ubuntu, UFW enabled).
#
#   sudo env LBM_GENERATOR_IP=<mac-lan-ip> LBM_SUT_IP=<sut-lan-ip> LBM_SUT_IF=<lan-iface> \
#     LBM_PUBLISHED_PORTS=<approved-ports> bash scripts/local-lan/sut-firewall-rules.sh apply
#   ... bash scripts/local-lan/sut-firewall-rules.sh status | remove
#
# apply:  one UFW rule admits the Generator to the assessment ports 18901-18902 on
#         the SUT LAN address and interface. Docker-published benchmark ports are
#         contained in DOCKER-USER: the Generator is accepted, every other LAN
#         source is dropped, and only the approved ports are matched. Matching uses
#         the conntrack original destination, because DNAT rewrites the destination
#         before DOCKER-USER runs. Existing rules, including unrelated ones, are kept.
# remove: deletes only the rules this script tagged (comments starting lbm-). An
#         absent UFW rule is not an error on removal. UFW stays enabled.
# status: read-only.
#
# Idempotent: rules are created only when missing. apply fails closed before any
# change when the DOCKER-USER chain does not exist (Docker must be running).
# Rules are not persistent across reboot; re-apply after a reboot.
#
# Manual rollback, if this script is unavailable:
#   sudo ufw delete allow in on <lan-iface> from <mac-ip> to <sut-ip> port 18901:18902 proto tcp comment lbm-assess-from-mac
#   sudo iptables -S DOCKER-USER | grep -- '--comment lbm-'   # then: sudo iptables -D DOCKER-USER <same spec>
set -euo pipefail

ASSESS_PORTS="18901:18902"
ASSESS_COMMENT="lbm-assess-from-mac"
ACTION="${1:-}"
PORTS=()

die() {
  echo "error: $*" >&2
  exit 1
}

require_root() {
  [ "$(id -u)" -eq 0 ] || die "run as root (sudo) for $ACTION"
}

validate_addresses() {
  MAC_IP="${LBM_GENERATOR_IP:?set LBM_GENERATOR_IP to the Mac generator LAN address}"
  SUT_IP="${LBM_SUT_IP:?set LBM_SUT_IP to the SUT LAN address}"
  LAN_IF="${LBM_SUT_IF:?set LBM_SUT_IF to the SUT LAN interface name}"
  [[ "$MAC_IP" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "LBM_GENERATOR_IP is not an IPv4 address"
  [[ "$SUT_IP" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "LBM_SUT_IP is not an IPv4 address"
  [[ "$LAN_IF" =~ ^[A-Za-z0-9._-]{1,15}$ ]] || die "LBM_SUT_IF is not a valid interface name"
}

parse_approved_ports() {
  local raw="${LBM_PUBLISHED_PORTS:?set LBM_PUBLISHED_PORTS to the approved benchmark ports}"
  local port
  local -a list
  IFS=',' read -r -a list <<< "$raw"
  for port in "${list[@]}"; do
    [[ "$port" =~ ^[0-9]+$ ]] || die "approved port '$port' is not numeric"
    (( port >= 1024 && port <= 65535 )) || die "approved port $port is outside 1024-65535"
    (( port != 22 )) || die "port 22 may not be published"
    PORTS+=("$port")
  done
  (( ${#PORTS[@]} > 0 )) || die "no approved ports given"
}

require_docker_user() {
  iptables -S DOCKER-USER >/dev/null 2>&1 || die "DOCKER-USER chain is missing; start Docker first"
}

drop_args() {
  DROP_ARGS=(-i "$LAN_IF" -p tcp -m conntrack --ctstate NEW \
    --ctorigdst "$SUT_IP" --ctorigdstport "$1" \
    -m comment --comment "lbm-drop-lan-$1" -j DROP)
}

accept_args() {
  ACCEPT_ARGS=(-i "$LAN_IF" -s "$MAC_IP" -p tcp -m conntrack --ctstate NEW \
    --ctorigdst "$SUT_IP" --ctorigdstport "$1" \
    -m comment --comment "lbm-accept-mac-$1" -j ACCEPT)
}

ensure_drop() {
  drop_args "$1"
  iptables -C DOCKER-USER "${DROP_ARGS[@]}" 2>/dev/null || iptables -I DOCKER-USER "${DROP_ARGS[@]}"
}

ensure_accept() {
  accept_args "$1"
  iptables -C DOCKER-USER "${ACCEPT_ARGS[@]}" 2>/dev/null || iptables -I DOCKER-USER "${ACCEPT_ARGS[@]}"
}

ufw_assess_allow() {
  ufw allow in on "$LAN_IF" from "$MAC_IP" to "$SUT_IP" port "$ASSESS_PORTS" proto tcp \
    comment "$ASSESS_COMMENT"
}

ufw_assess_delete() {
  ufw delete allow in on "$LAN_IF" from "$MAC_IP" to "$SUT_IP" port "$ASSESS_PORTS" proto tcp \
    comment "$ASSESS_COMMENT" 2>/dev/null || true
}

# The earlier script added an unscoped assessment rule and a broad DOCKER-USER
# drop. Both are removed here, so only the scoped rules above remain.
ufw_legacy_delete() {
  ufw delete allow from "$MAC_IP" to any port "$ASSESS_PORTS" proto tcp \
    comment "$ASSESS_COMMENT" 2>/dev/null || true
}

remove_legacy_docker_rules() {
  local line
  local -a words
  while IFS= read -r line; do
    [[ "$line" == "-A DOCKER-USER "* && "$line" == *"--comment lbm-drop-lan-published"* ]] || continue
    read -r -a words <<< "${line#-A DOCKER-USER }"
    iptables -D DOCKER-USER "${words[@]}"
  done < <(iptables -S DOCKER-USER)
}

apply() {
  validate_addresses
  parse_approved_ports
  require_root
  require_docker_user
  ufw_legacy_delete
  remove_legacy_docker_rules
  ufw_assess_allow
  local port
  # DROP first, then ACCEPT: each -I places the new rule at the top, so the
  # Generator's ACCEPT rules sit above the approved-port DROP rules.
  for port in "${PORTS[@]}"; do ensure_drop "$port"; done
  for port in "${PORTS[@]}"; do ensure_accept "$port"; done
  status
}

remove_lbm_docker_rules() {
  local line rule
  local -a words
  while IFS= read -r line; do
    [[ "$line" == "-A DOCKER-USER "* && "$line" == *"--comment lbm-"* ]] || continue
    rule="${line#-A DOCKER-USER }"
    read -r -a words <<< "$rule"
    iptables -D DOCKER-USER "${words[@]}"
  done < <(iptables -S DOCKER-USER)
}

remove() {
  validate_addresses
  require_root
  ufw_assess_delete
  ufw_legacy_delete
  if iptables -S DOCKER-USER >/dev/null 2>&1; then
    remove_legacy_docker_rules
    remove_lbm_docker_rules
  fi
  echo "removed lbm rules; unrelated rules untouched; UFW remains enabled"
}

status() {
  echo "ufw assessment rule:"
  ufw status numbered | grep -F "$ASSESS_COMMENT" || echo "  none"
  echo "DOCKER-USER lbm rules:"
  iptables -S DOCKER-USER | grep -F -- "--comment lbm-" || echo "  none"
}

case "$ACTION" in
  apply) apply ;;
  remove) require_root; remove ;;
  status) require_root; validate_addresses; status ;;
  *) die "usage: sudo bash $0 apply|remove|status (see header)" ;;
esac
