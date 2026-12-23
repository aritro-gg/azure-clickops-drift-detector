import sqlite3

from azure.core.exceptions import AzureError
import pytest

from app.database import (
    get_event_stats,
    get_baseline,
    initialize_database,
    list_events,
    record_event,
    replace_baselines,
)
from app.event_processor import process_resource_event
from app.auth import AuthenticatedUser
from app.main import delete_alerts, receive_event_grid_events


def test_deleting_baselined_nsg_is_moderate_out_of_band_drift(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/sandbox"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_network_security_group",
        "source_address": "azurerm_network_security_group.sandbox",
        "expected": {"security_rules": []},
    }], database_path)

    class GraphMustNotBeQueried:
        def get_resource(self, *_):
            raise AssertionError("Deleted resources should use the event, not a live lookup")

        def get_affected_resources(self, *_):
            return []

    event = {
        "id": "nsg-delete-event",
        "eventType": "Microsoft.Resources.ResourceDeleteSuccess",
        "subject": resource_id,
        "eventTime": "2026-12-07T10:00:00Z",
        "data": {
            "resourceUri": resource_id,
            "operationName": {"localizedValue": "Delete Network Security Group"},
            "claims": {"oid": "human-object-id", "name": "operator@example.com"},
        },
    }

    alert, created = process_resource_event(
        event,
        GraphMustNotBeQueried(),
        iac_principal_ids={"terraform-object-id"},
        database_path=database_path,
    )

    assert created is True
    assert alert["drift_state"] == "drift"
    assert alert["severity"] == "moderate"
    assert alert["actor_classification"] == "out_of_band"
    assert alert["differences"] == {
        "resource_exists": {"expected": True, "actual": False}
    }
    assert len(list_events(database_path=database_path)) == 1


def test_unbaselined_azure_resource_event_is_still_flagged(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Storage/storageAccounts/appdata"

    class GraphMustNotBeCreated:
        def __init__(self):
            raise AssertionError("An unbaselined resource should not initialize ARG")

    monkeypatch.setattr("app.main.settings.database_path", database_path)
    monkeypatch.setattr("app.main.settings.azure_subscription_ids", "")
    monkeypatch.setattr("app.main.settings.iac_principal_ids", "terraform-object-id")
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")
    monkeypatch.setattr("app.main.AzureGraph", GraphMustNotBeCreated)

    event = {
        "id": "storage-change-event",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "eventTime": "2026-12-07T10:00:00Z",
        "data": {
            "resourceUri": resource_id,
            "operationName": {"localizedValue": "Update Storage Account"},
            "claims": {"oid": "human-object-id", "name": "operator@example.com"},
        },
    }

    result = receive_event_grid_events([event])

    assert result["processed"] == 1
    assert result["ignored"] == 0
    assert result["alerts"][0]["drift_state"] == "baseline_missing"
    assert len(list_events(database_path=database_path)) == 1


def test_approved_terraform_identity_is_recorded_as_iac_not_drift(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_network_security_group",
        "source_address": "azurerm_network_security_group.app",
        "expected": {"security_rules": []},
    }], database_path)

    class LiveGraph:
        def get_resource(self, requested_id, _):
            assert requested_id == resource_id
            return {
                "id": resource_id,
                "type": "microsoft.network/networkSecurityGroups",
                "properties": {"securityRules": [{
                    "name": "allow-https",
                    "properties": {"priority": 220},
                }]},
            }

    event = {
        "id": "terraform-change-event",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "data": {
            "resourceUri": resource_id,
            "claims": {"oid": "terraform-object-id", "name": "terraform"},
        },
    }

    alert, created = process_resource_event(
        event,
        LiveGraph(),
        iac_principal_ids={"terraform-object-id"},
        database_path=database_path,
    )

    assert alert["drift_state"] == "approved_iac"
    assert alert["actor_classification"] == "approved_iac"
    assert alert["severity"] == "informational"
    assert alert["expected"] == {"security_rules": [{
        "name": "allow-https",
        "priority": 220,
    }]}
    assert get_baseline(resource_id, database_path)["expected"] == alert["expected"]
    assert created is True
    assert len(list_events(database_path=database_path)) == 1


