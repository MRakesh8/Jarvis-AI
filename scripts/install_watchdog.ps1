# Registers JARVIS Laptop Watchdog to start automatically at Windows Logon
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) {
    $Pythonw = Join-Path $Root ".venv\Scripts\python.exe"
}
$Script = Join-Path $Root "scripts\laptop_watchdog.py"

# Stop any older running watchdog instances first so the latest code takes over cleanly
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*laptop_watchdog.py*" } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 500

$RegisteredTask = $false
try {
    $Action = New-ScheduledTaskAction -Execute $Pythonw -Argument "`"$Script`"" -WorkingDirectory $Root
    $Trigger = New-ScheduledTaskTrigger -AtLogOn
    $Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName "JarvisLaptopWatchdog" -Action $Action -Trigger $Trigger -Settings $Settings -Description "Keeps JARVIS laptop connected to Render Cloud Relay and handles remote wake/start commands." -Force -ErrorAction Stop | Out-Null
    Start-ScheduledTask -TaskName "JarvisLaptopWatchdog" -ErrorAction Stop
    $RegisteredTask = $true
    Write-Host "JarvisLaptopWatchdog registered via Task Scheduler and started!"
} catch {
    # Non-admin fallback: HKCU Run key + start background process immediately
    $RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
    $Cmd = "`"$Pythonw`" `"$Script`""
    Set-ItemProperty -Path $RunKey -Name "JarvisLaptopWatchdog" -Value $Cmd
    Start-Process -FilePath $Pythonw -ArgumentList "`"$Script`"" -WorkingDirectory $Root -WindowStyle Hidden
    Write-Host "JarvisLaptopWatchdog registered in user Startup (HKCU Run) and started in background!"
}
