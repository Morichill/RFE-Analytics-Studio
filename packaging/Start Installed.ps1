$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'launcher\python.exe') -B (Join-Path $PSScriptRoot 'Start Installed.pyw') @args
exit $LASTEXITCODE
