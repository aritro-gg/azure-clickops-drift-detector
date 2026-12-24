# Drift Detector

Simple Azure Terraform drift monitoring powered by **remote Terraform state** in Azure Blob Storage, **Azure Event Grid**, and **Microsoft Entra ID RBAC**.

- **No local `.tfstate` files:** reads your remote `azurerm` `.tfstate` blob directly via Managed Identity (or accepts CI/CD baseline pushes).
- **No app signup:** developers sign in with the same Microsoft account they use for the Azure Portal and automatically see only the resources/drifts allowed by their Azure RBAC.
- **Enterprise-ready:** Admin UI for whitelisting Terraform SPNs, Teams/Slack/generic drift webhooks, immutable admin audit trail, and optional offline RS256 license validation.

**Live dashboard:** https://driftwatch.lemonpond-f2313298.centralindia.azurecontainerapps.io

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

## App Infrastructure (`terraform/`)

All Azure resources required by Drift Detector live in a **single common resource group** (`rg-driftwatch`, `centralindia`) managed by Terraform in [`terraform/`](terraform/):

- `azurerm_resource_group` (`rg-driftwatch`)
- `azurerm_log_analytics_workspace` (`driftwatch-logs`)
- `azurerm_cosmosdb_account` (Free Tier) + `driftwatch` DB + `records` container
- `azurerm_container_app_environment` (`driftwatch-env`, Consumption)
- `azurerm_container_app` (`driftwatch`, scale-to-zero, Managed Identity)
- `azurerm_cosmosdb_sql_role_assignment` (Data Contributor) + `azurerm_role_assignment` (Subscription `Reader`)
- `azurerm_eventgrid_system_topic` (`eg-azure-drift-watch-prod`) + `azurerm_eventgrid_system_topic_event_subscription` (`azure-drift-watch`)

Deploy or update the app stack:

```powershell
Copy-Item terraform/terraform.tfvars.example terraform/terraform.tfvars
# Fill in IDs and secrets (terraform.tfvars is gitignored)
terraform -chdir=terraform init
terraform -chdir=terraform apply
```

To build and push a new container image manually (since GitHub workflows were removed):

```powershell
docker build -t ghcr.io/aritro-gg/azure-clickops-drift-detector:<tag> .
docker push ghcr.io/aritro-gg/azure-clickops-drift-detector:<tag>
```

Then update `container_image` in `terraform/terraform.tfvars` and run `terraform -chdir=terraform apply`.

## Local Development & Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Optional commercial licensing: set `LICENSE_PUBLIC_KEY` (RS256 PEM) and `LICENSE_KEY` (signed JWT). Leaving `LICENSE_PUBLIC_KEY` empty runs in community mode.
