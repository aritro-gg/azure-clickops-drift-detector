import hashlib
import json
from functools import lru_cache
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from azure.cosmos.exceptions import CosmosResourceExistsError, CosmosResourceNotFoundError

from app.config import settings
from app.drift import classify_severity
from app.resource_scope import resource_is_in_scopes


BASELINE_PARTITION = "baselines"
EVENT_PARTITION = "events"
SETTINGS_PARTITION = "settings"
AUDIT_PARTITION = "audit"


@lru_cache(maxsize=1)
def _cosmos_container():
    from azure.cosmos import CosmosClient
    from azure.identity import DefaultAzureCredential

    client = CosmosClient(
        settings.cosmos_endpoint,
        credential=DefaultAzureCredential(),
    )
    return client.get_database_client(settings.cosmos_database).get_container_client(
        settings.cosmos_container
    )


class CosmosStore:
    def __init__(self, container=None):
        self.container = container or _cosmos_container()

    def initialize(self) -> None:
        self.container.read()

    def replace_baselines(
        self,
        resources: list[dict[str, Any]],
        *,
        source_revision: str | None,
        pipeline_run_id: str | None,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        snapshot = self._snapshot_document()
        active_generation = snapshot.get("generation") if snapshot else None
        generation = str(uuid4())

        for document in self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key AND c.doc_type = @doc_type",
            [
                {"name": "@partition_key", "value": BASELINE_PARTITION},
                {"name": "@doc_type", "value": "baseline"},
            ],
        ):
            if document.get("generation") != active_generation:
                self._delete(document)

        documents = [
            {
                "id": self._baseline_id(item["resource_id"], generation),
                "partition_key": BASELINE_PARTITION,
                "doc_type": "baseline",
                "generation": generation,
                "resource_id": item["resource_id"],
                "resource_type": item["resource_type"],
                "source_address": item["source_address"],
                "expected_json": json.dumps(item["expected"], sort_keys=True),
                "updated_at": now,
            }
            for item in resources
        ]
        for document in documents:
            self.container.create_item(body=document)

        self.container.upsert_item(
            body={
                "id": "baseline-snapshot",
                "partition_key": BASELINE_PARTITION,
                "doc_type": "baseline_snapshot",
                "generation": generation,
                "imported_at": now,
                "source_revision": source_revision,
                "pipeline_run_id": pipeline_run_id,
                "resource_count": len(documents),
            }
        )
        return len(documents)

    def get_baseline_snapshot(self) -> dict[str, Any] | None:
        snapshot = self._snapshot_document()
        if snapshot is None:
            return None
        return {
            key: snapshot[key]
            for key in ("imported_at", "source_revision", "pipeline_run_id", "resource_count")
        }

    def get_baseline(self, resource_id: str) -> dict[str, Any] | None:
        snapshot = self._snapshot_document()
        if snapshot is None:
            return None
        document = self._read(
            self._baseline_id(resource_id, snapshot["generation"]),
            BASELINE_PARTITION,
        )
        if document is None or document.get("doc_type") != "baseline":
            return None
        return {
            "resource_id": document["resource_id"],
            "resource_type": document["resource_type"],
            "source_address": document["source_address"],
            "expected": json.loads(document["expected_json"]),
            "updated_at": document["updated_at"],
        }

    def upsert_baseline(
        self,
        resource_id: str,
        resource_type: str,
        source_address: str,
        expected: dict[str, Any],
    ) -> None:
        if not expected:
            raise ValueError("A baseline must include comparable expected values.")
        snapshot = self._snapshot_document()
        generation = snapshot["generation"] if snapshot else str(uuid4())
        existing = next(
            (
                document
                for document in self._active_baselines(generation)
                if document["resource_id"].casefold() == resource_id.casefold()
            ),
            None,
        )
        now = datetime.now(timezone.utc).isoformat()
        document = {
            "id": existing["id"] if existing else self._baseline_id(resource_id, generation),
            "partition_key": BASELINE_PARTITION,
            "doc_type": "baseline",
            "generation": generation,
            "resource_id": resource_id,
            "resource_type": resource_type,
            "source_address": source_address,
            "expected_json": json.dumps(expected, sort_keys=True),
            "updated_at": now,
        }
        self.container.upsert_item(body=document)
        if snapshot is None:
            snapshot = {
                "id": "baseline-snapshot",
                "partition_key": BASELINE_PARTITION,
                "doc_type": "baseline_snapshot",
                "generation": generation,
                "imported_at": now,
                "source_revision": None,
                "pipeline_run_id": None,
                "resource_count": 0,
            }
        if existing is None:
            snapshot["resource_count"] += 1
        self.container.upsert_item(body=snapshot)

    def delete_baseline(self, resource_id: str) -> None:
        snapshot = self._snapshot_document()
        if snapshot is None:
            return
        existing = next(
            (
                document
                for document in self._active_baselines(snapshot["generation"])
                if document["resource_id"].casefold() == resource_id.casefold()
            ),
            None,
        )
        if existing is None:
            return
        self._delete(existing)
        snapshot["resource_count"] = max(0, snapshot["resource_count"] - 1)
        self.container.upsert_item(body=snapshot)

    def record_event(self, event: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        event_id = event.get("event_id") or str(uuid4())
        received_at = datetime.now(timezone.utc).isoformat()
        document = {
            "id": self._event_id(event_id),
            "partition_key": EVENT_PARTITION,
            "doc_type": "event",
            "event_id": event_id,
            "resource_id": event["resource_id"],
            "resource_type": event.get("resource_type"),
            "event_type": event["event_type"],
            "operation": event.get("operation"),
            "actor": event.get("actor"),
            "actor_id": event.get("actor_id"),
            "actor_classification": event["actor_classification"],
            "caller_ip": event.get("caller_ip"),
            "event_time": event.get("event_time"),
            "received_at": received_at,
            "drift_state": event["drift_state"],
            "differences_json": json.dumps(event.get("differences") or {}, sort_keys=True),
            "expected_json": (
                json.dumps(event["expected"], sort_keys=True)
                if event.get("expected") is not None
                else None
            ),
            "actual_json": (
                json.dumps(event["actual"], sort_keys=True)
                if event.get("actual") is not None
                else None
            ),
            "affected_resources_json": json.dumps(
                event.get("affected_resources") or [], sort_keys=True
            ),
            "impact_analysis_status": event.get("impact_analysis_status", "not_checked"),
            "billing_sensitive": bool(event.get("billing_sensitive", False)),
            "billing_note": event.get("billing_note"),
            "severity": event["severity"],
            "status": "open",
        }
        created = True
        try:
            self.container.create_item(body=document)
        except CosmosResourceExistsError:
            created = False
        stored = self._read(document["id"], EVENT_PARTITION)
        if stored is None:
            raise RuntimeError("Cosmos DB did not return the stored event.")
        return self._decode_event(stored), created

    def list_events(
        self,
        limit: int,
        status: str | None,
        resource_scope_ids: set[str] | None,
    ) -> list[dict[str, Any]]:
        if resource_scope_ids is not None and not resource_scope_ids:
            return []
        query = (
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type"
        )
        parameters = [
            {"name": "@partition_key", "value": EVENT_PARTITION},
            {"name": "@doc_type", "value": "event"},
        ]
        if status and status != "all":
            query += " AND c.status = @status"
            parameters.append({"name": "@status", "value": status})
        query += " ORDER BY c.received_at DESC"
        events = []
        for document in self._query(query, parameters):
            if (
                resource_scope_ids is not None
                and not resource_is_in_scopes(
                    document["resource_id"], resource_scope_ids
                )
            ):
                continue
            events.append(self._decode_event(document))
            if len(events) == limit:
                break
        return events

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        document = self._read(self._event_id(event_id), EVENT_PARTITION)
        if document is None or document.get("event_id") != event_id:
            return None
        return self._decode_event(document)

    def get_event_stats(
        self, resource_scope_ids: set[str] | None
    ) -> dict[str, int]:
        stats = {
            "total": 0,
            "confirmed_drift": 0,
            "iac_changes": 0,
            "non_iac_changes": 0,
        }
        if resource_scope_ids is not None and not resource_scope_ids:
            return stats
        query = (
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type"
        )
        parameters = [
            {"name": "@partition_key", "value": EVENT_PARTITION},
            {"name": "@doc_type", "value": "event"},
        ]
        for document in self._query(query, parameters):
            if (
                resource_scope_ids is not None
                and not resource_is_in_scopes(
                    document["resource_id"], resource_scope_ids
                )
            ):
                continue
            stats["total"] += 1
            if (
                document["drift_state"] == "drift"
                and document["actor_classification"] == "out_of_band"
            ):
                stats["confirmed_drift"] += 1
            if document["actor_classification"] == "approved_iac":
                stats["iac_changes"] += 1
            if document["actor_classification"] == "out_of_band":
                stats["non_iac_changes"] += 1
        return stats

    def update_event_status(self, event_id: str, status: str) -> bool:
        document = self._read(self._event_id(event_id), EVENT_PARTITION)
        if document is None or document.get("event_id") != event_id:
            return False
        document["status"] = status
        self.container.replace_item(item=document["id"], body=document)
        return True

    def clear_events(self, resource_scope_ids: set[str] | None) -> int:
        if resource_scope_ids is not None and not resource_scope_ids:
            return 0
        query = (
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type"
        )
        parameters = [
            {"name": "@partition_key", "value": EVENT_PARTITION},
            {"name": "@doc_type", "value": "event"},
        ]
        documents = self._query(query, parameters)
        selected = [
            document
            for document in documents
            if resource_scope_ids is None
            or resource_is_in_scopes(document["resource_id"], resource_scope_ids)
        ]
        for document in selected:
            self._delete(document)
        return len(selected)

    def list_iac_principals(self) -> list[dict[str, Any]]:
        documents = self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type ORDER BY c.created_at DESC",
            [
                {"name": "@partition_key", "value": SETTINGS_PARTITION},
                {"name": "@doc_type", "value": "iac_principal"},
            ],
        )
        return [
            {
                "principal_id": doc["principal_id"],
                "display_name": doc["display_name"],
                "added_by": doc.get("added_by"),
                "created_at": doc["created_at"],
            }
            for doc in documents
        ]

    def add_iac_principal(
        self, principal_id: str, display_name: str, added_by: str
    ) -> tuple[dict[str, Any], bool]:
        normalized = principal_id.strip().casefold()
        now = datetime.now(timezone.utc).isoformat()
        document = {
            "id": self._iac_principal_id(normalized),
            "partition_key": SETTINGS_PARTITION,
            "doc_type": "iac_principal",
            "principal_id": normalized,
            "display_name": display_name.strip(),
            "added_by": added_by,
            "created_at": now,
        }
        created = True
        try:
            self.container.create_item(body=document)
        except CosmosResourceExistsError:
            created = False
            document = self._read(document["id"], SETTINGS_PARTITION) or document
        return (
            {
                "principal_id": document["principal_id"],
                "display_name": document["display_name"],
                "added_by": document.get("added_by"),
                "created_at": document["created_at"],
            },
            created,
        )

    def remove_iac_principal(self, principal_id: str) -> bool:
        normalized = principal_id.strip().casefold()
        document = self._read(self._iac_principal_id(normalized), SETTINGS_PARTITION)
        if document is None or document.get("doc_type") != "iac_principal":
            return False
        self._delete(document)
        return True

    def list_suppressed_iac_principals(self) -> set[str]:
        documents = self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type",
            [
                {"name": "@partition_key", "value": SETTINGS_PARTITION},
                {"name": "@doc_type", "value": "iac_principal_suppression"},
            ],
        )
        return {
            str(doc["principal_id"]).strip().casefold()
            for doc in documents
            if doc.get("principal_id")
        }

    def suppress_iac_principal(
        self, principal_id: str, suppressed_by: str
    ) -> bool:
        normalized = principal_id.strip().casefold()
        document = {
            "id": self._iac_suppression_id(normalized),
            "partition_key": SETTINGS_PARTITION,
            "doc_type": "iac_principal_suppression",
            "principal_id": normalized,
            "suppressed_by": suppressed_by,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            self.container.create_item(body=document)
            return True
        except CosmosResourceExistsError:
            return False

    def unsuppress_iac_principal(self, principal_id: str) -> bool:
        normalized = principal_id.strip().casefold()
        document = self._read(self._iac_suppression_id(normalized), SETTINGS_PARTITION)
        if document is None or document.get("doc_type") != "iac_principal_suppression":
            return False
        self._delete(document)
        return True

    def list_webhooks(self) -> list[dict[str, Any]]:
        documents = self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type ORDER BY c.created_at DESC",
            [
                {"name": "@partition_key", "value": SETTINGS_PARTITION},
                {"name": "@doc_type", "value": "notification_webhook"},
            ],
        )
        return [self._decode_webhook(doc) for doc in documents]

    def get_webhook(self, webhook_id: str) -> dict[str, Any] | None:
        document = self._read(self._webhook_id(webhook_id), SETTINGS_PARTITION)
        if document is None or document.get("doc_type") != "notification_webhook":
            return None
        return self._decode_webhook(document)

    def add_webhook(
        self,
        name: str,
        url: str,
        channel_type: str,
        min_severity: str,
        created_by: str,
    ) -> dict[str, Any]:
        webhook_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        document = {
            "id": self._webhook_id(webhook_id),
            "partition_key": SETTINGS_PARTITION,
            "doc_type": "notification_webhook",
            "webhook_id": webhook_id,
            "name": name.strip(),
            "url": url,
            "channel_type": channel_type,
            "min_severity": min_severity,
            "enabled": True,
            "created_by": created_by,
            "created_at": now,
        }
        self.container.create_item(body=document)
        return self._decode_webhook(document)

    def remove_webhook(self, webhook_id: str) -> bool:
        document = self._read(self._webhook_id(webhook_id), SETTINGS_PARTITION)
        if document is None or document.get("doc_type") != "notification_webhook":
            return False
        self._delete(document)
        return True

    def record_audit_log(
        self,
        action: str,
        actor_id: str,
        actor_name: str,
        actor_email: str,
        *,
        event_id: str | None = None,
        details: str | None = None,
    ) -> dict[str, Any]:
        audit_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        document = {
            "id": f"audit-{audit_id}",
            "partition_key": AUDIT_PARTITION,
            "doc_type": "audit_log",
            "audit_id": audit_id,
            "action": action,
            "event_id": event_id,
            "actor_id": actor_id,
            "actor_name": actor_name,
            "actor_email": actor_email,
            "details": details,
            "created_at": now,
        }
        self.container.create_item(body=document)
        all_logs = self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type ORDER BY c.created_at DESC",
            [
                {"name": "@partition_key", "value": AUDIT_PARTITION},
                {"name": "@doc_type", "value": "audit_log"},
            ],
        )
        for stale in all_logs[5:]:
            self._delete(stale)
        return {
            key: document[key]
            for key in (
                "audit_id",
                "action",
                "event_id",
                "actor_id",
                "actor_name",
                "actor_email",
                "details",
                "created_at",
            )
        }

    def list_audit_logs(self, limit: int = 5) -> list[dict[str, Any]]:
        limit = min(max(limit, 1), 5)
        documents = self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type ORDER BY c.created_at DESC",
            [
                {"name": "@partition_key", "value": AUDIT_PARTITION},
                {"name": "@doc_type", "value": "audit_log"},
            ],
        )
        return [
            {
                key: doc.get(key)
                for key in (
                    "audit_id",
                    "action",
                    "event_id",
                    "actor_id",
                    "actor_name",
                    "actor_email",
                    "details",
                    "created_at",
                )
            }
            for doc in documents[:limit]
        ]

    def _active_baselines(self, generation: str) -> list[dict[str, Any]]:
        return self._query(
            "SELECT * FROM c WHERE c.partition_key = @partition_key "
            "AND c.doc_type = @doc_type AND c.generation = @generation",
            [
                {"name": "@partition_key", "value": BASELINE_PARTITION},
                {"name": "@doc_type", "value": "baseline"},
                {"name": "@generation", "value": generation},
            ],
        )

    def _snapshot_document(self) -> dict[str, Any] | None:
        return self._read("baseline-snapshot", BASELINE_PARTITION)

    def _query(self, query: str, parameters: list[dict[str, Any]] | None = None):
        return list(
            self.container.query_items(
                query=query,
                parameters=parameters or [],
                enable_cross_partition_query=True,
            )
        )

    def _read(self, item_id: str, partition_key: str) -> dict[str, Any] | None:
        try:
            return self.container.read_item(item=item_id, partition_key=partition_key)
        except CosmosResourceNotFoundError:
            return None

    def _delete(self, document: dict[str, Any]) -> None:
        self.container.delete_item(
            item=document["id"],
            partition_key=document["partition_key"],
        )

    @staticmethod
    def _baseline_id(resource_id: str, generation: str) -> str:
        digest = hashlib.sha256(resource_id.casefold().encode("utf-8")).hexdigest()
        return f"baseline-{generation}-{digest}"

    @staticmethod
    def _event_id(event_id: str) -> str:
        return "event-" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()

    @staticmethod
    def _iac_principal_id(principal_id: str) -> str:
        digest = hashlib.sha256(principal_id.casefold().encode("utf-8")).hexdigest()
        return f"iac-{digest}"

    @staticmethod
    def _iac_suppression_id(principal_id: str) -> str:
        digest = hashlib.sha256(principal_id.casefold().encode("utf-8")).hexdigest()
        return f"iac-suppressed-{digest}"

    @staticmethod
    def _webhook_id(webhook_id: str) -> str:
        return "webhook-" + hashlib.sha256(webhook_id.encode("utf-8")).hexdigest()

    @staticmethod
    def _decode_webhook(document: dict[str, Any]) -> dict[str, Any]:
        return {
            "webhook_id": document["webhook_id"],
            "name": document["name"],
            "url": document["url"],
            "channel_type": document.get("channel_type", "generic"),
            "min_severity": document.get("min_severity", "moderate"),
            "enabled": bool(document.get("enabled", True)),
            "created_by": document.get("created_by"),
            "created_at": document["created_at"],
        }

    @staticmethod
    def _decode_event(document: dict[str, Any]) -> dict[str, Any]:
        result = {
            key: value
            for key, value in document.items()
            if key not in {"id", "partition_key", "doc_type"}
        }
        result["differences"] = json.loads(result.pop("differences_json"))
        result["affected_resources"] = json.loads(
            result.pop("affected_resources_json")
        )
        for key in ("expected_json", "actual_json"):
            value = result.pop(key)
            result[key.removesuffix("_json")] = json.loads(value) if value else None
        result["billing_sensitive"] = bool(result["billing_sensitive"])
        result["severity"] = classify_severity(
            result["drift_state"],
            result["actor_classification"],
            result["resource_type"],
            result["differences"],
        )
        return result
