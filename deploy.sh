#!/usr/bin/env bash
# deploy.sh — Deploy polymarket-bot on a fresh Ubuntu VPS
# Usage: bash deploy.sh <REPO_URL> [--env /path/to/.env]
set -euo pipefail

REPO_URL="${1:?Usage: deploy.sh <REPO_URL> [--env /path/to/.env]}"
ENV_FILE=""
INSTALL_DIR="/opt/polymarket-bot"

# Parse optional --env argument
while [[ $# -gt 1 ]]; do
  case "$2" in
    --env) ENV_FILE="$3"; shift 2 ;;
    *) shift ;;
  esac
done

echo "==> [1/6] Installing system dependencies"
apt-get update -qq
apt-get install -y -qq git curl ca-certificates gnupg

echo "==> [2/6] Installing Docker"
if ! command -v docker &>/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
    | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
    https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    | tee /etc/apt/sources.list.d/docker.list > /dev/null
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
  systemctl enable --now docker
  echo "Docker installed."
else
  echo "Docker already installed, skipping."
fi

echo "==> [3/6] Cloning repository to ${INSTALL_DIR}"
if [[ -d "${INSTALL_DIR}/.git" ]]; then
  git -C "${INSTALL_DIR}" pull --ff-only
else
  git clone "${REPO_URL}" "${INSTALL_DIR}"
fi

echo "==> [4/6] Setting up .env"
if [[ -n "${ENV_FILE}" && -f "${ENV_FILE}" ]]; then
  cp "${ENV_FILE}" "${INSTALL_DIR}/.env"
  echo ".env copied from ${ENV_FILE}"
elif [[ ! -f "${INSTALL_DIR}/.env" ]]; then
  cp "${INSTALL_DIR}/.env.example" "${INSTALL_DIR}/.env"
  echo "WARNING: .env created from .env.example — fill in credentials before starting!"
  echo "  Edit: ${INSTALL_DIR}/.env"
  exit 1
else
  echo ".env already exists, skipping."
fi

echo "==> [5/6] Creating log and data directories"
mkdir -p "${INSTALL_DIR}/logs" "${INSTALL_DIR}/data"

echo "==> [6/6] Building and starting the bot"
cd "${INSTALL_DIR}"
docker compose build --pull
docker compose up -d

echo ""
echo "Done! Bot is running. Useful commands:"
echo "  docker compose -f ${INSTALL_DIR}/docker-compose.yml logs -f"
echo "  docker compose -f ${INSTALL_DIR}/docker-compose.yml stop"
echo "  docker compose -f ${INSTALL_DIR}/docker-compose.yml restart"
