# remove-tunnel.ps1 - undo setup-tunnel.ps1 (steps 2 to 5): turn Guardian's home tunnel off on this PC.
# The OWNER runs this from an ELEVATED PowerShell (Run as administrator). Safe to run again; it only removes what is there.
#   powershell -ExecutionPolicy Bypass -File E:\salavage\AI-Cyberdeck\guardian-platform\deploy\windows\remove-tunnel.ps1
#
# What it does, step by step:
#   1. server.env: takes 10.66.66.1 out of DNS_BIND and 10.66.66.0/24 out of ALLOWED_CLIENT_NETS (a dated backup first,
#      then an atomic rewrite that keeps everything else as it was).
#   2. Firewall: removes the "Guardian tunnel", "Guardian tunnel DNS" and "Guardian tunnel app" rules.
#   3. Internet sharing: removes Windows NAT "GuardianTunnel", or turns off the Internet Connection Sharing that
#      setup-tunnel.ps1 turned on, and puts IP forwarding on the home-network adapter back the way it was.
#   4. Removes the tunnel service WireGuardTunnel$guardian-home.
#   5. Restarts Guardian with restart-server.ps1 so it stops listening on 10.66.66.1.
# Left in place on purpose: the WireGuard program (remove it in Settings -> Apps if you like), Guardian's tunnel keys and
# the list of phones (remove phones in the app or Security Center), and the router's port forward (remove it in UniFi).
param(
    [string]$Home_ = "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel"   # same drive as this checkout
)
$ErrorActionPreference = "Stop"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { Write-Host "Run this from an elevated PowerShell (Run as administrator)." -ForegroundColor Yellow; exit 1 }

$Tunnel = "guardian-home"
$Service = 'WireGuardTunnel$guardian-home'
$Subnet = "10.66.66.0/24"
$TunnelIp = "10.66.66.1"
$NatName = "GuardianTunnel"
$WireGuardExe = Join-Path (Join-Path $env:ProgramFiles "WireGuard") "wireguard.exe"
$EnvFile = Join-Path $Home_ "server.env"
$StateFile = Join-Path $Home_ "data\tunnel\setup-state.json"

$checklist = New-Object System.Collections.ArrayList
function Step([string]$n, [string]$text) { Write-Host ""; Write-Host "Step ${n}: $text" -ForegroundColor Cyan }
function Say([string]$text) { Write-Host "  $text" }
function Result([string]$what, [bool]$ok, [string]$detail) {
    [void]$checklist.Add([pscustomobject]@{ What = $what; Ok = $ok; Detail = $detail })
    if ($ok) { Write-Host "  OK: $detail" -ForegroundColor Green } else { Write-Host "  Needs attention: $detail" -ForegroundColor Yellow }
}

