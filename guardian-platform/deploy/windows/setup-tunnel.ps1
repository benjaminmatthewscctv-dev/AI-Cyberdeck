# setup-tunnel.ps1 - Home protection when away (Part 6): set up Guardian's own WireGuard tunnel on this PC.
# The OWNER runs this once from an ELEVATED PowerShell (Run as administrator). It is safe to run again: every step checks
# what is already in place and only does what is missing.
#   powershell -ExecutionPolicy Bypass -File E:\salavage\AI-Cyberdeck\guardian-platform\deploy\windows\setup-tunnel.ps1
#
# What it does, step by step (each step prints what it did; a checklist comes at the end):
#   1. Checks it runs as administrator and that WireGuard for Windows is installed. If not, it downloads the official
#      installer from https://download.wireguard.com/windows-client/wireguard-installer.exe, checks that it is signed by
#      "WireGuard LLC", and installs it.
#   2. Signs in to Guardian on this PC (http://127.0.0.1:8080) with the admin password from data\admin_password.txt
#      (read into memory, never shown), asks Guardian where its tunnel file is (GET /api/admin/tunnel/config-path) and
#      installs it as the Windows service WireGuardTunnel$guardian-home.
#   3. Turns on IP forwarding on the tunnel and the home-network adapter and shares the internet with the tunnel
#      subnet 10.66.66.0/24 (Windows NAT "GuardianTunnel"; if this Windows edition has no NAT, Internet Connection
#      Sharing from the home-network adapter to the tunnel instead). It says which one it used.
#   4. Firewall: allows UDP 51820 in ("Guardian tunnel"), DNS (UDP/TCP 53) from 10.66.66.0/24 ("Guardian tunnel DNS")
#      and the app (TCP 8080) from 10.66.66.0/24 ("Guardian tunnel app").
#   5. Adds 10.66.66.1 to DNS_BIND and 10.66.66.0/24 to ALLOWED_CLIENT_NETS in server.env (a dated backup first, then
#      an atomic rewrite that keeps everything else as it was) and restarts Guardian with restart-server.ps1.
#   6. Prints the router step (forward UDP 51820 to this PC) and the dynamic-DNS step, and how to set the home address.
# remove-tunnel.ps1 undoes steps 2 to 5. What this script changed is kept in data\tunnel\setup-state.json for it.
param(
    [string]$Home_ = "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel",   # same drive as this checkout
    [string]$Server = "http://127.0.0.1:8080",
    [string]$LanAlias = ""                       # the home-network adapter; found automatically when left empty
)
$ErrorActionPreference = "Stop"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { Write-Host "Run this from an elevated PowerShell (Run as administrator)." -ForegroundColor Yellow; exit 1 }

$Tunnel = "guardian-home"
$Service = 'WireGuardTunnel$guardian-home'
$Subnet = "10.66.66.0/24"
$TunnelIp = "10.66.66.1"
$Port = 51820
$NatName = "GuardianTunnel"
$InstallerUrl = "https://download.wireguard.com/windows-client/wireguard-installer.exe"
$WgDir = Join-Path $env:ProgramFiles "WireGuard"
$WireGuardExe = Join-Path $WgDir "wireguard.exe"
$WgExe = Join-Path $WgDir "wg.exe"
$EnvFile = Join-Path $Home_ "server.env"
$PasswordFile = Join-Path $Home_ "data\admin_password.txt"
$StateFile = Join-Path $Home_ "data\tunnel\setup-state.json"
$PrivateNets = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128,fc00::/7,fe80::/10"   # config.py's default

