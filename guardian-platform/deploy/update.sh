#!/usr/bin/env bash
# Pull new source, rebuild, restart with zero-downtime for Caddy.
set -euo pipefail
cd /opt/guardian
docker compose -f deploy/docker-compose.prod.yml --env-file .env build guardian
docker compose -f deploy/docker-compose.prod.yml --env-file .env up -d guardian
docker image prune -f >/dev/null
docker compose -f deploy/docker-compose.prod.yml --env-file .env ps
