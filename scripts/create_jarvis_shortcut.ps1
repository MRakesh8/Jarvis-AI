$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
$PyW = Join-Path $RootDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $PyW)) {
    $PyW = Join-Path $RootDir ".venv\Scripts\python.exe"
}
$MainPy = Join-Path $RootDir "main.py"
$IconPath = Join-Path $RootDir "config\jarvis.ico"

$DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "JARVIS AI.lnk"
$StartMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$StartLnk = Join-Path $StartMenuDir "JARVIS AI.lnk"

$Wsh = New-Object -ComObject WScript.Shell
foreach ($LnkPath in @($DesktopLnk, $StartLnk)) {
    $Sc = $Wsh.CreateShortcut($LnkPath)
    $Sc.TargetPath = $PyW
    $Sc.Arguments = "`"$MainPy`""
    $Sc.WorkingDirectory = $RootDir
    if (Test-Path $IconPath) {
        $Sc.IconLocation = "$IconPath,0"
    }
    $Sc.Description = "Launch JARVIS AI Assistant"
    $Sc.Save()
    Write-Output "Created: $LnkPath"
}

# Try Windows Shell Pin verbs (Windows 11 restricts programmatic taskbar pinning on some builds)
$Shell = New-Object -ComObject Shell.Application
$Folder = $Shell.Namespace([System.IO.Path]::GetDirectoryName($DesktopLnk))
$Item = $Folder.ParseName([System.IO.Path]::GetFileName($DesktopLnk))
$Pinned = @()
foreach ($verb in $Item.Verbs()) {
    $vName = ($verb.Name -replace "&", "").Trim()
    if ($vName -match "Pin to Start|Pin to taskbar") {
        try {
            $verb.DoIt()
            $Pinned += $vName
        } catch {
            Write-Output "Verb skipped ($vName): $_"
        }
    }
}
if ($Pinned.Count -gt 0) {
    Write-Output ("Shell pinned: " + ($Pinned -join ", "))
} else {
    Write-Output "Taskbar pin verb not exposed by Windows Shell; right-click Desktop 'JARVIS AI' -> Show more options -> Pin to taskbar."
}
