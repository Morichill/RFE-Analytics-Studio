$ErrorActionPreference = 'Stop'
$pointer = Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $PSScriptRoot 'active.json') | ConvertFrom-Json
if ($pointer.version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.]+)?$') {
    throw 'Invalid Studio version'
}
$release = Join-Path (Join-Path $PSScriptRoot 'versions') $pointer.version
if (-not $env:STUDIO_DATA) {
    $env:STUDIO_DATA = Join-Path $PSScriptRoot 'Data'
}
$launchArgs = @($args)
if ($pointer.project -and $launchArgs -notcontains '--project' -and (
        $launchArgs.Count -eq 0 -or $launchArgs[0] -notin @('validate', 'run', 'export', 'import-legacy'))) {
    $launchArgs += @('--project', $pointer.project)
}
& (Join-Path $release 'runtime\python.exe') -B -m studio @launchArgs
exit $LASTEXITCODE
