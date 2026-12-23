# Drift Detector

An Azure change-monitoring app with a React dashboard. It compares selected Azure resource settings against a Terraform baseline published by your CI/CD pipeline, records Azure Resource Manager change events, and highlights likely manual drift.

## Architecture

- **React frontend:** Vite-built React/TypeScript SPA; FastAPI serves the production build. The existing dashboard layout, filters, theme, event details, refresh, and activity-clearing behavior are retained.
- **Developer sign-in:** Microsoft Entra ID user accounts sign in through MSAL. Human developers should not sign in as service principals; use SPNs or managed identities for automation.
- **RBAC:** Entra app roles are checked by the API, not just hidden in the UI:

  | Role | Access |
  | --- | --- |
  | `Viewer` | View the dashboard and alerts |
  | `Developer` | Viewer access; resolve or reopen alerts |
  | `Admin` | Developer access; clear recorded activity |

  Tenant users can sign in without an app role and view only Azure resources the signed-in user can read. The API exchanges the user's delegated token with Azure Resource Graph (On-Behalf-Of flow), then scopes dashboard rows, statistics, affected-resource details, alert updates, and clears to the returned resource IDs. Missing delegated access or a Resource Graph failure denies the request; it never falls back to the app's broader identity for user visibility.

- **Terraform state:** Keep the canonical state in a remote backend such as Azure Blob Storage. After a successful apply, the pipeline extracts the app's supported baseline values and sends that snapshot to the app. The app does not read a local state file or download the remote state.
- **Azure change feed:** Event Grid sends resource change events to the app. Drift comparisons read current Azure Resource Manager state; Resource Graph is used for impact analysis.

Only supported comparable values are sent to the app: managed disk size/SKU, VM size, and NSG security rules. The raw Terraform state is not uploaded or persisted by the app. The dashboard displays the latest pipeline import time (revision and run ID are stored in the baseline snapshot record).

## Run locally

Install Python 3.11+, Node.js 22+, and Azure CLI. Terraform is not required to run the dashboard.

1. Install the Python dependencies:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Sign in to Azure CLI with an identity that can read the monitored resources:

   ```powershell
   az login
   ```

3. Configure the Entra app registrations and `.env` values described below. Keep `.env` local; it is ignored by Git.

4. Start the app from PowerShell:

   ```powershell
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass; .\start.ps1
   ```

   Or pass the subscription directly:

   ```powershell
   .\start.ps1 -SubscriptionId "your-subscription-id"
   ```

The launcher creates missing local secrets, installs/builds the React frontend, checks Azure CLI sign-in, and starts FastAPI locally. It does not use ngrok or configure Event Grid. Local mode cannot receive Azure change notifications; deploy the app at a stable HTTPS endpoint and follow the hosting steps below to enable Event Grid. The launcher does not import a local Terraform state file.

The local dashboard is at http://127.0.0.1:8000. Keep the launcher terminal open; Ctrl+C stops the app.

## Configure Microsoft Entra ID and RBAC

Use registrations in one Entra tenant:

1. **API app registration:** expose a delegated API scope such as `access_as_user`. Set its Application ID URI to `api://<API_CLIENT_ID>`. In **Manifest**, set `"requestedAccessTokenVersion": 2` (or `"accessTokenAcceptedVersion": 2` in the legacy manifest schema) so Entra issues v2.0 access tokens matching the backend validator. Add app roles with exact values `Viewer`, `Developer`, and `Admin`, enabled for users/groups.
2. **SPA app registration:** add a Single-page application redirect URI for the app's HTTPS URL. For the local launcher, use `http://127.0.0.1:8000` (also add `http://localhost:8000` only if you will browse using that hostname). Add delegated permission for the API scope.
3. Add the **Azure Service Management** delegated permission `user_impersonation` to the API app registration and grant tenant admin consent. This is required for the API's On-Behalf-Of exchange with Azure Resource Graph.
4. Create a confidential credential for the API app registration. Store it as `ENTRA_API_CLIENT_SECRET` in the backend only; never put it in the SPA or source control. Configure the SPA's API delegated permission and grant tenant admin consent as required by your tenant.
5. Assign `Developer` or `Admin` app roles only to users who should change or clear alerts. A tenant user with no app role can still sign in and view resources allowed by their Azure RBAC. Assign Azure `Reader` (or equivalent read permissions) at the subscription, resource-group, or resource scope that user should see.
6. Configure the app's `.env`:

   ```dotenv
   ENTRA_TENANT_ID=<tenant-guid>
   ENTRA_SPA_CLIENT_ID=<spa-application-client-id>
   ENTRA_API_CLIENT_ID=<api-application-client-id>
   ENTRA_API_SCOPE=api://<api-application-client-id>/access_as_user
   ENTRA_API_CLIENT_SECRET=<api-confidential-client-secret>
   AZURE_SUBSCRIPTION_IDS=<subscription-guid>
   ```

The backend validates the access-token signature using the tenant's signing keys and checks its issuer, audience, expiry, delegated API scope, and SPA client ID. The API then queries Azure Resource Graph using the signed-in user's delegated identity. Users need Azure Resource Graph read access and ordinary Azure read access to the resources they should see. The app roles govern write/clear operations; Azure RBAC governs which resources are visible.

## Hosting and container publishing

