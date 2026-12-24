# Azure ClickOps Drift Detector

Monitors Azure infrastructure changes in real time, compares them against your **remote Terraform state** in Azure Blob Storage, distinguishes approved Terraform SPN changes from manual (ClickOps) drift, and scopes dashboard visibility strictly by each user's **Azure RBAC permissions**.

**Live dashboard:** https://driftwatch.lemonpond-f2313298.centralindia.azurecontainerapps.io

## Repository Layout

The application code is bundled separately from Terraform infrastructure:

```text
azure-clickops-drift-detector/
├── driftwatch/        # Complete app bundle (FastAPI, React SPA, tests, Dockerfile, .env.example)
├── terraform/         # App hosting infrastructure (single common RG: rg-driftwatch)
├── infra/             # Separate monitored Azure POC infrastructure (cbpoc-rg)
└── README.md
```

| Folder | Purpose |
| --- | --- |
| `driftwatch/app/` | FastAPI backend, Entra ID auth + OBO RBAC scoping, remote `.tfstate` reader, Event Grid handler, Cosmos DB/SQLite storage, drift webhooks, audit trail, offline licensing |
| `driftwatch/frontend/` | Vite + React + TypeScript SPA with MSAL sign-in, Drift monitoring feed, and Admin **Settings & audit** tab |
| `driftwatch/tests/` | Pytest unit and route tests (70 tests) |
| `driftwatch/Dockerfile` | Multi-stage Docker build (Node builds SPA, Python 3.12 serves FastAPI) |
| `terraform/` | All Azure resources required to host Drift Detector in one common resource group (`rg-driftwatch`) |
| `infra/` | Your separate Terraform-managed Azure POC resources monitored for drift |

### Is Docker Required?

**Yes.** Azure Container Apps runs the app as a **container image**, and `driftwatch/Dockerfile` packages both the React frontend and FastAPI backend into that single image. You don't need Docker for local Python/Vite development, only when building and pushing a new container image for Azure deployment.

## How It Works

1. **No app signup:** Developers sign in with the same Microsoft account they use for the Azure Portal.
2. **Per-user Azure RBAC:** The backend exchanges the user's Entra token (On-Behalf-Of flow) with Azure Resource Graph (`Resources | union ResourceContainers | project id | distinct id`), so a user with `Reader` on RG1 sees only RG1's drift/logs/affected resources, while higher-RBAC users see everything within their scope.
3. **Whitelisted Terraform SPNs:** Changes made by object IDs or client IDs in `IAC_PRINCIPAL_IDS` or added in **Settings & audit → Whitelisted Terraform SPNs** are marked **Approved IaC** and refresh the baseline. All other changes are compared against the baseline and flagged as drift.
4. **Remote `.tfstate` baseline:** Reads comparable values (`azurerm_network_security_group`, `azurerm_linux_virtual_machine`, `azurerm_windows_virtual_machine`, `azurerm_managed_disk`) directly from your Azure Blob Storage `.tfstate` via Managed Identity—raw secrets are never stored. Supports both raw `.tfstate` v4 blobs and `terraform show -json`.
5. **Real-time events & alerts:** Azure Event Grid sends `ResourceWriteSuccess`, `ResourceDeleteSuccess`, and `ResourceActionSuccess` events to `POST /events/event-grid` (accepts `X-EventGrid-Key`, `Authorization: Bearer`, or `?code=`). Confirmed out-of-band drift triggers optional **Microsoft Teams**, **Slack**, or **generic HTTPS** webhooks.

## Roles & Permissions

| Entra App Role | Access |
| --- | --- |
| *(none)* or `Viewer` | View drift events and stats filtered strictly by Azure RBAC |
| `Developer` | Viewer access + resolve/reopen alerts inside visible scope |
| `Admin` | Developer access + clear scoped activity + **Sync remote state** + **Settings & audit** (SPN whitelist, webhooks, license status, audit trail) |

## Local Development & Tests