def test_approved_terraform_client_id_matches_when_object_id_is_also_present(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_network_security_group",
        "source_address": "azurerm_network_security_group.app",
        "expected": {"security_rules": []},
    }], database_path)

    class LiveGraph:
        def get_resource(self, requested_id, _):
            assert requested_id == resource_id
            return {
                "id": resource_id,
                "type": "microsoft.network/networkSecurityGroups",
                "properties": {"securityRules": []},
            }

    event = {
        "id": "terraform-client-id-event",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "data": {
            "resourceUri": resource_id,
            "claims": {
                "oid": "terraform-object-id",
                "appid": "terraform-client-id",
                "name": "terraform",
            },
        },
    }

    alert, created = process_resource_event(
        event,
        LiveGraph(),
        iac_principal_ids={"terraform-client-id"},
        database_path=database_path,
    )

    assert alert["drift_state"] == "approved_iac"
    assert alert["actor_classification"] == "approved_iac"
    assert created is True
    assert len(list_events(database_path=database_path)) == 1


def test_approved_iac_event_adds_new_resource_to_baseline(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/newdisk"
    monkeypatch.setattr("app.main.settings.database_path", database_path)
    monkeypatch.setattr("app.main.settings.azure_subscription_ids", "sub-id")
    monkeypatch.setattr("app.main.settings.iac_principal_ids", "terraform-object-id")
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")

    class LiveGraph:
        def __init__(self):
            pass

        def get_resource(self, requested_id, subscription_ids):
            assert requested_id == resource_id
            assert subscription_ids == ["sub-id"]
            return {
                "id": resource_id,
                "type": "microsoft.compute/disks",
                "sku": {"name": "Premium_LRS"},
                "properties": {"diskSizeGB": 64},
            }

    monkeypatch.setattr("app.main.AzureGraph", LiveGraph)
    event = {
        "id": "terraform-create-disk-event",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "data": {"resourceUri": resource_id, "claims": {"oid": "terraform-object-id"}},
    }

    result = receive_event_grid_events([event])

    assert result["processed"] == 1
    assert result["alerts"][0]["drift_state"] == "approved_iac"
    assert get_baseline(resource_id, database_path)["expected"] == {
        "disk_size_gb": 64,
        "sku": "Premium_LRS",
    }


def test_approved_iac_delete_removes_resource_from_baseline(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/data"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_managed_disk",
        "source_address": "azurerm_managed_disk.data",
        "expected": {"disk_size_gb": 128},
    }], database_path)

    class GraphMustNotBeQueried:
        def get_resource(self, *_):
            raise AssertionError("Deleted resources should not be fetched")

    event = {
        "id": "terraform-delete-disk-event",
        "eventType": "Microsoft.Resources.ResourceDeleteSuccess",
        "subject": resource_id,
        "data": {"resourceUri": resource_id, "claims": {"oid": "terraform-object-id"}},
    }
    alert, created = process_resource_event(
        event,
        GraphMustNotBeQueried(),
        iac_principal_ids={"terraform-object-id"},
        database_path=database_path,
    )

    assert alert["drift_state"] == "approved_iac"
    assert created is True
    assert get_baseline(resource_id, database_path) is None


def test_in_sync_resource_event_is_recorded_without_confirmed_drift(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_network_security_group",
        "source_address": "azurerm_network_security_group.app",
        "expected": {"security_rules": []},
    }], database_path)

    class MatchingGraph:
        def get_resource(self, *_):
            return {
                "id": resource_id,
                "type": "microsoft.network/networkSecurityGroups",
                "properties": {"securityRules": []},
            }

    event = {
        "id": "in-sync-event",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "data": {"resourceUri": resource_id, "claims": {"oid": "human-id"}},
    }

    alert, created = process_resource_event(
        event,
        MatchingGraph(),
        iac_principal_ids={"terraform-id"},
        database_path=database_path,
    )

    assert alert["drift_state"] == "in_sync"
    assert alert["actor_classification"] == "out_of_band"
    assert alert["severity"] == "informational"
    assert created is True
    assert len(list_events(database_path=database_path)) == 1


