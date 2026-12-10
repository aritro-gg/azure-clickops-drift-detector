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
- Asks for the local path to your Terraform working directory on first launch and saves it in `.env`; later launches reuse it. Keep the Terraform project in its own repository and folder.
- Refreshes the baseline from that directory's current Terraform state on every launcher run.
- Starts the app and an HTTPS ngrok tunnel, then creates or updates the Event Grid subscription.
  The Azure Event Grid system topic is named `eg-azure-drift-watch-prod`.
- Opens the dashboard at http://127.0.0.1:8000.

Keep the launcher terminal open while using the app. Press Ctrl+C to stop the processes it started. On launch, it restarts an existing app server only when that process uses this project's virtual environment and Uvicorn entry point, ensuring current code and settings are loaded; if another process owns port 8000, stop it before launching. It reuses an existing healthy ngrok tunnel when available.

The `.env` file contains local secrets and is ignored by Git. Copy `.env.example` when setting up the project, keep real values only in `.env`, and never commit that file. The launcher does not print generated keys. Azure sign-in needs Reader access for Resource Graph and permission to manage Event Grid subscriptions.

## Baseline synchronization

On first launch, the launcher asks for the local path to the Terraform working directory in your separate `azure-infra` repository and saves it as `TERRAFORM_WORKING_DIRECTORY` in this app's `.env`. The folder must contain initialized Terraform state and the Terraform CLI must be available on `PATH`. You can edit `TERRAFORM_WORKING_DIRECTORY` in `.env` to change the folder later.

Each time you run `start.ps1`, it runs `terraform show -json` in that directory and replaces the app's baseline with supported managed resources in the current state. Terraform data sources (`mode: data`) are excluded. The app does not run `terraform plan` or evaluate data blocks, so a data source's plan-time read cannot itself update the baseline. This startup import reads persisted state; it does not run `terraform apply`, pull Terraform code, or refresh state from Azure. Do not start the app against an unreviewed state, because the imported state becomes the expected baseline.

To import the local Terraform state automatically after every successful apply, run applies through `terraform-apply.ps1` from this repository instead of running raw `terraform apply`:

```powershell
.\terraform-apply.ps1
```

The wrapper runs `terraform apply` in the configured external Terraform directory, then imports the resulting state only if apply succeeds. Pass Terraform flags with `-TerraformArguments`, for example `.\terraform-apply.ps1 -TerraformArguments @("-auto-approve")`. If the apply succeeds but the app is unavailable during the import, start the app and retry the import without applying again using `.\terraform-apply.ps1 -ImportOnly`. The Terraform project remains in its separate directory; the wrapper does not copy or modify its configuration.

While the app is running, successful Azure change events from a principal in `IAC_PRINCIPAL_IDS` also refresh the matching supported resource's baseline from its current Azure state. New supported resources are added and Terraform-deleted resources are removed. Azure sends events per resource, not one event for the whole Terraform apply, so these baseline updates happen incrementally as each resource operation succeeds. Manual changes from other principals do not update the baseline.

The dashboard counts received resource-change events, confirmed non-IaC drift, matched IaC changes, and known non-IaC changes. The watcher's own Event Grid subscription write is ignored to avoid reporting its startup configuration as a resource change. IaC changes are identified by principal IDs in `IAC_PRINCIPAL_IDS`. Events with an unknown identity remain visible in the total but are not labeled IaC, non-IaC, or confirmed drift until the Terraform identity is configured. For drift comparisons, the app reads the current resource directly from Azure Resource Manager rather than relying on Resource Graph's potentially delayed index. Resource Graph is used for impact analysis: for NSGs it lists associated subnets, directly associated NICs, NICs on those subnets, and VMs using those NICs; for other supported resources it finds direct property references. Results are paginated and the dashboard displays all matches returned. These are potential dependencies, not a guarantee of effective network reachability. The app confirms drift for imported NSGs' security rules, VM sizes, and managed-disk sizes/SKUs. Changes to other resource types or properties are not currently compared.

### Terraform identity and drift detection

The app identifies Terraform-originated changes by the Azure principal ID in the activity event. The Azure subscription ID is not an identity, and Azure does not label an event as “Terraform” or “Portal.” The app can continue using your normal `az login` account; only Terraform needs to use the separate identity.

Configure the Terraform identity in the **drift-detector app's** `.env`, not in Terraform configuration or state. In the separate `azure-infra` repository, authenticate Terraform as a dedicated service principal or managed identity so Azure events carry that identity. For a local service-principal run, create it while signed in with an account allowed to create service principals and role assignments. This example grants `Contributor` at subscription scope; use a narrower scope and role where practical:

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

Run `terraform init` and `terraform apply` from that same PowerShell session while your working directory is in the `azure-infra` Terraform folder. The AzureRM provider reads these `ARM_*` variables, so its provider configuration should not force Azure CLI authentication (for example, `use_cli = true`). Keep the client secret only in the current process or a secrets manager; do not put it in Terraform files, either repository's `.env`, or state.

Get the service principal's **object ID** (not its client ID) and configure it in the drift-detector app's `.env`:

```powershell
$spObjectId = az ad sp show --id $sp.appId --query id -o tsv
Write-Host "Set IAC_PRINCIPAL_IDS=$spObjectId in the drift-detector app's .env"
```

```dotenv
IAC_PRINCIPAL_IDS=<terraform-principal-object-id>
```

For multiple Terraform identities, separate their IDs with commas. The app checks both object ID and client ID claims when Azure provides them; the object ID is preferred. Restart the app after changing `.env`. Events from these identities are recorded as IaC changes and are not classified as confirmed drift; portal events remain visible because they have your personal account's different principal ID.

**Important:** if Terraform and your Portal login use the same Azure identity, the app cannot tell which tool made a change. Adding that identity to `IAC_PRINCIPAL_IDS` will suppress Portal changes by that identity as well. To ignore Terraform applies while still detecting your Portal edits, use a dedicated service principal or managed identity for Terraform and list only that identity's object ID here.

Use **Clear logs** in the dashboard to permanently remove all recorded drift events. This does not change the imported Terraform baseline.

Run the tests with:

```powershell
python -m pytest -q
```
