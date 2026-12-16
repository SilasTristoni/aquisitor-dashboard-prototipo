@echo off
setlocal DisableDelayedExpansion
set "APP=%~dp0"
for %%I in ("%APP%..\Dados-R7") do set "THERMOPOWER_APP_DATA_DIR=%%~fI"
set "DB=%THERMOPOWER_APP_DATA_DIR%\data\thermopower.db"
if not exist "%APP%ThermoPowerMonitor.exe" goto :package_error
if not exist "%APP%_internal\VERSION.txt" goto :package_error
set "THERMOPOWER_PORTABLE_EXISTING="
if exist "%DB%" (
    set "THERMOPOWER_PORTABLE_EXISTING=1"
    if /I "%~1"=="/novo" goto :existing
    for %%I in ("%DB%") do if %%~zI LSS 100 goto :missing
) else (
    if /I not "%~1"=="/novo" goto :missing
    if exist "%THERMOPOWER_APP_DATA_DIR%" goto :existing
)
set "THERMOPOWER_DATABASE_URL=sqlite:///%DB:\=/%"
set "THERMOPOWER_LOG_DIRECTORY=%THERMOPOWER_APP_DATA_DIR%\logs"
set "THERMOPOWER_REPORT_OUTPUT_DIRECTORY=%THERMOPOWER_APP_DATA_DIR%\reports"
set "TEMP=%THERMOPOWER_APP_DATA_DIR%\temp"
set "TMP=%TEMP%"
if not exist "%TEMP%\." mkdir "%TEMP%"
if not exist "%TEMP%\." (
    echo Nao foi possivel criar a pasta temporaria em "%TEMP%".
    echo Confira a protecao de escrita, o espaco livre e as permissoes de Dados-R7.
    if not defined THERMOPOWER_BATCH_TEST pause
    exit /b 3
)
echo Dados do ensaio em "%DB%"
start "" /wait "%APP%ThermoPowerMonitor.exe"
exit /b %errorlevel%
:package_error
echo Extraia todo o ZIP na pasta R7 antes de iniciar.
goto :error
:missing
echo Banco esperado ausente ou vazio em "%DB%".
echo Copie uma base consistente antes de atualizar. Para instalacao nova, use /novo.
goto :error
:existing
echo A pasta Dados-R7 ja existe. Confira a copia antes de continuar.
:error
if not defined THERMOPOWER_BATCH_TEST pause
exit /b 2
