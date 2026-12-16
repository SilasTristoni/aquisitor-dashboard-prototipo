#Requires -RunAsAdministrator
param([string]$Config = "$env:ProgramData\ThermoPowerAgent\agent.json")
$ErrorActionPreference = "Stop"
$exe = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "ThermoPowerAgent.exe")).Path
$profilePath = (Resolve-Path -LiteralPath $Config).Path
$folder = [IO.Path]::GetDirectoryName($profilePath)
if ((Get-Service -Name ThermoPowerAgent -ErrorAction SilentlyContinue)) {
    throw "Servico ja registrado. Atualize o binario com o servico parado."
}
if ($folder -ne "$env:ProgramData\ThermoPowerAgent") {
    throw "Use a pasta dedicada ProgramData\ThermoPowerAgent para os dados locais."
}
& icacls.exe $folder /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' '*S-1-5-19:(OI)(CI)M'
if ($LASTEXITCODE -ne 0) {throw "Falha ao proteger a pasta"}
$command = '"{0}" service --config "{1}"' -f $exe,$profilePath
$created = Invoke-CimMethod -ClassName Win32_Service -MethodName Create -Arguments @{
    Name='ThermoPowerAgent'
    DisplayName='ThermoPower Agent'
    PathName=$command
    ServiceType=[byte]16
    StartMode='Automatic'
    StartName='NT AUTHORITY\LocalService'
}
if ($created.ReturnValue -ne 0) {throw "Falha ao registrar o servico ($($created.ReturnValue))"}
& sc.exe failure ThermoPowerAgent reset= 86400 actions= restart/10000/restart/30000/restart/60000
if ($LASTEXITCODE -ne 0) {throw "Falha ao configurar a recuperacao"}
Start-Service -Name ThermoPowerAgent
Get-Service -Name ThermoPowerAgent
