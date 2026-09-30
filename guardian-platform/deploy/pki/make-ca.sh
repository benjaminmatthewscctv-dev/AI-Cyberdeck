#!/usr/bin/env bash
# Create the Guardian device CA. Run ONCE, on your home PC (not the VPS). Keep guardian-ca.key offline.
#   ./make-ca.sh ~/pki
set -euo pipefail
DIR="${1:-$HOME/pki}"; mkdir -p "$DIR"; cd "$DIR"
[ -f guardian-ca.key ] && { echo "guardian-ca.key exists; refusing to overwrite"; exit 1; }
openssl ecparam -genkey -name prime256v1 -noout -out guardian-ca.key
chmod 600 guardian-ca.key
openssl req -x509 -new -key guardian-ca.key -sha256 -days 3650 -subj "/CN=Guardian Device CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -out guardian-ca.crt
echo "CA written to $DIR/guardian-ca.crt  (copy this ONE file to the VPS as caddy/guardian-ca.crt)"
