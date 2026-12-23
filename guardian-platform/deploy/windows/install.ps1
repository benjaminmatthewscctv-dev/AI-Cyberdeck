# install.ps1 - Harbor on the home PC (Windows 11), re-runnable. Mirrors the deckd-ml installer.
#   * venv (Python 3.12) with the server + sentinel requirements
#   * analysis keypair on THIS PC (the home PC is the analysis environment; the private key never leaves it)
#   * server.env with fresh secrets (only written once), data\ and logs\
#   * scheduled task "guardian-server":   the resolver + Harbor + admin panel at logon, restarted if it stops
#   * scheduled task "guardian-sentinel": the desktop sentinel at logon (shadow mode until you switch it)
#   * links the sentinel to the local server, mints an extension token (written to a file, never printed)
# Firewall rules need an elevated shell: run deploy\windows\firewall.ps1 separately.
param(
    [string]$Install = "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel",   # D:\Guardian\sentinel; never %LOCALAPPDATA% (see ensure-running.ps1)
    [string]$Model = "qwen3.5:9b",                     # any model `ollama list` shows; change later from /admin
    [string]$NodeName = $env:COMPUTERNAME.ToLower(),
    [switch]$NoTasks
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$py = "$Install\venv\Scripts\python.exe"; $pyw = "$Install\venv\Scripts\pythonw.exe"
New-Item -ItemType Directory -Force "$Install", "$Install\data", "$Install\logs", "$Install\analysis" | Out-Null

# ---- venv
if (-not (Test-Path $py)) {
    $base = & py -3.12 -c "import sys;print(sys.executable)"
    if (-not $base) { throw "Python 3.12 not found (py -3.12)" }
    & $base -m venv "$Install\venv"
}
& $py -m pip install -q --upgrade pip
& $py -m pip install -q -r "$repo\guardian\requirements-dev.txt" -r "$repo\agent\requirements.txt"
Write-Output "venv: $py"

# ---- analysis keypair (private half stays here, only the public half goes into server.env)
Push-Location $repo
if (-not (Test-Path "$Install\analysis\analysis.key")) { & $py -m analysis.keygen --out "$Install\analysis" | Out-Null }
Pop-Location
$pub = (Get-Content "$Install\analysis\analysis.pub" -Raw).Trim()

# ---- server.env (written once; edit by hand or from /admin afterwards)
$envFile = "$Install\server.env"
$binds = ((Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '169.254*' -and $_.IPAddress -notlike '172.*' } | Select-Object -Expand IPAddress) + '127.0.0.1' | Select-Object -Unique) -join ','
if (-not (Test-Path $envFile)) {
    $salt = -join ((1..32) | ForEach-Object { '{0:x}' -f (Get-Random -Maximum 16) })
@"
# Harbor on $NodeName - loaded by deploy\windows\launch.py for the scheduled task
DATA_DIR=$Install\data
GUARDIAN_NODE_NAME=$NodeName
# Windows Internet Connection Sharing owns 0.0.0.0:53, so bind the LAN, Tailscale and loopback addresses explicitly
DNS_BIND=$binds
DNS_PORT=53
API_BIND=0.0.0.0
API_PORT=8080
ALLOWED_CLIENT_NETS=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,127.0.0.0/8,::1/128,fc00::/7,fe80::/10
WG_ENABLED=false
# shadow first: score everything, block nothing, label the would-be blocks on /admin for two weeks
SHADOW=1
# [TESTING-PHASE] the deck and this PC run over Tailscale from remote networks: tailnet clients on the
# resolver, http:// peers and phone links. Set to 0 (and use https) when this leaves the testing phase.
TESTING_PHASE=1
# [LICENSE-REVIEW] community forums (Reddit) for early warnings: personal use only
WATCH_COMMUNITY=1
LLM_PROVIDER=openai
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_MODEL=$Model
CALLER_SALT=$salt
ANALYSIS_PUBLIC_KEY=$pub
INGEST_RETENTION_DAYS=7
INGEST_REQUIRE_CLIENT_CERT=0
REPORTER_NAME=Harbor
TRUSTED_PROXIES=127.0.0.1
"@ | Out-File -Encoding utf8 $envFile
    Write-Output "wrote $envFile"
}

