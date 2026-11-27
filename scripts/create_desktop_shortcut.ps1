<#
Creates or repairs the ForgeAI Desktop shortcut.
Windows chooses taskbar and Desktop icons from a shortcut, not only from the
Qt window icon, so this explicitly keeps both surfaces on the ForgeAI icon.
#>
param(
    [string]$DesktopPath = [Environment]::GetFolderPath('Desktop')
)

$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$shortcutPath = Join-Path $DesktopPath 'ForgeAI.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $projectRoot 'ForgeAI.vbs'
$shortcut.WorkingDirectory = $projectRoot
$shortcut.IconLocation = "$(Join-Path $projectRoot 'assets\forgeai.ico'),0"
$shortcut.Description = 'ForgeAI local development workspace'
$shortcut.Save()

Write-Host "ForgeAI shortcut updated: $shortcutPath"
