# laptop_enable_ssh.ps1 - lets deckhub (the Pi) log in to this Windows PC over Tailscale with its SSH key.
#
# Run ONCE on the laptop in an *administrator* PowerShell:
#   iwr http://100.100.233.56:8110/setup/laptop_enable_ssh.ps1 -OutFile $env:TEMP\s.ps1; powershell -ExecutionPolicy Bypass -File $env:TEMP\s.ps1
#
# What it does:
#   1. installs Windows' own OpenSSH Server (a Windows optional feature) and starts it now and at every boot
#   2. allows port 22 ONLY from Tailscale addresses (100.64.0.0/10) - not from the home WiFi, not from anywhere else
#   3. trusts one key: deckhub's (techup-dev0@deckhub). Passwords still work for you locally; nothing else changes.
#   4. makes PowerShell the shell for SSH sessions
# Undo: Stop-Service sshd; Set-Service sshd -StartupType Disabled; Remove-NetFirewallRule -Name deckd-ssh-tailscale
$ErrorActionPreference = "Stop"
$key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINXASGS4Xe1fb4qlZYJC69qLjvWzJ2I+7nlpPv4mMFjG techup-dev0@deckhub"

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this in an administrator PowerShell (right-click PowerShell > Run as administrator)."
}

Write-Host "1/4 OpenSSH Server"
$cap = Get-WindowsCapability -Online -Name "OpenSSH.Server*"
if ($cap.State -ne "Installed") { Add-WindowsCapability -Online -Name $cap.Name | Out-Null }
Start-Service sshd
Set-Service -Name sshd -StartupType Automatic

Write-Host "2/4 firewall: port 22 from Tailscale only"
Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue | Disable-NetFirewallRule   # the installer's any-address rule
Remove-NetFirewallRule -Name "deckd-ssh-tailscale" -ErrorAction SilentlyContinue
New-NetFirewallRule -Name "deckd-ssh-tailscale" -DisplayName "OpenSSH (Tailscale only, for deckhub)" -Direction Inbound -Protocol TCP `
    -LocalPort 22 -RemoteAddress 100.64.0.0/10 -Action Allow | Out-Null

Write-Host "3/4 trusting deckhub's key"
# Administrators' keys live in one shared file that only SYSTEM and Administrators may read (sshd ignores it otherwise);
# a standard user's in their own profile.
$files = @("$env:ProgramData\ssh\administrators_authorized_keys", "$env:USERPROFILE\.ssh\authorized_keys")
foreach ($f in $files) {
    New-Item -ItemType Directory -Force -Path (Split-Path $f) | Out-Null
    if (-not (Test-Path $f) -or -not (Select-String -Path $f -SimpleMatch $key -Quiet)) { Add-Content -Path $f -Value $key -Encoding ascii }
}
icacls "$env:ProgramData\ssh\administrators_authorized_keys" /inheritance:r /grant "*S-1-5-32-544:F" /grant "SYSTEM:F" | Out-Null

Write-Host "4/4 PowerShell as the SSH shell"
New-ItemProperty -Path "HKLM:\SOFTWARE\OpenSSH" -Name DefaultShell -Value "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -PropertyType String -Force | Out-Null
Restart-Service sshd

Write-Host ""
Write-Host "Done. deckhub can now reach this PC as: ssh $env:USERNAME@$(hostname)  (over Tailscale)"
Write-Host "Windows user name to tell Claude: $env:USERNAME"