$checklist = New-Object System.Collections.ArrayList
function Step([string]$n, [string]$text) { Write-Host ""; Write-Host "Step ${n}: $text" -ForegroundColor Cyan }
function Say([string]$text) { Write-Host "  $text" }
function Result([string]$what, [bool]$ok, [string]$detail) {
    [void]$checklist.Add([pscustomobject]@{ What = $what; Ok = $ok; Detail = $detail })
    if ($ok) { Write-Host "  OK: $detail" -ForegroundColor Green } else { Write-Host "  Needs attention: $detail" -ForegroundColor Yellow }
}
function Show-Checklist {
    Write-Host ""
    Write-Host "Checklist" -ForegroundColor Cyan
    foreach ($c in $checklist) {
        $mark = if ($c.Ok) { "[done]  " } else { "[to do] " }
        $color = if ($c.Ok) { "Green" } else { "Yellow" }
        Write-Host ("  {0}{1}: {2}" -f $mark, $c.What, $c.Detail) -ForegroundColor $color
    }
}
function Stop-Here([string]$why) {
    Write-Host "  $why" -ForegroundColor Yellow
    Show-Checklist
    Write-Host ""
    Write-Host "Nothing else was changed. Fix the step above and run this script again." -ForegroundColor Yellow
    exit 1
}

# ---------------------------------------------------------------- state kept for remove-tunnel.ps1
function Read-State {
    if (Test-Path -LiteralPath $StateFile) {
        try { return (Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json) } catch { }
    }
    return [pscustomobject]@{}
}
function Save-State($state) {
    $dir = Split-Path $StateFile
    if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $json = $state | ConvertTo-Json -Depth 4
    [IO.File]::WriteAllText($StateFile, $json, (New-Object System.Text.UTF8Encoding($false)))
}
function Set-StateValue($state, [string]$name, $value, [switch]$KeepFirst) {
    $has = $state.PSObject.Properties.Name -contains $name
    if ($has -and $KeepFirst) { return }
    if ($has) { $state.$name = $value } else { $state | Add-Member -NotePropertyName $name -NotePropertyValue $value }
}

# ---------------------------------------------------------------- server.env (same rules as guardian_addons/quicksetup.py)
# The first active line for a key is the one launch.py loads; that line is replaced and later duplicates are dropped.
# A dated copy server.env.bak-<time> is made first (the newest five are kept); the new file is written next to it and
# swapped in, so the file is never half written. Comments, blank lines, order, line endings and a byte-order mark stay.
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

