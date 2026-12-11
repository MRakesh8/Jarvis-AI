# Registers JARVIS Laptop Watchdog to start automatically at Windows Logon
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) {
    $Pythonw = Join-Path $Root ".venv\Scripts\python.exe"
}
$Script = Join-Path $Root "scripts\laptop_watchdog.py"

$Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$Script`"" -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "JarvisLaptopWatchdog" -Action $Action -Trigger $Trigger -Settings $Settings -Description "Keeps JARVIS laptop connected to Render Cloud Relay and handles remote wake/start commands." -Force | Out-Null
Start-ScheduledTask -TaskName "JarvisLaptopWatchdog"
Write-Host "JarvisLaptopWatchdog installed and started!"
