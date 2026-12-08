[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][switch]$Qualification,
    [string]$Distribution = 'Ubuntu',
    [string]$InstallRoot = '',
    [ValidateRange(1024, 65535)][int]$Port = 8799,
    [string]$Archive = '',
    [switch]$NoDesktop
)
$ErrorActionPreference = 'Stop'
if (-not $Qualification) { throw 'This demo release requires -Qualification.' }
$release = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../.github/demo-windows.json') -Raw | ConvertFrom-Json
if ($release.tag -notmatch '^demo-[a-zA-Z0-9._-]+$' -or $release.sha256 -notmatch '^[a-f0-9]{64}$') {
    throw 'Invalid release reference in this checkout.'
}
& (Join-Path $PSScriptRoot 'docker-ready.ps1') -Distribution $Distribution
$tempZip = $null
$staging = $null
try {
    if (-not $Archive) {
        $tempZip = [IO.Path]::GetTempFileName()
        $Archive = $tempZip
        $url = "https://github.com/Melmouth/dexp/releases/download/$($release.tag)/data-explorer-demo-windows-x64.zip"
        & curl.exe --fail --location --retry 3 --output $Archive $url
        if ($LASTEXITCODE -ne 0) { throw 'Could not download the demo release from GitHub.' }
    }
    $zip = (Resolve-Path -LiteralPath $Archive).ProviderPath
    if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $release.sha256) {
        throw 'The downloaded ZIP does not match this Git revision.'
    }
    $linuxZip = (& wsl.exe -d $Distribution --exec wslpath -a -u $zip | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'The selected WSL distribution cannot access the ZIP.' }
    $staging = (& wsl.exe -d $Distribution --exec mktemp -d /tmp/data-explorer-release.XXXXXXXX | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $staging -cnotmatch '^/tmp/data-explorer-release\.[A-Za-z0-9]{8}$') {
        throw 'Could not create a private staging directory in WSL.'
    }
    & wsl.exe -d $Distribution --exec python3 -I -m zipfile -e $linuxZip $staging
    if ($LASTEXITCODE -ne 0) { throw 'Could not unpack the verified ZIP.' }
    $windows = (& wsl.exe -d $Distribution --exec wslpath -w $staging | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Could not locate the verified installer.' }
    & (Join-Path $windows 'install.ps1') -Qualification -Distribution $Distribution -InstallRoot $InstallRoot -Port $Port -NoDesktop:$NoDesktop
} finally {
    if ($tempZip) { Remove-Item -LiteralPath $tempZip -ErrorAction SilentlyContinue }
    if ($staging -cmatch '^/tmp/data-explorer-release\.[A-Za-z0-9]{8}$') {
        & wsl.exe -d $Distribution --exec rm -rf -- $staging
    }
}
