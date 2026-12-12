<#
.SYNOPSIS
  Registers (or removes) a Windows Task Scheduler task that starts ScholarPulse at logon.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1 -Uninstall
#>
param(
    [string]$TaskName = "ScholarPulse",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed scheduled task '$TaskName'."
    } else {
        Write-Host "No scheduled task named '$TaskName'."
    }
    exit 0
}

# Prefer the project's virtual environment; pythonw.exe runs without a console window.
$Python = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Python)) {
    $Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"
}
if (-not (Test-Path $Python)) {
    Write-Error "No virtual environment found in $ProjectDir\.venv. Create it first (see README)."
}
if (-not (Test-Path (Join-Path $ProjectDir "config.yaml"))) {
    Write-Error "config.yaml not found in $ProjectDir. Copy config.example.yaml and edit it first."
}

$Action = New-ScheduledTaskAction -Execute $Python `
    -Argument "-m scholarpulse --config `"$ProjectDir\config.yaml`" run --no-browser" `
    -WorkingDirectory $ProjectDir

# Start at logon of the current user, with a short delay so the network and Ollama are up.
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$Trigger.Delay = "PT1M"

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew

$Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Principal $Principal -Description "ScholarPulse research monitor (python -m scholarpulse run)" -Force | Out-Null

Write-Host "Registered scheduled task '$TaskName'."
Write-Host "  Program:   $Python"
Write-Host "  Folder:    $ProjectDir"
Write-Host "Start it now with:  Start-ScheduledTask -TaskName $TaskName"
Write-Host "Then open http://localhost:8765 (or run: python -m scholarpulse run, which just opens the page)."
Write-Host "Logs are written to $ProjectDir\logs\scholarpulse.log"
