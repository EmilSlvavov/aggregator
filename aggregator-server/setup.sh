#!/usr/bin/env bash
# One-time setup on Ubuntu 22.04. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo ">> Installing Docker (official script)..."
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
  echo ">> Docker installed. Log out and back in (for group access), then run ./setup.sh again."
  exit 0
fi

if [ ! -f .env ]; then
  cp .env.example .env
  sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(openssl rand -hex 24)|" .env
  sed -i "s|^APP_API_TOKEN=.*|APP_API_TOKEN=$(openssl rand -hex 32)|" .env
  chmod 600 .env
  echo ">> Created .env with random passwords."
fi

missing=0
grep -q '^CLAUDE_CODE_OAUTH_TOKEN=.\+' .env || { echo "!! Set CLAUDE_CODE_OAUTH_TOKEN in .env (see README, step 2)"; missing=1; }
instance=$(grep -oP '^INSTANCE_NAME=\K.+' .env || echo aggregator)
port=$(grep -oP '^LOCAL_PORT=\K.+' .env || echo 8000)
if ! docker volume inspect "${instance}_ts-state" >/dev/null 2>&1; then
  grep -q '^TS_AUTHKEY=.\+' .env || { echo "!! Set TS_AUTHKEY in .env for the first start (see README, step 3)"; missing=1; }
fi
[ "$missing" -eq 0 ] || exit 1

mkdir -p backups secrets
docker compose build
docker compose up -d
echo ">> Running. Check with: docker compose ps   and   curl http://127.0.0.1:${port}/health"
