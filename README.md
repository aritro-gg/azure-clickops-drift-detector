# Drift Detector

Simple Azure Terraform drift monitoring powered by **remote Terraform state** in Azure Blob Storage, **Azure Event Grid**, and **Microsoft Entra ID RBAC**.

- **No local `.tfstate` files:** reads your remote `azurerm` `.tfstate` blob directly via Managed Identity (or accepts CI/CD baseline pushes).
- **No app signup:** developers sign in with the same Microsoft account they use for the Azure Portal and automatically see only the resources/drifts allowed by their Azure RBAC.
- **Enterprise-ready:** Admin UI for whitelisting Terraform SPNs, Teams/Slack/generic drift webhooks, immutable admin audit trail, and optional offline RS256 license validation.

**Live dashboard:** https://driftwatch.graystone-293c65d4.centralindia.azurecontainerapps.io

## How It Works

1. Your Terraform CI/CD pipeline runs `terraform apply` using your dedicated Terraform SPN (`terraform-drift-detector`, client ID `11b5751e-fe33-43ad-a2f0-6f752008b062`) and stores state in Azure Blob Storage.
2. Right after `apply`, CI/CD calls `POST /api/baselines/sync` (or an Admin clicks **Sync remote state** in the dashboard). The app reads only supported comparable fields (`azurerm_network_security_group`, `azurerm_linux_virtual_machine`, `azurerm_windows_virtual_machine`, `azurerm_managed_disk`) directly from the remote `.tfstate` blob—raw secrets are never stored.
3. Event Grid delivers real-time `ResourceWriteSuccess`, `ResourceDeleteSuccess`, and `ResourceActionSuccess` events to `POST /events/event-grid` (accepts `X-EventGrid-Key`, `Authorization: Bearer`, or `?code=`).
4. Changes from whitelisted Terraform SPNs are marked **Approved IaC** and refresh the baseline; all other changes are compared against the remote-state baseline, flagged as drift, and sent to configured Teams/Slack/webhook alerts.

## App Roles & Access

| Role | Access |
| --- | --- |
| *(no role)* / `Viewer` | View drift events scoped strictly by Azure RBAC (via Entra On-Behalf-Of + Azure Resource Graph) |
| `Developer` | Viewer access + resolve/reopen alerts inside visible scope |
| `Admin` | Developer access + clear scoped activity + **Sync remote state** + **Settings & audit** (SPN whitelist, webhooks, audit trail) |

## Remote Terraform State Setup (One-Time)

1. Configure your Terraform repo with an Azure Blob Storage backend (`use_azuread_auth = true`):

   ```hcl
   terraform {
     backend "azurerm" {
       resource_group_name  = "rg-tfstate"
       storage_account_name = "<your-tfstate-storage-account>"
       container_name       = "tfstate"
       key                  = "production.tfstate"
       use_azuread_auth     = true
     }
   }
   ```

2. Grant the Container App managed identity **Storage Blob Data Reader** on the `tfstate` container:

   ```powershell
   $identity = az containerapp show --name driftwatch --resource-group rg-driftwatch --query identity.principalId --output tsv
   az role assignment create `
     --assignee-object-id $identity `
     --assignee-principal-type ServicePrincipal `
     --role "Storage Blob Data Reader" `
     --scope "/subscriptions/7a9c0610-c101-4862-8e7a-1124bfe88ba6/resourceGroups/<rg>/providers/Microsoft.Storage/storageAccounts/<storage-account>/blobServices/default/containers/tfstate"
   ```

3. Set the 3 environment variables on the Container App (or local `.env`):

   ```powershell
   az containerapp update `
     --name driftwatch `
     --resource-group rg-driftwatch `
     --set-env-vars `
       TFSTATE_STORAGE_ACCOUNT=<storage-account> `
       TFSTATE_CONTAINER=tfstate `
       TFSTATE_BLOB_NAME=production.tfstate
   ```

## Terraform CI/CD Pipeline (GitHub Actions + OIDC)

Copy [`.github/workflows/terraform-cicd.example.yml`](.github/workflows/terraform-cicd.example.yml) into your separate Terraform repo as `.github/workflows/terraform.yml`:

- Runs `terraform fmt`, `init`, `validate`, and `plan` on pull requests.
- Runs `terraform apply` on pushes to `main` using **OIDC workload identity federation** (zero stored SPN secrets).
- Calls `POST /api/baselines/sync` right after `apply` to refresh the Drift Detector baseline from remote state.

## Hosting & Container Publishing

- Hosted on **Azure Container Apps (Consumption, scale-to-zero)** + **Cosmos DB Free Tier** in `rg-driftwatch` (`centralindia`).
- Container image is built and pushed to GHCR by `.github/workflows/publish-container.yml` on pushes to `main`.
- Event Grid system topic `eg-azure-drift-watch-prod` (`Default-EventGrid`) pushes Azure change events directly to the Container App (no ngrok).

Roll out a new build:

```powershell
az containerapp update `
  --name driftwatch `
  --resource-group rg-driftwatch `
  --image "ghcr.io/aritro-gg/azure-clickops-drift-detector:<commit-sha>"
```

## Local Development & Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd --prefix frontend run build
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass; .\start.ps1
```

Optional commercial licensing: set `LICENSE_PUBLIC_KEY` (RS256 PEM) and `LICENSE_KEY` (signed JWT). Leaving `LICENSE_PUBLIC_KEY` empty runs in community mode.
