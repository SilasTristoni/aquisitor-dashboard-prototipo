param([string]$DesktopDirectory = [Environment]::GetFolderPath('DesktopDirectory'))
$ErrorActionPreference = 'Stop'
$batch = Join-Path $PSScriptRoot 'Iniciar-ThermoPower-R7.bat'
$icon = Join-Path $PSScriptRoot 'ThermoPowerMonitor.exe'
if (!(Test-Path -LiteralPath $batch -PathType Leaf) -or !(Test-Path -LiteralPath $icon -PathType Leaf)) {
    throw 'Extraia o pacote completo antes de criar o atalho.'
}
# Keep the shortcut runnable when the removable drive is absent.
$pathLiteral = "'" + $batch.Replace("'", "''") + "'"
# WScript.Shell truncates long shortcut arguments. Keep the command in Unicode
# text so the removable drive path is stored only once and fits ordinary .lnk files.
$command = "`$batch = $pathLiteral" + '; ' +
    'if (Test-Path -LiteralPath $batch -PathType Leaf) { ' +
    'Start-Process -FilePath $batch -WorkingDirectory (Split-Path -LiteralPath $batch) ' +
    "} else { (New-Object -ComObject WScript.Shell).Popup('Conecte o pendrive do ThermoPower. Se a letra mudou, crie o atalho novamente.',0,'ThermoPower Monitor',48) | Out-Null }"
$launchArguments = '-NoProfile -WindowStyle Hidden -Command "' + $command + '"'
if ($launchArguments.Length -gt 1023) {
    throw 'O caminho do aplicativo excede o limite do atalho. Extraia o pacote em uma pasta mais curta.'
}
$linkPath = Join-Path $DesktopDirectory 'ThermoPower Monitor.lnk'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($linkPath)
$link.TargetPath = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$link.Arguments = $launchArguments
$link.WorkingDirectory = $env:LOCALAPPDATA
$link.IconLocation = "$icon,0"
$link.Save()
if ($shell.CreateShortcut($linkPath).Arguments -cne $launchArguments) {
    throw 'Falha ao verificar o comando do atalho gravado.'
}
Write-Output "Atalho criado em $linkPath"
