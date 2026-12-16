param(
    [Parameter(Mandatory=$true)][string]$Python,
    [Parameter(Mandatory=$true)][string]$Output
)
$ErrorActionPreference = "Stop"
$pythonPath=(Resolve-Path -LiteralPath $Python).Path
$root=(Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$target=[IO.Path]::GetFullPath($Output)
if (Test-Path -LiteralPath $target) {throw "Escolha uma pasta nova para preservar as builds anteriores."}
New-Item -ItemType Directory -Path $target | Out-Null
Push-Location -LiteralPath (Join-Path $root 'backend')
try {
    # Use the output drive for both the entry script and the generated spec.
    $entry = Join-Path $target 'worker.py'
    [IO.File]::WriteAllText($entry, "from app.fleet.agent import main`nmain()`n")
    # Windows PowerShell routes PyInstaller's progress on stderr to the error stream.
    $ErrorActionPreference = "Continue"
    & $pythonPath -m PyInstaller --name ThermoPowerAgent --onedir --console --noupx --paths "$root/backend" --distpath "$target/dist" --workpath "$target/work" --specpath $target --collect-all tzdata --add-data "$root/VERSION.txt;." --hidden-import servicemanager --hidden-import win32timezone $entry
    $buildExit = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($buildExit -ne 0) {throw "Falha no PyInstaller"}
    $folder=Join-Path $target 'dist/ThermoPowerAgent'
    foreach ($file in @('scripts/install-agent.ps1','scripts/agent.example.json','docs/AGENT_WINDOWS.md')) {
        Copy-Item -LiteralPath (Join-Path $root $file) -Destination $folder
    }
    & "$folder/ThermoPowerAgent.exe" --help
    if ($LASTEXITCODE -ne 0) {throw "Executavel indisponivel"}
    $zip=Join-Path $target "ThermoPower-Agent-0.7.1-fleet.1-windows-x64.zip"
    & $pythonPath -c "import sys,shutil;shutil.make_archive(sys.argv[1][:-4],'zip',sys.argv[2])" $zip $folder
    if ($LASTEXITCODE -ne 0) {throw "Falha na compactacao"}
    Get-FileHash -Algorithm SHA256 -LiteralPath $zip
} finally {
    Pop-Location
}
