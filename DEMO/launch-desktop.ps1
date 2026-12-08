[CmdletBinding()]
param(
    [string]$Distribution = 'Ubuntu',
    [string]$InstallRoot = '',
    [string]$DesktopExecutable = '',
    [switch]$StartBackend,
    [switch]$InstallShortcut
)
$ErrorActionPreference = 'Stop'
if (-not $InstallRoot) {
    $InstallRoot = (& wsl.exe -d $Distribution --exec printenv HOME | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Could not locate the installed WSL product.' }
    $InstallRoot += '/.local/share/data-explorer-demo'
}
if ($StartBackend) {
    & (Join-Path $PSScriptRoot 'docker-ready.ps1') -Distribution $Distribution
    & wsl.exe -d $Distribution --exec "$InstallRoot/start.bsh"
    if ($LASTEXITCODE -ne 0) { throw 'Demo startup failed. Inspect the installed status.bsh and health.bsh commands.' }
}
$profileRaw = (& wsl.exe -d $Distribution --exec cat "$InstallRoot/config/desktop-profile.json" | Out-String)
if ($LASTEXITCODE -ne 0) { throw 'The demo must be installed before opening its console.' }
$profile = $profileRaw | ConvertFrom-Json
$uri = [Uri]$profile.server_url
if ($uri.Scheme -ne 'http' -or $uri.Host -ne '127.0.0.1' -or $uri.Port -lt 1024) { throw 'Invalid installed backend address.' }
# This checks the chosen backend, rather than reusing another console's port.
$ready = Invoke-RestMethod -Uri "$($profile.server_url)/health/ready" -TimeoutSec 10
$about = Invoke-RestMethod -Uri "$($profile.server_url)/api/v1/about" -TimeoutSec 10
$status = Invoke-RestMethod -Uri "$($profile.server_url)/api/v1/status" -TimeoutSec 10
if ($ready.status -ne 'ready' -or $about.version -ne '0.9.0' -or $status.deployment_mode -ne 'private_local_demo') {
    throw 'The admitted Data Explorer 0.9.0 demo is not ready at its configured port.'
}
# Run the catalogue gate from this trusted bootstrap, independently of any
# older manager still installed during a rolling operator-tool update.
$bootstrap = (& wsl.exe -d $Distribution --exec wslpath -u (Join-Path $PSScriptRoot 'install.py') | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Could not locate the catalogue admission bootstrap.' }
function Quote-NativeArgument([string]$Value) {
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
    return '"' + [regex]::Replace([regex]::Replace($Value, '(\\*)"', '$1$1\"'), '(\\+)$', '$1$1') + '"'
}
$gateClock = [Diagnostics.Stopwatch]::StartNew()
$lastCount = -1
while ($true) {
    $remaining = 900000 - $gateClock.ElapsedMilliseconds
    if ($remaining -le 0) { throw 'Catalogue admission timed out; the backend was preserved.' }
    $gateArguments = @('-d',$Distribution,'--exec',"$InstallRoot/python/bin/python3.11",'-I','-B',
        $bootstrap,'status','--root',$InstallRoot)
    $gateProcess = [Diagnostics.Process]::new()
    try {
        $gateProcess.StartInfo.FileName = 'wsl.exe'
        $gateProcess.StartInfo.Arguments = ($gateArguments | ForEach-Object { Quote-NativeArgument $_ }) -join ' '
        $gateProcess.StartInfo.UseShellExecute = $false
        $gateProcess.StartInfo.CreateNoWindow = $true
        $gateProcess.StartInfo.RedirectStandardOutput = $true
        $gateProcess.StartInfo.RedirectStandardError = $true
        $gateProcess.StartInfo.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
        [void]$gateProcess.Start()
        $gateOutput = $gateProcess.StandardOutput.ReadToEndAsync()
        $gateError = $gateProcess.StandardError.ReadToEndAsync()
        if (-not $gateProcess.WaitForExit([int][Math]::Min(10000,$remaining))) {
            $gateProcess.Kill()
            throw 'Catalogue admission could not be inspected; the backend was preserved.'
        }
        $admission = $null
        if ($gateProcess.ExitCode -eq 0) { $admission = $gateOutput.Result | ConvertFrom-Json }
    } finally { $gateProcess.Dispose() }
    $count = if ($admission) { [int]$admission.catalog.fresh_sources } else { 0 }
    if ($count -ne $lastCount) {
        Write-Output "Catalogue admission: $count/4 sources current."
        $lastCount = $count
    }
    if ($gateClock.ElapsedMilliseconds -ge 900000) { throw 'Catalogue admission timed out; the backend was preserved.' }
    if ($admission.product_ready -eq $true -and $admission.pipeline_ready -eq $true -and
        $admission.catalog_ready -eq $true -and $count -eq 4) { break }
    Start-Sleep -Milliseconds ([int][Math]::Min(5000,900000-$gateClock.ElapsedMilliseconds))
}
$deploymentRaw = (& wsl.exe -d $Distribution --exec cat "$InstallRoot/.data-explorer-demo.json" | Out-String)
if ($LASTEXITCODE -ne 0) { throw 'The installed deployment receipt is missing.' }
$deployment = $deploymentRaw | ConvertFrom-Json
$payloadWindows = (& wsl.exe -d $Distribution --exec wslpath -w $deployment.payload | Out-String).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Could not locate the admitted desktop payload.' }
$explicitDesktop = $DesktopExecutable
if (-not $DesktopExecutable) {
    $admitted = Join-Path $payloadWindows 'payload/desktop'
    if (Test-Path -LiteralPath "$admitted/data-harness.exe" -PathType Leaf) {
        $manifest = Get-Content -LiteralPath (Join-Path $payloadWindows 'demo-release.json') -Raw | ConvertFrom-Json
        $clientParent = Join-Path $env:LOCALAPPDATA 'DataExplorer-Demo/clients'
        New-Item -ItemType Directory -Force -Path $clientParent | Out-Null
        $client = Join-Path $clientParent (Split-Path -Leaf $deployment.payload)
        $staged = $null
        if (-not (Test-Path -LiteralPath $client)) {
            $staged = Join-Path $clientParent ([Guid]::NewGuid().ToString('N'))
            Copy-Item -LiteralPath $admitted -Destination $staged -Recurse
        }
        $candidate = if ($staged) { $staged } else { $client }
        $expectedFiles = @()
        foreach ($record in $manifest.files.PSObject.Properties) {
            if (-not $record.Name.StartsWith('payload/desktop/')) { continue }
            $relative = $record.Name.Substring('payload/desktop/'.Length)
            $expectedFiles += $relative
            $path = Join-Path $candidate $relative
            if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or
                (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $record.Value) {
                throw 'The admitted desktop copy failed its integrity check.'
            }
        }
        $actualFiles = @(Get-ChildItem -LiteralPath $candidate -File -Recurse -Force | ForEach-Object {
            $_.FullName.Substring($candidate.Length + 1).Replace('\','/')
        })
        if (@(Compare-Object ($expectedFiles | Sort-Object) ($actualFiles | Sort-Object)).Count -ne 0) {
            throw 'An unlisted desktop file is present in the private client copy.'
        }
        if ($staged) { Move-Item -LiteralPath $staged -Destination $client }
        $DesktopExecutable = Join-Path $client 'data-harness.exe'
    }
}
if (-not $DesktopExecutable) {
    $DesktopExecutable = @(
        "$PSScriptRoot/payload/desktop/data-harness.exe",
        "$env:LOCALAPPDATA/Programs/Data Explorer/data-harness.exe",
        "$env:LOCALAPPDATA/Programs/data-harness/data-harness.exe"
    ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $DesktopExecutable -or -not (Test-Path -LiteralPath $DesktopExecutable -PathType Leaf)) {
    throw 'Provide -DesktopExecutable pointing to the installed Data Explorer desktop client. The backend remains ready.'
}
$clientState = Join-Path $env:LOCALAPPDATA 'DataExplorer-Demo'
if ($uri.Port -ne 8799) { $clientState += '-' + $uri.Port }
New-Item -ItemType Directory -Force -Path $clientState | Out-Null
# No account/token material is copied from another Electron or provider profile.
$profilePath = Join-Path $clientState 'server-profile.json'
[IO.File]::WriteAllText($profilePath, $profileRaw, [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText((Join-Path $clientState '.harness-private-local-demo'), "data-harness-private-local-demo-v1`n", [Text.UTF8Encoding]::new($false))
if ($InstallShortcut) {
    # Use the admitted installation copy so the ZIP and clone may be moved.
    $launcher = Join-Path $payloadWindows 'launch-desktop.ps1'
    $shortcutArgs = @('-NoProfile','-ExecutionPolicy','Bypass','-File',$launcher,'-StartBackend',
        '-Distribution',$Distribution,'-InstallRoot',$InstallRoot)
    if ($explicitDesktop) { $shortcutArgs += @('-DesktopExecutable',$explicitDesktop) }
    $name = if ($uri.Port -eq 8799) { 'Data Explorer (demo).lnk' } else { "Data Explorer (demo $($uri.Port)).lnk" }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) $name))
    $link.TargetPath = Join-Path $PSHOME 'powershell.exe'
    $link.Arguments = ($shortcutArgs | ForEach-Object { Quote-NativeArgument $_ }) -join ' '
    $link.IconLocation = "$DesktopExecutable,0"
    $link.Save()
}
$values = @{
    HARNESS_DESKTOP_PROFILE = $profilePath
    HARNESS_ALLOW_LOCAL_BACKEND = '1'
    HARNESS_DESKTOP_MODE = 'private_local_demo'
    HARNESS_DESKTOP_DEMO_STATE = $clientState
}
$previous = @{}
try {
    foreach ($key in $values.Keys) {
        $previous[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
        [Environment]::SetEnvironmentVariable($key,$values[$key],'Process')
    }
    Start-Process -FilePath (Resolve-Path -LiteralPath $DesktopExecutable).Path | Out-Null
} finally {
    foreach ($key in $values.Keys) { [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process') }
}
Write-Output 'Console opened against the verified installed backend.'
