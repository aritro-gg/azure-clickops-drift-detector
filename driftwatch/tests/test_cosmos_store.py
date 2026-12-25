from copy import deepcopy

from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError

from app.cosmos_store import CosmosStore


class MemoryContainer:
    def __init__(self):
        self.documents = {}

    def read(self):
        return {}

    def query_items(self, *, query, parameters, enable_cross_partition_query):
        assert enable_cross_partition_query is True
        assert "@resourceScopes" not in query
        values = {item["name"]: item["value"] for item in parameters}
        documents = list(self.documents.values())
        if "@partition_key" in values:
            documents = [
                item for item in documents
                if item["partition_key"] == values["@partition_key"]
            ]
        if "@doc_type" in values:
            documents = [
                item for item in documents if item["doc_type"] == values["@doc_type"]
            ]
        if "@generation" in values:
            documents = [
                item for item in documents
                if item["generation"] == values["@generation"]
            ]
        if "@status" in values:
            documents = [
                item for item in documents if item["status"] == values["@status"]
            ]
        if "ORDER BY c.received_at DESC" in query:
            documents.sort(key=lambda item: item["received_at"], reverse=True)
        if "ORDER BY c.created_at DESC" in query:
            documents.sort(key=lambda item: item["created_at"], reverse=True)
        return deepcopy(documents)

    def create_item(self, *, body):
        if body["id"] in self.documents:
            raise CosmosResourceExistsError(status_code=409)
        self.documents[body["id"]] = deepcopy(body)
        return deepcopy(body)

    def upsert_item(self, *, body):
        self.documents[body["id"]] = deepcopy(body)
        return deepcopy(body)

    def read_item(self, *, item, partition_key):
        document = self.documents.get(item)
        if document is None or document["partition_key"] != partition_key:
            raise CosmosResourceNotFoundError(status_code=404)
        return deepcopy(document)

    def replace_item(self, *, item, body):
        self.documents[item] = deepcopy(body)
        return deepcopy(body)

    def delete_item(self, *, item, partition_key):
        document = self.documents[item]
        assert document["partition_key"] == partition_key
        del self.documents[item]


def _baseline(resource_id, expected):
    return {
        "resource_id": resource_id,
        "resource_type": "azurerm_managed_disk",
        "source_address": "azurerm_managed_disk.data",
        "expected": expected,
    }


def _event(event_id, resource_id):
    return {
        "event_id": event_id,
        "resource_id": resource_id,
        "resource_type": "microsoft.compute/disks",
        "event_type": "Microsoft.Resources.ResourceWriteSuccess",
        "actor_classification": "out_of_band",
        "drift_state": "drift",
        "differences": {"disk_size_gb": {"expected": 128, "actual": 256}},
        "expected": {"disk_size_gb": 128},
        "actual": {"disk_size_gb": 256},
        "severity": "high",
        "billing_sensitive": True,
    }


def test_baseline_snapshot_switches_generations_after_import():
    store = CosmosStore(MemoryContainer())
    first = _baseline("/subscriptions/s/resourceGroups/rg1/disks/one", {"size": 1})
    second = _baseline("/subscriptions/s/resourceGroups/rg2/disks/two", {"size": 2})

    assert store.replace_baselines(
        [first], source_revision="rev-1", pipeline_run_id="run-1"
    ) == 1
    first_baseline = store.get_baseline(first["resource_id"])
    assert first_baseline is not None
    assert first_baseline["expected"] == {"size": 1}
    assert store.get_baseline_snapshot()["source_revision"] == "rev-1"

    assert store.replace_baselines(
        [second], source_revision="rev-2", pipeline_run_id="run-2"
    ) == 1
    assert store.get_baseline(first["resource_id"]) is None
    second_baseline = store.get_baseline(second["resource_id"])
    assert second_baseline is not None
    assert second_baseline["expected"] == {"size": 2}
    assert store.get_baseline_snapshot()["pipeline_run_id"] == "run-2"


def test_events_are_idempotent_and_scoped_for_listing_stats_and_clearing():
    store = CosmosStore(MemoryContainer())
    visible_id = "/subscriptions/s/resourceGroups/visible/disks/one"
    hidden_id = "/subscriptions/s/resourceGroups/hidden/disks/two"

    visible, created = store.record_event(_event("evt-1", visible_id))
    duplicate, duplicate_created = store.record_event(_event("evt-1", hidden_id))
    store.record_event(_event("evt-2", hidden_id))

    assert created is True
    assert duplicate_created is False
    assert duplicate["resource_id"] == visible_id
    assert store.list_events(10, "all", {"/subscriptions/s/resourcegroups/visible"}) == [
        visible
    ]
    assert store.get_event_stats(
        {"/subscriptions/s/resourcegroups/visible"}
    ) == {
        "total": 1,
        "confirmed_drift": 1,
        "iac_changes": 0,
        "non_iac_changes": 1,
    }
    assert store.clear_events(
        {"/subscriptions/s/resourcegroups/visible"}
    ) == 1
    assert store.get_event("evt-1") is None
    remaining = store.get_event("evt-2")
    assert remaining is not None


def test_cosmos_settings_webhooks_and_audit_logs():
    store = CosmosStore(MemoryContainer())

    entry, created = store.add_iac_principal("SPN-1", "prod-tf", "admin@example.com")
    assert created is True
    assert entry["principal_id"] == "spn-1"
    _, dup_created = store.add_iac_principal("spn-1", "dup", "admin@example.com")
    assert dup_created is False
    assert len(store.list_iac_principals()) == 1
    assert store.remove_iac_principal("SPN-1") is True
    assert store.list_iac_principals() == []

    assert store.suppress_iac_principal("ENV-SPN", "admin@example.com") is True
    assert store.suppress_iac_principal("env-spn", "admin@example.com") is False
    assert store.list_suppressed_iac_principals() == {"env-spn"}
    assert store.unsuppress_iac_principal("ENV-SPN") is True
    assert store.list_suppressed_iac_principals() == set()

    hook = store.add_webhook(
        "Slack", "https://hooks.slack.com/services/a/b/c", "slack", "moderate", "admin@example.com"
    )
    assert store.get_webhook(hook["webhook_id"])["name"] == "Slack"
    assert len(store.list_webhooks()) == 1
    assert store.remove_webhook(hook["webhook_id"]) is True
    assert store.list_webhooks() == []

    store.record_audit_log(
        "iac_principal_added",
        "admin-oid",
        "Admin",
        "admin@example.com",
        details="Added spn-1",
    )
    logs = store.list_audit_logs(limit=10)
    assert len(logs) == 1
    assert logs[0]["action"] == "iac_principal_added"

    for idx in range(7):
        store.record_audit_log(
            f"evt_{idx}", "admin-oid", "Admin", "admin@example.com", details=f"d{idx}"
        )
    capped = store.list_audit_logs(limit=100)
    assert len(capped) == 5
