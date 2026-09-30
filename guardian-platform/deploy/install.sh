#!/usr/bin/env bash
# Guardian / Security Center — one-shot VPS installer for Ubuntu 24.04.
# Run as root on a fresh VPS:  bash install.sh guard.example.com you@example.com
set -euo pipefail

DOMAIN="${1:?usage: install.sh <domain> <letsencrypt-email>}"
EMAIL="${2:?usage: install.sh <domain> <letsencrypt-email>}"
APP_DIR=/opt/guardian
PUBLIC_IP=$(curl -4 -s https://icanhazip.com || hostname -I | awk '{print $1}')

echo "==> System packages"
apt-get update -q
apt-get install -y -q ca-certificates curl gnupg ufw fail2ban unattended-upgrades wireguard-tools

echo "==> Docker"
if ! command -v docker >/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" > /etc/apt/sources.list.d/docker.list
  apt-get update -q && apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

echo "==> Free port 53 (systemd-resolved keeps 127.0.0.53 only)"
mkdir -p /etc/systemd/resolved.conf.d
cat > /etc/systemd/resolved.conf.d/guardian.conf <<CONF
[Resolve]
DNSStubListener=yes
DNSStubListenerExtra=127.0.0.53
DNS=1.1.1.1 9.9.9.9
CONF
systemctl restart systemd-resolved

echo "==> Kernel: forwarding for WireGuard"
cat > /etc/sysctl.d/99-guardian.conf <<CONF
net.ipv4.ip_forward=1
net.ipv4.conf.all.src_valid_mark=1
CONF
sysctl --system >/dev/null

echo "==> Firewall"
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 51820/udp
# DNS is NOT opened to the world. Customers reach it over WireGuard (10.8.0.1)
# or DNS-over-HTTPS on 443. An open resolver on 53 gets abused within hours.
ufw --force enable

echo "==> fail2ban for ssh"
systemctl enable --now fail2ban

echo "==> App directory"
mkdir -p "$APP_DIR"/{data,caddy,ntfy}
cp -r "$(dirname "$0")"/. "$APP_DIR"/deploy/ 2>/dev/null || true
cd "$APP_DIR"

if [ ! -f .env ]; then
  cp deploy/guardian.env.example .env
  sed -i "s|^PUBLIC_HOST=.*|PUBLIC_HOST=$DOMAIN|" .env
  sed -i "s|^ACME_EMAIL=.*|ACME_EMAIL=$EMAIL|" .env
  sed -i "s|^SESSION_SECRET=.*|SESSION_SECRET=$(openssl rand -hex 32)|" .env
  sed -i "s|^CALLER_SALT=.*|CALLER_SALT=$(openssl rand -hex 16)|" .env
  TOPIC="guardian-$(openssl rand -hex 6)"
  sed -i "s|^NTFY_TOPIC=.*|NTFY_TOPIC=$TOPIC|" .env
  sed -i "s|^NTFY_URL=.*|NTFY_URL=http://ntfy:80/$TOPIC|" .env
  sed -i "s|^DASHBOARD_PASSWORD=.*|DASHBOARD_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=')|" .env
  chmod 600 .env
  echo "    wrote .env with fresh secrets"
fi
export DOMAIN EMAIL
envsubst '$DOMAIN $EMAIL' < deploy/Caddyfile.template > caddy/Caddyfile

# Device CA for mTLS on /api/ingest/*. The real CA is made on your home PC (deploy/pki/make-ca.sh)
# and only its .crt is copied here. Until then a throwaway CA is generated so Caddy starts; no device
# can present a cert it signed, so ingest simply refuses everything — the safe default.
if [ ! -s caddy/guardian-ca.crt ]; then
  openssl ecparam -genkey -name prime256v1 -noout -out /tmp/tmp-ca.key
  openssl req -x509 -new -key /tmp/tmp-ca.key -sha256 -days 30 -subj "/CN=Guardian placeholder CA (replace me)" \
    -addext "basicConstraints=critical,CA:TRUE" -out caddy/guardian-ca.crt
  rm -f /tmp/tmp-ca.key
  echo "    !! placeholder device CA in caddy/guardian-ca.crt — replace with your real guardian-ca.crt (deploy/pki/make-ca.sh)"
fi

echo "==> Bring it up"
[ -d guardian ] || { echo "!! Put the Guardian source (the guardian/ folder from guardian.zip) at $APP_DIR/guardian and re-run."; exit 1; }
docker compose -f deploy/docker-compose.prod.yml --env-file .env up -d --build

echo "==> ntfy: trusted-contact reader account"
sleep 5
NTFY_PASS=$(openssl rand -base64 15 | tr -d '/+=')
docker compose -f deploy/docker-compose.prod.yml --env-file .env exec -T ntfy sh -c \
  "NTFY_PASSWORD=$NTFY_PASS ntfy user add contact 2>/dev/null; ntfy access contact '$(grep ^NTFY_TOPIC .env | cut -d= -f2)' ro" || true

echo
echo "Done.  Dashboard:  https://$DOMAIN/    Operations: https://$DOMAIN/center"
echo "       Alerts:     ntfy app -> server https://$DOMAIN/ntfy, user 'contact', password $NTFY_PASS"
echo "                   topic $(grep ^NTFY_TOPIC .env | cut -d= -f2)"
echo "       Password:   $(grep ^DASHBOARD_PASSWORD .env | cut -d= -f2)"
echo "       DoH for phones/browsers: https://$DOMAIN/dns-query"
echo "       Point your DNS A record for $DOMAIN at $PUBLIC_IP if you haven't."
