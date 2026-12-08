param([string]$Distribution = 'Ubuntu')
$ErrorActionPreference = 'Stop'
$desktop = @(
    "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe",
    "$env:LOCALAPPDATA\Docker\Docker Desktop.exe"
) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
# Probe inside Linux so Windows PowerShell 5 does not promote Docker stderr to a terminating error.
& wsl.exe -d $Distribution --exec sh -c 'docker info >/dev/null 2>&1'
if ($LASTEXITCODE -ne 0) {
    if (-not $desktop) { throw 'Start Docker Engine in WSL2 with user access, or install Docker Desktop and enable Ubuntu integration.' }
    Start-Process -FilePath $desktop | Out-Null
    $deadline = (Get-Date).AddMinutes(3)
    do {
        Start-Sleep -Seconds 2
        & wsl.exe -d $Distribution --exec sh -c 'docker info >/dev/null 2>&1'
        $ready = $LASTEXITCODE -eq 0
    } while (-not $ready -and (Get-Date) -lt $deadline)
    if (-not $ready) { throw 'Docker Desktop did not become ready. Enable integration for this WSL2 distribution, then retry.' }
}
$containerOS = (& wsl.exe -d $Distribution --exec env docker info --format '{{.OSType}}' | Out-String).Trim()
if ($containerOS -ne 'linux') { throw 'Select Linux containers in Docker Desktop before installing this WSL2 environment.' }
& wsl.exe -d $Distribution --exec env docker compose version --short *> $null
if ($LASTEXITCODE -ne 0) { throw 'The Docker Compose plugin must be available in the selected WSL2 distribution.' }
