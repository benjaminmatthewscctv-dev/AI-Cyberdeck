#!/usr/bin/env bash
# On your home PC: package the guardian/ tree as a signed release. Ed25519 via openssl.
#   ./sign-release.sh 2026.09.29 ~/release-keys ~/releases
# First time: openssl genpkey -algorithm ed25519 -out release.key && openssl pkey -in release.key -pubout -out release.pub
# Put release.pub on every box as /opt/guardian/release.pub; serve ~/releases over HTTPS as RELEASE_URL.
set -euo pipefail
REL="${1:?release id}"; KEYS="${2:?key dir}"; OUT="${3:?output dir}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
# [TESTING-PHASE] never package with an off-site testing allowance switched on
python3 "$HERE/tools/testing_phase.py" --check || { echo "refusing to package: testing-phase allowances are still on"; exit 1; }
mkdir -p "$OUT"
tar --exclude='__pycache__' --exclude='.pytest_cache' --exclude='tests' -czf "$OUT/guardian-$REL.tar.gz" -C "$HERE" guardian
openssl pkeyutl -sign -inkey "$KEYS/release.key" -rawin -in "$OUT/guardian-$REL.tar.gz" -out "$OUT/guardian-$REL.tar.gz.sig"
printf '{"release":"%s","published":"%s"}\n' "$REL" "$(date -u +%FT%TZ)" > "$OUT/latest.json"
# latest.json is signed too, so a compromised release host cannot point boxes at an older release
openssl pkeyutl -sign -inkey "$KEYS/release.key" -rawin -in "$OUT/latest.json" -out "$OUT/latest.json.sig"
echo "signed release $REL in $OUT"
