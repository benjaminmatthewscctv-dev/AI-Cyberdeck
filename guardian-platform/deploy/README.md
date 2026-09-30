# Deploying Security Center to a VPS

Tested target: Ubuntu 24.04, 2 vCPU / 4 GB, any provider with a static IPv4.

## What you get
- **Caddy** terminates HTTPS with automatic Let's Encrypt, fronts the dashboard,
  the extension/phone API and DNS-over-HTTPS at `/dns-query`.
- **guardian** container: resolver (tunnel-only on 10.8.0.1), WireGuard server,
  dashboard, add-on API for the extension and phones.
- **ntfy** self-hosted so trusted-contact alerts never leave your box.
- **backup** sidecar: nightly SQLite snapshot, 14 kept.

Port 53 is never exposed publicly. Customers get filtering through WireGuard,
DoH on 443, or the browser extension. This is what stops the box from becoming
an open resolver.

## Steps
1. Point an A record (`guard.yourdomain.com`) at the VPS IP.
2. Copy this repo to the box and unzip `guardian.zip` so the tree is:
   ```
   /opt/guardian/
     guardian/          ← the Guardian core, add-ons already inside (guardian/guardian_addons/)
     deploy/            ← this folder
   ```
3. `sudo bash deploy/install.sh guard.yourdomain.com you@yourdomain.com`
4. The script prints the dashboard URL and generated password.

## Add-ons
Already wired: `guardian/api.py` installs `guardian_addons` at the end of
`create_app` unless `ADDONS=0`. That gives you `/api/ext/*`, `/api/calls/*`,
`/api/devices/tokens` and DNS-over-HTTPS at `/dns-query` on the same port 8080.
The image's health check is `/api/health`.

## Creating device tokens
Dashboard → Devices → "Link a browser or phone". Or:
```
curl -b cookies -X POST https://guard.yourdomain.com/api/devices/tokens \
  -H 'content-type: application/json' -d '{"name":"Mom Chrome","kind":"extension"}'
```
The token is shown once. Paste it into the extension options or scan the QR in the phone app.

## Updating
`sudo bash /opt/guardian/deploy/update.sh`

## Hardening checklist before the first paying customer
- [ ] SSH keys only (`PasswordAuthentication no` in sshd_config)
- [ ] `unattended-upgrades` enabled (installer does this)
- [ ] Off-box backup: rsync `/opt/guardian/backups` nightly somewhere else
- [ ] Rotate `DASHBOARD_PASSWORD` and store in a password manager
- [ ] Status page (UptimeRobot on `https://guard.yourdomain.com/api/health`)
- [ ] Privacy policy published: "allowed lookups are counted, never logged"

## Capture ingest (Security Center)
1. On your home PC: `python -m analysis.keygen` → put the public key in `.env` as `ANALYSIS_PUBLIC_KEY`.
2. On your home PC: `deploy/pki/make-ca.sh ~/pki` → copy **only** `guardian-ca.crt` to `/opt/guardian/caddy/guardian-ca.crt`
   on the VPS (install.sh drops a placeholder CA there so Caddy starts; replace it).
3. Per device: `deploy/pki/issue-client.sh ~/pki moms-pc` → `.crt/.key` for the agent, `.p12` for a phone.
4. `INGEST_REQUIRE_CLIENT_CERT=1` in `.env` refuses any `/api/ingest/*` request without a certificate the CA issued.
   Caddy verifies the cert and forwards its subject as `X-Client-Cert-CN`; the app is only reachable through Caddy.
5. Envelopes leave the box only via `analysis/export.sh` (SSH). The nightly backup includes them; they are sealed.

## Unattended updates
On your home PC: `openssl genpkey -algorithm ed25519 -out release.key && openssl pkey -in release.key -pubout -out release.pub`,
then `deploy/sign-release.sh 2026.09.29 ~/release-keys ~/releases` and serve `~/releases` over HTTPS.
On the box: `release.pub` → `/opt/guardian/release.pub`, `RELEASE_URL=` and `HEALTH_TOKEN=` in `.env`,
`cp deploy/guardian-update.{service,timer} /etc/systemd/system/ && systemctl enable --now guardian-update.timer`.
Nightly: fetch → verify signature → build a new image (old one untouched) → start → gates (/api/health, a DoH query,
a known-bad and a known-good extension check) → keep, or roll back to the previous source and image. Log: `data/update.log`.

## Partner feed
Mint a key on `/center` (or `POST /api/partner/keys`). A resolver pulls `https://your-box/api/partner/feed.rpz` with
`X-Partner-Key`; BIND example: `response-policy { zone "rpz.guardian.local"; };` with the zone fetched by a cron
`curl -H 'X-Partner-Key: gp_…' … > /var/named/rpz.guardian.local; rndc reload`. Set `RPZ_BLOCK_PAGE_HOST` so held
domains land on a page that explains what happened.
