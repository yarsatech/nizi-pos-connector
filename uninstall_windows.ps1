<#
.SYNOPSIS
    Nizi POS Connector — Windows Uninstaller
.DESCRIPTION
    Stops running NiziPOSConnector/ota-updater processes, executes the Inno Setup
    uninstaller if present, removes installation binaries, Start Menu/Desktop shortcuts,
    HKCU Run autostart entries, and purges saved configuration and DPAPI API keys.
#>

$ErrorActionPreference = "SilentlyContinue"

Write-Host "============================================="
Write-Host " Uninstalling Nizi POS Connector (Windows)"
Write-Host "============================================="

# 1. Terminate running instances
Write-Host "Stopping running instances..."
foreach ($procName in @("NiziPOSConnector", "ota-updater")) {
    Get-Process -Name $procName -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 400

# 2. Run Inno Setup uninstaller silently if present
$installDirs = @(
    (Join-Path $env:ProgramFiles "NiziPOSConnector"),
    (Join-Path ${env:ProgramFiles(x86)} "NiziPOSConnector"),
    (Join-Path $env:LOCALAPPDATA "Programs\NiziPOSConnector")
)

foreach ($dir in $installDirs) {
    if ([string]::IsNullOrWhiteSpace($dir)) { continue }
    $unins = Join-Path $dir "unins000.exe"
    if (Test-Path $unins) {
        Write-Host "Running Inno Setup uninstaller ($unins)..."
        Start-Process -FilePath $unins -ArgumentList "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES" -Wait -ErrorAction SilentlyContinue
    }
}

# 3. Remove any remaining installation directories and shortcuts
foreach ($dir in $installDirs) {
    if ([string]::IsNullOrWhiteSpace($dir)) { continue }
    if (Test-Path $dir) {
        Write-Host "Removing $dir..."
        Remove-Item -Path $dir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$shortcutTargets = @(
    (Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\Nizi POS Connector"),
    (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Nizi POS Connector"),
    (Join-Path $env:USERPROFILE "Desktop\Nizi POS Connector.lnk")
)
foreach ($sc in $shortcutTargets) {
    if (Test-Path $sc) {
        Write-Host "Removing shortcut path $sc..."
        Remove-Item -Path $sc -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# 4. Remove HKCU autostart Run entry
$runKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Test-Path $runKey) {
    $existing = Get-ItemProperty -Path $runKey -Name "NiziPOSConnector" -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        Write-Host "Removing HKCU autostart registry entry..."
        Remove-ItemProperty -Path $runKey -Name "NiziPOSConnector" -Force -ErrorAction SilentlyContinue
    }
}

# 5. Purge user configuration, logs, and protected DPAPI API keys
$userDataDirs = @(
    (Join-Path $env:LOCALAPPDATA "Yarsa Tech\Nizi POS Connector"),
    (Join-Path $env:APPDATA "Yarsa Tech\Nizi POS Connector")
)
foreach ($dataDir in $userDataDirs) {
    if (Test-Path $dataDir) {
        Write-Host "Removing user configuration and saved API key ($dataDir)..."
        Remove-Item -Path $dataDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "============================================="
Write-Host "Uninstallation complete! All files and keys removed."
Write-Host "============================================="
