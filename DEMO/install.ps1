[CmdletBinding()]
param(
    [string]$Distribution = 'Ubuntu',
    [string]$InstallRoot = '',
    [string]$PublicKey = '',
    [switch]$Qualification,
    [string]$DesktopExecutable = '',
    [switch]$NoDesktop
)
$ErrorActionPreference = 'Stop'
function Invoke-Wsl([string[]]$Arguments) {
    $result = & wsl.exe -d $Distribution --exec @Arguments
    if ($LASTEXITCODE -ne 0) { throw 'The selected WSL operation failed. Existing installations were preserved.' }
    return $result
}
if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw 'WSL2 is required. Install WSL2 and Ubuntu, complete any Windows restart, then rerun this command.'
}
$wslVersion = (& wsl.exe --list --verbose | Out-String) -replace "`0", ''
$escaped = [regex]::Escape($Distribution)
if ($wslVersion -notmatch "(?m)^\s*\*?\s*$escaped\s+.*\s+2\s*$") {
    throw 'The selected distribution must already use WSL2. Complete that prerequisite before installation.'
}
$desktop = @(
    "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe",
    "$env:LOCALAPPDATA\Docker\Docker Desktop.exe"
) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (-not $desktop) {
    throw 'Docker Desktop is required. Install it, enable the WSL2 engine and integration for the selected distribution, complete any restart, then rerun. This installer does not change Docker settings.'
}
# Start only the existing Desktop application when its engine is unavailable.
& wsl.exe -d $Distribution --exec docker info --format '{{.ServerVersion}}' *> $null
if ($LASTEXITCODE -ne 0) {
    Start-Process -FilePath $desktop | Out-Null
    $deadline = (Get-Date).AddMinutes(3)
    do {
        Start-Sleep -Seconds 2
        & wsl.exe -d $Distribution --exec docker info --format '{{.ServerVersion}}' *> $null
        $ready = $LASTEXITCODE -eq 0
    } while (-not $ready -and (Get-Date) -lt $deadline)
    if (-not $ready) { throw 'Docker Desktop did not become ready. Enable integration for this WSL2 distribution, then retry.' }
}
$containerOS = (Invoke-Wsl -Arguments @('docker','info','--format','{{.OSType}}') | Out-String).Trim()
if ($containerOS -ne 'linux') { throw 'Select Linux containers in Docker Desktop before installing this WSL2 environment.' }
& wsl.exe -d $Distribution --exec docker compose version --short *> $null
if ($LASTEXITCODE -ne 0) { throw 'The Docker Compose plugin must be available in the selected WSL2 distribution.' }
$payload = (Invoke-Wsl -Arguments @('wslpath', '-a', '-u', $PSScriptRoot) | Out-String).Trim()
$arguments = @('python3', '-I', "$payload/install.py", 'install', '--payload', $payload)
if ($InstallRoot) { $arguments += @('--root', $InstallRoot) }
if ($Qualification) { $arguments += '--qualification' }
if ($PublicKey) {
    $key = (Resolve-Path -LiteralPath $PublicKey).Path
    $linuxKey = (Invoke-Wsl -Arguments @('wslpath','-a','-u',$key) | Out-String).Trim()
    $arguments += @('--public-key', $linuxKey)
}
Invoke-Wsl -Arguments $arguments
if (-not $NoDesktop) {
    & "$PSScriptRoot/launch-desktop.ps1" -Distribution $Distribution -InstallRoot $InstallRoot -DesktopExecutable $DesktopExecutable
}
