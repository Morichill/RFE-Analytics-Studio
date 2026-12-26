param([string]$Bundle, [string]$Setup, [string]$Location, [string]$Arch)

$ErrorActionPreference = 'Stop'
$runtime = Join-Path $Bundle 'runtime\python.exe'
$work = Split-Path -Parent $Location
$plan = Join-Path $work 'launcher-smoke.json'
'{"version":1,"name":"Offline launcher smoke","repeats":1,"steps":[{"kind":"rigol","action":"capture","args":{}},{"kind":"gw","action":"measure","args":{}}]}' |
    Set-Content -Encoding utf8 -LiteralPath $plan
$previous = '1.8.0-ci'
$version = (Get-Content -Raw -LiteralPath (Join-Path $Bundle 'release.json') | ConvertFrom-Json).version
$oldPath = $env:PATH
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
$env:PIP_NO_INDEX = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:STUDIO_DATA = $null

function Assert-NativeExit([string]$Step, [int]$Expected = 0) {
    if ($LASTEXITCODE -ne $Expected) { throw "$Step exited with $LASTEXITCODE, expected $Expected" }
}

function Invoke-Setup([string]$Target) {
    $process = Start-Process -FilePath $Setup -ArgumentList @('/S', "/D=$Target") -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0) {
        Get-Content -LiteralPath (Join-Path $Target 'install-log.jsonl') -ErrorAction SilentlyContinue
        throw "Setup exited with $($process.ExitCode)"
    }
}

try {
    $portableData = Join-Path $work 'Portable данные'
    & (Join-Path $Bundle 'Start Portable.cmd') --data-dir $portableData validate $plan --demo --format json
    Assert-NativeExit 'Portable launch without Python on PATH'
    if (-not (Test-Path -LiteralPath $portableData)) { throw 'Portable data directory is missing' }

    $fresh = Join-Path $work 'Чистая установка'
    Invoke-Setup $fresh
    $freshLauncher = Join-Path $fresh 'Start Installed.cmd'
    & $freshLauncher run $plan --demo --output (Join-Path $work 'Test runs') --format json
    Assert-NativeExit 'Freshly installed launcher'
    $smokeScript = Join-Path $PSScriptRoot 'smoke_installed.py'
    Push-Location (Join-Path $fresh "versions\$version")
    try {
        & .\runtime\python.exe -B -c "import runpy, sys; runpy.run_path(sys.argv[1], run_name='__main__')" $smokeScript $Arch
        Assert-NativeExit 'Freshly installed simulator GUI'
    } finally {
        Pop-Location
    }
    $process = Start-Process -FilePath (Join-Path $fresh 'Uninstall.exe') -ArgumentList @('/S', "_?=$fresh") -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0 -or (Test-Path -LiteralPath (Join-Path $fresh 'active.json'))) {
        throw 'Fresh installation could not be uninstalled'
    }

    $old = Join-Path $work 'previous bundle'
    @'
import json
from pathlib import Path
import shutil
import sys
from studio.file_io import atomic_json, file_digest
from studio.releases import build_id

