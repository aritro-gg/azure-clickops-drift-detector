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
                $value = $value.Substring(1, $value.Length - 2)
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

function Get-NgrokTunnelUrl {
    try {
        $response = Invoke-RestMethod -Uri "http://127.0.0.1:4040/api/tunnels" -TimeoutSec 2
        foreach ($tunnel in $response.tunnels) {
            if ($tunnel.public_url -like "https://*" -and $tunnel.config.addr -match ":8000/?$") {
                return ([string]$tunnel.public_url).TrimEnd("/")
            }
        }
    }
    catch {
        return $null
    }
    return $null
}

function Get-NgrokStartupDiagnostics {
    $lines = @()
    foreach ($logPath in @($script:ngrokStdoutPath, $script:ngrokStderrPath)) {
        if ($logPath -and (Test-Path -LiteralPath $logPath)) {
            $lines += Get-Content -LiteralPath $logPath -Tail 12
        }
    }
    if ($lines.Count -eq 0) {
        return "No ngrok output was captured."
    }
    return ($lines -join " ").Trim()
}

if (-not $SubscriptionId) {
    $SubscriptionId = Read-Host "Azure subscription ID"
}
$SubscriptionId = $SubscriptionId.Trim()
$parsedSubscriptionId = [guid]::Empty
if (-not [guid]::TryParse($SubscriptionId, [ref]$parsedSubscriptionId)) {
    throw "Enter a valid Azure subscription ID."
}
$SubscriptionId = $parsedSubscriptionId.ToString()

$ngrokCommand = Get-Command ngrok -ErrorAction SilentlyContinue
if (-not $ngrokCommand) {
    throw "ngrok is required. Install it, then run this launcher again."
}
$ngrokPath = $ngrokCommand.Source

Write-Host "Sign in to your personal ngrok account at https://dashboard.ngrok.com/ and copy its authtoken."
$secureNgrokToken = Read-Host "Personal ngrok authtoken (input is hidden)" -AsSecureString
if ($secureNgrokToken.Length -eq 0) {
    $secureNgrokToken.Dispose()
    throw "An ngrok authtoken is required."
}
$ngrokTokenPointer = [IntPtr]::Zero
try {
    $ngrokTokenPointer = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureNgrokToken)
    $ngrokToken = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($ngrokTokenPointer).Trim()
    if (-not $ngrokToken) {
        throw "An ngrok authtoken is required."
    }
    & $ngrokPath config add-authtoken $ngrokToken *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "ngrok could not save the supplied token. Check it and try again."
    }
    Write-Host "ngrok is configured using your user-level account settings."
}
finally {
    if ($ngrokTokenPointer -ne [IntPtr]::Zero) {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ngrokTokenPointer)
    }
    $ngrokToken = $null
    $secureNgrokToken.Dispose()
}

$existingEventKey = Get-DotEnvValue "EVENT_GRID_WEBHOOK_KEY"
$existingBaselineKey = Get-DotEnvValue "BASELINE_API_KEY"
$eventKey = if ($existingEventKey) { $existingEventKey } else { New-LocalSecret }
$baselineKey = if ($existingBaselineKey) { $existingBaselineKey } else { New-LocalSecret }
Set-DotEnvValue "EVENT_GRID_WEBHOOK_KEY" $eventKey
Set-DotEnvValue "BASELINE_API_KEY" $baselineKey
if (-not (Get-DotEnvValue "DATABASE_PATH")) {
    Set-DotEnvValue "DATABASE_PATH" "data/driftwatch.db"
}
[System.IO.File]::WriteAllLines(
    $envFile,
    [string[]]$envLines.ToArray(),
    [System.Text.UTF8Encoding]::new($false)
)

$env:AZURE_SUBSCRIPTION_IDS = $SubscriptionId
$env:EVENT_GRID_WEBHOOK_KEY = $eventKey
$env:BASELINE_API_KEY = $baselineKey

$systemPython = (Get-Command python -ErrorAction Stop).Source
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating the local Python environment..."
    & $systemPython -m venv (Join-Path $projectRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the Python environment."
    }
}
$dependencyCheckCode = "import importlib.metadata as m,sys; installed={d.metadata.get('Name','').lower().replace('_','-') for d in m.distributions()}; required={'fastapi','uvicorn','pydantic-settings','azure-identity','azure-mgmt-resourcegraph'}; sys.exit(not required.issubset(installed))"
& $venvPython -c $dependencyCheckCode 2>$null | Out-Null
$dependencyCheckExitCode = $LASTEXITCODE
if ($dependencyCheckExitCode -ne 0) {
    Write-Host "Installing app dependencies..."
    & $venvPython -m pip install -r (Join-Path $projectRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not install the project dependencies."
    }
}
$python = $venvPython

