import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config import settings
from app.drift import classify_severity
from app.resource_scope import resource_is_in_scopes


def _cosmos_store(database_path: str | None = None):
    if database_path is not None or not settings.cosmos_endpoint:
        return None
    from app.cosmos_store import CosmosStore

    return CosmosStore()


def _connect(database_path: str | None = None) -> sqlite3.Connection:
    path = database_path or settings.database_path
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database(database_path: str | None = None) -> None:
    if store := _cosmos_store(database_path):
        store.initialize()
        return
    with _connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS baselines (
                resource_id TEXT PRIMARY KEY COLLATE NOCASE,
                resource_type TEXT NOT NULL,
                source_address TEXT NOT NULL,
                expected_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS baseline_snapshots (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                imported_at TEXT NOT NULL,
                source_revision TEXT,
                pipeline_run_id TEXT,
                resource_count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                resource_id TEXT NOT NULL,
                resource_type TEXT,
                event_type TEXT NOT NULL,
                operation TEXT,
                actor TEXT,
                actor_id TEXT,
                actor_classification TEXT NOT NULL,
                caller_ip TEXT,
                event_time TEXT,
                received_at TEXT NOT NULL,
                drift_state TEXT NOT NULL,
                differences_json TEXT NOT NULL,
                expected_json TEXT,
                actual_json TEXT,
                affected_resources_json TEXT NOT NULL DEFAULT '[]',
                impact_analysis_status TEXT NOT NULL DEFAULT 'not_checked',
                billing_sensitive INTEGER NOT NULL,
                billing_note TEXT,
                severity TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
            );
            CREATE TABLE IF NOT EXISTS iac_principals (
                principal_id TEXT PRIMARY KEY COLLATE NOCASE,
                display_name TEXT NOT NULL,
                added_by TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS iac_principal_suppressions (
                principal_id TEXT PRIMARY KEY COLLATE NOCASE,
                suppressed_by TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notification_webhooks (
                webhook_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                channel_type TEXT NOT NULL DEFAULT 'generic',
                min_severity TEXT NOT NULL DEFAULT 'moderate',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_by TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
                audit_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                event_id TEXT,
                actor_id TEXT,
                actor_name TEXT,
                actor_email TEXT,
                details TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_received_at_idx ON events(received_at);
            CREATE INDEX IF NOT EXISTS events_status_idx ON events(status);
            CREATE INDEX IF NOT EXISTS audit_logs_created_at_idx ON audit_logs(created_at);
            """
        )
        event_columns = {
            column["name"]
            for column in connection.execute("PRAGMA table_info(events)").fetchall()
        }
        if "affected_resources_json" not in event_columns:
            connection.execute(
                "ALTER TABLE events ADD COLUMN affected_resources_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "impact_analysis_status" not in event_columns:
            connection.execute(
                "ALTER TABLE events ADD COLUMN impact_analysis_status TEXT NOT NULL DEFAULT 'not_checked'"
            )


def replace_baselines(
    resources: list[dict[str, Any]],
    database_path: str | None = None,
    *,
    source_revision: str | None = None,
    pipeline_run_id: str | None = None,
) -> int:
    if store := _cosmos_store(database_path):
        return store.replace_baselines(
            resources,
            source_revision=source_revision,
            pipeline_run_id=pipeline_run_id,
        )
    now = datetime.now(timezone.utc).isoformat()
    records = [
        (
            item["resource_id"],
            item["resource_type"],
            item["source_address"],
            json.dumps(item["expected"], sort_keys=True),
            now,
        )
        for item in resources
    ]
    with _connect(database_path) as connection:
        connection.execute("DELETE FROM baselines")
        connection.executemany(
            """INSERT INTO baselines
               (resource_id, resource_type, source_address, expected_json, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            records,
        )
        connection.execute(
            """INSERT INTO baseline_snapshots
               (id, imported_at, source_revision, pipeline_run_id, resource_count)
               VALUES (1, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   imported_at = excluded.imported_at,
                   source_revision = excluded.source_revision,
                   pipeline_run_id = excluded.pipeline_run_id,
                   resource_count = excluded.resource_count""",
            (now, source_revision, pipeline_run_id, len(records)),
        )
    return len(records)


def get_baseline_snapshot(database_path: str | None = None) -> dict[str, Any] | None:
    if store := _cosmos_store(database_path):
        return store.get_baseline_snapshot()
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT imported_at, source_revision, pipeline_run_id, resource_count "
            "FROM baseline_snapshots WHERE id = 1"
        ).fetchone()
    return dict(row) if row is not None else None


def upsert_baseline(
    resource_id: str,
    resource_type: str,
    source_address: str,
    expected: dict[str, Any],
    database_path: str | None = None,
) -> None:
    if not expected:
        raise ValueError("A baseline must include comparable expected values.")
    if store := _cosmos_store(database_path):
        store.upsert_baseline(resource_id, resource_type, source_address, expected)
        return
    now = datetime.now(timezone.utc).isoformat()
    with _connect(database_path) as connection:
        connection.execute(
            """INSERT INTO baselines
               (resource_id, resource_type, source_address, expected_json, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(resource_id) DO UPDATE SET
                   resource_type = excluded.resource_type,
                   expected_json = excluded.expected_json,
                   updated_at = excluded.updated_at""",
            (
                resource_id,
                resource_type,
                source_address,
                json.dumps(expected, sort_keys=True),
                now,
            ),
        )


def delete_baseline(resource_id: str, database_path: str | None = None) -> None:
    if store := _cosmos_store(database_path):
        store.delete_baseline(resource_id)
        return
    with _connect(database_path) as connection:
        connection.execute(
            "DELETE FROM baselines WHERE resource_id = ? COLLATE NOCASE",
            (resource_id,),
        )


def get_baseline(
    resource_id: str, database_path: str | None = None
) -> dict[str, Any] | None:
    if store := _cosmos_store(database_path):
        return store.get_baseline(resource_id)
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM baselines WHERE resource_id = ? COLLATE NOCASE",
            (resource_id,),
        ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["expected"] = json.loads(result.pop("expected_json"))
    return result


def record_event(
    event: dict[str, Any], database_path: str | None = None
) -> tuple[dict[str, Any], bool]:
    if store := _cosmos_store(database_path):
        return store.record_event(event)
    event_id = event.get("event_id") or str(uuid4())
    received_at = datetime.now(timezone.utc).isoformat()
    with _connect(database_path) as connection:
        connection.execute(
            """INSERT OR IGNORE INTO events (
                event_id, resource_id, resource_type, event_type, operation, actor,
                actor_id, actor_classification, caller_ip, event_time, received_at,
                drift_state, differences_json, expected_json, actual_json, affected_resources_json,
                impact_analysis_status,
                billing_sensitive, billing_note, severity, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event_id,
                event["resource_id"],
                event.get("resource_type"),
                event["event_type"],
                event.get("operation"),
                event.get("actor"),
                event.get("actor_id"),
                event["actor_classification"],
                event.get("caller_ip"),
                event.get("event_time"),
                received_at,
                event["drift_state"],
                json.dumps(event.get("differences") or {}, sort_keys=True),
                json.dumps(event["expected"], sort_keys=True)
                if event.get("expected") is not None else None,
                json.dumps(event["actual"], sort_keys=True)
                if event.get("actual") is not None else None,
                json.dumps(event.get("affected_resources") or [], sort_keys=True),
                event.get("impact_analysis_status", "not_checked"),
                int(event.get("billing_sensitive", False)),
                event.get("billing_note"),
                event["severity"],
                "open",
            ),
        )
        created = connection.total_changes > 0
        row = connection.execute(
            "SELECT * FROM events WHERE event_id = ?", (event_id,)
        ).fetchone()
    return _decode_event(row), created


def list_events(
    limit: int = 200,
    status: str | None = None,
    database_path: str | None = None,
    *,
    resource_scope_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    limit = min(max(limit, 1), 1000)
    if store := _cosmos_store(database_path):
        return store.list_events(limit, status, resource_scope_ids)
    query = "SELECT * FROM events"
    parameters: list[Any] = []
    if status and status != "all":
        query += " WHERE status = ?"
        parameters.append(status)
    query += " ORDER BY received_at DESC"
    if resource_scope_ids is None:
        query += " LIMIT ?"
        parameters.append(limit)
    elif not resource_scope_ids:
        return []

    events = []
    with _connect(database_path) as connection:
        for row in connection.execute(query, parameters):
            if (
                resource_scope_ids is not None
                and not resource_is_in_scopes(row["resource_id"], resource_scope_ids)
            ):
                continue
            events.append(_decode_event(row))
            if len(events) == limit:
                break
    return events


def get_event(
    event_id: str, database_path: str | None = None
) -> dict[str, Any] | None:
    if store := _cosmos_store(database_path):
        return store.get_event(event_id)
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM events WHERE event_id = ?", (event_id,)
        ).fetchone()
    return _decode_event(row) if row is not None else None


def get_event_stats(
    database_path: str | None = None,
    *,
    resource_scope_ids: set[str] | None = None,
) -> dict[str, int]:
    if store := _cosmos_store(database_path):
        return store.get_event_stats(resource_scope_ids)
    with _connect(database_path) as connection:
        if resource_scope_ids is None:
            row = connection.execute(
                """SELECT
                   COUNT(*) AS total,
                   SUM(CASE
                       WHEN drift_state = 'drift'
                       AND actor_classification = 'out_of_band'
                       THEN 1 ELSE 0
                   END) AS confirmed_drift,
                   SUM(CASE
                       WHEN actor_classification = 'approved_iac'
                       THEN 1 ELSE 0
                   END) AS iac_changes,
                   SUM(CASE
                       WHEN actor_classification = 'out_of_band'
                       THEN 1 ELSE 0
                   END) AS non_iac_changes
               FROM events"""
            ).fetchone()
            return {
                "total": row["total"] or 0,
                "confirmed_drift": row["confirmed_drift"] or 0,
                "iac_changes": row["iac_changes"] or 0,
                "non_iac_changes": row["non_iac_changes"] or 0,
            }

        stats = {
            "total": 0,
            "confirmed_drift": 0,
            "iac_changes": 0,
            "non_iac_changes": 0,
        }
        if not resource_scope_ids:
            return stats
        rows = connection.execute(
            "SELECT resource_id, drift_state, actor_classification FROM events"
        )
        for row in rows:
            if not resource_is_in_scopes(row["resource_id"], resource_scope_ids):
                continue
            stats["total"] += 1
            if (
                row["drift_state"] == "drift"
                and row["actor_classification"] == "out_of_band"
            ):
                stats["confirmed_drift"] += 1
            if row["actor_classification"] == "approved_iac":
                stats["iac_changes"] += 1
            if row["actor_classification"] == "out_of_band":
                stats["non_iac_changes"] += 1
        return stats


def update_event_status(
    event_id: str, status: str, database_path: str | None = None
) -> bool:
    if store := _cosmos_store(database_path):
        return store.update_event_status(event_id, status)
    with _connect(database_path) as connection:
        cursor = connection.execute(
            "UPDATE events SET status = ? WHERE event_id = ?",
            (status, event_id),
        )
    return cursor.rowcount > 0


def clear_events(
    database_path: str | None = None,
    *,
    resource_scope_ids: set[str] | None = None,
) -> int:
    if store := _cosmos_store(database_path):
        return store.clear_events(resource_scope_ids)
    with _connect(database_path) as connection:
        if resource_scope_ids is not None:
            if not resource_scope_ids:
                return 0
            event_ids = [
                row["event_id"]
                for row in connection.execute("SELECT event_id, resource_id FROM events")
                if resource_is_in_scopes(row["resource_id"], resource_scope_ids)
            ]
            connection.executemany(
                "DELETE FROM events WHERE event_id = ?",
                [(event_id,) for event_id in event_ids],
            )
            return len(event_ids)
        cursor = connection.execute("DELETE FROM events")
    return cursor.rowcount


def list_iac_principals(database_path: str | None = None) -> list[dict[str, Any]]:
    if store := _cosmos_store(database_path):
        return store.list_iac_principals()
    with _connect(database_path) as connection:
        rows = connection.execute(
            "SELECT principal_id, display_name, added_by, created_at "
            "FROM iac_principals ORDER BY created_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def add_iac_principal(
    principal_id: str,
    display_name: str,
    added_by: str,
    database_path: str | None = None,
) -> tuple[dict[str, Any], bool]:
    if store := _cosmos_store(database_path):
        return store.add_iac_principal(principal_id, display_name, added_by)
    normalized = principal_id.strip().casefold()
    now = datetime.now(timezone.utc).isoformat()
    with _connect(database_path) as connection:
        connection.execute(
            """INSERT OR IGNORE INTO iac_principals
               (principal_id, display_name, added_by, created_at)
               VALUES (?, ?, ?, ?)""",
            (normalized, display_name.strip(), added_by, now),
        )
        created = connection.total_changes > 0
        row = connection.execute(
            "SELECT principal_id, display_name, added_by, created_at "
            "FROM iac_principals WHERE principal_id = ? COLLATE NOCASE",
            (normalized,),
        ).fetchone()
    return dict(row), created


def remove_iac_principal(
    principal_id: str, database_path: str | None = None
) -> bool:
    if store := _cosmos_store(database_path):
        return store.remove_iac_principal(principal_id)
    with _connect(database_path) as connection:
        cursor = connection.execute(
            "DELETE FROM iac_principals WHERE principal_id = ? COLLATE NOCASE",
            (principal_id.strip().casefold(),),
        )
    return cursor.rowcount > 0


def list_suppressed_iac_principals(
    database_path: str | None = None,
) -> set[str]:
    if store := _cosmos_store(database_path):
        return store.list_suppressed_iac_principals()
    with _connect(database_path) as connection:
        rows = connection.execute(
            "SELECT principal_id FROM iac_principal_suppressions"
        ).fetchall()
    return {str(row["principal_id"]).strip().casefold() for row in rows}


def suppress_iac_principal(
    principal_id: str,
    suppressed_by: str,
    database_path: str | None = None,
) -> bool:
    if store := _cosmos_store(database_path):
        return store.suppress_iac_principal(principal_id, suppressed_by)
    normalized = principal_id.strip().casefold()
    now = datetime.now(timezone.utc).isoformat()
    with _connect(database_path) as connection:
        connection.execute(
            """INSERT OR IGNORE INTO iac_principal_suppressions
               (principal_id, suppressed_by, created_at)
               VALUES (?, ?, ?)""",
            (normalized, suppressed_by, now),
        )
        return connection.total_changes > 0


def unsuppress_iac_principal(
    principal_id: str, database_path: str | None = None
) -> bool:
    if store := _cosmos_store(database_path):
        return store.unsuppress_iac_principal(principal_id)
    with _connect(database_path) as connection:
        cursor = connection.execute(
            "DELETE FROM iac_principal_suppressions WHERE principal_id = ? COLLATE NOCASE",
            (principal_id.strip().casefold(),),
        )
    return cursor.rowcount > 0


def get_effective_iac_principal_ids(
    env_ids: set[str] | None = None, database_path: str | None = None
) -> set[str]:
    suppressed = list_suppressed_iac_principals(database_path)
    merged = {
        item.strip().casefold()
        for item in (env_ids or set())
        if item.strip() and item.strip().casefold() not in suppressed
    }
    for entry in list_iac_principals(database_path):
        pid = str(entry.get("principal_id") or "").strip().casefold()
        if pid:
            merged.add(pid)
    return merged


def list_webhooks(database_path: str | None = None) -> list[dict[str, Any]]:
    if store := _cosmos_store(database_path):
        return store.list_webhooks()
    with _connect(database_path) as connection:
        rows = connection.execute(
            "SELECT webhook_id, name, url, channel_type, min_severity, enabled, "
            "created_by, created_at FROM notification_webhooks "
            "ORDER BY created_at DESC"
        ).fetchall()
    return [{**dict(row), "enabled": bool(row["enabled"])} for row in rows]


def get_webhook(
    webhook_id: str, database_path: str | None = None
) -> dict[str, Any] | None:
    if store := _cosmos_store(database_path):
        return store.get_webhook(webhook_id)
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT webhook_id, name, url, channel_type, min_severity, enabled, "
            "created_by, created_at FROM notification_webhooks WHERE webhook_id = ?",
            (webhook_id,),
        ).fetchone()
    if row is None:
        return None
    return {**dict(row), "enabled": bool(row["enabled"])}


def add_webhook(
    name: str,
    url: str,
    channel_type: str,
    min_severity: str,
    created_by: str,
    database_path: str | None = None,
) -> dict[str, Any]:
    if store := _cosmos_store(database_path):
        return store.add_webhook(name, url, channel_type, min_severity, created_by)
    webhook_id = str(uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with _connect(database_path) as connection:
        connection.execute(
            """INSERT INTO notification_webhooks
               (webhook_id, name, url, channel_type, min_severity, enabled, created_by, created_at)
               VALUES (?, ?, ?, ?, ?, 1, ?, ?)""",
            (webhook_id, name.strip(), url, channel_type, min_severity, created_by, now),
        )
    return {
        "webhook_id": webhook_id,
        "name": name.strip(),
        "url": url,
        "channel_type": channel_type,
        "min_severity": min_severity,
        "enabled": True,
        "created_by": created_by,
        "created_at": now,
    }


def remove_webhook(
    webhook_id: str, database_path: str | None = None
) -> bool:
    if store := _cosmos_store(database_path):
        return store.remove_webhook(webhook_id)
    with _connect(database_path) as connection:
        cursor = connection.execute(
            "DELETE FROM notification_webhooks WHERE webhook_id = ?",
            (webhook_id,),
        )
    return cursor.rowcount > 0


MAX_AUDIT_LOGS = 5


def record_audit_log(
    action: str,
    actor_id: str,
    actor_name: str,
    actor_email: str,
    *,
    event_id: str | None = None,
    details: str | None = None,
    database_path: str | None = None,
) -> dict[str, Any]:
    if store := _cosmos_store(database_path):
        return store.record_audit_log(
            action,
            actor_id,
            actor_name,
            actor_email,
            event_id=event_id,
            details=details,
        )
    audit_id = str(uuid4())
    now = datetime.now(timezone.utc).isoformat()
    with _connect(database_path) as connection:
        connection.execute(
            """INSERT INTO audit_logs
               (audit_id, action, event_id, actor_id, actor_name, actor_email, details, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (audit_id, action, event_id, actor_id, actor_name, actor_email, details, now),
        )
        connection.execute(
            """DELETE FROM audit_logs
               WHERE audit_id NOT IN (
                   SELECT audit_id FROM audit_logs
                   ORDER BY created_at DESC, rowid DESC
                   LIMIT ?
               )""",
            (MAX_AUDIT_LOGS,),
        )
    return {
        "audit_id": audit_id,
        "action": action,
        "event_id": event_id,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "actor_email": actor_email,
        "details": details,
        "created_at": now,
    }


def list_audit_logs(
    limit: int = MAX_AUDIT_LOGS, database_path: str | None = None
) -> list[dict[str, Any]]:
    limit = min(max(limit, 1), MAX_AUDIT_LOGS)
    if store := _cosmos_store(database_path):
        return store.list_audit_logs(limit)
    with _connect(database_path) as connection:
        rows = connection.execute(
            "SELECT audit_id, action, event_id, actor_id, actor_name, actor_email, "
            "details, created_at FROM audit_logs ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def _decode_event(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["differences"] = json.loads(result.pop("differences_json"))
    result["affected_resources"] = json.loads(result.pop("affected_resources_json"))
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