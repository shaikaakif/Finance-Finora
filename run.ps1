$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Finora is not set up. Run setup.bat first."
}
& $python (Join-Path $PSScriptRoot "main.py")
exit $LASTEXITCODE