@pytest.mark.parametrize(
    ("resource_type", "terraform_type", "expected"),
    [
        ("virtualMachines/app", "azurerm_linux_virtual_machine", {"vm_size": "Standard_D2s_v5"}),
        ("disks/data", "azurerm_managed_disk", {"disk_size_gb": 128}),
    ],
)
def test_deleting_baselined_data_resource_is_high_severity(
    tmp_path, resource_type, terraform_type, expected
):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = (
        "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/"
        + resource_type
    )
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": terraform_type,
        "source_address": f"{terraform_type}.app",
        "expected": expected,
    }], database_path)

    event = {
        "id": "vm-delete-event",
        "eventType": "Microsoft.Resources.ResourceDeleteSuccess",
        "subject": resource_id,
        "data": {"resourceUri": resource_id, "claims": {"oid": "human-id"}},
    }

    alert, created = process_resource_event(
        event,
        graph=None,
        iac_principal_ids={"terraform-id"},
        database_path=database_path,
    )

    assert created is True
    assert alert["drift_state"] == "drift"
    assert alert["severity"] == "high"


def test_event_stats_separate_confirmed_drift_iac_and_non_iac(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    common = {
        "resource_id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app",
        "resource_type": "microsoft.network/networkSecurityGroups",
        "event_type": "Microsoft.Resources.ResourceWriteSuccess",
        "severity": "low",
    }
    for event_id, classification, drift_state in (
        ("drift-event", "out_of_band", "drift"),
        ("iac-event", "approved_iac", "approved_iac"),
        ("portal-event", "out_of_band", "in_sync"),
        ("unknown-event", "unclassified", "drift"),
    ):
        record_event({
            **common,
            "event_id": event_id,
            "actor_classification": classification,
            "drift_state": drift_state,
        }, database_path)

    assert get_event_stats(database_path) == {
        "total": 4,
        "confirmed_drift": 1,
        "iac_changes": 1,
        "non_iac_changes": 2,
    }


def test_impact_lookup_failure_does_not_drop_confirmed_drift(tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/data"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_managed_disk",
        "source_address": "azurerm_managed_disk.data",
        "expected": {"disk_size_gb": 128},
    }], database_path)

    class GraphWithUnavailableImpact:
        def get_resource(self, *_):
            return {
                "id": resource_id,
                "type": "microsoft.compute/disks",
                "properties": {"diskSizeGB": 256},
            }

        def get_affected_resources(self, *_):
            raise AzureError("Resource Graph is temporarily unavailable")

    event = {
        "id": "impact-query-failure",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "data": {"resourceUri": resource_id, "claims": {"oid": "human-id"}},
    }

    alert, created = process_resource_event(
        event,
        GraphWithUnavailableImpact(),
        iac_principal_ids={"terraform-id"},
        database_path=database_path,
    )

    assert created is True
    assert alert["drift_state"] == "drift"
    assert alert["affected_resources"] == []
    assert alert["impact_analysis_status"] == "unavailable"
    assert len(list_events(database_path=database_path)) == 1


def test_nsg_security_rule_write_uses_parent_baseline(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app"
    rule_id = f"{resource_id}/securityRules/allow-https"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_network_security_group",
        "source_address": "azurerm_network_security_group.app",
        "expected": {"security_rules": [{"name": "allow-http"}]},
    }], database_path)

    class ModifiedGraph:
        def get_resource(self, requested_id, _):
            assert requested_id == resource_id
            return {
                "id": resource_id,
                "type": "microsoft.network/networkSecurityGroups",
                "properties": {"securityRules": [{"name": "allow-https"}]},
            }

        def get_affected_resources(self, *_):
            return []

    event = {
        "id": "nsg-rule-write-event",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": rule_id,
        "data": {
            "resourceUri": rule_id,
            "operationName": {"localizedValue": "Create or Update Network Security Group Rule"},
            "claims": {"oid": "human-object-id"},
        },
    }

    monkeypatch.setattr("app.main.settings.database_path", database_path)
    monkeypatch.setattr("app.main.settings.azure_subscription_ids", "sub-id")
    monkeypatch.setattr("app.main.settings.iac_principal_ids", "terraform-object-id")
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")
    monkeypatch.setattr("app.main.AzureGraph", ModifiedGraph)

    result = receive_event_grid_events([event])
    assert result["processed"] == 1
    alert = result["alerts"][0]
    assert alert["resource_id"] == resource_id
    assert alert["drift_state"] == "drift"
    assert alert["differences"]["security_rules"]["expected"] == [{"name": "allow-http"}]
    assert alert["differences"]["security_rules"]["actual"] == [{"name": "allow-https"}]


