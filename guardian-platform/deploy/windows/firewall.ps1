# firewall.ps1 - run from an ELEVATED PowerShell once. Opens the resolver and the Security Center to the
# home LAN and the Tailscale network only (the Pi 5 "deckhub" peer syncs over Tailscale).
$ErrorActionPreference = "Stop"
$nets = @("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "100.64.0.0/10")
foreach ($r in @("guardian-dns-udp", "guardian-dns-tcp", "guardian-web")) { Remove-NetFirewallRule -Name $r -ErrorAction SilentlyContinue }
New-NetFirewallRule -Name "guardian-dns-udp" -DisplayName "Guardian DNS (LAN + Tailscale)" -Direction Inbound -Protocol UDP -LocalPort 53 -RemoteAddress $nets -Action Allow | Out-Null
New-NetFirewallRule -Name "guardian-dns-tcp" -DisplayName "Guardian DNS TCP (LAN + Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 53 -RemoteAddress $nets -Action Allow | Out-Null
New-NetFirewallRule -Name "guardian-web" -DisplayName "Guardian Security Center (LAN + Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 8080,8443 -RemoteAddress $nets -Action Allow | Out-Null
Write-Output "firewall: 53/udp, 53/tcp, 8080/tcp, 8443/tcp (https for the app) open to $($nets -join ', ')"
