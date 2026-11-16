# Invoke from the unpacked release. Python 3.11+ must already be available.
$ErrorActionPreference = "Stop"
& python (Join-Path $PSScriptRoot "install.py") @args
exit $LASTEXITCODE
