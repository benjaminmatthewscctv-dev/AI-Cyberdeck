#!/usr/bin/env bash
# Unattended, health-gated update for the box. Same principle as the robot: an update must never
# leave the service in a state it can't serve from.
#
#   1. fetch the release tarball + its signature from RELEASE_URL; verify with the release public key
#   2. stage into a new source dir, build a new image tagged with the release id (old image untouched)
#   3. start the new container, run health gates: /api/health, a DoH query, an extension check
#      of a known-bad and a known-good domain, all within 90 s
#   4. gates pass -> keep; any gate fails -> restart the previous image and keep the old source
#
# Install: cp deploy/guardian-update.{service,timer} /etc/systemd/system/ && systemctl enable --now guardian-update.timer
set -euo pipefail
cd /opt/guardian
# read only the two keys this script needs; .env is not a shell script
RELEASE_URL="$(grep -E '^RELEASE_URL=' .env 2>/dev/null | head -1 | cut -d= -f2- || true)"
HEALTH_TOKEN="$(grep -E '^HEALTH_TOKEN=' .env 2>/dev/null | head -1 | cut -d= -f2- || true)"
RELEASE_URL="${RELEASE_URL:-}"; RELEASE_PUBKEY="${RELEASE_PUBKEY:-/opt/guardian/release.pub}"
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env"
log() { echo "$(date -u +%FT%TZ) $*" | tee -a /opt/guardian/data/update.log; }

[ -n "$RELEASE_URL" ] || { log "RELEASE_URL not set; nothing to do"; exit 0; }
[ -f "$RELEASE_PUBKEY" ] || { log "no release public key at $RELEASE_PUBKEY; refusing unsigned updates"; exit 1; }

# ---- 1. fetch + verify
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
curl -fsSL "$RELEASE_URL/latest.json" -o "$TMP/latest.json"
curl -fsSL "$RELEASE_URL/latest.json.sig" -o "$TMP/latest.sig"
openssl pkeyutl -verify -pubin -inkey "$RELEASE_PUBKEY" -rawin -in "$TMP/latest.json" -sigfile "$TMP/latest.sig" \
  || { log "SIGNATURE FAILED for latest.json — not applying"; exit 1; }
REL=$(python3 -c "import json,re,sys;r=json.load(open('$TMP/latest.json'))['release'];sys.exit(0) if re.fullmatch(r'[0-9][0-9A-Za-z.\-]{0,40}',r) and print(r) is None else sys.exit(1)")
CUR=$(cat /opt/guardian/RELEASE 2>/dev/null || echo none)
[ "$REL" != "$CUR" ] || { log "already on $REL"; exit 0; }
# never go backwards: a release host that serves an older (still validly signed) release is a downgrade attack
if [ "$CUR" != none ] && [ "$(printf '%s\n%s\n' "$CUR" "$REL" | sort -V | tail -1)" = "$CUR" ]; then
  log "refusing downgrade $CUR -> $REL"; exit 1
fi
curl -fsSL "$RELEASE_URL/guardian-$REL.tar.gz" -o "$TMP/rel.tgz"
curl -fsSL "$RELEASE_URL/guardian-$REL.tar.gz.sig" -o "$TMP/rel.sig"
openssl pkeyutl -verify -pubin -inkey "$RELEASE_PUBKEY" -rawin -in "$TMP/rel.tgz" -sigfile "$TMP/rel.sig" \
  || { log "SIGNATURE FAILED for $REL — not applying"; exit 1; }

# ---- 2. stage + build (old image stays as guardian:current)
mkdir -p "$TMP/src"; tar -xzf "$TMP/rel.tgz" -C "$TMP/src"
IMG=$($COMPOSE config --images 2>/dev/null | grep -i guardian | head -1 || true)
docker tag "$($COMPOSE images -q guardian 2>/dev/null | head -1)" guardian:previous 2>/dev/null || true
rm -rf /opt/guardian/guardian.prev                      # a stale copy from an interrupted run would nest
cp -a /opt/guardian/guardian "/opt/guardian/guardian.prev"
rsync -a --delete "$TMP/src/guardian/" /opt/guardian/guardian/
if ! $COMPOSE build guardian; then log "build failed for $REL; restoring source"; rm -rf /opt/guardian/guardian; mv /opt/guardian/guardian.prev /opt/guardian/guardian; exit 1; fi

# ---- 3. start + health gates
# The container only *exposes* 8080 (never published on the host), so every gate runs inside it.
$COMPOSE up -d guardian
inside() { $COMPOSE exec -T guardian python - "$@"; }
ok=0
for i in $(seq 1 18); do
  sleep 5
  if inside <<'PY' 2>/dev/null
import sys, urllib.request
from dnslib import DNSRecord
u = "http://127.0.0.1:8080"
assert urllib.request.urlopen(u + "/api/health", timeout=8).status == 200
q = bytes(DNSRecord.question("example.com", "A").pack())
# from inside the container the client is 127.0.0.1, which is always inside ALLOWED_CLIENT_NETS
r = urllib.request.urlopen(urllib.request.Request(u + "/dns-query", data=q, headers={"content-type": "application/dns-message"}), timeout=8)
assert r.status == 200 and DNSRecord.parse(r.read()).header.rcode in (0, 2)   # NOERROR, or SERVFAIL if upstream is slow to come up
PY
  then ok=1; break; fi
done
if [ "$ok" = 1 ] && [ -n "${HEALTH_TOKEN:-}" ]; then
  verdicts=$(HEALTH_TOKEN="$HEALTH_TOKEN" $COMPOSE exec -T -e HEALTH_TOKEN guardian python - <<'PY' 2>/dev/null || echo err/err
import json, os, urllib.request
u = "http://127.0.0.1:8080/api/ext/check"
def check(url):
    req = urllib.request.Request(u, data=json.dumps({"url": url}).encode(),
                                 headers={"content-type": "application/json", "Authorization": "Bearer " + os.environ["HEALTH_TOKEN"]})
    return json.load(urllib.request.urlopen(req, timeout=15)).get("action")
print(check("https://secure-paypal-login-verify.com/") + "/" + check("https://www.wikipedia.org/"))
PY
)
  case "$verdicts" in hold/allow|block/allow|warn/allow) ;; *) log "detector gate failed: $verdicts"; ok=0;; esac
fi

# ---- 4. keep or roll back
if [ "$ok" = 1 ]; then
  echo "$REL" > /opt/guardian/RELEASE; rm -rf /opt/guardian/guardian.prev; docker image prune -f >/dev/null
  log "updated to $REL"
else
  log "health gates failed for $REL — rolling back to $CUR"
  rm -rf /opt/guardian/guardian; mv /opt/guardian/guardian.prev /opt/guardian/guardian
  if ! $COMPOSE build guardian >/dev/null 2>&1; then
    [ -n "$IMG" ] && docker tag guardian:previous "$IMG" || true      # restore the old image under the compose name
  fi
  $COMPOSE up -d guardian
  exit 1
fi
