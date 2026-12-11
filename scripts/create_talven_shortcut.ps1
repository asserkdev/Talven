<#!
.SYNOPSIS
Creates or refreshes the Talven desktop shortcut.

.DESCRIPTION
The shortcut launches Talven.vbs so no terminal window flashes. Its icon is
derived from assets/talven-logo.png by build_talven_logo.ps1.
#>
[CmdletBinding()]
param(
    [string]$DesktopPath = [Environment]::GetFolderPath("Desktop")
)

$root = Split-Path -Parent $PSScriptRoot
$logoBuilder = Join-Path $PSScriptRoot "build_talven_logo.ps1"
& $logoBuilder

$target = Join-Path $root "Talven.vbs"
$icon = Join-Path $root "assets\talven.ico"
if (-not (Test-Path -LiteralPath $target)) { throw "Missing launcher: $target" }
if (-not (Test-Path -LiteralPath $icon)) { throw "Missing icon: $icon" }

[IO.Directory]::CreateDirectory($DesktopPath) | Out-Null
$shortcutPath = Join-Path $DesktopPath "Talven.lnk"
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $target
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = "$icon,0"
$shortcut.Description = "Talven - local AI workspace"
$shortcut.Save()

Write-Output "Created Talven shortcut: $shortcutPath"
