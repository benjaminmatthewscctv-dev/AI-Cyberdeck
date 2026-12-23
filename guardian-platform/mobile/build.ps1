# build.ps1 - build (and publish) the Android apps on the home PC (re-runnable).
# Build 17 split the app in two, built from this one project as Gradle flavors:
#   Harbor (-App security, lib/main.dart, com.guardian.securitycenter) and
#   Harbor Money  (-App money,    lib/main_money.dart, com.guardian.money). -App both (the default) builds both.
#   powershell -File build.ps1                       release APKs -> Downloads\Harbor-<version>[-arm64].apk
#                                                                   Downloads\HarborMoney-<version>[-arm64].apk
#   powershell -File build.ps1 -Publish -Notes "..." bump the build number, build, upload to this PC's node, each app
#                                                    on its own release channel (phones update themselves)
#   powershell -File build.ps1 -Publish -Version 0.3.0   new version number (the build number still goes up: Android
#                                                    refuses an update whose version code is lower)
#   powershell -File build.ps1 -Install              also adb-install on the attached phone (USB or wireless adb)
#   powershell -File build.ps1 -App money -Install   just Harbor Money
# Toolchain: Flutter SDK in <drive>:\tools\flutter (this checkout's drive), Android Studio's JDK 21, the Android SDK
# in %LOCALAPPDATA%.
# Signing: the release key (key.properties in <drive>:\Guardian\release-key, or -KeyProperties; read by
# android/app/build.gradle.kts). Both apps must carry it: they trust each other through signature permissions, and
# Android refuses an update signed with another key. Without it a build is signed with the debug key, and -Publish
# refuses to publish (it also checks each APK's certificate before uploading).
param([switch]$Install, [switch]$Publish, [switch]$Production, [string]$Version = "", [string]$Notes = "", [switch]$Mandatory,
      [ValidateSet("both", "security", "money")][string]$App = "both", [string]$Device = "",
      [string]$Flutter = "$(Split-Path -Qualifier $PSScriptRoot)\tools\flutter",
      [string]$KeyProperties = "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\release-key\key.properties", [string]$Node = "http://127.0.0.1:8080",
      [string]$PasswordFile = "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel\data\admin_password.txt")   # the real install (see deploy/windows/ensure-running.ps1)
$ErrorActionPreference = "Stop"
$env:PATH = "$Flutter\bin;$env:PATH"
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
Set-Location $PSScriptRoot
if (Test-Path -LiteralPath $KeyProperties) { $env:RELEASE_KEY_PROPERTIES = $KeyProperties; Write-Output "signing: release key" }
elseif ($Publish) { throw "No release key at ${KeyProperties}: a published build must be signed with the release key." }
else { Write-Output "signing: DEBUG key (no release key found; this build cannot be published)" }

