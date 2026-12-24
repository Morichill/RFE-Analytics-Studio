$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Threading.Thread]::CurrentThread.CurrentCulture = [Globalization.CultureInfo]::InvariantCulture

try {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class Ccd {
    const string Library = "CCDUSBDCOM01.dll";
    [DllImport("kernel32", CharSet=CharSet.Unicode, SetLastError=true)]
    public static extern bool SetDllDirectory(string path);
    [DllImport(Library)] public static extern byte CCD_Init(IntPtr hwnd, IntPtr prm, out int id);
    [DllImport(Library)] public static extern byte CCD_HitTest(int id);
    [DllImport(Library)] public static extern IntPtr CCD_GetSerialNumber(int id);
    [DllImport(Library)] public static extern IntPtr CCD_GetSensorName(int id);
    [DllImport(Library)] public static extern byte CCD_GetParameter(int id, uint code, out float value);
    [DllImport(Library)] public static extern byte CCD_SetParameter(int id, uint code, float value);
    [DllImport(Library)] public static extern byte CCD_InitMeasuring(int id);
    [DllImport(Library)] public static extern byte CCD_StartMeasuring(int id);
    [DllImport(Library)] public static extern byte CCD_GetMeasureStatus(int id, out uint status);
    [DllImport(Library)] public static extern byte CCD_GetData(int id, [Out] uint[] data);
    [DllImport(Library)] public static extern byte CCD_DoneMeasuring(int id);
    [DllImport(Library)] public static extern byte CCD_CameraReset(int id);
}
'@
    $sdk = $env:STUDIO_CCD_SDK
    if (-not $sdk) { $sdk = Join-Path $PSScriptRoot 'OLD/#SS1-181/SDK' }
    if (-not [Ccd]::SetDllDirectory($sdk)) { throw 'Could not set SDK directory.' }
    [int]$startupId = 0
    $initialized = $false
    while ($null -ne ($line = [Console]::ReadLine())) {
        try {
            $request = ConvertFrom-Json -InputObject $line
            if ($request.op -eq 'scan' -or -not $initialized) {
                $initialized = [Ccd]::CCD_Init([IntPtr]::Zero, [IntPtr]::Zero, [ref]$startupId) -ne 0
            }
            $devices = @()
            if ($initialized) {
                foreach ($id in 0..2) {
                    if ([Ccd]::CCD_HitTest($id) -eq 0) { continue }
                    $serial = [Runtime.InteropServices.Marshal]::PtrToStringAnsi([Ccd]::CCD_GetSerialNumber($id))
                    $sensor = [Runtime.InteropServices.Marshal]::PtrToStringAnsi([Ccd]::CCD_GetSensorName($id))
                    $prefix = if ($serial -match '^SS\d') { 'S-100 ' } else { '' }
                    $devices += @{ id=$id; serial=$serial; identity="$prefix$serial $sensor".Trim() }
                }
            }
            if ($request.op -eq 'scan') {
                [Console]::WriteLine('RFE_OK ' + (ConvertTo-Json -InputObject @($devices) -Compress))
                continue
            }
            $selected = @($devices | Where-Object {
                ($_.serial -and $_.serial -eq $request.device) -or
                (-not $_.serial -and [string]$_.id -eq $request.device)
            })
            if ($selected.Count -ne 1) { throw 'CCD device unavailable or ambiguous.' }
            $id = $selected[0].id
            [float]$pixels = 0
            if ([Ccd]::CCD_GetParameter($id, 3, [ref]$pixels) -eq 0 -or $pixels -lt 1) {
                [float]$columns = 0
                [float]$rows = 0
                $hasColumns = [Ccd]::CCD_GetParameter($id, 7, [ref]$columns)
                $hasRows = [Ccd]::CCD_GetParameter($id, 8, [ref]$rows)
                if ($hasColumns -eq 0 -or $hasRows -eq 0 -or $columns -lt 1 -or $rows -lt 1) {
                    throw "CCD SDK detected the sensor but could not read its pixel dimensions ($columns x $rows)."
                }
                $pixels = $columns * $rows
            }
            if ($pixels -lt 1 -or $pixels -gt 65536 -or $pixels -ne [Math]::Truncate($pixels)) {
                throw 'CCD SDK reported an invalid pixel count.'
            }
            if ([Ccd]::CCD_SetParameter($id, 4, 1) -eq 0 -or
                [Ccd]::CCD_SetParameter($id, 5, [float]$request.exposure) -eq 0 -or
                [Ccd]::CCD_SetParameter($id, 6, [float]$request.sync) -eq 0) {
                throw 'CCD rejected exposure or acquisition parameters.'
            }
            if ([Ccd]::CCD_InitMeasuring($id) -eq 0) { throw 'CCD acquisition setup failed.' }
            $ready = $false
            try {
                if ([Ccd]::CCD_StartMeasuring($id) -eq 0) { throw 'CCD acquisition did not start.' }
                $end = [DateTime]::UtcNow.AddMilliseconds(3000 + [double]$request.exposure)
                [uint32]$status = 0
                do {
                    if ([Ccd]::CCD_GetMeasureStatus($id, [ref]$status) -eq 0) { throw 'CCD status unavailable.' }
                    if ($status -eq 3) { break }
                    Start-Sleep -Milliseconds 10
                } while ([DateTime]::UtcNow -lt $end)
                if ($status -ne 3) { throw 'CCD exposure timed out.' }
                $data = New-Object 'uint32[]' ([int]$pixels)
                if ([Ccd]::CCD_GetData($id, $data) -eq 0) { throw 'CCD read failed.' }
                $ready = $true
                [Console]::WriteLine('RFE_OK [' + ($data -join ',') + ']')
            } finally {
                $null = [Ccd]::CCD_DoneMeasuring($id)
                if (-not $ready) { $null = [Ccd]::CCD_CameraReset($id) }
            }
        } catch {
            [Console]::WriteLine('RFE_ERROR ' + ($_.Exception.Message -replace '[\r\n]+', ' '))
        }
    }
} catch {
    [Console]::WriteLine('RFE_ERROR ' + ($_.Exception.Message -replace '[\r\n]+', ' '))
}
