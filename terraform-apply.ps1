param(
    [string]$TerraformDirectory,
    [string]$BaselineEndpoint,
    [string[]]$TerraformArguments = @(),
    [switch]$ImportOnly
)

$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot

function Get-ProjectSetting {
    param([string]$Name)

    $envFile = Join-Path $projectRoot ".env"
    if (-not (Test-Path -LiteralPath $envFile)) {
        return ""
    }

    $pattern = "^\s*" + [regex]::Escape($Name) + "\s*=(.*)$"
    foreach ($line in Get-Content -LiteralPath $envFile) {
        if ($line -match $pattern) {
            $value = $Matches[1].Trim()
            if ($value.Length -ge 2 -and
                (($value.StartsWith('"') -and $value.EndsWith('"')) -or
                ($value.StartsWith("'") -and $value.EndsWith("'")))) {
                $value = $value.Substring(1, $value.Length - 2)
            }
            return $value
        }
    }
    return ""
}

if (-not $TerraformDirectory) {
    $TerraformDirectory = Get-ProjectSetting "TERRAFORM_WORKING_DIRECTORY"
}
if (-not $TerraformDirectory) {
    throw "Set TERRAFORM_WORKING_DIRECTORY in .env or pass -TerraformDirectory."
}
if (-not [System.IO.Path]::IsPathRooted($TerraformDirectory)) {
    $TerraformDirectory = Join-Path $projectRoot $TerraformDirectory
}
if (-not (Test-Path -LiteralPath $TerraformDirectory -PathType Container)) {
    throw "Terraform directory not found at '$TerraformDirectory'."
}
$TerraformDirectory = (Resolve-Path -LiteralPath $TerraformDirectory).Path

if (-not (Get-Command terraform -ErrorAction SilentlyContinue)) {
    throw "Terraform is required to apply and refresh the baseline."
}

if (-not $env:BASELINE_API_KEY) {
    $env:BASELINE_API_KEY = Get-ProjectSetting "BASELINE_API_KEY"
}
if (-not $BaselineEndpoint) {
    $BaselineEndpoint = $env:BASELINE_API_ENDPOINT
}
if (-not $BaselineEndpoint) {
    $BaselineEndpoint = Get-ProjectSetting "BASELINE_API_ENDPOINT"
}
if (-not $BaselineEndpoint) {
    $BaselineEndpoint = "http://127.0.0.1:8000/api/baselines"
}

$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    $python = $venvPython
}
else {
    $python = (Get-Command python -ErrorAction Stop).Source
}

if (-not $ImportOnly -and $BaselineEndpoint -eq "http://127.0.0.1:8000/api/baselines") {
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 3
    }
    catch {
        throw "The app is not running. Start it with .\start.ps1 before applying Terraform."
    }
    if ($health.status -ne "ok") {
        throw "The app health check failed. Start it with .\start.ps1 before applying Terraform."
    }
}

$stateFile = Join-Path ([System.IO.Path]::GetTempPath()) "driftwatch-$([guid]::NewGuid().ToString('N')).json"
try {
    Push-Location $TerraformDirectory
    try {
        if (-not $ImportOnly) {
            Write-Host "Running terraform apply in '$TerraformDirectory'..."
            & terraform apply @TerraformArguments
            if ($LASTEXITCODE -ne 0) {
                throw "terraform apply failed with exit code $LASTEXITCODE; the baseline was not changed."
            }
        }

        Write-Host "Exporting the current Terraform state..."
        & terraform show -json | Set-Content -LiteralPath $stateFile -Encoding utf8
        if ($LASTEXITCODE -ne 0) {
            throw "terraform show failed; the baseline was not changed."
        }
    }
    finally {
        Pop-Location
    }

    Write-Host "Importing Terraform state into the app baseline..."
    Push-Location $projectRoot
    try {
        & $python -m app.baseline_import --state-json $stateFile --endpoint $BaselineEndpoint
        if ($LASTEXITCODE -ne 0) {
            if ($ImportOnly) {
                throw "Baseline import failed."
            }
            throw "Terraform apply succeeded, but baseline import failed. Retry with .\terraform-apply.ps1 -ImportOnly."
        }
    }
    finally {
        Pop-Location
    }
}
finally {
    if (Test-Path -LiteralPath $stateFile) {
        Remove-Item -LiteralPath $stateFile -Force
    }
}