def test_nsg_security_rule_delete_compares_parent_state(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app"
    rule_id = f"{resource_id}/securityRules/allow-https"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_network_security_group",
        "source_address": "azurerm_network_security_group.app",
        "expected": {"security_rules": [{"name": "allow-https"}]},
    }], database_path)

    class ModifiedGraph:
        def get_resource(self, requested_id, _):
            assert requested_id == resource_id
            return {
                "id": resource_id,
                "type": "microsoft.network/networkSecurityGroups",
                "properties": {"securityRules": []},
            }

        def get_affected_resources(self, *_):
            return []

    event = {
        "id": "nsg-rule-delete-event",
        "eventType": "Microsoft.Resources.ResourceDeleteSuccess",
        "subject": rule_id,
        "data": {
            "resourceUri": rule_id,
            "operationName": {"localizedValue": "Delete Network Security Group Rule"},
            "claims": {"oid": "human-object-id"},
        },
    }

    monkeypatch.setattr("app.main.settings.database_path", database_path)
    monkeypatch.setattr("app.main.settings.azure_subscription_ids", "sub-id")
    monkeypatch.setattr("app.main.settings.iac_principal_ids", "terraform-object-id")
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")
    monkeypatch.setattr("app.main.AzureGraph", ModifiedGraph)

    result = receive_event_grid_events([event])
    assert result["processed"] == 1
    alert = result["alerts"][0]
    assert alert["resource_id"] == resource_id
    assert alert["severity"] == "moderate"
    assert "resource_exists" not in alert["differences"]
    assert alert["differences"]["security_rules"]["actual"] == []


def test_event_grid_subscription_validation(monkeypatch):
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")
    result = receive_event_grid_events([{
        "eventType": "Microsoft.EventGrid.SubscriptionValidationEvent",
        "data": {"validationCode": "challenge-123"},
    }])

    assert result == {"validationResponse": "challenge-123"}


def test_watcher_event_subscription_write_is_ignored(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    monkeypatch.setattr("app.main.settings.database_path", database_path)
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")

    class GraphMustNotBeCreated:
        def __init__(self):
            raise AssertionError("The watcher's own Event Grid write should be ignored")

    monkeypatch.setattr("app.main.AzureGraph", GraphMustNotBeCreated)
    resource_id = (
        "/subscriptions/s/resourceGroups/Default-EventGrid/providers/"
        "Microsoft.EventGrid/systemTopics/eg-azure-drift-watch-prod/"
        "eventSubscriptions/azure-drift-watch"
    )
    result = receive_event_grid_events([{
        "id": "watcher-subscription-write",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "data": {"resourceUri": resource_id},
    }])

    assert result == {
        "processed": 0,
        "duplicates": 0,
        "ignored": 1,
        "alerts": [],
    }
    assert list_events(database_path=database_path) == []


def test_other_event_grid_subscription_writes_are_not_suppressed():
    from app.main import _is_watcher_subscription_resource

    hosted_watcher_id = (
        "/subscriptions/s/resourceGroups/rg-driftwatch/providers/"
        "Microsoft.EventGrid/systemTopics/driftwatch-changes/"
        "eventSubscriptions/driftwatch-events"
    )
    resource_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.EventGrid/systemTopics/other-topic/"
        "eventSubscriptions/another-subscription"
    )

    assert _is_watcher_subscription_resource(hosted_watcher_id) is True
    assert _is_watcher_subscription_resource(resource_id) is False