Create/activate the virtual environment (at repo root) and copy `driftwatch/.env.example` to `driftwatch/.env`:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r driftwatch\requirements.txt
Copy-Item driftwatch\.env.example driftwatch\.env
# Fill in Entra ID & Azure values in driftwatch/.env
```

Run tests, build the frontend, and start locally:

```powershell
Set-Location driftwatch
..\.venv\Scripts\python.exe -m pytest -q
npm.cmd --prefix frontend run build
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Local mode uses SQLite (`data/driftwatch.db`) and does not receive Event Grid webhooks; use the hosted Azure Container App URL for live clickops detection.

## App Hosting (`terraform/`)

All Azure resources required to run Drift Detector live in **`rg-driftwatch`** (`centralindia`):

- `driftwatch` (Container App, Consumption scale-to-zero, Managed Identity)
- `driftwatch-env` (Container Apps Environment)
- `driftwatch-logs` (Log Analytics Workspace)
- `driftwatch-cosmos-db` (Cosmos DB Free Tier, `driftwatch` DB / `records` container)
- `eg-azure-drift-watch-prod` (Event Grid System Topic + `azure-drift-watch` subscription)
- Cosmos DB Data Contributor assignment + subscription `Reader` role for the Container App Managed Identity

### Deploy or update infrastructure

```powershell
Copy-Item terraform/terraform.tfvars.example terraform/terraform.tfvars
# Fill in IDs and secrets (terraform.tfvars is gitignored)
terraform -chdir=terraform init
terraform -chdir=terraform apply
```

### Build and push a new container image

```powershell
docker build -t ghcr.io/aritro-gg/azure-clickops-drift-detector:<tag> driftwatch
docker push ghcr.io/aritro-gg/azure-clickops-drift-detector:<tag>
```

Then update `container_image` in `terraform/terraform.tfvars` and run `terraform -chdir=terraform apply`.

## Connecting Remote Terraform State

1. Grant the Container App Managed Identity **Storage Blob Data Reader** on the container storing your `.tfstate`:

   ```powershell
   $identity = az containerapp show --name driftwatch --resource-group rg-driftwatch --query identity.principalId --output tsv
   az role assignment create `
     --assignee-object-id $identity `
     --assignee-principal-type ServicePrincipal `
     --role "Storage Blob Data Reader" `
     --scope "/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/<TFSTATE_RG>/providers/Microsoft.Storage/storageAccounts/<TFSTATE_ACCOUNT>/blobServices/default/containers/<CONTAINER>"
   ```

2. Set `tfstate_storage_account`, `tfstate_container`, and `tfstate_blob_name` in `terraform/terraform.tfvars` and run `terraform -chdir=terraform apply`.
3. Trigger a sync anytime from **Sync remote state** in the Admin dashboard or from CI/CD right after `terraform apply`:

   ```bash
   curl --fail --silent --show-error -X POST \
     -H "Authorization: Bearer ${BASELINE_API_KEY}" \
     -H "X-Pipeline-Run-Id: ${PIPELINE_RUN_ID}" \
     "https://driftwatch.lemonpond-f2313298.centralindia.azurecontainerapps.io/api/baselines/sync"
   ```

## Microsoft Entra ID Requirements (One-Time)

Use two single-tenant app registrations in the same Entra tenant as the monitored subscription:

1. **API app (`driftwatch-api`):** expose scope `access_as_user` with URI `api://<API_CLIENT_ID>`, set `"requestedAccessTokenVersion": 2` in **Manifest**, add delegated permission **Azure Service Management → `user_impersonation`** with tenant admin consent, create a client secret (`ENTRA_API_CLIENT_SECRET`), and define optional app roles `Viewer`, `Developer`, and `Admin`.
2. **SPA app (`driftwatch-spa`):** register your local (`http://127.0.0.1:8000`) and hosted HTTPS URLs as **Single-page application** redirect URIs, and grant delegated permission to `access_as_user` with admin consent.

## Optional Enterprise Licensing

For commercial deployments, set `LICENSE_PUBLIC_KEY` (RS256 PEM) and `LICENSE_KEY` (signed JWT). When `LICENSE_PUBLIC_KEY` is blank, the app runs in community mode with no license enforcement and no phone-home requests.
