#!/usr/bin/env bash
# Prepare the new SUT for the role-reversal diagnostic. Run by the owner with sudo.
#
# Installs the same Docker packages as the original SUT, the benchmark resource
# slice and one firewall rule that limits the published API to the Generator.
# It does not touch SSH, ufw rules, existing data or any other host.
#
#   provision_new_sut.sh --expect-hostname H --private-ip IP --allowed-ip IP \
#       --api-port PORT --keyring docker.asc --slice rbbenchbudget.slice --record DIR
#   provision_new_sut.sh --record-only FILE          (read-only firewall record)
#   provision_new_sut.sh --rollback --expect-hostname H
set -euo pipefail

readonly KEYRING_SHA256=1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570
readonly SLICE_SHA256=fbcc3fd722b22f9eb9994e16b9cc27fecc36e67f23b59d22800ee4411611ba5d
readonly PACKAGES=(
  docker-ce=5:29.10.2-1~ubuntu.24.04~noble
  docker-ce-cli=5:29.10.2-1~ubuntu.24.04~noble
  containerd.io=2.4.3-1~ubuntu.24.04~noble
  docker-buildx-plugin=0.39.1-1~ubuntu.24.04~noble
  docker-compose-plugin=5.8.1-1~ubuntu.24.04~noble
)
readonly APT_KEY=/etc/apt/keyrings/docker.asc
readonly APT_LIST=/etc/apt/sources.list.d/docker.list
readonly SLICE_UNIT=/run/systemd/system/rbbenchbudget.slice
readonly RULE_UNIT=/etc/systemd/system/rbbench-containment.service
readonly OPERATOR=admin

fail() { echo "REFUSED: $*" >&2; exit 2; }

record_firewall() {
  local out=$1
  { echo "## ufw"; ufw status verbose
    echo "## iptables filter"; iptables -S
    echo "## iptables nat"; iptables -t nat -S
    echo "## ip6tables filter"; ip6tables -S
  } >"$out"
  chown "$OPERATOR" "$out"
  chmod 0600 "$out"
}

expect_host=""; private_ip=""; allowed_ip=""; api_port=""; keyring=""; slice=""
record_dir=""; record_only=""; rollback=no
while (($#)); do
  case $1 in
    --expect-hostname) expect_host=$2; shift 2 ;;
    --private-ip) private_ip=$2; shift 2 ;;
    --allowed-ip) allowed_ip=$2; shift 2 ;;
    --api-port) api_port=$2; shift 2 ;;
    --keyring) keyring=$2; shift 2 ;;
    --slice) slice=$2; shift 2 ;;
    --record) record_dir=$2; shift 2 ;;
    --record-only) record_only=$2; shift 2 ;;
    --rollback) rollback=yes; shift ;;
    *) fail "unknown argument $1" ;;
  esac
done

((EUID == 0)) || fail "run with sudo"

if [[ -n $record_only ]]; then
  [[ ! -e $record_only ]] || fail "record file already exists"
  record_firewall "$record_only"
  echo "RECORDED $record_only"
  exit 0
fi

[[ -n $expect_host && $(hostname) == "$expect_host" ]] || fail "this host is not the one named"

if [[ $rollback == yes ]]; then
  if [[ -f $RULE_UNIT ]]; then
    systemctl disable --now rbbench-containment.service
    rm -f "$RULE_UNIT"
  fi
  systemctl disable --now docker.service docker.socket containerd.service || true
  systemctl stop rbbenchbudget.slice || true
  rm -f "$SLICE_UNIT"
  systemctl daemon-reload
  gpasswd -d "$OPERATOR" docker || true
  echo "ROLLED_BACK (packages, images and volumes are left in place)"
  exit 0
fi

[[ $private_ip =~ ^10\.[0-9]+\.[0-9]+\.[0-9]+$ && $allowed_ip =~ ^10\.[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
  fail "private and allowed addresses must be in 10.0.0.0/8"
[[ $api_port =~ ^[0-9]{4,5}$ && -n $record_dir ]] || fail "--api-port and --record are required"
ip -4 -o addr show | grep -qF " inet $private_ip/" || fail "private address is not on this host"
[[ -z $(swapon --show --noheadings) ]] || fail "swap is enabled"
[[ $(sha256sum "$keyring" | cut -d' ' -f1) == "$KEYRING_SHA256" ]] || fail "apt keyring differs from the original SUT"
[[ $(sha256sum "$slice" | cut -d' ' -f1) == "$SLICE_SHA256" ]] || fail "slice unit differs from the original SUT"
[[ ! -e /etc/docker/daemon.json ]] || fail "an unexpected Docker daemon.json exists"

install -d -o "$OPERATOR" -m 0700 "$record_dir"
[[ -e $record_dir/firewall-before.txt ]] || record_firewall "$record_dir/firewall-before.txt"

install -d -m 0755 /etc/apt/keyrings
install -m 0644 "$keyring" "$APT_KEY"
echo "deb [arch=amd64 signed-by=$APT_KEY] https://download.docker.com/linux/ubuntu noble stable" >"$APT_LIST"
apt-get update
# Same set as the original SUT, which has no recommended extras. NEEDRESTART_MODE=l
# lists services needing a restart instead of restarting them.
DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get install -y --no-install-recommends "${PACKAGES[@]}"

install -m 0644 "$slice" "$SLICE_UNIT"
systemctl daemon-reload
systemctl start rbbenchbudget.slice

# Published container ports bypass ufw's INPUT rules, so restrict them in DOCKER-USER.
rule="-p tcp -m conntrack --ctorigdst $private_ip --ctorigdstport $api_port ! --ctorigsrc $allowed_ip -j DROP"
cat >"$RULE_UNIT" <<UNIT
[Unit]
Description=Limit the benchmark API to the load generator
After=docker.service
Requires=docker.service
PartOf=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'iptables -C DOCKER-USER $rule 2>/dev/null || iptables -I DOCKER-USER $rule'
ExecStop=/bin/sh -c 'iptables -D DOCKER-USER $rule 2>/dev/null || true'

[Install]
WantedBy=docker.service
UNIT
systemctl daemon-reload
systemctl enable --now rbbench-containment.service

# Membership of the docker group is root-equivalent; the original SUT grants it too.
usermod -aG docker "$OPERATOR"

[[ -e $record_dir/firewall-after.txt ]] || record_firewall "$record_dir/firewall-after.txt"
iptables -S DOCKER-USER
docker version --format 'docker {{.Server.Version}}'
docker compose version
if ss -Hltn | grep -qE ':(2375|2376)[[:space:]]'; then fail "a Docker TCP socket is listening"; fi
echo "PROVISIONED. Log in again so the docker group takes effect."
