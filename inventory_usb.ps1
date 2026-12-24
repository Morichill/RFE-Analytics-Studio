$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$pattern = '^USB\\VID_(5345|2184|1AB1|0547|04B4|10C4)&PID_'
$keys = @(
    'DEVPKEY_Device_BusReportedDeviceDesc', 'DEVPKEY_Device_Manufacturer',
    'DEVPKEY_Device_Service', 'DEVPKEY_Device_ProblemCode',
    'DEVPKEY_Device_ContainerId', 'DEVPKEY_Device_LocationPaths', 'DEVPKEY_Device_DriverInfPath'
)
$devices = @(Get-PnpDevice -PresentOnly)
$comByParent = @{}
foreach ($port in $devices | Where-Object { $_.InstanceId -match '^FTDIBUS\\VID_2184\+' }) {
    if ($port.FriendlyName -match '\((COM\d+)\)') {
        $name = $Matches[1]
        $parent = (Get-PnpDeviceProperty -InstanceId $port.InstanceId -KeyName 'DEVPKEY_Device_Parent' -ErrorAction SilentlyContinue).Data
        if ($parent) { $comByParent[[string]$parent] = $name }
    }
}
$rows = @(
    foreach ($device in $devices | Where-Object { $_.InstanceId -match $pattern }) {
        $fields = @{}
        foreach ($property in Get-PnpDeviceProperty -InstanceId $device.InstanceId -KeyName $keys -ErrorAction SilentlyContinue) {
            $fields[$property.KeyName] = $property.Data
        }
        [pscustomobject]@{
            instance_id = $device.InstanceId
            friendly_name = $device.FriendlyName
            reported_name = $fields['DEVPKEY_Device_BusReportedDeviceDesc']
            manufacturer = $fields['DEVPKEY_Device_Manufacturer']
            device_class = $device.Class
            service = $fields['DEVPKEY_Device_Service']
            problem = $fields['DEVPKEY_Device_ProblemCode']
            container = [string]$fields['DEVPKEY_Device_ContainerId']
            location = $fields['DEVPKEY_Device_LocationPaths']
            driver_inf = $fields['DEVPKEY_Device_DriverInfPath']
            os_status = $device.Status
            associated_com = $comByParent[$device.InstanceId]
        }
    }
)
[Console]::WriteLine((ConvertTo-Json -InputObject $rows -Compress -Depth 4))
