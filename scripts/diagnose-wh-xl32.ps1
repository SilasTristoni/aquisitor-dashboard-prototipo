param([string]$Port, [ValidateRange(1,247)][int]$Unit=1,
      [ValidateRange(300,4000000)][int]$Baud=19200,
      [ValidateRange(0,3600)][int]$Duration=0, [switch]$Grouped,
      [string]$OutputFile)
$ErrorActionPreference = 'Stop'
if (-not $Port) {
    [IO.Ports.SerialPort]::GetPortNames()
    Write-Host 'Indique -Port COMx para consultar um WH-XL-32 associado. Feche Instrument e ThermoPower.'
    return
}
if (-not $OutputFile) {
    $OutputFile = Join-Path $PWD ('WH-XL32-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.jsonl')
}
$OutputFile = [IO.Path]::GetFullPath($OutputFile)
if (Test-Path -LiteralPath $OutputFile) { throw 'Escolha um arquivo de saida novo.' }
$exe = Join-Path $PSScriptRoot 'ThermoPowerMonitor.exe'
$paramsList = @('--diagnose-wh-xl32','--port',$Port,'--unit',$Unit,'--baud',$Baud,'--duration',$Duration,'--output',('"' + $OutputFile + '"'))
if ($Grouped) { $paramsList += '--grouped' }
$run = Start-Process -FilePath $exe -ArgumentList $paramsList -PassThru -Wait -WindowStyle Hidden
if (Test-Path -LiteralPath $OutputFile) {
    Get-Content -LiteralPath $OutputFile | ForEach-Object {
        $scan = $_ | ConvertFrom-Json
        if ($scan.error) { Write-Warning $scan.error }
        if ($scan.temperature_c) {
            for ($i=0; $i -lt 32; $i++) {
                Write-Output ('CH{0}: {1} {2}' -f ($i+1), $scan.temperature_c[$i], $scan.quality[$i])
            }
            Write-Output ('Varredura: {0:N3} s. Latencias por consulta em {1}' -f $scan.seconds,$OutputFile)
        }
    }
}
if ($run.ExitCode -ne 0) { throw 'Diagnostico falhou. Confira o arquivo de saida, a COM e o modo Modbus.' }
