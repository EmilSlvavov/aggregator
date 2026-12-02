#!/usr/bin/env bash
# Pulls the latest code, rebuilds with the latest Claude Code + base images, restarts. Data is kept.
set -euo pipefail
cd "$(dirname "$0")"
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  git pull --ff-only
fi
mkdir -p secrets backups
docker compose pull db tailscale backup
docker compose build --pull
docker compose up -d
docker image prune -f
echo ">> Updated. Check: docker compose ps   and   docker compose logs --tail 20 worker"