if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    throw "Azure CLI is required. Install it, then run this launcher again."
}
$terraformDirectory = Get-DotEnvValue "TERRAFORM_WORKING_DIRECTORY"
if (-not $terraformDirectory) {
    $terraformDirectory = Read-Host "Enter the local path to your Terraform working directory (saved in .env)"
    if (-not $terraformDirectory.Trim()) {
        throw "A local Terraform working directory is required."
    }
    $terraformDirectory = $terraformDirectory.Trim()
    if ($terraformDirectory.Length -ge 2 -and
        (($terraformDirectory.StartsWith('"') -and $terraformDirectory.EndsWith('"')) -or
        ($terraformDirectory.StartsWith("'") -and $terraformDirectory.EndsWith("'")))) {
        $terraformDirectory = $terraformDirectory.Substring(1, $terraformDirectory.Length - 2)
    }
}
if (-not [System.IO.Path]::IsPathRooted($terraformDirectory)) {
    $terraformDirectory = Join-Path $projectRoot $terraformDirectory
}
if (-not (Test-Path -LiteralPath $terraformDirectory -PathType Container)) {
    throw "Terraform directory not found at '$terraformDirectory'."
}
if (-not (Get-Command terraform -ErrorAction SilentlyContinue)) {
    throw "Terraform is required to import the baseline from '$terraformDirectory'."
}
$terraformDirectory = (Resolve-Path -LiteralPath $terraformDirectory).Path
Set-DotEnvValue "TERRAFORM_WORKING_DIRECTORY" $terraformDirectory
[System.IO.File]::WriteAllLines(
    $envFile,
    [string[]]$envLines.ToArray(),
    [System.Text.UTF8Encoding]::new($false)
)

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
$ngrokProcess = $null
$ngrokStdoutPath = $null
$ngrokStderrPath = $null
$tunnelUrl = $null
$eventEndpoint = $null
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
        Write-Host "Restarting the existing app server (PID $ownerId) to load current code and settings..."
        Stop-Process -Id ([int]$ownerId) -Force
    }
    if ($ownerIds.Count -gt 0) {
        $listenerStopped = $false
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            $listeners = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)
            if ($listeners.Count -eq 0) {
                $listenerStopped = $true
                break
            }
            Start-Sleep -Seconds 1
        }
        if (-not $listenerStopped) {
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

    Write-Host "Refreshing the baseline from Terraform state in '$terraformDirectory'..."
    $stateFile = Join-Path ([System.IO.Path]::GetTempPath()) "driftwatch-$([guid]::NewGuid().ToString('N')).json"
    try {
        Push-Location $terraformDirectory
        try {
            & terraform show -json | Set-Content -Path $stateFile -Encoding utf8
            if ($LASTEXITCODE -ne 0) {
                throw "terraform show failed in '$terraformDirectory'."
            }
        }
        finally {
            Pop-Location
        }
        & $python -m app.baseline_import --state-json $stateFile --endpoint "http://127.0.0.1:8000/api/baselines"
        if ($LASTEXITCODE -ne 0) {
            throw "Terraform baseline import failed."
        }
    }
    finally {
        if (Test-Path $stateFile) {
            Remove-Item -LiteralPath $stateFile -Force
        }
    }

    $tunnelUrl = Get-NgrokTunnelUrl
    if (-not $tunnelUrl) {
        $ngrokStdoutPath = Join-Path ([System.IO.Path]::GetTempPath()) "driftwatch-ngrok-$([guid]::NewGuid().ToString('N')).out.log"
        $ngrokStderrPath = Join-Path ([System.IO.Path]::GetTempPath()) "driftwatch-ngrok-$([guid]::NewGuid().ToString('N')).err.log"
        $ngrokProcess = Start-Process `
            -FilePath $ngrokPath `
            -ArgumentList @("http", "8000") `
            -PassThru `
            -WindowStyle Hidden `
            -RedirectStandardOutput $ngrokStdoutPath `
            -RedirectStandardError $ngrokStderrPath
        for ($attempt = 0; $attempt -lt 30; $attempt++) {
            if ($ngrokProcess.HasExited) {
                $diagnostics = Get-NgrokStartupDiagnostics
                throw "ngrok stopped during startup with exit code $($ngrokProcess.ExitCode). $diagnostics"
            }
            Start-Sleep -Seconds 1
            $tunnelUrl = Get-NgrokTunnelUrl
            if ($tunnelUrl) {
                break
            }
        }
    }
    if (-not $tunnelUrl) {
        $diagnostics = Get-NgrokStartupDiagnostics
        throw "Could not find an HTTPS ngrok tunnel to port 8000. $diagnostics"
    }

    $tunnelHealthReady = $false
    $lastTunnelHealthResponse = ""
    for ($attempt = 0; $attempt -lt 15; $attempt++) {
        try {
            $tunnelHealth = Invoke-RestMethod `
                -Uri "$tunnelUrl/health" `
                -Headers @{ "ngrok-skip-browser-warning" = "true" } `
                -TimeoutSec 10
            if ($tunnelHealth.status -eq "ok") {
                $tunnelHealthReady = $true
                break
            }
            if ($tunnelHealth -is [string]) {
                $lastTunnelHealthResponse = $tunnelHealth.Substring(0, [Math]::Min(300, $tunnelHealth.Length))
            }
            else {
                $lastTunnelHealthResponse = ConvertTo-Json -InputObject $tunnelHealth -Compress
            }
        }
        catch {
            $lastTunnelHealthResponse = $_.Exception.Message
        }
        Start-Sleep -Seconds 1
    }
    if (-not $tunnelHealthReady) {
        throw "The ngrok HTTPS endpoint did not return app health JSON. Last response: $lastTunnelHealthResponse"
    }

    $eventEndpoint = "$tunnelUrl/events/event-grid?code=$([uri]::EscapeDataString($eventKey))"
    $sourceResourceId = "/subscriptions/$SubscriptionId"
    $systemTopicName = "eg-azure-drift-watch-prod"
    $systemTopicResourceGroup = "Default-EventGrid"

    $topicArguments = @(
        "eventgrid", "system-topic", "create",
        "--name", $systemTopicName,
        "--resource-group", $systemTopicResourceGroup,
        "--location", "global",
        "--source", $sourceResourceId,
        "--topic-type", "Microsoft.Resources.Subscriptions",
        "--subscription", $SubscriptionId,
        "--output", "none",
        "--only-show-errors"
    )
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $topicOutput = & az @topicArguments 2>&1
        $topicExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($topicExitCode -ne 0) {
        $message = ($topicOutput | ForEach-Object { $_.ToString() }) -join "`n"
        throw "Could not create or update the Event Grid system topic: $message"
    }

    $topicProvisioningState = & az eventgrid system-topic show `
        --name $systemTopicName `
        --resource-group $systemTopicResourceGroup `
        --subscription $SubscriptionId `
        --query provisioningState `
        --output tsv `
        --only-show-errors
    if ($LASTEXITCODE -ne 0 -or $topicProvisioningState -ne "Succeeded") {
        throw "Event Grid system topic provisioning did not succeed. State: $topicProvisioningState"
    }

    $eventGridArguments = @(
        "eventgrid", "system-topic", "event-subscription", "create",
        "--name", "azure-drift-watch",
        "--resource-group", $systemTopicResourceGroup,
        "--system-topic-name", $systemTopicName,
        "--endpoint", $eventEndpoint,
        "--included-event-types",
        "Microsoft.Resources.ResourceWriteSuccess",
        "Microsoft.Resources.ResourceDeleteSuccess",
        "Microsoft.Resources.ResourceActionSuccess",
        "--event-delivery-schema", "EventGridSchema",
        "--max-delivery-attempts", "30",
        "--event-ttl", "1440",
        "--max-events-per-batch", "1",
        "--preferred-batch-size-in-kilobytes", "64",
        "--subscription", $SubscriptionId,
        "--output", "none",
        "--only-show-errors"
    )
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $eventGridOutput = & az @eventGridArguments 2>&1
        $eventGridExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($eventGridExitCode -ne 0) {
        $message = ($eventGridOutput | ForEach-Object { "$_" }) -join "`n"
        $message = $message.Replace($eventEndpoint, "<redacted endpoint>").Replace($eventKey, "<redacted key>")
        throw "Could not create the Event Grid subscription: $message"
    }

    try {
        $ErrorActionPreference = "Continue"
        $provisioningState = & az eventgrid system-topic event-subscription show `
            --name "azure-drift-watch" `
            --resource-group $systemTopicResourceGroup `
            --system-topic-name $systemTopicName `
            --subscription $SubscriptionId `
            --query provisioningState `
            --output tsv `
            --only-show-errors
        $provisioningExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($provisioningExitCode -ne 0 -or $provisioningState -ne "Succeeded") {
        throw "Event Grid subscription provisioning did not succeed. State: $provisioningState"
    }

    Write-Host "Event Grid subscription: $provisioningState"
    Write-Host "Dashboard: http://127.0.0.1:8000"
    Write-Host "Tunnel: $tunnelUrl"
    Write-Host "Press Ctrl+C to stop the processes started by this launcher."
    Start-Process "http://127.0.0.1:8000"

    while ($true) {
        if ($serverProcess -and $serverProcess.HasExited) {
            throw "The web app stopped."
        }
        Start-Sleep -Seconds 2
    }
}
catch {
    Write-Error $_.Exception.Message
    exit 1
}
finally {
    if ($ngrokProcess -and -not $ngrokProcess.HasExited) {
        Stop-Process -Id $ngrokProcess.Id -Force
    }
    if ($serverProcess -and -not $serverProcess.HasExited) {
        Stop-Process -Id $serverProcess.Id -Force
    }
    foreach ($logPath in @($ngrokStdoutPath, $ngrokStderrPath)) {
        if ($logPath -and (Test-Path -LiteralPath $logPath)) {
            Remove-Item -LiteralPath $logPath -Force -ErrorAction SilentlyContinue
        }
    }
}
