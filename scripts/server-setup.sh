#!/bin/sh
# One-time preparation of a fresh Ubuntu 22.04/24.04 server (run as root).
# Installs Docker, turns on the firewall (SSH only - the agent opens no ports)
# and automatic security updates. It does not touch any WhatsApp data.
set -eu
if [ "$(id -u)" -ne 0 ]; then echo "run as root (sudo sh scripts/server-setup.sh)" >&2; exit 1; fi
apt-get update
apt-get install -y ca-certificates curl ufw unattended-upgrades rsync
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker
ufw allow OpenSSH
ufw --force enable
dpkg-reconfigure -f noninteractive unattended-upgrades
# a small swap file helps the local transcription model on 2-4 GB servers
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
echo "Server ready. Docker containers restart by themselves after a reboot (restart: unless-stopped)."
