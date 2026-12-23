param(
    [string]$SubscriptionId
)

$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot
Set-Location $projectRoot

$envFile = Join-Path $projectRoot ".env"
$envLines = [System.Collections.Generic.List[string]]::new()
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
        $envLines.Add($line)
    }
}

function Get-DotEnvValue {
    param([string]$Name)

    $pattern = "^\s*" + [regex]::Escape($Name) + "\s*=(.*)$"
    foreach ($line in $script:envLines) {
        if ($line -match $pattern) {
            $value = $Matches[1].Trim()
            if ($value.Length -ge 2 -and
                (($value.StartsWith('"') -and $value.EndsWith('"')) -or
                ($value.StartsWith("'") -and $value.EndsWith("'")))) {
                return $value.Substring(1, $value.Length - 2)
            }
            return $value
        }
    }
    return ""
}

function Set-DotEnvValue {
    param(
        [string]$Name,
        [string]$Value
    )

    $pattern = "^\s*" + [regex]::Escape($Name) + "\s*="
    for ($index = 0; $index -lt $script:envLines.Count; $index++) {
        if ($script:envLines[$index] -match $pattern) {
            $script:envLines[$index] = "$Name=$Value"
            return
        }
    }
    $script:envLines.Add("$Name=$Value")
}

function New-LocalSecret {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
    }
    finally {
        $generator.Dispose()
    }
    return [System.BitConverter]::ToString($bytes).Replace("-", "").ToLowerInvariant()
}

$eventKey = Get-DotEnvValue "EVENT_GRID_WEBHOOK_KEY"
$baselineKey = Get-DotEnvValue "BASELINE_API_KEY"
if (-not $eventKey) {
    $eventKey = New-LocalSecret
    Set-DotEnvValue "EVENT_GRID_WEBHOOK_KEY" $eventKey
}
if (-not $baselineKey) {
    $baselineKey = New-LocalSecret
    Set-DotEnvValue "BASELINE_API_KEY" $baselineKey
}
if (-not (Get-DotEnvValue "DATABASE_PATH")) {
    Set-DotEnvValue "DATABASE_PATH" "data/driftwatch.db"
}
[System.IO.File]::WriteAllLines(
    $envFile,
    [string[]]$envLines.ToArray(),
    [System.Text.UTF8Encoding]::new($false)
)

$configuredSubscriptions = if ($SubscriptionId) {
    $SubscriptionId
} else {
    Get-DotEnvValue "AZURE_SUBSCRIPTION_IDS"
}
if (-not $configuredSubscriptions) {
    $configuredSubscriptions = Read-Host "Azure subscription ID"
}
$validatedSubscriptions = [System.Collections.Generic.List[string]]::new()
foreach ($candidate in $configuredSubscriptions.Split(",")) {
    $parsedSubscriptionId = [guid]::Empty
    if (-not [guid]::TryParse($candidate.Trim(), [ref]$parsedSubscriptionId)) {
        throw "Enter valid comma-separated Azure subscription IDs."
    }
    $validatedSubscriptions.Add($parsedSubscriptionId.ToString())
}
if ($validatedSubscriptions.Count -eq 0) {
    throw "At least one Azure subscription ID is required."
}
$SubscriptionId = $validatedSubscriptions[0]
$env:AZURE_SUBSCRIPTION_IDS = $validatedSubscriptions -join ","
$env:EVENT_GRID_WEBHOOK_KEY = $eventKey
$env:BASELINE_API_KEY = $baselineKey

$systemPython = (Get-Command python -ErrorAction Stop).Source
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Creating the local Python environment..."
    & $systemPython -m venv (Join-Path $projectRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the Python environment."
    }
}
$dependencyCheckCode = "import importlib.metadata as m,sys; installed={d.metadata.get('Name','').lower().replace('_','-') for d in m.distributions()}; required={'fastapi','uvicorn','pydantic-settings','pyjwt','cryptography','azure-identity','azure-cosmos','azure-mgmt-resourcegraph'}; sys.exit(not required.issubset(installed))"
& $python -c $dependencyCheckCode 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing app dependencies..."
    & $python -m pip install -r (Join-Path $projectRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not install the Python dependencies."
    }
}

