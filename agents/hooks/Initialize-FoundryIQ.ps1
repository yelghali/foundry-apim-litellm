#requires -Version 7.0
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repository = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$python = if ($IsWindows) {
    Join-Path $repository '.venv\Scripts\python.exe'
} else {
    Join-Path $repository '.venv/bin/python'
}
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Create the repository .venv and install requirements-dev.txt before azd deploy.'
}
Push-Location $repository
try {
    Write-Host 'Preparing the required Foundry IQ Blob index, knowledge source and knowledge base.'
    $contract = Join-Path $repository '.local\infrastructure.json'
    & $python -m lifecycle.foundry_iq --contract $contract --apply
    if ($LASTEXITCODE -ne 0) {
        throw 'Foundry IQ preparation failed. Check the infrastructure contract, private operator connectivity and Search/Blob RBAC.'
    }
} finally {
    Pop-Location
}
