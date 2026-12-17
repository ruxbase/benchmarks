#!/usr/bin/env bash
# Owner-run, root-only shared envelope and containment for LOCAL_BARE_METAL_LAN on the SUT.
#
#   sudo env LBM_GENERATOR_IP=<mac-lan-ip> LBM_SUT_IP=<sut-lan-ip> LBM_SUT_IF=<lan-iface> \
#     LBM_RUN_USER=<ordinary-user> LBM_TRAIL_BIN=<absolute-path> LBM_TRAIL_DEPOT=<absolute-path> \
#     bash scripts/local-lan/sut-envelope-and-firewall.sh apply
#   sudo env <same addresses> bash scripts/local-lan/sut-envelope-and-firewall.sh status
#   sudo env <same addresses as status> bash scripts/local-lan/sut-envelope-and-firewall.sh remove
#
# apply
#   1. Writes /etc/systemd/system/rbbenchbudget.slice (CPUQuota=500%, MemoryMax=6442450944,
#      MemorySwapMax=0) and starts it. Docker containers and the TrailBase unit join this slice.
#   2. Writes rbbench-trailbase-lan.service inside that slice. The unit is NOT started or enabled.
#   3. UFW: one rule admits the Mac to TCP 4000 on the SUT LAN address and LAN interface only.
#      This covers the native TrailBase process. DOCKER-USER is not used for it.
#   4. DOCKER-USER: for Docker-published 18090 and 18080, accepts the Mac and drops other LAN
#      sources. Matching uses the conntrack original destination, because DNAT rewrites the
#      destination before DOCKER-USER runs.
#   5. Refuses unless UFW's default incoming policy is deny and no untagged rule admits TCP 4000.
#      Removes rules left by an earlier generator address. Then prints read-only verification and
#      fails on a wildcard listener on an approved port, or on
#      a database port listening on the LAN address or a wildcard address.
# status   Read-only verification.
# remove   Deletes the lbm ACCEPT rules and the native UFW rule. The LAN DROP rules stay, so published
#          ports remain closed to the LAN. The slice and unit files stay; UFW stays enabled.
#          Stop the TrailBase unit before removing rules.
#
# Firewall rules do not persist across reboot; re-run apply after one. The unit files persist.
# Test seams only: LBM_SYSTEMD_DIR, LBM_CGROUP_ROOT, LBM_SS_FILE.
set -euo pipefail

SLICE="rbbenchbudget.slice"
UNIT="rbbench-trailbase-lan.service"
CPU_MAX_LINE="500000 100000"
MEMORY_MAX_BYTES="6442450944"
SWAP_MAX_BYTES="0"
DOCKER_PORTS="18090 18080"
NATIVE_PORT="4000"
DB_PORTS="5432 6379 8123 9000 9009"
TAG_NATIVE="lbm-trailbase-from-mac"
TAG_LEGACY_ASSESS="lbm-assess-from-mac"
LEGACY_ASSESS_PORTS="18901:18902"
SYSTEMD_DIR="${LBM_SYSTEMD_DIR:-/etc/systemd/system}"
CGROUP_ROOT="${LBM_CGROUP_ROOT:-/sys/fs/cgroup}"
ACTION="${1:-}"

die() {
  echo "error: $*" >&2
  exit 1
}

valid_ipv4() {
  local a b c d octet
  [[ "$1" =~ ^(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})){3}$ ]] || return 1
  IFS=. read -r a b c d <<< "$1"
  for octet in "$a" "$b" "$c" "$d"; do
    (( octet <= 255 )) || return 1
  done
}

private_ipv4() {
  local a b c d
  valid_ipv4 "$1" || return 1
  IFS=. read -r a b c d <<< "$1"
  (( a == 10 )) && return 0
  (( a == 172 && b >= 16 && b <= 31 )) && return 0
  (( a == 192 && b == 168 )) && return 0
  return 1
}

