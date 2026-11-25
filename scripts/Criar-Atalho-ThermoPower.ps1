param([string]$DesktopDirectory = [Environment]::GetFolderPath('DesktopDirectory'))
$ErrorActionPreference = 'Stop'
$batch = Join-Path $PSScriptRoot 'Iniciar-ThermoPower-R7.bat'
$icon = Join-Path $PSScriptRoot 'ThermoPowerMonitor.exe'
if (!(Test-Path -LiteralPath $batch -PathType Leaf) -or !(Test-Path -LiteralPath $icon -PathType Leaf)) {
    throw 'Extraia o pacote completo antes de criar o atalho.'
}
# Keep the shortcut runnable when the removable drive is absent.
$pathLiteral = "'" + $batch.Replace("'", "''") + "'"
$command = @"
`$batch = $pathLiteral
if (!(Test-Path -LiteralPath `$batch -PathType Leaf)) {
    (New-Object -ComObject WScript.Shell).Popup('Conecte o pendrive do ThermoPower. Se a letra mudou, crie o atalho novamente.',0,'ThermoPower Monitor',48) | Out-Null
    exit 2
}
Start-Process -FilePath `$batch -WorkingDirectory (Split-Path -LiteralPath `$batch)
"@
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
$linkPath = Join-Path $DesktopDirectory 'ThermoPower Monitor.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
$link.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$link.Arguments = "-NoProfile -WindowStyle Hidden -EncodedCommand $encoded"
$link.WorkingDirectory = $env:LOCALAPPDATA
$link.IconLocation = "$icon,0"
$link.Save()
Write-Output "Atalho criado em $linkPath"
