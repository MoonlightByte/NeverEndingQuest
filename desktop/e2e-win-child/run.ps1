# Disposable Windows runner only. Keep the blocks for the lifetime of the VM.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:CHECK_RUNNER -ne 'github-hosted' -or
    $env:GITHUB_REF -ne 'refs/heads/test/win-child') { throw 'Wrong runner/ref' }
$out = "$env:RUNNER_TEMP\evidence"
$install = "$env:LOCALAPPDATA\Programs\NeverEndingQuest"
$server = "$install\resources\server"
$app = "$install\NeverEndingQuest.exe"
New-Item -ItemType Directory -Force $out | Out-Null
$new = @(Get-ChildItem "desktop\release" -Recurse -File -Filter 'NeverEndingQuest-Setup-*.exe')
if ($new.Count -ne 1) { throw "Expected exactly one installer, got $($new.Count)" }
if ((Test-Path $install) -or (Test-Path "$env:APPDATA\NeverEndingQuest")) { throw 'Expected a fresh runner' }
function Note([string]$line) {
    Write-Host $line
    Add-Content "$out\install.txt" $line
}
$rules = @{}
function Deny-App([string]$exe) {
    if (!$rules.ContainsKey($exe)) {
        $id = "NEQ-test-$($rules.Count)"
        New-NetFirewallRule -Name $id -DisplayName $id -Direction Outbound -Action Block -Program $exe -Profile Any -Enabled True | Out-Null
        $rules[$exe] = $id
    }
    $rule = Get-NetFirewallRule -Name $rules[$exe] -PolicyStore ActiveStore
    $filter = $rule | Get-NetFirewallApplicationFilter
    if ($filter.Program -ne $exe -or $rule.Enabled -ne 'True' -or $rule.Direction -ne 'Outbound' -or $rule.Action -ne 'Block') {
        throw "Missing active outbound block for $exe"
    }
    Note "Outbound block $exe"
}
# Some disposable images start with a profile disabled.
if (Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object Enabled -ne 'True') {
    Set-NetFirewallProfile -Profile Domain,Private,Public -Enabled True
}
if (Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object Enabled -ne 'True') { throw 'Firewall profile disabled' }
foreach ($file in @($app, "$server\run_web.exe", "$server\_internal\bin\firelight-apply.exe",
    "$server\_internal\bin\nql-apply.exe", $new[0].FullName)) { Deny-App $file }

# Positive and negative controls use the same public endpoint and executable.
# No app has been installed yet. Only the loopback connection is needed later.
$probe = "$env:RUNNER_TEMP\curl.exe"
Copy-Item "$env:SystemRoot\System32\curl.exe" $probe
$probeArgs = @('--silent','--head','--noproxy','*','--max-time','12','--output','NUL','https://github.com/')
$PSNativeCommandUseErrorActionPreference = $false
& $probe @probeArgs
if ($LASTEXITCODE -ne 0) { throw "Public control failed before blocking probe ($LASTEXITCODE)" }
Deny-App $probe
& $probe @probeArgs
$denied = $LASTEXITCODE
if ($denied -notin @(7,28)) { throw "Expected connect failure or timeout, got $denied" }
Note "Public HTTPS control 0 before, $denied after"
function Install-And-Test([string]$file, [string]$phase) {
    Note "$phase installer $((Get-FileHash $file).Hash)"
    # NSIS /D must be the last argument, unquoted even with spaces.
    $proc = Start-Process -FilePath $file -ArgumentList "/S /D=$install" -PassThru
    if (!$proc.WaitForExit(240000)) { throw "$phase installer timed out" }
    if ($proc.ExitCode -ne 0) { throw "$phase installer exit $($proc.ExitCode)" }
    foreach ($path in @($app, "$server\run_web.exe")) {
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing $path" }
    }
    Get-ChildItem $install -File -Recurse -Filter '*.exe' | ForEach-Object { Deny-App $_.FullName }
    $hash = (Get-FileHash "$server\run_web.exe").Hash
    Note "$phase installed run_web.exe $hash"
}
Install-And-Test $new[0].FullName 'target'
$env:DESKTOP_TEST_BLOCKED = 'yes'
$failed = @()
foreach ($mode in 'responses','electron') {
    node "$PSScriptRoot\drive.cjs" $mode
    if ($LASTEXITCODE) { $failed += $mode }
}
if ($failed.Count) { throw "Failed modes $failed (see driver.log)" }
