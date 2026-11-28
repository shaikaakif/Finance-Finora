# Registers Finora to start with Windows. Run PowerShell as Administrator.
# It does not stop Windows from sleeping. For real 24/7 uptime, configure the
# power plan to never sleep or run Finora on an always-on machine.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    throw "Finora is not set up. Run setup.bat first."
}

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$root\run.ps1`"" `
    -WorkingDirectory $root

$trigger = New-ScheduledTaskTrigger -AtStartup

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName "Finora" `
    -Description "Finora private financial assistant (Telegram)" `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -User "SYSTEM" `
    -RunLevel Highest `
    -Force | Out-Null

Write-Host "Finora task installed. It starts at boot and restarts after failure."
Write-Host "Start now:  Start-ScheduledTask -TaskName Finora"
Write-Host "Status:     Get-ScheduledTask -TaskName Finora | Get-ScheduledTaskInfo"
Write-Host "Remove:     Unregister-ScheduledTask -TaskName Finora -Confirm:`$false"