# ---------------------------------------------------------------- server.env (same rules as setup-tunnel.ps1)
function Read-EnvFile([string]$path) {
    $raw = [IO.File]::ReadAllBytes($path)
    $bom = $raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF
    $start = if ($bom) { 3 } else { 0 }
    $text = (New-Object System.Text.UTF8Encoding($false)).GetString($raw, $start, $raw.Length - $start)
    $eol = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $trailing = $text.EndsWith("`n") -or $text.EndsWith("`r")
    $lines = New-Object System.Collections.ArrayList
    foreach ($l in ($text -split "\r?\n")) { [void]$lines.Add($l) }
    if ($trailing -and $lines.Count -gt 0 -and $lines[$lines.Count - 1] -eq "") { $lines.RemoveAt($lines.Count - 1) }
    return [pscustomobject]@{ Bom = $bom; Eol = $eol; Trailing = $trailing; Lines = $lines }
}
function Get-LineKey([string]$line) {
    $s = $line.Trim()
    if (-not $s -or $s.StartsWith("#") -or -not $s.Contains("=")) { return $null }
    return $s.Split("=", 2)[0].Trim()
}
function Get-EnvValue($envInfo, [string]$key) {
    foreach ($l in $envInfo.Lines) {
        if ((Get-LineKey $l) -eq $key) { return $l.Split("=", 2)[1].Trim().Trim('"') }
    }
    return $null
}
function Set-EnvValue($envInfo, [string]$key, [string]$value) {
    $out = New-Object System.Collections.ArrayList
    $done = $false
    foreach ($l in $envInfo.Lines) {
        if ((Get-LineKey $l) -eq $key) {
            if (-not $done) { [void]$out.Add("$key=$value") }
            $done = $true
            continue
        }
        [void]$out.Add($l)
    }
    if (-not $done) { [void]$out.Add("$key=$value"); $envInfo.Trailing = $true }
    $envInfo.Lines = $out
}
function Write-EnvFile($envInfo, [string]$path) {
    $body = ($envInfo.Lines -join $envInfo.Eol)
    if ($envInfo.Trailing) { $body += $envInfo.Eol }
    $bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes($body)
    if ($envInfo.Bom) { $bytes = [byte[]](@([byte]0xEF, [byte]0xBB, [byte]0xBF) + $bytes) }
    $backup = "$path.bak-" + (Get-Date -Format "yyyyMMdd-HHmmss")
    $n = 2
    while (Test-Path -LiteralPath $backup) { $backup = "$path.bak-" + (Get-Date -Format "yyyyMMdd-HHmmss") + "-$n"; $n++ }
    Copy-Item -LiteralPath $path -Destination $backup
    $tmp = Join-Path (Split-Path $path) (".{0}.tmp-{1}" -f (Split-Path $path -Leaf), [guid]::NewGuid().ToString("N").Substring(0, 8))
    try {
        [IO.File]::WriteAllBytes($tmp, $bytes)
        [IO.File]::Replace($tmp, $path, [NullString]::Value)    # no second backup: the dated copy above is it
    } finally {
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    }
    $olds = Get-ChildItem -LiteralPath (Split-Path $path) -Filter ((Split-Path $path -Leaf) + ".bak-*") | Sort-Object LastWriteTime, Name
    if ($olds.Count -gt 5) { $olds | Select-Object -First ($olds.Count - 5) | Remove-Item -Force -ErrorAction SilentlyContinue }
    return $backup
}
function Split-List([string]$value) { return @($value -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }

Write-Host "Home protection when away: removing Guardian's home tunnel from this PC." -ForegroundColor Cyan
$state = [pscustomobject]@{}
if (Test-Path -LiteralPath $StateFile) { try { $state = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json } catch { } }
$names = $state.PSObject.Properties.Name

# ================================================================ 1. server.env
Step 1 "Guardian stops answering DNS on the tunnel"
if (-not (Test-Path -LiteralPath $EnvFile)) {
    Result "server.env" $false "Guardian's settings file was not found at $EnvFile; nothing was changed there."
} else {
    $envInfo = Read-EnvFile $EnvFile
    $changed = @()
    $bindsRaw = Get-EnvValue $envInfo "DNS_BIND"
    if ($null -ne $bindsRaw) {
        $binds = @(Split-List $bindsRaw)
        if ($binds -contains $TunnelIp) {
            $keep = @($binds | Where-Object { $_ -ne $TunnelIp })
            if ($keep.Count -gt 0) { Set-EnvValue $envInfo "DNS_BIND" ($keep -join ","); $changed += "DNS_BIND" }
        }
    }
    $netsRaw = Get-EnvValue $envInfo "ALLOWED_CLIENT_NETS"
    if ($null -ne $netsRaw) {
        $nets = @(Split-List $netsRaw)
        if ($nets -contains $Subnet) {
            $keep = @($nets | Where-Object { $_ -ne $Subnet })
            if ($keep.Count -gt 0) { Set-EnvValue $envInfo "ALLOWED_CLIENT_NETS" ($keep -join ","); $changed += "ALLOWED_CLIENT_NETS" }
        }
    }
    if ($changed.Count -gt 0) {
        $backup = Write-EnvFile $envInfo $EnvFile
        Result "server.env" $true ("Took the tunnel out of {0} (backup: {1})." -f ($changed -join " and "), (Split-Path $backup -Leaf))
    } else {
        Result "server.env" $true "server.env has no tunnel addresses; nothing to change."
    }
}

# ================================================================ 2. firewall
Step 2 "Firewall"
$removed = 0
foreach ($n in @("guardian-tunnel-udp", "guardian-tunnel-dns-udp", "guardian-tunnel-dns-tcp", "guardian-tunnel-web")) {
    if (Get-NetFirewallRule -Name $n -ErrorAction SilentlyContinue) { Remove-NetFirewallRule -Name $n; $removed++ }
}
Result "Firewall" $true ("Removed {0} Guardian tunnel rule{1}." -f $removed, $(if ($removed -eq 1) { "" } else { "s" }))

# ================================================================ 3. NAT / sharing and forwarding
Step 3 "Internet sharing and forwarding"
$nat = $null
try { $nat = Get-NetNat -Name $NatName -ErrorAction SilentlyContinue } catch { $nat = $null }
if ($nat) {
    Remove-NetNat -Name $NatName -Confirm:$false
    Result "Windows NAT" $true "Removed Windows NAT $NatName."
} elseif ($names -contains "nat" -and $state.nat -eq "ics") {
    $share = New-Object -ComObject HNetCfg.HNetShare
    $off = @()
    foreach ($c in $share.EnumEveryConnection) {
        $props = $share.NetConnectionProps.Invoke($c)
        $cfg = $share.INetSharingConfigurationForINetConnection.Invoke($c)
        $isOurs = ($props.Name -eq $Tunnel) -or (($names -contains "ics_public") -and $props.Name -eq $state.ics_public)
        if ($isOurs -and $cfg.SharingEnabled) { $cfg.DisableSharing(); $off += $props.Name }
    }
    Result "Internet sharing" $true ("Internet Connection Sharing turned off for: {0}." -f $(if ($off) { $off -join ", " } else { "nothing was on" }))
} else {
    Result "Internet sharing" $true "No Guardian NAT or sharing was found."
}
if ($names -contains "lan_alias" -and $names -contains "lan_forwarding_before" -and $state.lan_forwarding_before -eq "Disabled") {
    try {
        Set-NetIPInterface -InterfaceAlias $state.lan_alias -AddressFamily IPv4 -Forwarding Disabled
        Result "Forwarding" $true ("IP forwarding on {0} is off again, as it was before." -f $state.lan_alias)
    } catch {
        Result "Forwarding" $false ("Could not turn IP forwarding off on {0}: {1}" -f $state.lan_alias, $_.Exception.Message)
    }
} else {
    Result "Forwarding" $true "IP forwarding on the home-network adapter was left as it was before setup."
}

# ================================================================ 4. the tunnel service
Step 4 "Guardian's tunnel service"
if (Get-Service -Name $Service -ErrorAction SilentlyContinue) {
    if (Test-Path -LiteralPath $WireGuardExe) {
        & $WireGuardExe /uninstalltunnelservice $Tunnel | Out-Null
    } else {
        Stop-Service -Name $Service -Force -ErrorAction SilentlyContinue
        & sc.exe delete $Service | Out-Null
    }
    for ($i = 0; $i -lt 30 -and (Get-Service -Name $Service -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
    if (Get-Service -Name $Service -ErrorAction SilentlyContinue) {
        Result "Tunnel service" $false "The tunnel service is still there. Open the WireGuard app and remove the guardian-home tunnel."
    } else {
        Result "Tunnel service" $true "Removed the tunnel service $Service."
    }
} else {
    Result "Tunnel service" $true "The tunnel service was not installed."
}

# ================================================================ 5. restart Guardian
Step 5 "Restart Guardian"
& (Join-Path $PSScriptRoot "restart-server.ps1")
if ($LASTEXITCODE -eq 0) { Result "Guardian" $true "Guardian restarted without the tunnel address." }
else { Result "Guardian" $false "restart-server.ps1 reported a problem (see above)." }
if (Test-Path -LiteralPath $StateFile) { Remove-Item -LiteralPath $StateFile -Force -ErrorAction SilentlyContinue }

Write-Host ""
Write-Host "Checklist" -ForegroundColor Cyan
foreach ($c in $checklist) {
    $mark = if ($c.Ok) { "[done]  " } else { "[to do] " }
    $color = if ($c.Ok) { "Green" } else { "Yellow" }
    Write-Host ("  {0}{1}: {2}" -f $mark, $c.What, $c.Detail) -ForegroundColor $color
}
Write-Host ""
Write-Host "Still in place, if you want to remove them too:" -ForegroundColor Cyan
Write-Host "  - The router's port forward for UDP 51820 (UniFi: Settings -> Routing -> Port Forwarding)."
Write-Host "  - The WireGuard program (Settings -> Apps)."
Write-Host "  - The phones on Guardian's tunnel list (Guardian app -> Protect -> Home protection when away -> Remove this phone)."
Write-Host "Phones can't reach home through the tunnel now; at home, Guardian keeps protecting them through the router."
exit 0