$npmCommand = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (-not $npmCommand) {
    throw "Node.js and npm are required to build the React dashboard."
}
$frontendDirectory = Join-Path $projectRoot "frontend"
$frontendInstallStamp = Join-Path $frontendDirectory "node_modules\.package-lock.json"
$frontendLock = Join-Path $frontendDirectory "package-lock.json"
$needsFrontendInstall = -not (Test-Path $frontendInstallStamp)
if (-not $needsFrontendInstall) {
    $needsFrontendInstall = (
        (Get-Item $frontendLock).LastWriteTimeUtc -gt (Get-Item $frontendInstallStamp).LastWriteTimeUtc
    )
}
if ($needsFrontendInstall) {
    Write-Host "Installing React dashboard dependencies..."
    & $npmCommand.Source ci --prefix $frontendDirectory
    if ($LASTEXITCODE -ne 0) {
        throw "Could not install the React dashboard dependencies."
    }
}
Write-Host "Building the React dashboard..."
& $npmCommand.Source run build --prefix $frontendDirectory
if ($LASTEXITCODE -ne 0) {
    throw "Could not build the React dashboard."
}

if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    throw "Azure CLI is required for local Azure access. Install it, then run this launcher again."
}
$accountOutput = & az account show --subscription $SubscriptionId --output none 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Azure sign-in is required. Complete the browser sign-in if prompted."
    & az login --subscription $SubscriptionId --output none
    if ($LASTEXITCODE -ne 0) {
        throw "Azure sign-in failed."
    }
}
& az account set --subscription $SubscriptionId --output none
if ($LASTEXITCODE -ne 0) {
    throw "Could not select the requested Azure subscription."
}

$serverProcess = $null
try {
    $existingListeners = @(
        Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    )
    $ownerIds = @($existingListeners | Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($ownerId in $ownerIds) {
        $existingProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerId"
        $expectedPythonPath = [System.IO.Path]::GetFullPath($python)
        $existingPythonPath = if ($existingProcess.ExecutablePath) {
            [System.IO.Path]::GetFullPath($existingProcess.ExecutablePath)
        } else {
            ""
        }
        if (
            -not [System.String]::Equals(
                $existingPythonPath,
                $expectedPythonPath,
                [System.StringComparison]::OrdinalIgnoreCase
            ) -or
            $existingProcess.CommandLine -notmatch "(?i)\buvicorn\b.*\bapp\.main:app\b"
        ) {
            throw "Port 8000 is used by another process (PID $ownerId). Stop it before starting this app."
        }
        Write-Host "Restarting the existing app server (PID $ownerId)..."
        Stop-Process -Id ([int]$ownerId) -Force
    }
    if ($ownerIds.Count -gt 0) {
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            if (@(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).Count -eq 0) {
                break
            }
            Start-Sleep -Seconds 1
        }
        if (@(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue).Count -gt 0) {
            throw "The previous app server did not release port 8000."
        }
    }

    $serverProcess = Start-Process `
        -FilePath $python `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") `
        -WorkingDirectory $projectRoot `
        -PassThru `
        -NoNewWindow
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if ($serverProcess.HasExited) {
            throw "The web app stopped during startup. Check the error shown above."
        }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 2
            if ($health.status -eq "ok") {
                $ready = $true
                break
            }
        }
        catch {
            Start-Sleep -Seconds 1
        }
    }
    if (-not $ready) {
        throw "The web app did not become ready at http://127.0.0.1:8000."
    }

    Write-Host "Dashboard: http://127.0.0.1:8000"
    Write-Host "Local mode does not receive Azure Event Grid notifications. Deploy a public HTTPS endpoint to enable them."
    Write-Host "Press Ctrl+C to stop the app."
    Start-Process "http://127.0.0.1:8000"
    while (-not $serverProcess.HasExited) {
        Start-Sleep -Seconds 2
    }
    throw "The web app stopped."
}
finally {
    if ($serverProcess -and -not $serverProcess.HasExited) {
        Stop-Process -Id $serverProcess.Id -Force
    }
}