# ---- version: pubspec "version: X.Y.Z+N"; -Publish bumps N (and sets X.Y.Z with -Version; N never goes back down)
# read and write as UTF-8 without a BOM: Windows PowerShell 5.1 otherwise reads it as ANSI (mangling any non-ASCII
# character) and writes a BOM, and pub refuses the result (seen when 0.2.0 was published)
$pubPath = Join-Path $PSScriptRoot "pubspec.yaml"
$utf8 = New-Object System.Text.UTF8Encoding($false)
$pub = [IO.File]::ReadAllText($pubPath, $utf8)
$m = [regex]::Match($pub, '(?m)^version:\s*(\S+?)\+(\d+)\s*$')
$ver = $m.Groups[1].Value; $build = [int]$m.Groups[2].Value
if ($Publish) {
    if ($Version) { $ver = $Version }
    $build += 1          # always up: the APK's version code comes from the build number
    $pub = [regex]::Replace($pub, '(?m)^version:[ 	]*\S+?(
?)$', "version: $ver+$build`$1")
    [IO.File]::WriteAllText($pubPath, $pub, $utf8)
    Write-Output "version $ver build $build"
}
Copy-Item "$env:USERPROFILE\.android\debug.keystore" "$(Split-Path -Qualifier $PSScriptRoot)\Guardian\sentinel\android-debug.keystore" -Force -ErrorAction SilentlyContinue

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
$apps = if ($App -eq "both") { @("security", "money") } else { @($App) }
$built = @()
foreach ($a in $apps) {
    $entry = if ($a -eq "money") { "lib/main_money.dart" } else { "lib/main.dart" }
    $name = if ($a -eq "money") { "HarborMoney" } else { "Harbor" }
    Run "flutter build apk --release --split-per-abi --flavor $a -t $entry $define"
    Run "flutter build apk --release --flavor $a -t $entry $define"
    $ErrorActionPreference = "Stop"
    $arm = "$env:USERPROFILE\Downloads\$name-$ver-arm64.apk"; $all = "$env:USERPROFILE\Downloads\$name-$ver.apk"
    Copy-Item "build\app\outputs\flutter-apk\app-arm64-v8a-$a-release.apk" $arm -Force
    Copy-Item "build\app\outputs\flutter-apk\app-$a-release.apk" $all -Force
    if ($Publish) {
        # what Android will see: each APK's real certificate must be the release key, never the debug one
        $apksigner = Get-ChildItem "$env:ANDROID_HOME\build-tools\*\apksigner.bat" | Sort-Object FullName | Select-Object -Last 1
        foreach ($f in @($arm, $all)) {
            $certs = (cmd /c "`"$($apksigner.FullName)`" verify --print-certs `"$f`" 2>&1") -join "`n"
            if ($LASTEXITCODE -ne 0 -or $certs -match "CN=Android Debug") { throw "$f is not signed with the release key" }
        }
    }
    Write-Output "APK: $arm"; Write-Output "APK: $all"
    $built += @{ app = $a; arm = $arm; all = $all }
    $ErrorActionPreference = "Continue"
}
$ErrorActionPreference = "Stop"
if ($Install) {
    $adb = "$env:ANDROID_HOME\platform-tools\adb.exe"
    $target = if ($Device) { @("-s", $Device) } else { @() }
    foreach ($b in $built) {
        & $adb @target install -r $b.arm
        if ($LASTEXITCODE -ne 0) { throw "adb could not install $($b.arm) (is the phone attached? wireless debugging on?)" }
    }
}

if ($Publish) {
    # 0.4.0 (2026-11-17): PowerShell 5.1 closed the 33 MB upload with "unexpected error on a send" while the same PUT
    # from Python went through; it asks the server "Expect: 100-continue" first. Send the body straight away.
    [System.Net.ServicePointManager]::Expect100Continue = $false
    $pw = (Get-Content $PasswordFile -Raw).Trim()
    Invoke-RestMethod -Uri "$Node/api/login" -Method Post -ContentType "application/json" -Body (@{password=$pw} | ConvertTo-Json) -SessionVariable web | Out-Null
    # Harbor Money first: a phone that updates Harbor and is sent to the Money app must find it there.
    # A run that stops half way can simply be repeated: a file that is already published is not published twice.
    foreach ($b in ($built | Sort-Object { if ($_.app -eq "money") { 0 } else { 1 } })) {
        foreach ($x in @(@{f=$b.arm; abi="arm64-v8a"}, @{f=$b.all; abi="universal"})) {
            $q = "version=$ver&build=$build&abi=$($x.abi)&app=$($b.app)&mandatory=$([int]$Mandatory.IsPresent)&notes=$([uri]::EscapeDataString($Notes))"
            $r = Invoke-RestMethod -Uri "$Node/api/admin/app/releases?$q" -Method Put -ContentType "application/octet-stream" -InFile $x.f -WebSession $web
            Write-Output ("published " + $b.app + " " + $r.release.version + " build " + $r.release.build + " " + $r.release.abi + " (" + [math]::Round($r.release.size/1MB,1) + " MB)")
        }
    }
}
