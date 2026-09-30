#!/usr/bin/env bash
# Pull sealed envelopes off the box. Runs the export CLI over SSH, then scp's the file.
# There is no HTTP route for this on purpose; the envelopes are useless without analysis.key anyway.
#   ./export.sh user@your-box ~/guardian-analysis/inbox
set -euo pipefail
HOST="${1:?user@host}"; DEST="${2:-$HOME/guardian-analysis/inbox}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$DEST"
ssh "$HOST" "cd /opt/guardian && docker compose -f deploy/docker-compose.prod.yml exec -T guardian \
  python -m guardian.guardian_addons.ingest export --db /data/guardian.db --out /data/export-$STAMP.jsonl"
scp "$HOST:/opt/guardian/data/export-$STAMP.jsonl" "$DEST/"
ssh "$HOST" "rm -f /opt/guardian/data/export-$STAMP.jsonl"
echo "-> $DEST/export-$STAMP.jsonl"