function Health { try { (Invoke-WebRequest -Uri "$Server/api/health" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch { $false } }
function DnsOnTunnel { [bool](Get-NetUDPEndpoint -LocalAddress $TunnelIp -LocalPort 53 -ErrorAction SilentlyContinue) }

Write-Host "Home protection when away: setting up Guardian's home tunnel on this PC." -ForegroundColor Cyan
Write-Host "Install folder: $Home_"
if (-not (Test-Path -LiteralPath $EnvFile)) { Write-Host "Guardian's settings file was not found at $EnvFile. Pass -Home_ <install folder>." -ForegroundColor Yellow; exit 1 }
$state = Read-State

# ================================================================ 1. WireGuard for Windows
Step 1 "WireGuard for Windows"
if ((Test-Path -LiteralPath $WireGuardExe) -and (Test-Path -LiteralPath $WgExe)) {
    Result "WireGuard installed" $true "WireGuard for Windows is already installed."
} else {
    Say "WireGuard is not installed yet. Downloading the official installer from download.wireguard.com..."
    $dl = Join-Path $env:TEMP ("guardian-wireguard-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Force -Path $dl | Out-Null
    $installer = Join-Path $dl "wireguard-installer.exe"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $InstallerUrl -OutFile $installer -UseBasicParsing -TimeoutSec 120
    } catch {
        Remove-Item -LiteralPath $dl -Recurse -Force -ErrorAction SilentlyContinue
        Stop-Here ("The WireGuard installer could not be downloaded ({0}). Check the internet connection." -f $_.Exception.Message)
    }
    $sig = Get-AuthenticodeSignature -FilePath $installer
    $signer = if ($sig.SignerCertificate) { $sig.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) } else { "" }
    if ($sig.Status -ne "Valid" -or $signer -ne "WireGuard LLC") {
        Remove-Item -LiteralPath $dl -Recurse -Force -ErrorAction SilentlyContinue
        Stop-Here ("The downloaded installer is not signed by WireGuard LLC (signature: {0}, signer: '{1}'). It was deleted and not run." -f $sig.Status, $signer)
    }
    Say "The installer is signed by WireGuard LLC. Installing (this can take a minute)..."
    Start-Process -FilePath $installer -Wait
    for ($i = 0; $i -lt 120 -and -not ((Test-Path -LiteralPath $WireGuardExe) -and (Test-Path -LiteralPath $WgExe)); $i++) { Start-Sleep 1 }
    Remove-Item -LiteralPath $dl -Recurse -Force -ErrorAction SilentlyContinue
    if (-not ((Test-Path -LiteralPath $WireGuardExe) -and (Test-Path -LiteralPath $WgExe))) {
        Stop-Here "WireGuard did not finish installing. Install it from https://www.wireguard.com/install/ and run this script again."
    }
    Result "WireGuard installed" $true "WireGuard for Windows was installed."
}

# ================================================================ 2. the tunnel service
Step 2 "Guardian's tunnel as a Windows service"
if (-not (Health)) { Stop-Here "Guardian is not answering at $Server. Start it with ensure-running.ps1 (or restart-server.ps1) and run this again." }
if (-not (Test-Path -LiteralPath $PasswordFile)) { Stop-Here "The admin password file was not found at $PasswordFile." }
$web = $null
$loginOk = $false
try {
    $adminPassword = (Get-Content -LiteralPath $PasswordFile -Raw).Trim()          # kept in memory only, never shown
    $loginBody = @{ password = $adminPassword } | ConvertTo-Json -Compress
    $null = Invoke-WebRequest -Uri "$Server/api/login" -Method Post -Body $loginBody -ContentType "application/json" -SessionVariable web -UseBasicParsing -TimeoutSec 10
    $loginOk = $true
} catch {
    $loginOk = $false
}
$adminPassword = $null; $loginBody = $null
Remove-Variable -Name adminPassword, loginBody -ErrorAction SilentlyContinue
if (-not $loginOk) {
    Stop-Here "Guardian did not accept the admin password from admin_password.txt. If ADMIN_PASSWORD is set in server.env, that one is used instead."
}
try {
    $conf = (Invoke-RestMethod -Uri "$Server/api/admin/tunnel/config-path" -WebSession $web -TimeoutSec 10).path
} catch {
    Stop-Here "Guardian did not give the tunnel file. It may be running older code: restart it with restart-server.ps1 and run this again."
}
if (-not $conf -or -not (Test-Path -LiteralPath $conf)) { Stop-Here "Guardian named a tunnel file that does not exist: $conf" }
Say "Guardian's tunnel file: $conf"

$svc = Get-CimInstance Win32_Service -Filter ("Name='" + $Service + "'") -ErrorAction SilentlyContinue
if ($svc -and -not ([string]$svc.PathName).ToLower().Contains($conf.ToLower())) {
    Say "A tunnel service with this name points at a different file. Replacing it."
    & $WireGuardExe /uninstalltunnelservice $Tunnel | Out-Null
    for ($i = 0; $i -lt 20 -and (Get-Service -Name $Service -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
    $svc = $null
}
if (-not $svc) {
    Say "Installing the tunnel service $Service..."
    & $WireGuardExe /installtunnelservice $conf | Out-Null
    for ($i = 0; $i -lt 30 -and -not (Get-Service -Name $Service -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
} else {
    Say "The tunnel service is already installed."
}
$s = Get-Service -Name $Service -ErrorAction SilentlyContinue
if (-not $s) { Stop-Here "The tunnel service did not appear. Open the WireGuard app to see why, then run this again." }
if ($s.Status -ne "Running") { Start-Service -Name $Service; $s.WaitForStatus("Running", [TimeSpan]::FromSeconds(30)) }
for ($i = 0; $i -lt 30 -and -not (Get-NetIPAddress -IPAddress $TunnelIp -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
if (-not (Get-NetIPAddress -IPAddress $TunnelIp -ErrorAction SilentlyContinue)) {
    Stop-Here "The tunnel service runs, but the tunnel adapter has no address $TunnelIp yet. Restart the PC and run this again."
}
$svcStart = (Get-Service -Name $Service).StartType
if ($svcStart -ne "Automatic") { Set-Service -Name $Service -StartupType Automatic }
Result "Tunnel service" $true "$Service is running and starts with Windows; the tunnel adapter is $TunnelIp."

# ================================================================ 3. forwarding and NAT
Step 3 "Forwarding and internet sharing for $Subnet"
if (-not $LanAlias) {
    # the adapter that holds Guardian's home-network DNS address (first private IPv4 in DNS_BIND), else the default route
    $envInfo = Read-EnvFile $EnvFile
    foreach ($b in @(Split-List ([string](Get-EnvValue $envInfo "DNS_BIND")))) {
        if ($b -eq $TunnelIp -or $b -like "127.*" -or $b -like "100.*") { continue }
        $a = Get-NetIPAddress -IPAddress $b -AddressFamily IPv4 -ErrorAction SilentlyContinue
        if ($a) { $LanAlias = $a.InterfaceAlias; break }
    }
}
if (-not $LanAlias) {
    $r = Get-NetRoute -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue | Where-Object { $_.InterfaceAlias -ne $Tunnel } |
         Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1
    if ($r) { $LanAlias = $r.InterfaceAlias }
}
if (-not $LanAlias) { Stop-Here "The home-network adapter could not be found. Run again with -LanAlias ""Ethernet"" (the adapter's name)." }
Say "Home-network adapter: $LanAlias"

$lanIf = Get-NetIPInterface -InterfaceAlias $LanAlias -AddressFamily IPv4
Set-StateValue $state "lan_alias" $LanAlias
Set-StateValue $state "lan_forwarding_before" ([string]$lanIf.Forwarding) -KeepFirst
Save-State $state
Set-NetIPInterface -InterfaceAlias $Tunnel -AddressFamily IPv4 -Forwarding Enabled
Set-NetIPInterface -InterfaceAlias $LanAlias -AddressFamily IPv4 -Forwarding Enabled
Say "IP forwarding is on for $Tunnel and $LanAlias."

$natUsed = $null
$natOk = $true
$natNote = ""
if (Get-Command New-NetNat -ErrorAction SilentlyContinue) {
    try {
        $existing = Get-NetNat -Name $NatName -ErrorAction SilentlyContinue
        if ($existing -and $existing.InternalIPInterfaceAddressPrefix -eq $Subnet) {
            Say "Windows NAT $NatName is already in place."
        } else {
            if ($existing) { Remove-NetNat -Name $NatName -Confirm:$false }
            New-NetNat -Name $NatName -InternalIPInterfaceAddressPrefix $Subnet | Out-Null
            Say "Windows NAT $NatName was created for $Subnet."
        }
        $natUsed = "netnat"
    } catch {
        $natNote = $_.Exception.Message
        Say "Windows NAT is not available on this edition of Windows ($natNote). Using Internet Connection Sharing instead."
    }
} else {
    Say "Windows NAT is not available on this edition of Windows. Using Internet Connection Sharing instead."
}
if (-not $natUsed) {
    $share = New-Object -ComObject HNetCfg.HNetShare
    $pubConn = $null; $privConn = $null; $inTheWay = @()
    foreach ($c in $share.EnumEveryConnection) {
        $props = $share.NetConnectionProps.Invoke($c)
        $cfg = $share.INetSharingConfigurationForINetConnection.Invoke($c)
        if ($props.Name -eq $LanAlias) { $pubConn = $cfg }
        elseif ($props.Name -eq $Tunnel) { $privConn = $cfg }
        elseif ($cfg.SharingEnabled) { $inTheWay += $props.Name }
    }
    if (-not $pubConn -or -not $privConn) {
        Result "Internet sharing" $false "Internet Connection Sharing could not find the adapters $LanAlias and $Tunnel."
    } elseif ($inTheWay.Count -gt 0) {
        Result "Internet sharing" $false ("Internet Connection Sharing is already used by: {0}. It was left as it is; turn that sharing off and run this again." -f ($inTheWay -join ", "))
    } else {
        if (-not ($pubConn.SharingEnabled -and $pubConn.SharingConnectionType -eq 0)) { $pubConn.EnableSharing(0) }
        if (-not ($privConn.SharingEnabled -and $privConn.SharingConnectionType -eq 1)) { $privConn.EnableSharing(1) }
        # sharing gives the private adapter its own address (192.168.137.1); restarting the tunnel puts 10.66.66.1 back
        Restart-Service -Name $Service
        for ($i = 0; $i -lt 30 -and -not (Get-NetIPAddress -IPAddress $TunnelIp -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
        Set-NetIPInterface -InterfaceAlias $Tunnel -AddressFamily IPv4 -Forwarding Enabled
        $natUsed = "ics"
        Set-StateValue $state "ics_public" $LanAlias
        if (-not (Get-NetIPAddress -IPAddress $TunnelIp -ErrorAction SilentlyContinue)) {
            $natOk = $false
            Result "Internet sharing" $false "Internet Connection Sharing is on, but the tunnel adapter lost $TunnelIp. Restart the PC and run this again."
        }
    }
}
if ($natUsed) {
    Set-StateValue $state "nat" $natUsed
    Save-State $state
}
if ($natUsed -and $natOk) {
    $how = if ($natUsed -eq "netnat") { "Windows NAT ($NatName)" } else { "Internet Connection Sharing from $LanAlias to $Tunnel" }
    Result "Internet sharing" $true "Phones' traffic leaves through the home internet using $how."
}

# ================================================================ 4. firewall
Step 4 "Firewall"
foreach ($n in @("guardian-tunnel-udp", "guardian-tunnel-dns-udp", "guardian-tunnel-dns-tcp", "guardian-tunnel-web")) { Remove-NetFirewallRule -Name $n -ErrorAction SilentlyContinue }
New-NetFirewallRule -Name "guardian-tunnel-udp" -DisplayName "Guardian tunnel" -Direction Inbound -Protocol UDP -LocalPort $Port -Action Allow -Profile Any | Out-Null
New-NetFirewallRule -Name "guardian-tunnel-dns-udp" -DisplayName "Guardian tunnel DNS" -Direction Inbound -Protocol UDP -LocalPort 53 -RemoteAddress $Subnet -Action Allow -Profile Any | Out-Null
New-NetFirewallRule -Name "guardian-tunnel-dns-tcp" -DisplayName "Guardian tunnel DNS" -Direction Inbound -Protocol TCP -LocalPort 53 -RemoteAddress $Subnet -Action Allow -Profile Any | Out-Null
# while the tunnel is up the phone's Tailscale is off (Android allows one VPN at a time), so the app talks to Guardian
# at http://10.66.66.1:8080 or http://<LAN address>:8080 through the tunnel
New-NetFirewallRule -Name "guardian-tunnel-web" -DisplayName "Guardian tunnel app" -Direction Inbound -Protocol TCP -LocalPort 8080,8443 -RemoteAddress $Subnet -Action Allow -Profile Any | Out-Null
Result "Firewall" $true "UDP $Port is allowed in (Guardian tunnel); DNS (53) and the app (TCP 8080, https 8443) are allowed from $Subnet."

# ================================================================ 5. Guardian's settings and restart
Step 5 "Guardian answers DNS on the tunnel"
$envInfo = Read-EnvFile $EnvFile
$changed = @()
$dnsBind = [string](Get-EnvValue $envInfo "DNS_BIND")
$binds = @(Split-List $dnsBind)
if (-not $binds -or $binds -contains "0.0.0.0") {
    Say "DNS_BIND listens on every address already; nothing to add."
} elseif ($binds -notcontains $TunnelIp) {
    Set-EnvValue $envInfo "DNS_BIND" (($binds + $TunnelIp) -join ",")
    $changed += "DNS_BIND"
}
$allowedRaw = Get-EnvValue $envInfo "ALLOWED_CLIENT_NETS"
$nets = if ($null -eq $allowedRaw -or -not $allowedRaw.Trim()) { @(Split-List $PrivateNets) } else { @(Split-List $allowedRaw) }
$nets = @($nets)
if ($nets -notcontains $Subnet) {
    Set-EnvValue $envInfo "ALLOWED_CLIENT_NETS" (($nets + $Subnet) -join ",")
    $changed += "ALLOWED_CLIENT_NETS"
}
if ($changed.Count -gt 0) {
    $backup = Write-EnvFile $envInfo $EnvFile
    Say ("Updated {0} in server.env (backup: {1})." -f ($changed -join " and "), (Split-Path $backup -Leaf))
    $added = @()
    if ($state.PSObject.Properties.Name -contains "env_added") { $added = @($state.env_added) }
    Set-StateValue $state "env_added" (@($added + $changed) | Sort-Object -Unique)
    Save-State $state
} else {
    Say "server.env already has $TunnelIp in DNS_BIND and $Subnet in ALLOWED_CLIENT_NETS."
}
if ($changed.Count -gt 0 -or -not (DnsOnTunnel)) {
    Say "Restarting Guardian so it listens on $TunnelIp..."
    & (Join-Path $PSScriptRoot "restart-server.ps1")
    if ($LASTEXITCODE -ne 0) { Say "restart-server.ps1 reported a problem (see above)." }
    for ($i = 0; $i -lt 20 -and -not (DnsOnTunnel); $i++) { Start-Sleep 1 }
}
if (DnsOnTunnel) {
    Result "Guardian DNS on the tunnel" $true "Guardian answers DNS on $TunnelIp."
} else {
    Result "Guardian DNS on the tunnel" $false "Guardian is not answering DNS on $TunnelIp yet. Run restart-server.ps1, then check Quick setup."
}
$status = $null
try { $status = Invoke-RestMethod -Uri "$Server/api/f/tunnel/status" -WebSession $web -TimeoutSec 15 } catch { }

# ================================================================ 6. router and home address
Step 6 "The router and the home address (done by you, in the UniFi app or console)"
$lanIp = (Get-NetIPAddress -InterfaceAlias $LanAlias -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1).IPAddress
if (-not $lanIp) { $lanIp = "192.168.1.32" }
Say "a) Forward the tunnel port to this PC:"
Say "   UniFi: Settings -> Routing -> Port Forwarding -> Create Entry"
Say "   Name: Guardian tunnel   Protocol: UDP   Port: $Port   Forward to: $lanIp   Forward port: $Port"
Say "b) Give your home a name that stays the same when the internet address changes:"
Say "   UniFi: Settings -> Internet -> (your WAN) -> Dynamic DNS -> Create, for example home.example.ui.com"
Say "c) Tell Guardian that name: open Security Center -> Quick setup -> Settings and keys ->"
Say "   'Home address for phones away from home' (TUNNEL_ENDPOINT), Save, then Restart Guardian."
Say "   Without it, phones use today's public address, which can change."
if ($status) {
    if ($status.ready) {
        Result "Guardian's tunnel check" $true ("Ready. Phones will connect to {0}." -f $status.endpoint)
    } else {
        Result "Guardian's tunnel check" $false ([string]$status.reason)
    }
}
Result "Router port forward" $false "Forward UDP $Port to $lanIp on the router (step 6a). Quick setup turns green once a phone has connected."

Show-Checklist
Write-Host ""
Write-Host "Then, on each phone: open Guardian -> Protect -> Home protection when away, and turn it on." -ForegroundColor Cyan
Write-Host "To undo steps 2 to 5 later: remove-tunnel.ps1 (run as administrator)."
exit 0
