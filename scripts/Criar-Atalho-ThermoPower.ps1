param([string]$DesktopDirectory = [Environment]::GetFolderPath('DesktopDirectory'))
$ErrorActionPreference = 'Stop'
$batch = Join-Path $PSScriptRoot 'Iniciar-ThermoPower-R7.bat'
$icon = Join-Path $PSScriptRoot 'ThermoPowerMonitor.exe'
if (!(Test-Path -LiteralPath $batch -PathType Leaf) -or !(Test-Path -LiteralPath $icon -PathType Leaf)) {
    throw 'Extraia o pacote completo antes de criar o atalho.'
}
$shell = New-Object -ComObject WScript.Shell
$linkPath = Join-Path $DesktopDirectory 'ThermoPower.lnk'
$link = $shell.CreateShortcut($linkPath)
$link.TargetPath = $batch
$link.WorkingDirectory = $PSScriptRoot
$link.Arguments = ''
$link.IconLocation = "$icon,0"
$link.Save()
$saved = $shell.CreateShortcut($linkPath)
if ($saved.TargetPath -ne $batch -or $saved.WorkingDirectory -ne $PSScriptRoot) {
    throw 'Falha ao verificar o atalho gravado.'
}
# Keep older desktop and pinned shortcuts working after an upgrade.
$oldPath = Join-Path $DesktopDirectory 'ThermoPower Monitor.lnk'
if (Test-Path -LiteralPath $oldPath -PathType Leaf) {
    $old = $shell.CreateShortcut($oldPath)
    if ($old.Arguments -like '*Iniciar-ThermoPower-R7.bat*' -or
        (Split-Path -Leaf $old.TargetPath) -eq 'Iniciar-ThermoPower-R7.bat') {
        $old.TargetPath = $batch
        $old.Arguments = ''
        $old.WorkingDirectory = $PSScriptRoot
        $old.IconLocation = "$icon,0"
        $old.Save()
    }
}
Write-Output "Atalho criado em $linkPath"
