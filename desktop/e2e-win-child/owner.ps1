# Warm once, before play. Return only numeric IDs and boolean checks.
$ErrorActionPreference = 'Stop'
$exe = Join-Path $env:LOCALAPPDATA 'Programs\NeverEndingQuest\resources\server\run_web.exe'
$null = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
[Console]::WriteLine('ready')
while ($null -ne ($line = [Console]::ReadLine())) {
    $client = [int]$line
    $p = Get-CimInstance Win32_Process -Filter "ProcessId=$client"
    $record = [pscustomobject]@{
        client = $client
        parent = $p.ParentProcessId
        image = ($p.ExecutablePath -eq $exe)
        provider = [bool]($p.CommandLine -match '(?:^|\s)--provider-child(?:\s|$)')
    }
    [Console]::WriteLine(($record | ConvertTo-Json -Compress))
}
