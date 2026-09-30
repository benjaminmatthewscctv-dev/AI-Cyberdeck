#!/usr/bin/env bash
# Issue a client certificate for one box / PC / phone. Each device gets its own; revoke by reissuing the CA list.
#   ./issue-client.sh ~/pki moms-pc
set -euo pipefail
DIR="${1:?pki dir}"; NAME="${2:?device name}"; DAYS="${3:-730}"; cd "$DIR"
openssl ecparam -genkey -name prime256v1 -noout -out "$NAME.key"; chmod 600 "$NAME.key"
openssl req -new -key "$NAME.key" -subj "/CN=$NAME/O=Guardian devices" -out "$NAME.csr"
cat > "$NAME.ext" <<EXT
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EXT
openssl x509 -req -in "$NAME.csr" -CA guardian-ca.crt -CAkey guardian-ca.key -CAcreateserial -days "$DAYS" -sha256 \
  -extfile "$NAME.ext" -out "$NAME.crt"
rm -f "$NAME.csr" "$NAME.ext"
# a PKCS#12 bundle for phones (iOS/Android import this)
openssl pkcs12 -export -inkey "$NAME.key" -in "$NAME.crt" -certfile guardian-ca.crt -name "$NAME" -passout pass:guardian -out "$NAME.p12"
echo "issued $NAME.crt / $NAME.key (agent) and $NAME.p12 (phone, password 'guardian' — change it before sending)"
