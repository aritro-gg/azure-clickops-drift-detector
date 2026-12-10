param(
    [string]$TerraformDirectory,
    [string]$BaselineEndpoint,
    [string[]]$TerraformArguments = @()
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

function Get-GitHubRepositoryKey {
    param([string]$Url)

    $match = [regex]::Match(
        $Url.Trim(),
        '^(?:https://github\.com/|git@github\.com:)([^/]+)/([^/]+?)(?:\.git)?/?$',
        [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
    )
    if (-not $match.Success) {
        throw "TERRAFORM_REPOSITORY_URL must be a GitHub repository URL."
    }
    return ("{0}/{1}" -f $match.Groups[1].Value, $match.Groups[2].Value).ToLowerInvariant()
}

if (-not $TerraformDirectory) {
    $TerraformDirectory = Get-ProjectSetting "TERRAFORM_WORKING_DIRECTORY"
    if (-not $TerraformDirectory) {
        $TerraformDirectory = Join-Path (Split-Path $projectRoot -Parent) "azure-infra\environments\test"
    }
}
if (-not [System.IO.Path]::IsPathRooted($TerraformDirectory)) {
    $TerraformDirectory = Join-Path $projectRoot $TerraformDirectory
}
if (-not (Test-Path -LiteralPath $TerraformDirectory -PathType Container)) {
    throw "Terraform directory not found at '$TerraformDirectory'."
}
$TerraformDirectory = (Resolve-Path -LiteralPath $TerraformDirectory).Path

if (-not $env:TERRAFORM_REPOSITORY_URL) {
    $env:TERRAFORM_REPOSITORY_URL = Get-ProjectSetting "TERRAFORM_REPOSITORY_URL"
}
if (-not $env:TERRAFORM_REPOSITORY_URL) {
    throw "Set TERRAFORM_REPOSITORY_URL to the GitHub repository used for this apply."
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "Git is required to verify the configured Terraform repository."
}
$terraformRemoteUrl = & git -C $TerraformDirectory remote get-url origin
if ($LASTEXITCODE -ne 0) {
    throw "Could not read the Git origin for '$TerraformDirectory'."
}
if ((Get-GitHubRepositoryKey $terraformRemoteUrl) -ne (Get-GitHubRepositoryKey $env:TERRAFORM_REPOSITORY_URL)) {
    throw "The local Terraform checkout does not match TERRAFORM_REPOSITORY_URL."
}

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

if ($env:PYTHON) {
    $python = $env:PYTHON
}
else {
    $venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython) {
        $python = $venvPython
    }
    else {
        $python = (Get-Command python -ErrorAction Stop).Source
    }
}

$stateFile = Join-Path ([System.IO.Path]::GetTempPath()) "driftwatch-$([guid]::NewGuid().ToString('N')).json"
try {
    Write-Host "Running terraform apply in '$TerraformDirectory'..."
    Push-Location $TerraformDirectory
    try {
        & terraform apply @TerraformArguments
        if ($LASTEXITCODE -ne 0) {
            throw "terraform apply failed with exit code $LASTEXITCODE; the baseline was not changed."
        }

        Write-Host "Exporting the applied Terraform state..."
        & terraform show -json | Set-Content -LiteralPath $stateFile -Encoding utf8
        if ($LASTEXITCODE -ne 0) {
            throw "terraform show failed; the baseline was not changed."
        }
    }
    finally {
        Pop-Location
    }

    Write-Host "Refreshing the app baseline..."
    Push-Location $projectRoot
    try {
        & $python -m app.baseline_import --state-json $stateFile --endpoint $BaselineEndpoint
        if ($LASTEXITCODE -ne 0) {
            throw "Terraform apply succeeded, but baseline import failed."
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