source, copy = map(Path, sys.argv[1:3])
shutil.copytree(source, copy)
manifest = copy / "release.json"
data = json.loads(manifest.read_text(encoding="utf-8"))
data["version"] = sys.argv[3]
components = copy / "offline-components.json"
package = json.loads(components.read_text(encoding="utf-8"))
package["version"] = data["version"]
atomic_json(components, package)
data["files"]["offline-components.json"] = file_digest(components)
data["build_id"] = build_id(data)
atomic_json(manifest, data)
'@ | & $runtime -B - $Bundle $old $previous
    Assert-NativeExit 'Previous-version fixture'
    & (Join-Path $old 'Install Studio.cmd') $Location
    Assert-NativeExit 'Offline command installation'

    $pointer = Join-Path $Location 'active.json'
    $data = Join-Path $Location 'Data'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    $receipt = Join-Path $data 'keep.txt'
    Set-Content -LiteralPath $receipt -Value 'operator data'
    $log = Join-Path $Location 'install-log.jsonl'
    Invoke-Setup $Location
    $active = Get-Content -Raw -LiteralPath $pointer | ConvertFrom-Json
    if ($active.version -ne $version -or $active.previous -ne $previous) { throw 'Unexpected active version' }

    $desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) 'RFE Analytics Studio.lnk'
    $program = Join-Path ([Environment]::GetFolderPath('Programs')) 'RFE Analytics Studio.lnk'
    foreach ($path in @($desktop, $program)) {
        if (-not (Test-Path -LiteralPath $path)) { throw "Shortcut missing: $path" }
        & $runtime -B -m studio.windows_shortcut verify $Location $path
        Assert-NativeExit "Shortcut verification: $path"
    }

    $start = Join-Path $Location 'Start Installed.cmd'
    & $start validate $plan --demo --format json
    Assert-NativeExit 'Launch after update'
    $diagnostics = & $start diagnose-install
    Assert-NativeExit 'Installation diagnostics after update'
    if (($diagnostics | Out-String | ConvertFrom-Json).layout -ne 'windows-installed') {
        throw 'Installation diagnostics did not detect the active installation'
    }

    $archivedRun = Join-Path $data 'runs\future'
    New-Item -ItemType Directory -Path $archivedRun -Force | Out-Null
    $archivedPointer = Join-Path $archivedRun 'recording-location.json'
    $external = Join-Path $work 'Detached recording'
    $link = ConvertTo-Json -Compress -InputObject @{schema=1; target=$external; manifest_sha256=('0' * 64)}
    Set-Content -Encoding utf8 -LiteralPath $archivedPointer -Value $link
    $preflight = & $runtime -B -m studio.releases check-update $Bundle $Location
    Assert-NativeExit 'Report unavailable external recording' 2
    $unavailable = ($preflight | Out-String | ConvertFrom-Json).result.archives.unavailable_paths
    if ($unavailable.Count -ne 1 -or $unavailable[0] -ne $external) {
        throw 'Preflight did not report the unavailable external recording path'
    }
    & $runtime -B -m studio.releases rollback $Location
    Assert-NativeExit 'Reject rollback with unavailable external recording' 2
    if ((Get-Content -Raw -LiteralPath $pointer | ConvertFrom-Json).version -ne $version -or
            (Get-Content -Raw -LiteralPath $archivedPointer).Trim() -ne $link) {
        throw 'Incompatible archive changed the active version'
    }
    Remove-Item -LiteralPath $archivedPointer

    $future = Join-Path $data 'studio-project.json'
    '{"version": 999}' | Set-Content -Encoding utf8 -LiteralPath $future
    & $runtime -B -m studio.releases rollback $Location
    Assert-NativeExit 'Reject incompatible rollback' 2
    if ((Get-Content -Raw -LiteralPath $pointer | ConvertFrom-Json).version -ne $version) {
        throw 'Incompatible rollback changed the active version'
    }
    Remove-Item -LiteralPath $future
    & $runtime -B -m studio.releases rollback $Location
    Assert-NativeExit 'Rollback'
    if ((Get-Content -Raw -LiteralPath $pointer | ConvertFrom-Json).version -ne $previous) { throw 'Rollback failed' }
    & $start validate $plan --demo --format json
    Assert-NativeExit 'Launch after rollback'
    $uninstaller = Join-Path $Location 'Uninstall.exe'
    $process = Start-Process -FilePath $uninstaller -ArgumentList @('/S', "_?=$Location") -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0 -or (Test-Path -LiteralPath $pointer) -or (Test-Path -LiteralPath $desktop) -or
            (Test-Path -LiteralPath $program) -or -not (Test-Path -LiteralPath $receipt)) { throw 'Uninstall failed' }
    if (-not (Select-String -Quiet -SimpleMatch '"action": "rollback", "stage": "activated"' -LiteralPath $log)) {
        throw 'Rollback is missing from installation log'
    }
} finally {
    $env:PATH = $oldPath
}
