# build.ps1 - build the Security Center Android APK on the home PC (re-runnable).
#   powershell -File build.ps1            release APK -> Downloads\SecurityCenter-<version>.apk
#   powershell -File build.ps1 -Install   also installs it on the USB-attached phone (adb)
# Toolchain: Flutter SDK in E:\tools\flutter, Android Studio's JDK 21, the Android SDK in %LOCALAPPDATA%.
# The APK is signed with the debug key (fine for sideloading on your own phones); add a keystore to
# android/app/build.gradle.kts before a Play upload.
param([switch]$Install, [string]$Flutter = "E:\tools\flutter")
$ErrorActionPreference = "Stop"
$env:PATH = "$Flutter\bin;$env:PATH"
$env:JAVA_HOME = "C:\Program Files\Android\Android Studio\jbr"
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
Set-Location $PSScriptRoot
flutter pub get | Out-Null
flutter analyze
flutter test
flutter build apk --release
$ver = (Select-String -Path pubspec.yaml -Pattern '^version:\s*(\S+)').Matches[0].Groups[1].Value -replace '\+.*', ''
$out = "$env:USERPROFILE\Downloads\SecurityCenter-$ver.apk"
Copy-Item build\app\outputs\flutter-apk\app-release.apk $out -Force
Write-Output "APK: $out"
if ($Install) { & "$env:ANDROID_HOME\platform-tools\adb.exe" install -r $out }
