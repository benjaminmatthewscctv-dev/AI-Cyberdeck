# ensure-running.ps1 - start the Guardian server and the sentinel if they are not already running.
# Safe to run any number of times: it only starts what is missing. Run by the "guardian-server" scheduled
# task at boot (as SYSTEM, no sign-in needed - since 2026-10-12 this PC is the only Security Center host and
# the house's only resolver), by the Startup-folder shortcut at sign-in as a second line, and by hand after
# the PC wakes from a long sleep:
#   powershell -ExecutionPolicy Bypass -File ensure-running.ps1            start what is missing
#   powershell -ExecutionPolicy Bypass -File ensure-running.ps1 -Install   also add the Startup shortcut
# Every run appends to <Home_>\logs\ensure-running.log AND to C:\Windows\Temp\guardian-ensure-running.log
# (a path SYSTEM can always write), so a task that fails can be diagnosed even when the first cannot be written.
# Default install: E:\Guardian\sentinel - a real path. The earlier %LOCALAPPDATA% install was created from inside
# the Claude desktop app's sandbox, which virtualizes AppData\Local: those files exist only inside its package
# store and the scheduler (as SYSTEM or the user) could not find them ("The system cannot find the file specified").
# The install sits on the same drive as this checkout (<drive>:\Guardian\sentinel), so moving both to another drive needs
# no edits here (the live install moved from E: to D: on 2026-11-07).
param([switch]$Install, [string]$Home_ = $(if (Test-Path "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel\venv") { "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel" } else { "$env:LOCALAPPDATA\guardian-sentinel" }))
$ErrorActionPreference = "Stop"
$fallbackLog = "C:\Windows\Temp\guardian-ensure-running.log"
$homeLog = Join-Path $Home_ "logs\ensure-running.log"
function Note([string]$msg) {
    $line = "{0} [{1}] {2}" -f (Get-Date -Format s), [Environment]::UserName, $msg
    foreach ($p in @($fallbackLog, $homeLog)) { try { Add-Content -Path $p -Value $line -ErrorAction Stop } catch {} }
    Write-Output $msg
}

$py = Join-Path $Home_ "venv\Scripts\pythonw.exe"           # windowless, for interactive sessions
$pyConsole = Join-Path $Home_ "venv\Scripts\python.exe"     # for session 0 (a boot task): no window station there
$launch = Join-Path $PSScriptRoot "launch.py"
# the owning user's profile: the one that holds the sentinel's link marker (.guardian-agent). Under SYSTEM
# $env:USERPROFILE is the system profile and the install folder (E:\Guardian\sentinel) says nothing about the user.
$userProfile = (Get-ChildItem (Split-Path $env:PUBLIC) -Directory -ErrorAction SilentlyContinue |
                Where-Object { Test-Path (Join-Path $_.FullName ".guardian-agent\config.json") } | Select-Object -First 1).FullName
if (-not $userProfile) { $userProfile = $env:USERPROFILE }
$interactive = [Environment]::UserInteractive
Note ("--- start: interactive={0} home={1} script={2}" -f $interactive, $Home_, $PSCommandPath)

function Running([string]$what) {
    # match the argument right after launch.py: the install folder is itself called "guardian-sentinel".
    # The venv's python.exe or pythonw.exe may be the launcher (hand starts use python.exe): accept both.
    # Only THIS install's copy counts (its folder is on the command line): a second node started from the same
    # launcher, such as a throwaway test node on another port, is not "already running" (2026-11-10: it was counted,
    # and the live server was not started again after a restart until the test node was stopped).
    if (Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -match "launch\.py`"?\s+$what\b" -and $_.CommandLine -like "*$Home_*" }) { return $true }
    # a server started by the SYSTEM boot task hides its command line from the signed-in user: the API port
    # listening is proof enough (a second copy would only fail to bind and die)
    if ($what -eq "server") {
        # a real connect: Get-NetTCPConnection sometimes misses a SYSTEM-owned listener from a user session and the
        # sign-in shortcut then started a duplicate that died on the bind (seen 2026-10-18)
        try { $t = New-Object Net.Sockets.TcpClient; $t.Connect("127.0.0.1", 8080); $t.Close(); return $true } catch { return $false }
    }
    return $false
}
function Start-Part([string]$what, [string]$arg) {
    if (Running $what) { Note "$what already running"; return }
    $args_ = @("`"$launch`"", $what, "`"$arg`"")
    if ($interactive) {
        $p = Start-Process -FilePath $py -ArgumentList $args_ -WorkingDirectory $Home_ -WindowStyle Hidden -PassThru
    } else {
        $p = Start-Process -FilePath $pyConsole -ArgumentList $args_ -WorkingDirectory $Home_ -PassThru
    }
    Note ("{0} started (pid {1})" -f $what, $p.Id)
}

try {
    Start-Sleep -Seconds 1
    Start-Part "server" (Join-Path $Home_ "server.env")
    # the sentinel watches the signed-in user's windows and clipboard and keeps its link under that user's profile,
    # so it is only ever started from an interactive session (the Startup shortcut at sign-in), never from the
    # SYSTEM boot task in session 0.
    if ($interactive -and (Test-Path (Join-Path $userProfile ".guardian-agent"))) { Start-Part "sentinel" $Home_ }   # only once linked
    elseif (-not $interactive) { Note "sentinel left to the sign-in shortcut (session 0)" }

    if ($Install) {
        $lnk = Join-Path ([Environment]::GetFolderPath("Startup")) "Guardian Security Center.lnk"
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $s.TargetPath = "powershell.exe"
        # a short wait lets the boot/logon tasks go first, so this only fills in for a task that did not fire
        $s.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"Start-Sleep 45; & '$PSCommandPath'`""
        $s.WindowStyle = 7
        $s.Description = "Starts the Guardian server and sentinel if they are not running"
        $s.Save()
        Note "startup shortcut: $lnk"
    }
    Note "--- done"
} catch {
    Note ("ERROR: {0} | at {1}" -f $_.Exception.Message, $_.InvocationInfo.PositionMessage -replace '\s+', ' ')
    exit 1
}