validate_addresses() {
  MAC_IP="${LBM_GENERATOR_IP:?set LBM_GENERATOR_IP to the Mac generator LAN address}"
  SUT_IP="${LBM_SUT_IP:?set LBM_SUT_IP to the SUT LAN address}"
  LAN_IF="${LBM_SUT_IF:?set LBM_SUT_IF to the SUT LAN interface name}"
  private_ipv4 "$MAC_IP" || die "LBM_GENERATOR_IP must be a private IPv4 address"
  private_ipv4 "$SUT_IP" || die "LBM_SUT_IP must be a private IPv4 address"
  [ "$MAC_IP" != "$SUT_IP" ] || die "generator and SUT addresses must differ"
  [[ "$LAN_IF" =~ ^[A-Za-z0-9._-]{1,15}$ ]] || die "LBM_SUT_IF is not a valid interface name"
}

validate_run_identity() {
  RUN_USER="${LBM_RUN_USER:?set LBM_RUN_USER to the ordinary account that runs TrailBase}"
  local uid
  uid="$(getent passwd "$RUN_USER" | cut -d: -f3)" || true
  [ -n "$uid" ] || die "LBM_RUN_USER does not exist"
  [ "$uid" -ne 0 ] || die "LBM_RUN_USER must not be root"
  RUN_GROUP="$(id -gn "$RUN_USER")"
}

