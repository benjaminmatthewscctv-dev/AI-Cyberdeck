# install_laptop.ps1 - sets up the deck's ML side on the home PC (run over SSH from deckhub; the venv is made by the pip install).
#   * models\yolo11s.onnx  exported once from Ultralytics' YOLO11s (export_model.py)
#   * firewall: port 8120 (person detector) from Tailscale addresses only
#   * scheduled task "deckd-detector": starts person_detector.py at logon, restarts it if it stops
#   * scheduled task "deckd-camvitals": hourly, camera_vitals.py on the newest SkyViper recordings
#   * scheduled task "deckd-train": 04:30 every day, pulls deckhub's dataset and retrains (train_csi.py --cnn; reports\)
$ErrorActionPreference = "Stop"
$d = "$env:USERPROFILE\deckd-ml"; $py = "$d\venv\Scripts\python.exe"; $pyw = "$d\venv\Scripts\pythonw.exe"
Set-Location $d
if (-not (Test-Path "$d\token")) { throw "deckd-ml\token missing (deckhub copies it)" }
New-Item -ItemType Directory -Force "$d\models" | Out-Null
& $py "$d\export_model.py" yolo11s          # exports once, then puts onnxruntime-directml back (Ultralytics swaps in the CPU one)
Write-Output ("model: " + (Get-Item "$d\models\yolo11s.onnx").Length + " bytes")
Remove-NetFirewallRule -Name "deckd-detector-tailscale" -ErrorAction SilentlyContinue
New-NetFirewallRule -Name "deckd-detector-tailscale" -DisplayName "deckd person detector (Tailscale only)" -Direction Inbound -Protocol TCP `
    -LocalPort 8120 -RemoteAddress 100.64.0.0/10 -Action Allow | Out-Null
Stop-ScheduledTask -TaskName "deckd-detector" -ErrorAction SilentlyContinue
# stopping the task does not always end its pythonw: free the port explicitly so the new code/model is what answers
Get-NetTCPConnection -LocalPort 8120 -State Listen -ErrorAction SilentlyContinue | Select-Object -Expand OwningProcess -Unique |
    ForEach-Object { Stop-Process -Id $_ -Force }
Unregister-ScheduledTask -TaskName "deckd-detector" -Confirm:$false -ErrorAction SilentlyContinue
$action = New-ScheduledTaskAction -Execute $pyw -Argument "person_detector.py" -WorkingDirectory $d
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "deckd-detector" -Action $action -Trigger $trigger -Settings $settings -Description "deckd person detector for deckhub (port 8120, Tailscale only)" | Out-Null
Start-ScheduledTask -TaskName "deckd-detector"
Unregister-ScheduledTask -TaskName "deckd-train" -Confirm:$false -ErrorAction SilentlyContinue
$train = New-ScheduledTaskAction -Execute $pyw -Argument "train_csi.py --cnn" -WorkingDirectory $d
Register-ScheduledTask -TaskName "deckd-train" -Action $train -Trigger (New-ScheduledTaskTrigger -Daily -At 4:30am) `
    -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3)) `
    -Description "deckd: pull the CSI + ground-truth dataset from deckhub and retrain" | Out-Null
Unregister-ScheduledTask -TaskName "deckd-camvitals" -Confirm:$false -ErrorAction SilentlyContinue
$cv = New-ScheduledTaskAction -Execute $pyw -Argument "camera_vitals.py --hours 3" -WorkingDirectory $d
Register-ScheduledTask -TaskName "deckd-camvitals" -Action $cv `
    -Trigger (New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Hours 1)) `
    -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 50) -MultipleInstances IgnoreNew) `
    -Description "deckd: breathing/heart rate from the SkyViper recordings, cross-checked with the watch" | Out-Null
Write-Output "installed; detector: $((Get-ScheduledTask -TaskName deckd-detector).State), camera vitals: $((Get-ScheduledTask -TaskName deckd-camvitals).State), nightly training: $((Get-ScheduledTask -TaskName deckd-train).State)"
