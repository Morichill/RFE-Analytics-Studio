param([string]$Bundle, [string]$Setup, [string]$Location)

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

try {
    $portableData = Join-Path $work 'Portable данные'
    & (Join-Path $Bundle 'Start Portable.cmd') --data-dir $portableData validate $plan --demo --format json
    Assert-NativeExit 'Portable launch without Python on PATH'
    if (-not (Test-Path -LiteralPath $portableData)) { throw 'Portable data directory is missing' }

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
    $process = Start-Process -FilePath $Setup -ArgumentList @('/S', "/D=$Location") -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0) {
        Get-Content -LiteralPath $log
        throw "Setup exited with $($process.ExitCode)"
    }
    $active = Get-Content -Raw -LiteralPath $pointer | ConvertFrom-Json
    if ($active.version -ne $version -or $active.previous -ne $previous) { throw 'Unexpected active version' }

    $shell = New-Object -ComObject WScript.Shell
    $desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) 'RFE Analytics Studio.lnk'
    $program = Join-Path ([Environment]::GetFolderPath('Programs')) 'RFE Analytics Studio.lnk'
    foreach ($path in @($desktop, $program)) {
        if (-not (Test-Path -LiteralPath $path)) { throw "Shortcut missing: $path" }
        $link = $shell.CreateShortcut($path)
        $target = [Environment]::ExpandEnvironmentVariables($link.TargetPath)
        $argument = [Environment]::ExpandEnvironmentVariables($link.Arguments.Trim('"'))
        $icon = [Environment]::ExpandEnvironmentVariables(($link.IconLocation -replace ',\s*\d+$', '').Trim('"'))
        # Windows can expose short or volume-alias paths through WScript.Shell.
        $pairs = @($target, (Join-Path $Location 'launcher\pythonw.exe'), $argument,
                   (Join-Path $Location 'Start Installed.pyw'), $icon, (Join-Path $Location 'Studio.ico'))
        & $runtime -B -c "import os,sys; assert all(os.path.samefile(a,b) for a,b in zip(sys.argv[1::2],sys.argv[2::2],strict=True))" @pairs
        if ($LASTEXITCODE -ne 0) { throw "Unexpected shortcut: $path, target=$target, argument=$argument, icon=$icon" }
    }

    $start = Join-Path $Location 'Start Installed.cmd'
    & $start run $plan --demo --output (Join-Path $work 'Test runs') --format json
    Assert-NativeExit 'Installed simulator run'
    $installedRuntime = Join-Path $Location "versions\$version\runtime\python.exe"
    @'
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from studio.app import Studio
from studio.projects import prepare_project

app = QApplication([])
view = Studio(demo=True, initial_scan=False, project=prepare_project(Path(sys.argv[1]), "Windows smoke"))
view.show()
app.processEvents()
assert view.isVisible() and not view.windowIcon().isNull()
view.close()
app.processEvents()
'@ | & $installedRuntime -B - (Join-Path $work 'Smoke project')
    Assert-NativeExit 'Installed Qt window and icon'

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