validate_native_paths() {
  TRAIL_BIN="${LBM_TRAIL_BIN:?set LBM_TRAIL_BIN to the absolute TrailBase binary path}"
  TRAIL_DEPOT="${LBM_TRAIL_DEPOT:?set LBM_TRAIL_DEPOT to the absolute TrailBase depot path}"
  local path
  for path in "$TRAIL_BIN" "$TRAIL_DEPOT"; do
    [[ "$path" == /* ]] || die "native paths must be absolute: $path"
    [[ "$path" != *[[:space:]]* ]] || die "native paths must not contain whitespace"
  done
  [ -x "$TRAIL_BIN" ] || die "TrailBase binary is not executable: $TRAIL_BIN"
}

require_root() {
  [ "$(id -u)" -eq 0 ] || die "run as root (sudo) for $ACTION"
}

require_docker_user() {
  iptables -S DOCKER-USER >/dev/null 2>&1 || die "DOCKER-USER chain is missing; start Docker first"
}

require_ufw_ready() {
  local text line
  text="$(ufw status verbose)" || die "cannot read UFW status"
  [[ "$text" == *"Status: active"* ]] || die "UFW must be active; this script does not enable or disable it"
  [[ "$text" == *"Default: deny (incoming)"* ]] || die "UFW default incoming policy must be deny; native containment depends on it"
  while IFS= read -r line; do
    if [[ "$line" == *4000* && "$line" != *"$TAG_NATIVE"* ]]; then
      die "an untagged UFW rule admits TCP 4000; remove it, then re-run"
    fi
  done <<< "$text"
}

write_if_changed() {
  local path="$1" content="$2" mode="$3" tmp
  if [ -f "$path" ] && [ "$(cat "$path")" = "$content" ]; then
    echo "unchanged $path"
    return 0
  fi
  tmp="$(dirname "$path")/.lbm.$$.tmp"
  printf '%s\n' "$content" > "$tmp"
  chmod "$mode" "$tmp"
  mv "$tmp" "$path"
  echo "wrote $path"
}

slice_unit_text() {
  cat <<EOF
[Unit]
Description=RUXBASE LOCAL_BARE_METAL_LAN shared benchmark envelope
[Slice]
CPUQuota=500%
MemoryMax=$MEMORY_MAX_BYTES
MemorySwapMax=$SWAP_MAX_BYTES
EOF
}

native_unit_text() {
  cat <<EOF
[Unit]
Description=RUXBASE LOCAL_BARE_METAL_LAN native TrailBase, LAN address only
After=$SLICE
[Service]
Type=exec
User=$RUN_USER
Group=$RUN_GROUP
Slice=$SLICE
WorkingDirectory=$TRAIL_DEPOT
ExecStart=$TRAIL_BIN --depot $TRAIL_DEPOT run --address $SUT_IP:$NATIVE_PORT
NoNewPrivileges=yes
Restart=no
RuntimeMaxSec=3600
KillMode=control-group
EOF
}

install_envelope() {
  mkdir -p "$SYSTEMD_DIR"
  write_if_changed "$SYSTEMD_DIR/$SLICE" "$(slice_unit_text)" 0644
  write_if_changed "$SYSTEMD_DIR/$UNIT" "$(native_unit_text)" 0644
  systemctl daemon-reload
  systemctl start "$SLICE"
}

ufw_native_allow() {
  ufw allow in on "$LAN_IF" from "$MAC_IP" to "$SUT_IP" port "$NATIVE_PORT" proto tcp \
    comment "$TAG_NATIVE"
}

ufw_legacy_delete() {
  ufw delete allow in on "$LAN_IF" from "$MAC_IP" to "$SUT_IP" port "$LEGACY_ASSESS_PORTS" proto tcp \
    comment "$TAG_LEGACY_ASSESS" 2>/dev/null || true
  ufw delete allow from "$MAC_IP" to any port "$LEGACY_ASSESS_PORTS" proto tcp \
    comment "$TAG_LEGACY_ASSESS" 2>/dev/null || true
}

native_rule_present() {
  local line
  while IFS= read -r line; do
    if [[ "$line" == *"$TAG_NATIVE"* && " $line " == *" $MAC_IP "* ]]; then
      return 0
    fi
  done < <(ufw status numbered)
  return 1
}

# Deletes the numbered UFW rules tagged for native TrailBase. With $1 set, that generator's rule is
# kept, so apply removes only rules left by an earlier generator address.
remove_native_allows() {
  local keep="${1:-}" line number
  local -a stale=()
  while IFS= read -r line; do
    if [[ "$line" == *"$TAG_NATIVE"* ]] && { [ -z "$keep" ] || [[ " $line " != *" $keep "* ]]; }; then
      if [[ "$line" =~ ^\[[[:space:]]*([0-9]+)\] ]]; then
        stale+=("${BASH_REMATCH[1]}")
      fi
    fi
  done < <(ufw status numbered)
  if [ "${#stale[@]}" -eq 0 ]; then
    return 0
  fi
  for number in $(printf '%s\n' "${stale[@]}" | sort -rn); do
    ufw --force delete "$number" || die "could not delete UFW rule $number"
  done
}

drop_spec() {
  DROP_ARGS=(-i "$LAN_IF" -p tcp -m conntrack --ctstate NEW \
    --ctorigdst "$SUT_IP" --ctorigdstport "$1" \
    -m comment --comment "lbm-drop-lan-$1" -j DROP)
}

accept_spec() {
  ACCEPT_ARGS=(-i "$LAN_IF" -s "$MAC_IP" -p tcp -m conntrack --ctstate NEW \
    --ctorigdst "$SUT_IP" --ctorigdstport "$1" \
    -m comment --comment "lbm-accept-mac-$1" -j ACCEPT)
}

ensure_docker_rules() {
  local port
  # DROP first, then ACCEPT: each -I puts its rule on top, so the Mac ACCEPT sits above the DROP.
  for port in $DOCKER_PORTS; do
    drop_spec "$port"
    iptables -C DOCKER-USER "${DROP_ARGS[@]}" 2>/dev/null || iptables -I DOCKER-USER "${DROP_ARGS[@]}"
  done
  for port in $DOCKER_PORTS; do
    accept_spec "$port"
    iptables -C DOCKER-USER "${ACCEPT_ARGS[@]}" 2>/dev/null || iptables -I DOCKER-USER "${ACCEPT_ARGS[@]}"
  done
}

# True when a DOCKER-USER rule carries comment $1 and, if $2 is set, names $2 as its source.
docker_rule_present() {
  local comment="$1" source="${2:-}" line
  while IFS= read -r line; do
    [[ "$line" == *"--comment $comment "* ]] || continue
    if [ -z "$source" ] || [[ "$line" == *" -s $source "* || "$line" == *" -s $source/32 "* ]]; then
      return 0
    fi
  done < <(iptables -S DOCKER-USER)
  return 1
}

# Deletes accept rules for the approved ports whose source is not the current generator.
remove_stale_docker_accepts() {
  local line
  local -a words
  while IFS= read -r line; do
    [[ "$line" == "-A DOCKER-USER "* ]] || continue
    [[ "$line" == *"--comment lbm-accept-mac-"* ]] || continue
    if [[ "$line" == *" -s $MAC_IP "* || "$line" == *" -s $MAC_IP/32 "* ]]; then
      continue
    fi
    read -r -a words <<< "${line#-A DOCKER-USER }"
    iptables -D DOCKER-USER "${words[@]}"
  done < <(iptables -S DOCKER-USER)
}

# Deletes DOCKER-USER rules whose comment contains $1. apply removes only the legacy tag,
# so the approved-port rules are never absent while the chain is being rebuilt.
remove_docker_rules_matching() {
  local line
  local -a words
  while IFS= read -r line; do
    [[ "$line" == "-A DOCKER-USER "* ]] || continue
    [[ "$line" == *"--comment $1"* ]] || continue
    read -r -a words <<< "${line#-A DOCKER-USER }"
    iptables -D DOCKER-USER "${words[@]}"
  done < <(iptables -S DOCKER-USER)
}

ss_source() {
  if [ -n "${LBM_SS_FILE:-}" ]; then
    cat "$LBM_SS_FILE"
  else
    ss -ltnH
  fi
}

listen_addresses() {
  ss_source | awk -v port="$1" '{ n = split($4, parts, ":"); if (parts[n] == port) { sub(":" port "$", "", $4); print $4 } }'
}

check_no_wildcard() {
  local port="$1" addr
  while IFS= read -r addr; do
    case "$addr" in
      0.0.0.0|'*'|'[::]'|'::') die "wildcard listener on port $port" ;;
    esac
  done < <(listen_addresses "$port")
}

check_database_ports() {
  local port addr
  for port in $DB_PORTS; do
    while IFS= read -r addr; do
      case "$addr" in
        0.0.0.0|'*'|'[::]'|'::'|"$SUT_IP") die "database port $port listens on $addr" ;;
      esac
    done < <(listen_addresses "$port")
  done
}

check_cgroup_value() {
  local name="$1" expected="$2" actual
  actual="$(cat "$CGROUP_ROOT/$SLICE/$name" 2>/dev/null || echo MISSING)"
  [ "$actual" = "$expected" ] || die "$name is '$actual', expected '$expected' (is $SLICE started?)"
  echo "verified $SLICE/$name = $actual"
}

verify_envelope() {
  check_cgroup_value cpu.max "$CPU_MAX_LINE"
  check_cgroup_value memory.max "$MEMORY_MAX_BYTES"
  check_cgroup_value memory.swap.max "$SWAP_MAX_BYTES"
}

require_containment_rules() {
  local port
  native_rule_present || die "missing containment rule: native UFW rule for TCP $NATIVE_PORT from the generator"
  for port in $DOCKER_PORTS; do
    docker_rule_present "lbm-accept-mac-$port" "$MAC_IP" || die "missing containment rule: ACCEPT for port $port from the generator"
    docker_rule_present "lbm-drop-lan-$port" || die "missing containment rule: LAN DROP for port $port"
  done
}

verify_firewall() {
  local port
  require_containment_rules
  echo "ufw rules tagged lbm-:"
  ufw status numbered | awk '/lbm-/ { found = 1; print } END { if (!found) print "  none" }'
  echo "DOCKER-USER lbm rules:"
  iptables -S DOCKER-USER | awk '/--comment lbm-/ { found = 1; print } END { if (!found) print "  none" }'
  for port in $DOCKER_PORTS $NATIVE_PORT; do
    check_no_wildcard "$port"
    echo "verified port $port has no wildcard listener"
  done
  check_database_ports
  echo "verified database ports have no LAN or wildcard listener"
}

apply() {
  validate_addresses
  validate_run_identity
  validate_native_paths
  require_root
  require_docker_user
  require_ufw_ready
  install_envelope
  ufw_legacy_delete
  remove_docker_rules_matching "lbm-drop-lan-published"
  ufw_native_allow
  ensure_docker_rules
  remove_stale_docker_accepts
  remove_native_allows "$MAC_IP"
  verify_envelope
  verify_firewall
  echo "apply complete; UFW remains active; the TrailBase unit is not started"
}

status() {
  validate_addresses
  require_root
  require_ufw_ready
  verify_envelope
  verify_firewall
}

remove() {
  validate_addresses
  require_root
  remove_native_allows
  ufw_legacy_delete
  remove_docker_rules_matching "lbm-accept-mac-"
  echo "removed lbm ACCEPT and native UFW rules; LAN DROP rules kept so published ports stay closed; slice and unit files kept; UFW remains active"
}

case "$ACTION" in
  apply) apply ;;
  status) status ;;
  remove) remove ;;
  *) die "usage: sudo bash $0 apply|status|remove (see header)" ;;
esac
