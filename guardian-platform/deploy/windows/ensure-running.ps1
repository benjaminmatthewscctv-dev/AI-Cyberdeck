# ensure-running.ps1 - start the Guardian server and the sentinel if they are not already running.
# Safe to run any number of times: it only starts what is missing. Run by the "guardian-server" scheduled
# task at boot (as SYSTEM, no sign-in needed - since 2026-10-12 this PC is the only Security Center host and
# the house's only resolver), by the Startup-folder shortcut at sign-in as a second line, and by hand after
# the PC wakes from a long sleep:
#   powershell -ExecutionPolicy Bypass -File ensure-running.ps1            start what is missing
#   powershell -ExecutionPolicy Bypass -File ensure-running.ps1 -Install   also add the Startup shortcut
# Every run appends to <Home_>\logs\ensure-running.log, so a task that fails can be diagnosed.
param([switch]$Install, [string]$Home_ = "$env:LOCALAPPDATA\guardian-sentinel")
$ErrorActionPreference = "Stop"
$py = Join-Path $Home_ "venv\Scripts\pythonw.exe"
$launch = Join-Path $PSScriptRoot "launch.py"
# the owning user's profile: derived from Home_ (…\<user>\AppData\Local\guardian-sentinel), because under
# SYSTEM $env:USERPROFILE is the system profile and the sentinel's link marker would never be found
$userProfile = Split-Path (Split-Path (Split-Path $Home_))
$interactive = [Environment]::UserInteractive          # false in session 0 (a boot-time task)

try { Start-Transcript -Path (Join-Path $Home_ "logs\ensure-running.log") -Append | Out-Null } catch {}
Write-Output ("--- {0} as {1}, interactive={2}" -f (Get-Date -Format s), [Environment]::UserName, $interactive)

function Running([string]$what) {
    # match the argument right after launch.py: the install folder is itself called "guardian-sentinel".
    # The venv's python.exe or pythonw.exe may be the launcher (hand starts use python.exe): accept both.
    [bool](Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
           Where-Object { $_.CommandLine -match "launch\.py`"?\s+$what\b" })
}
function Start-Part([string]$what, [string]$arg) {
    if (Running $what) { Write-Output "$what already running"; return }
    $args_ = @("`"$launch`"", $what, "`"$arg`"")
    if ($interactive) {
        Start-Process -FilePath $py -ArgumentList $args_ -WorkingDirectory $Home_ -WindowStyle Hidden
    } else {
        # session 0 has no window station to hide a window in: -WindowStyle would throw there
        Start-Process -FilePath $py -ArgumentList $args_ -WorkingDirectory $Home_
    }
    Write-Output "$what started"
}

Start-Sleep -Seconds 1
Start-Part "server" (Join-Path $Home_ "server.env")
if (Test-Path (Join-Path $userProfile ".guardian-agent")) { Start-Part "sentinel" $Home_ }   # only once the sentinel has been linked

if ($Install) {
    $lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Guardian Security Center.lnk"
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
    $s.TargetPath = "powershell.exe"
    # a short wait lets the boot/logon tasks go first, so this only fills in for a task that did not fire
    $s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"Start-Sleep 45; & '$PSCommandPath'`""
    $s.WindowStyle = 7
    $s.Description = "Starts the Guardian server and sentinel if they are not running"
    $s.Save()
    Write-Output "startup shortcut: $lnk"
}
try { Stop-Transcript | Out-Null } catch {}
