import json

import pytest
from fastapi import HTTPException

import app.main as main
import app.remote_state as remote_state
from app.auth import AuthenticatedUser
from app.database import get_baseline, get_baseline_snapshot, initialize_database, list_audit_logs
from app.terraform import extract_baselines


def _raw_tfstate_v4() -> dict:
    return {
        "version": 4,
        "serial": 17,
        "resources": [
            {
                "mode": "managed",
                "type": "azurerm_managed_disk",
                "name": "data",
                "instances": [
                    {
                        "index_key": 0,
                        "attributes": {
                            "id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute/disks/d0",
                            "disk_size_gb": 128,
                            "storage_account_type": "Premium_LRS",
                        },
                    }
                ],
            },
            {
                "module": "module.app",
                "mode": "managed",
                "type": "azurerm_linux_virtual_machine",
                "name": "web",
                "instances": [
                    {
                        "attributes": {
                            "id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/web",
                            "size": "Standard_D2s_v5",
                            "admin_password": "must-not-be-extracted",
                        }
                    }
                ],
            },
            {
                "mode": "data",
                "type": "azurerm_managed_disk",
                "name": "ignored_data",
                "instances": [
                    {
                        "attributes": {
                            "id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute/disks/ignored",
                            "disk_size_gb": 32,
                        }
                    }
                ],
            },
        ],
    }


def test_extract_baselines_parses_raw_tfstate_v4():
    baselines = extract_baselines(_raw_tfstate_v4())
    by_type = {item["resource_type"]: item for item in baselines}

    assert set(by_type) == {"azurerm_managed_disk", "azurerm_linux_virtual_machine"}
    assert by_type["azurerm_managed_disk"]["source_address"] == "azurerm_managed_disk.data[0]"
    assert by_type["azurerm_managed_disk"]["expected"] == {
        "disk_size_gb": 128,
        "sku": "Premium_LRS",
    }
    assert by_type["azurerm_linux_virtual_machine"]["source_address"] == "module.app.azurerm_linux_virtual_machine.web"
    assert "must-not-be-extracted" not in json.dumps(baselines)


def test_fetch_and_extract_remote_baselines_from_blob(monkeypatch):
    captured = {}

    class Credential:
        def get_token(self, scope):
            assert scope == "https://storage.azure.com/.default"
            return type("Token", (), {"token": "blob-token"})()

    class Response:
        headers = {"ETag": '"etag-1"'}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return json.dumps(_raw_tfstate_v4()).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["auth"] = request.get_header("Authorization")
        captured["version"] = request.get_header("X-ms-version")
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(remote_state, "urlopen", fake_urlopen)
    monkeypatch.setattr(remote_state.settings, "tfstate_storage_account", "mytfstateacct")
    monkeypatch.setattr(remote_state.settings, "tfstate_container", "tfstate")
    monkeypatch.setattr(remote_state.settings, "tfstate_blob_name", "env/prod.tfstate")

    baselines, revision = remote_state.extract_remote_baselines(credential=Credential())

    assert captured["url"] == "https://mytfstateacct.blob.core.windows.net/tfstate/env/prod.tfstate"
    assert captured["auth"] == "Bearer blob-token"
    assert captured["version"] == "2020-10-02"
    assert revision == "serial-17"
    assert len(baselines) == 2


def test_sync_remote_baselines_route_auth_and_audit(monkeypatch, tmp_path):
    db_path = str(tmp_path / "sync.db")
    initialize_database(db_path)
    monkeypatch.setattr(main.settings, "database_path", db_path)
    monkeypatch.setattr(main.settings, "baseline_api_key", "pipeline-secret")
    monkeypatch.setattr(main.settings, "tfstate_storage_account", "acct")
    monkeypatch.setattr(main.settings, "tfstate_container", "tfstate")
    monkeypatch.setattr(main.settings, "tfstate_blob_name", "prod.tfstate")
    monkeypatch.setattr(
        main,
        "extract_remote_baselines",
        lambda: (extract_baselines(_raw_tfstate_v4()), "serial-17"),
    )

    result = main.sync_remote_baselines(
        authorization="Bearer pipeline-secret", pipeline_run_id="run-99"
    )
    assert result == {"imported": 2, "source_revision": "serial-17"}
    assert get_baseline(
        "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute/disks/d0",
        db_path,
    )["expected"] == {"disk_size_gb": 128, "sku": "Premium_LRS"}
    assert get_baseline_snapshot(db_path)["pipeline_run_id"] == "run-99"
    assert list_audit_logs(database_path=db_path)[0]["action"] == "baseline_synced"

    monkeypatch.setattr(
        main,
        "get_current_user",
        lambda _creds: AuthenticatedUser(
            "viewer-id", "v@example.com", "Viewer", frozenset({"viewer"}), "tok"
        ),
    )
    with pytest.raises(HTTPException) as exc:
        main.sync_remote_baselines(authorization="Bearer user-tok")
    assert exc.value.status_code == 403
