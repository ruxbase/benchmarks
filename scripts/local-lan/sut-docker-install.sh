#!/usr/bin/env bash
# Owner-run privileged setup for the LOCAL_BARE_METAL_LAN SUT (Ubuntu 26.04.1, x86_64).
# Installs only Ubuntu archive packages (docker.io and docker-compose-v2) from the
# existing apt sources. No third-party repository and no key import. Run it on the
# SUT itself with sudo; the benchmark user never receives a password.
#
#   sudo bash scripts/local-lan/sut-docker-install.sh
#
# The optional group step at the end is the owner's decision: docker group
# membership is root-equivalent on this host. It is disabled by default.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo bash $0" >&2
  exit 1
fi


apt-get update
apt-get install -y --no-install-recommends docker.io docker-compose-v2
systemctl enable --now docker

docker version --format 'server={{.Server.Version}} api={{.Server.APIVersion}}'
docker compose version
docker info --format 'cgroup_version={{.CgroupVersion}} cgroup_driver={{.CgroupDriver}} storage={{.Driver}} root={{.DockerRootDir}}'

# OPTIONAL, owner decision (root-equivalent): set BENCH_USER and uncomment to let that account run docker.
# usermod -aG docker "$BENCH_USER"
echo "docker_install=COMPLETE (group step not applied)"
