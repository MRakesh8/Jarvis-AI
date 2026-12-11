$WshShell = New-Object -ComObject WScript.Shell
$DesktopPath = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path -Path $DesktopPath -ChildPath "JARVIS AI.lnk"
$TargetPath = "D:\Apps\Jarvis AI\run_jarvis.bat"
$IconPath = "D:\Apps\Jarvis AI\config\jarvis.ico"
$WorkingDir = "D:\Apps\Jarvis AI"

$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $TargetPath
$Shortcut.WorkingDirectory = $WorkingDir
if (Test-Path $IconPath) {
    $Shortcut.IconLocation = "$IconPath, 0"
}
$Shortcut.Description = "Start JARVIS AI Voice Assistant"
$Shortcut.Save()
Write-Output "Shortcut created at: $ShortcutPath"
