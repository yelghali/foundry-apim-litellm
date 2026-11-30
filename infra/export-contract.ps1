#requires -Version 7.0
[CmdletBinding()]
param(
    [switch]$IncludeRuntimeSecrets,
    [switch]$AllowPartial
)

$ErrorActionPreference = 'Stop'
$repository = Split-Path $PSScriptRoot -Parent
$local = Join-Path $repository '.local'
New-Item -ItemType Directory -Force $local | Out-Null

if ($IsWindows) {
    $operator = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls $local /inheritance:r /grant:r "*${operator}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the private handoff directory.' }
    foreach ($rule in (Get-Acl $local).Access) {
        $principal = $rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
        if ($principal -notin @($operator, 'S-1-5-18')) {
            & icacls $local /remove "*${principal}" | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Could not remove an existing handoff directory grant.' }
        }
    }
} else {
    & chmod 700 $local
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the private handoff directory.' }
}

function Read-TerraformOutput([string]$Root, [string]$OutputName) {
    $directory = Join-Path $PSScriptRoot $Root
    $attempts = if ($AllowPartial) { 3 } else { 21 }
    for ($attempt = 1; $attempt -le $attempts; $attempt++) {
        $json = & terraform "-chdir=$directory" output -json $OutputName 2>$null
        if ($LASTEXITCODE -eq 0) {
            return ($json | ConvertFrom-Json -AsHashtable)
        }
        # A concurrent refreshed plan can briefly hold the local state lock.
        if ($attempt -lt $attempts) { Start-Sleep -Seconds 3 }
    }
    throw "Cannot export $Root/$OutputName. Confirm apply success and that its state is unlocked."
}

$contract = [ordered]@{}
$status = [ordered]@{}
foreach ($root in 'network', 'aks', 'data', 'foundry', 'apim') {
    try {
        $contract[$root] = Read-TerraformOutput $root 'contract'
        $status[$root] = 'applied'
    } catch {
        if (-not $AllowPartial) { throw }
        $status[$root] = 'pending-or-failed'
        Write-Warning "No completed contract available for $root ($($_.Exception.Message)); inspect its apply log."
    }
}
$contract['deployment_status'] = $status
if ($status['apim'] -eq 'applied') {
    $contract['profile_endpoints'] = Read-TerraformOutput 'apim' 'profile_endpoints'
}
if ($IncludeRuntimeSecrets) {
    $contract['runtime_secrets'] = Read-TerraformOutput 'data' 'runtime_secrets'
}

$path = Join-Path $local 'infrastructure.json'
$staged = Join-Path $local "infrastructure.$PID.json.pending"
try {
    [System.IO.File]::WriteAllText($staged, ($contract | ConvertTo-Json -Depth 30))
    if (-not $IsWindows) {
        & chmod 600 $staged
        if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the handoff file.' }
    }
    [System.IO.File]::Move($staged, $path, $true)
} finally {
    if (Test-Path $staged) { Remove-Item $staged }
}
Write-Host "Exported deployment contract to $path. Keep this file private."
