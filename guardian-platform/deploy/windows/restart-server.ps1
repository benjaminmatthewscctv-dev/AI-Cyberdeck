# restart-server.ps1 - restart the Guardian server that the "guardian-server" task runs as SYSTEM, and prove it.
# Run from an ELEVATED PowerShell (the server belongs to SYSTEM):
#   powershell -ExecutionPolicy Bypass -File E:\salavage\AI-Cyberdeck\guardian-platform\deploy\windows\restart-server.ps1
# Finds the server by the process that owns port 8080 (no -State filter: on this PC Windows reports that socket without
# a Listen state, which made "Get-NetTCPConnection -State Listen" return nothing and the old one-liner stop nothing),
# stops it and its launcher, starts the task, then waits for /api/health and the three DNS listeners.
$ErrorActionPreference = "Stop"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { Write-Host "Run this from an elevated PowerShell (Run as administrator)." -ForegroundColor Yellow; exit 1 }

function Health { try { (Invoke-WebRequest -Uri "http://127.0.0.1:8080/api/health" -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200 } catch { $false } }

$owner = Get-NetTCPConnection -LocalPort 8080 -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -in "0.0.0.0", "::", "127.0.0.1" -and $_.OwningProcess -gt 0 } |
         Select-Object -ExpandProperty OwningProcess -Unique
$targets = @()
foreach ($id in $owner) {
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id"
    if (-not $p -or $p.Name -notmatch '^pythonw?\.exe$') { continue }
    $targets += $id
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)" -ErrorAction SilentlyContinue
    if ($parent -and $parent.Name -match '^pythonw?\.exe$') { $targets += $parent.ProcessId }   # the venv launcher stub
}
# any other copy of "launch.py server" (a duplicate that never got the port)
$targets += Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
            Where-Object { $_.CommandLine -match 'launch\.py"?\s+server' } | Select-Object -ExpandProperty ProcessId
$targets = $targets | Sort-Object -Unique
$started = Get-Date

if ($targets) {
    Write-Host ("Stopping the server: pid " + ($targets -join ", "))
    $targets | ForEach-Object { Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 20 -and (Health); $i++) { Start-Sleep -Milliseconds 500 }
} else {
    Write-Host "No server was running."
}
schtasks /Run /TN guardian-server | Out-Null
Write-Host "Started the guardian-server task; waiting for it to answer..."
for ($i = 0; $i -lt 60 -and -not (Health); $i++) { Start-Sleep 1 }

$up = Health
$new = Get-NetTCPConnection -LocalPort 8080 -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -gt 0 } | Select-Object -First 1
$proc = if ($new) { Get-CimInstance Win32_Process -Filter "ProcessId=$($new.OwningProcess)" } else { $null }
$dns = (Get-NetUDPEndpoint -LocalPort 53 -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -eq $new.OwningProcess } | ForEach-Object LocalAddress) -join ", "
if ($up -and $proc -and $proc.CreationDate -ge $started.AddSeconds(-2)) {
    Write-Host ("Restarted: pid {0}, started {1}, health ok, DNS on {2}" -f $proc.ProcessId, $proc.CreationDate.ToString("HH:mm:ss"), $dns) -ForegroundColor Green
    exit 0
}
Write-Host ("NOT restarted cleanly: health={0} pid={1} started={2}. See $(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel\logs\server.log and C:\Windows\Temp\guardian-ensure-running.log" -f $up, $proc.ProcessId, $(if ($proc) { $proc.CreationDate } else { "-" })) -ForegroundColor Red
exit 1