def test_changed_disk_event_is_persisted_and_deduplicated(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/data"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_managed_disk",
        "source_address": "azurerm_managed_disk.data",
        "expected": {"disk_size_gb": 128, "sku": "Premium_LRS"},
    }], database_path)
    monkeypatch.setattr("app.main.settings.database_path", database_path)
    monkeypatch.setattr("app.main.settings.azure_subscription_ids", "sub-id")
    monkeypatch.setattr("app.main.settings.iac_principal_ids", "terraform-object-id")
    monkeypatch.setattr("app.main.settings.event_grid_webhook_key", "")

    class FakeGraph:
        def get_resource(self, requested_id, subscription_ids):
            assert requested_id == resource_id
            assert subscription_ids == ["sub-id"]
            return {
                "id": resource_id,
                "type": "microsoft.compute/disks",
                "sku": {"name": "Premium_LRS"},
                "properties": {"diskSizeGB": 256},
            }

        def get_affected_resources(self, requested_id, subscription_ids):
            assert requested_id == resource_id
            assert subscription_ids == ["sub-id"]
            return [{
                "id": f"{resource_id}/attachedVM",
                "name": "attachedVM",
                "type": "microsoft.compute/virtualMachines",
                "label": "Virtual machine",
                "relationship": "Uses managed disk",
            }]

    monkeypatch.setattr("app.main.AzureGraph", FakeGraph)
    event = {
        "id": "change-event-1",
        "eventType": "Microsoft.Resources.ResourceWriteSuccess",
        "subject": resource_id,
        "eventTime": "2026-12-07T10:00:00Z",
        "data": {
            "resourceUri": resource_id,
            "operationName": {"localizedValue": "Update disk"},
            "claims": {
                "oid": "human-object-id",
                "name": "person@example.com",
            },
        },
    }

    first = receive_event_grid_events([event])
    duplicate = receive_event_grid_events([event])
    rows = list_events(database_path=database_path)

    assert first["processed"] == 1
    assert first["alerts"][0]["drift_state"] == "drift"
    assert first["alerts"][0]["actor_classification"] == "out_of_band"
    assert first["alerts"][0]["billing_sensitive"] is True
    assert first["alerts"][0]["differences"]["disk_size_gb"] == {
        "expected": 128,
        "actual": 256,
    }
    assert first["alerts"][0]["affected_resources"][0]["name"] == "attachedVM"
    assert duplicate["duplicates"] == 1
    assert len(rows) == 1
    assert rows[0]["affected_resources"][0]["name"] == "attachedVM"
    assert rows[0]["impact_analysis_status"] == "checked"


def test_clear_logs_removes_events_but_keeps_baselines(monkeypatch, tmp_path):
    database_path = str(tmp_path / "driftwatch.db")
    initialize_database(database_path)
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/data"
    replace_baselines([{
        "resource_id": resource_id,
        "resource_type": "azurerm_managed_disk",
        "source_address": "azurerm_managed_disk.data",
        "expected": {"disk_size_gb": 128},
    }], database_path)
    record_event({
        "resource_id": resource_id,
        "resource_type": "microsoft.compute/disks",
        "event_type": "Microsoft.Resources.ResourceWriteSuccess",
        "actor_classification": "out_of_band",
        "drift_state": "drift",
        "differences": {"disk_size_gb": {"expected": 128, "actual": 256}},
        "billing_sensitive": True,
        "severity": "high",
    }, database_path)
    monkeypatch.setattr("app.main.settings.database_path", database_path)

    monkeypatch.setattr(
        "app.main.get_accessible_resource_scopes",
        lambda _user: {"/subscriptions/s"},
    )

    assert delete_alerts(
        user=AuthenticatedUser(
            "admin",
            "admin@example.com",
            "Admin",
            frozenset({"admin"}),
            "token",
        )
    ) == {"cleared": 1}
    assert list_events(database_path=database_path) == []
    assert get_baseline(resource_id, database_path) is not None


def test_initialize_adds_impact_columns_to_existing_database(tmp_path):
    database_path = str(tmp_path / "existing.db")
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "CREATE TABLE events (event_id TEXT PRIMARY KEY, received_at TEXT, status TEXT)"
        )

    initialize_database(database_path)

    with sqlite3.connect(database_path) as connection:
        columns = {
            column[1]
            for column in connection.execute("PRAGMA table_info(events)").fetchall()
        }

    assert "affected_resources_json" in columns
    assert "impact_analysis_status" in columns