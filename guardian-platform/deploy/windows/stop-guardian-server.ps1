# Stops the Guardian server on this PC: ends the guardian-server scheduled task, kills whatever listens on its port, and (with
# -Disable, the default) keeps the task from starting it again. Self-elevates: the server runs as SYSTEM, so a normal shell
# cannot stop it; Windows shows one UAC prompt.
#
#   stop-guardian-server.ps1              stop + disable the task
#   stop-guardian-server.ps1 -Enable      re-enable the task and start the server again
param([switch]$Enable, [int]$Port = 8080, [string]$Task = "guardian-server")

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $args = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Port", $Port, "-Task", $Task)
    if ($Enable) { $args += "-Enable" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $args
    exit
}

if ($Enable) {
    schtasks /Change /TN $Task /Enable | Out-Null
    schtasks /Run /TN $Task | Out-Null
    Write-Host "guardian-server task enabled and started." -ForegroundColor Green
} else {
    schtasks /Change /TN $Task /Disable 2>$null | Out-Null
    schtasks /End /TN $Task 2>$null | Out-Null
    $pids = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique
    if ($pids) {
        foreach ($p in $pids) {
            $proc = Get-Process -Id $p -ErrorAction SilentlyContinue
            try { Stop-Process -Id $p -Force -ErrorAction Stop; Write-Host "stopped $($proc.ProcessName) (pid $p) on port $Port" -ForegroundColor Green }
            catch { Write-Host "could not stop pid ${p}: $($_.Exception.Message)" -ForegroundColor Red }
        }
    } else { Write-Host "nothing was listening on port $Port" -ForegroundColor Yellow }
    Start-Sleep 1
    if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { Write-Host "port $Port is STILL in use" -ForegroundColor Red }
    else { Write-Host "port $Port is free; the guardian-server task is disabled (run with -Enable to bring it back)" -ForegroundColor Green }
}
Write-Host ""
Write-Host "Press any key to close..."
$null = $Host.UI.RawUI.ReadKey("NoEcho,IncludeKeyDown")