# ---- scheduled tasks
if (-not $NoTasks) {
    foreach ($t in @("guardian-server", "guardian-sentinel")) {
        Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $t -Confirm:$false -ErrorAction SilentlyContinue
    }
    Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue | Select-Object -Expand OwningProcess -Unique |
        ForEach-Object { if ((Get-Process -Id $_ -ErrorAction SilentlyContinue).Path -like "$Install\*") { Stop-Process -Id $_ -Force } }
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    $srv = New-ScheduledTaskAction -Execute $pyw -Argument "`"$repo\deploy\windows\launch.py`" server `"$envFile`"" -WorkingDirectory "$repo\guardian"
    Register-ScheduledTask -TaskName "guardian-server" -Action $srv -Trigger $trigger -Settings $settings `
        -Description "Harbor: filtering DNS (53), Harbor + admin panel (8080). Env: $envFile" | Out-Null
    $sen = New-ScheduledTaskAction -Execute $pyw -Argument "`"$repo\deploy\windows\launch.py`" sentinel `"$Install`"" -WorkingDirectory "$repo\agent"
    Register-ScheduledTask -TaskName "guardian-sentinel" -Action $sen -Trigger $trigger -Settings $settings `
        -Description "Harbor desktop sentinel (~\.guardian-agent). Shadow mode until 'python -m sentinel mode enforce'." | Out-Null
    Start-ScheduledTask -TaskName "guardian-server"
}

# ---- wait for the server, then link the sentinel and mint an extension token
$ok = $false
for ($i = 0; $i -lt 30 -and -not $ok; $i++) {
    Start-Sleep -Seconds 2
    try { $ok = (Invoke-RestMethod -Uri "http://127.0.0.1:8080/api/health" -TimeoutSec 3).ok } catch {}
}
if (-not $ok) { Write-Warning "server did not answer on :8080; see $Install\logs\server.log"; exit 1 }
$pw = (Get-Content "$Install\data\admin_password.txt" -Raw).Trim()
Push-Location "$repo\agent"
$env:GUARDIAN_SRC = "$repo\guardian"
& $py -m sentinel link --server http://127.0.0.1:8080 --password $pw --name $NodeName --testing-phase | Out-Null   # [TESTING-PHASE]
& $py -m sentinel hook | Out-File -Encoding ascii "$Install\extension-hook-secret.txt"
Pop-Location
$s = Invoke-RestMethod -Uri "http://127.0.0.1:8080/api/login" -Method Post -ContentType "application/json" -Body (@{password=$pw} | ConvertTo-Json) -SessionVariable web
$tok = Invoke-RestMethod -Uri "http://127.0.0.1:8080/api/devices/tokens" -Method Post -ContentType "application/json" -WebSession $web `
    -Body (@{name="$NodeName browser"; kind="extension"} | ConvertTo-Json)
$tok.token | Out-File -Encoding ascii "$Install\extension-token.txt"
if (-not $NoTasks) { Start-ScheduledTask -TaskName "guardian-sentinel" }

Write-Output ""
Write-Output "Harbor is installed."
Write-Output "  admin panel      http://127.0.0.1:8080/admin   (password in $Install\data\admin_password.txt)"
Write-Output "  household view   http://127.0.0.1:8080/        operations  http://127.0.0.1:8080/center"
Write-Output "  extension        chrome://extensions -> Load unpacked -> $repo\extension"
Write-Output "                   options: server http://127.0.0.1:8080, link code in $Install\extension-token.txt,"
Write-Output "                   local agent ON, secret in $Install\extension-hook-secret.txt"
Write-Output "  sentinel         shadow mode; $py -m sentinel status   (run from $repo\agent)"
Write-Output "  logs             $Install\logs\"
Write-Output "  LAN / Tailscale  run deploy\windows\firewall.ps1 from an elevated PowerShell to open 53 and 8080"
