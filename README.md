# Drift Detector — Proof of Concept

An Azure change-monitoring proof of concept that compares activity against an imported Terraform baseline.

## Start the app

Install these prerequisites once: Python, Azure CLI, Terraform, and ngrok. The launcher first asks for the Azure subscription ID, then securely prompts for your personal ngrok authtoken in the same terminal. Sign in at https://dashboard.ngrok.com/ to get your token. The launcher saves it using ngrok's user-level configuration; it is not written to this project, `.env`, or the repository.

From the project directory, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass; .\start.ps1
```

To install the Python dependencies manually before starting the app:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

The launcher can also create `.venv` and install `requirements.txt` automatically when dependencies are missing, so manual installation is optional when using `start.ps1`.

Enter the Azure subscription ID each time the launcher starts, or pass `-SubscriptionId <id>` to avoid that prompt. The subscription ID is used only for that run and is not saved to `.env` or the repository. The launcher then:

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

Use **Clear logs** in the dashboard to permanently remove all recorded drift events. This does not change the imported Terraform baseline.

Run the tests with:

```powershell
python -m pytest -q
```
