# Drift Detector — Proof of Concept

An Azure change-monitoring proof of concept that compares activity against an imported Terraform baseline.

## Start the app

Install Python, Azure CLI, and Terraform before continuing.

### 1. Install the Python dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Run these commands from the project directory. The launcher can also create `.venv` and install `requirements.txt` automatically if dependencies are missing.

### 2. Install and configure ngrok

Install ngrok and make sure `ngrok` is available on your `PATH`. Sign in at https://dashboard.ngrok.com/ to get your personal authtoken. The launcher securely prompts for it and saves it using ngrok's user-level configuration; it is not written to this project, `.env`, or the repository.

### 3. Sign in to Azure

```powershell
az login
```

Complete the browser sign-in. If you are already signed in, you can skip this step; the launcher checks your Azure session and signs in if needed.

### 4. Start the app from PowerShell

From the project directory, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass; .\start.ps1
```

Enter the Azure subscription ID when prompted, or pass it directly:

```powershell
.\start.ps1 -SubscriptionId "your-subscription-id"
```

The subscription ID is used only for that run and is not saved to `.env` or the repository. The launcher then:

- Creates a local Python virtual environment and installs the app dependencies if needed.
- Signs in to Azure if necessary and selects the subscription.
- Creates local webhook/API keys in `.env` if they are missing.
- Imports the Terraform baseline on first run, using `..\azure-infra\environments\test` by default.
- Starts the app and an HTTPS ngrok tunnel, then creates or updates the Event Grid subscription.
  The Azure Event Grid system topic is named `eg-azure-drift-watch-prod`.
- Opens the dashboard at http://127.0.0.1:8000.

Keep the launcher terminal open while using the app. Press Ctrl+C to stop the processes it started. It reuses an existing healthy app or ngrok tunnel when available.

The `.env` file contains local secrets and is ignored by Git. Copy `.env.example` when setting up the project, keep real values only in `.env`, and never commit that file. The launcher does not print generated keys. Azure sign-in needs Reader access for Resource Graph and permission to manage Event Grid subscriptions.

## Baseline updates

The launcher does not replace an existing baseline on every start, so it will not silently approve later changes. After an approved Terraform apply, refresh the baseline deliberately:

```powershell
.\start.ps1 -RefreshBaseline
```

Confirm the replacement when prompted. If your Terraform working directory differs from the default, set `TERRAFORM_WORKING_DIRECTORY` in `.env`.

The app reports confirmed drift for imported NSGs' security rules, VM sizes, and managed-disk sizes/SKUs. Changes to other resource types or properties are not currently compared. Set `IAC_PRINCIPAL_IDS` in `.env` to classify your Terraform identity; otherwise actor classification may be unclassified.

### Terraform identity and drift detection

The app identifies Terraform-originated changes by the Azure principal ID in the activity event. The Azure subscription ID is not an identity, and Azure does not label an event as “Terraform” or “Portal.” The app can continue using your normal `az login` account; only Terraform needs to use the separate identity.

For local Terraform runs, create a dedicated service principal and pass its credentials to Terraform in the same PowerShell session. The following one-time example grants the `Contributor` role at subscription scope; prefer a narrower scope and role where practical. Run it while signed in with an account allowed to create service principals and role assignments:

```powershell
$subscriptionId = "<your-subscription-id>"
$tenantId = az account show --subscription $subscriptionId --query tenantId -o tsv
$sp = az ad sp create-for-rbac `
    --name "terraform-drift-detector" `
    --role Contributor `
    --scopes "/subscriptions/$subscriptionId" | ConvertFrom-Json

$env:ARM_CLIENT_ID = $sp.appId
$env:ARM_CLIENT_SECRET = $sp.password
$env:ARM_TENANT_ID = $tenantId
$env:ARM_SUBSCRIPTION_ID = $subscriptionId
```

Run `terraform init` and `terraform apply` from that same PowerShell session. The AzureRM provider reads these `ARM_*` variables, so its provider configuration should not force Azure CLI authentication (for example, `use_cli = true`). Keep the client secret only in the current process or a secrets manager; do not put it in Terraform files, `.env`, or state.

Get the service principal's **object ID** (not its client ID) and add it to your local `.env` file:

```powershell
$spObjectId = az ad sp show --id $sp.appId --query id -o tsv
Write-Host "Add this value to .env as IAC_PRINCIPAL_IDS: $spObjectId"
```

```dotenv
IAC_PRINCIPAL_IDS=<terraform-principal-object-id>
```

For multiple Terraform identities, separate their IDs with commas. The app checks both the object ID and client ID claims when Azure provides them; the object ID is preferred. Restart the app after changing `.env`. Events from these identities are excluded from drift detection; your portal events remain visible because they have your personal account's different principal ID.

**Important:** if Terraform and your Portal login use the same Azure identity, the app cannot tell which tool made a change. Adding that identity to `IAC_PRINCIPAL_IDS` will suppress Portal changes by that identity as well. To ignore Terraform applies while still detecting your Portal edits, use a dedicated service principal or managed identity for Terraform and list only that identity's object ID here.

Use **Clear logs** in the dashboard to permanently remove all recorded drift events. This does not change the imported Terraform baseline.

Run the tests with:

```powershell
python -m pytest -q
```
