[CmdletBinding()]
param(
    [string]$Distribution = 'Ubuntu',
    [string]$InstallRoot = '',
    [string]$PublicKey = '',
    [switch]$Qualification,
    [string]$DesktopExecutable = '',
    [ValidateRange(1024, 65535)][int]$Port = 8799,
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
& (Join-Path $PSScriptRoot 'docker-ready.ps1') -Distribution $Distribution
$payload = (Invoke-Wsl -Arguments @('wslpath', '-a', '-u', $PSScriptRoot) | Out-String).Trim()
$arguments = @('python3', '-I', "$payload/install.py", 'install', '--payload', $payload, '--port', [string]$Port)
if ($InstallRoot) { $arguments += @('--root', $InstallRoot) }
if ($Qualification) { $arguments += '--qualification' }
if ($PublicKey) {
    $key = (Resolve-Path -LiteralPath $PublicKey).Path
    $linuxKey = (Invoke-Wsl -Arguments @('wslpath','-a','-u',$key) | Out-String).Trim()
    $arguments += @('--public-key', $linuxKey)
}
Invoke-Wsl -Arguments $arguments
if (-not $NoDesktop) {
    & "$PSScriptRoot/launch-desktop.ps1" -Distribution $Distribution -InstallRoot $InstallRoot -DesktopExecutable $DesktopExecutable -InstallShortcut
}
