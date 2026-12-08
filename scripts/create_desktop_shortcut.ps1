<#
Creates or repairs the Talven Desktop shortcut.
Windows chooses taskbar and Desktop icons from a shortcut, not only from the
Qt window icon, so this explicitly keeps both surfaces on the Talven icon.
#>
param(
    [string]$DesktopPath = [Environment]::GetFolderPath('Desktop')
)

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$shortcutPath = Join-Path $DesktopPath 'Talven.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $projectRoot 'Talven.vbs'
$shortcut.WorkingDirectory = $projectRoot
$iconPath = Join-Path $projectRoot 'assets\talven.ico'
if (Test-Path $iconPath) { $shortcut.IconLocation = "$iconPath,0" }
$shortcut.Description = 'Talven local development workspace'
$shortcut.Save()

Write-Host "Talven shortcut updated: $shortcutPath"
