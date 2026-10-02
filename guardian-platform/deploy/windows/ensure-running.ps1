# ensure-running.ps1 - start the Guardian server and the sentinel if they are not already running.
# Safe to run any number of times: it only starts what is missing. A shortcut in the Startup folder runs
# it at sign-in as a second line behind the logon scheduled tasks (which install.ps1 registers), and it is
# the one command to use after the PC wakes from a long sleep:
#   powershell -ExecutionPolicy Bypass -File ensure-running.ps1            start what is missing
#   powershell -ExecutionPolicy Bypass -File ensure-running.ps1 -Install   also add the Startup shortcut
param([switch]$Install, [string]$Home_ = "$env:LOCALAPPDATA\guardian-sentinel")
$ErrorActionPreference = "Stop"
$py = Join-Path $Home_ "venv\Scripts\pythonw.exe"
$launch = Join-Path $PSScriptRoot "launch.py"

function Running([string]$what) {
    # match the argument right after launch.py: the install folder is itself called "guardian-sentinel"
    [bool](Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.CommandLine -match "launch\.py`"?\s+$what\b" })
}
function Start-Part([string]$what, [string]$arg) {
    if (Running $what) { Write-Output "$what already running"; return }
    Start-Process -FilePath $py -ArgumentList "`"$launch`"", $what, "`"$arg`"" -WorkingDirectory $Home_ -WindowStyle Hidden
    Write-Output "$what started"
}

Start-Sleep -Seconds 1
Start-Part "server" (Join-Path $Home_ "server.env")
if (Test-Path "$env:USERPROFILE\.guardian-agent") { Start-Part "sentinel" $Home_ }   # only once the sentinel has been linked

if ($Install) {
    $lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Guardian Security Center.lnk"
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    $s.TargetPath = "powershell.exe"
    # a short wait lets the logon tasks go first, so this only fills in for a task that did not fire
    $s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"Start-Sleep 45; & '$PSCommandPath'`""
    $s.WindowStyle = 7
    $s.Description = "Starts the Guardian server and sentinel if they are not running"
    $s.Save()
    Write-Output "startup shortcut: $lnk"
}
