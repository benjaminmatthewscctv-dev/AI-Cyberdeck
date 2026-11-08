# build.ps1 - build (and publish) the Security Center Android APK on the home PC (re-runnable).
#   powershell -File build.ps1                       release APKs -> Downloads\SecurityCenter-<version>[-arm64].apk
#   powershell -File build.ps1 -Publish -Notes "..." bump the build number, build, upload to this PC's node
#                                                    (phones update themselves; the Pi gets it on the next peer sync)
#   powershell -File build.ps1 -Publish -Version 0.2.0   new version number instead of a build bump
#   powershell -File build.ps1 -Install              also adb-install on the USB-attached phone
# Toolchain: Flutter SDK in E:\tools\flutter, Android Studio's JDK 21, the Android SDK in %LOCALAPPDATA%.
# Signing: the debug keystore (~\.android\debug.keystore, backed up to %LOCALAPPDATA%\guardian-sentinel).
# Every build must use the same key or Android refuses the update; add a real keystore before Play.
param([switch]$Install, [switch]$Publish, [switch]$Production, [string]$Version = "", [string]$Notes = "", [switch]$Mandatory,
      [string]$Flutter = "E:\tools\flutter", [string]$Node = "http://127.0.0.1:8080",
      [string]$PasswordFile = "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel\data\admin_password.txt")   # the real install (see deploy/windows/ensure-running.ps1)
$ErrorActionPreference = "Stop"
$env:PATH = "$Flutter\bin;$env:PATH"
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
Set-Location $PSScriptRoot

# ---- version: pubspec "version: X.Y.Z+N"; -Publish bumps N (or sets X.Y.Z and resets N to 1)
# read and write as UTF-8 without a BOM: Windows PowerShell 5.1 otherwise reads it as ANSI (mangling any non-ASCII
# character) and writes a BOM, and pub refuses the result (seen when 0.2.0 was published)
$pubPath = Join-Path $PSScriptRoot "pubspec.yaml"
$utf8 = New-Object System.Text.UTF8Encoding($false)
$pub = [IO.File]::ReadAllText($pubPath, $utf8)
$m = [regex]::Match($pub, '(?m)^version:\s*(\S+?)\+(\d+)\s*$')
$ver = $m.Groups[1].Value; $build = [int]$m.Groups[2].Value
if ($Publish) {
    if ($Version) { $ver = $Version; $build = 1 } else { $build += 1 }
    $pub = [regex]::Replace($pub, '(?m)^version:[ 	]*\S+?(
?)$', "version: $ver+$build`$1")
    [IO.File]::WriteAllText($pubPath, $pub, $utf8)
    Write-Output "version $ver build $build"
}
Copy-Item "$env:USERPROFILE\.android\debug.keystore" "$env:LOCALAPPDATA\guardian-sentinel\android-debug.keystore" -Force -ErrorAction SilentlyContinue

# PowerShell 5.1 treats a native command's stderr as an error under "Stop"; check exit codes instead
$ErrorActionPreference = "Continue"
function Run([string]$what) { Write-Output "> $what"; cmd /c "$what 2>&1"; if ($LASTEXITCODE -ne 0) { $ErrorActionPreference = "Stop"; throw "failed: $what" } }
# [TESTING-PHASE] testing builds allow plain http to LAN / Tailscale nodes; -Production turns that off
# (Dart const via --dart-define, manifest cleartext via the gradle property) and runs the packaging check.
$tp = if ($Production) { "false" } else { "true" }
$env:ORG_GRADLE_PROJECT_TESTING_PHASE = $tp
$define = "--dart-define=TESTING_PHASE=$tp"
# The node's own https address (GUARDIAN_WEBAPP_NODES), built in as the way home for phones whose stored addresses
# a production build can't use (plain http). Skipped quietly when the node doesn't answer.
try {
    $homeNode = (Invoke-RestMethod -Uri "$Node/app/nodes.json" -TimeoutSec 5).primary
    if ($homeNode -like "https://*") { $define += " --dart-define=HOME_NODE=$homeNode"; Write-Output "home node: $homeNode" }
} catch { Write-Output "home node: not known (the node did not answer)" }
if ($Production) { Run "python ..\tools\testing_phase.py --check" } else { Write-Output "testing-phase build (plain http to home nodes allowed)" }
Run "flutter pub get"
Run "flutter analyze --no-fatal-infos --no-fatal-warnings"
Run "flutter test"
Run "flutter build apk --release --split-per-abi $define"
Run "flutter build apk --release $define"
$ErrorActionPreference = "Stop"
$arm = "$env:USERPROFILE\Downloads\SecurityCenter-$ver-arm64.apk"; $all = "$env:USERPROFILE\Downloads\SecurityCenter-$ver.apk"
Copy-Item build\app\outputs\flutter-apk\app-arm64-v8a-release.apk $arm -Force
Copy-Item build\app\outputs\flutter-apk\app-release.apk $all -Force
Write-Output "APK: $arm"; Write-Output "APK: $all"
if ($Install) { & "$env:ANDROID_HOME\platform-tools\adb.exe" install -r $arm }

if ($Publish) {
    $pw = (Get-Content $PasswordFile -Raw).Trim()
    Invoke-RestMethod -Uri "$Node/api/login" -Method Post -ContentType "application/json" -Body (@{password=$pw} | ConvertTo-Json) -SessionVariable web | Out-Null
    foreach ($x in @(@{f=$arm; abi="arm64-v8a"}, @{f=$all; abi="universal"})) {
        $q = "version=$ver&build=$build&abi=$($x.abi)&mandatory=$([int]$Mandatory.IsPresent)&notes=$([uri]::EscapeDataString($Notes))"
        $r = Invoke-RestMethod -Uri "$Node/api/admin/app/releases?$q" -Method Put -ContentType "application/octet-stream" -InFile $x.f -WebSession $web
        Write-Output ("published " + $r.release.version + " build " + $r.release.build + " " + $r.release.abi + " (" + [math]::Round($r.release.size/1MB,1) + " MB)")
    }
}