Your Azure cloud infrastructure is managed separately with **Terraform** using a dedicated service principal (SPN). This repository contains only the Drift Detector application and its container build workflow (no Bicep templates).

The hosted app runs on **Azure Container Apps (Consumption, scale-to-zero)** with **Azure Cosmos DB Free Tier (400 RU/s shared)** and system-assigned managed identity:

- **Live dashboard:** `https://driftwatch.graystone-293c65d4.centralindia.azurecontainerapps.io`
- **Container image:** built and pushed automatically to GitHub Container Registry (`ghcr.io/aritro-gg/azure-clickops-drift-detector`) by `.github/workflows/publish-container.yml` on pushes to `main` or `v*` tags.
- **Event Grid:** the subscription's system topic `eg-azure-drift-watch-prod` (`Default-EventGrid`) delivers `ResourceWriteSuccess`, `ResourceDeleteSuccess`, and `ResourceActionSuccess` events to `POST /events/event-grid?code=<EVENT_GRID_WEBHOOK_KEY>` (replacing ngrok).

To roll out a new image version after pushing to `main`:

```powershell
az containerapp update `
  --name driftwatch `
  --resource-group rg-driftwatch `
  --image "ghcr.io/aritro-gg/azure-clickops-drift-detector:<commit-sha>"
```

Container Apps Consumption has a monthly free grant, not guaranteed zero cost, and Cosmos DB free tier is limited to one eligible account per subscription. Keep budgets and alerts configured on the subscription.

## Publish a baseline from CI/CD

Configure Terraform's AzureRM backend to use an Azure Storage container, with state access and locking restricted to the pipeline identity. Prefer workload identity federation/OIDC for the pipeline rather than a stored service-principal secret. For example:

```hcl
terraform {
  backend "azurerm" {
    resource_group_name  = "terraform-state-rg"
    storage_account_name = "companytfstate"
    container_name       = "tfstate"
    key                  = "production.tfstate"
    use_azuread_auth     = true
  }
}
```

In the pipeline, run the baseline publish step **only after `terraform apply` succeeds**. Check out the app repository alongside the infrastructure repository and set `PYTHONPATH` to the app checkout root so Python can import `app.baseline_import`. Store the app's `BASELINE_API_KEY` as a protected CI/CD secret; do not print it or put it in Terraform state. Set `SOURCE_REVISION` and `PIPELINE_RUN_ID` to your provider's commit and run identifiers. From PowerShell:

```powershell
$env:BASELINE_API_KEY = $env:DRIFTWATCH_BASELINE_API_KEY
$env:PYTHONPATH = "<path-to-the-app-checkout>"
$env:SOURCE_REVISION = "<commit-sha-from-your-CI-provider>"
$env:PIPELINE_RUN_ID = "<pipeline-run-id-from-your-CI-provider>"
Push-Location "<path-to-the-infrastructure-checkout>"
try {
    terraform show -json | python -m app.baseline_import `
      --state-json - `
      --endpoint "https://your-app.example.com/api/baselines"
    if ($LASTEXITCODE -ne 0) {
        throw "Baseline publish failed."
    }
}
finally {
    Pop-Location
}
```

This streams `terraform show -json` to the importer rather than writing a state artifact. Treat pipeline stdout/stderr and the runner as sensitive regardless; Terraform's JSON state representation can contain secrets. Configure `BASELINE_API_KEY` in the app environment to the same protected secret. The endpoint rejects missing or invalid keys and atomically replaces the baseline only after receiving a non-empty supported snapshot.

## Configuration and Azure events

The launcher creates local `BASELINE_API_KEY` and `EVENT_GRID_WEBHOOK_KEY` values if missing. For hosted deployment, configure strong random secrets for both. Protect and rotate the pipeline key like any credential.

Other useful settings in `.env`:

```dotenv
DATABASE_PATH=data/driftwatch.db
AZURE_SUBSCRIPTION_IDS=<subscription-guid>
COSMOS_ENDPOINT=
COSMOS_DATABASE=driftwatch
COSMOS_CONTAINER=records
ENTRA_API_CLIENT_SECRET=<backend-only-secret>
# Terraform principal object IDs or client IDs, comma-separated:
IAC_PRINCIPAL_IDS=<terraform-principal-object-id>
```

Set `COSMOS_ENDPOINT` only in hosted mode; leaving it blank selects SQLite for local development. In hosted mode, the Container App managed identity must have Cosmos DB built-in data-contributor access to the account.

`IAC_PRINCIPAL_IDS` identifies approved Terraform applies from Azure activity events. Use a dedicated service principal or managed identity for Terraform and list its object ID (preferred); the app cannot distinguish Terraform and Portal changes made by the same principal. These IDs are unrelated to the Entra app roles used to sign into the dashboard.

The app ignores its own Event Grid subscription write. It confirms drift for imported NSG security rules, VM sizes, and managed-disk sizes/SKUs. Other resource types/properties are not currently compared. Resource Graph impact matches indicate potential dependencies, not guaranteed effective network reachability.

## Frontend development

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

The Vite dev server proxies API and static requests to FastAPI on port 8000. For production, `npm.cmd run build` writes the frontend into `app/static`; Docker builds this automatically using a Node build stage.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
Set-Location frontend
npm.cmd run build
```
