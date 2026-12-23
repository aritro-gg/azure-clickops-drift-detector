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
            CREATE INDEX IF NOT EXISTS events_received_at_idx ON events(received_at);
            CREATE INDEX IF NOT EXISTS events_status_idx ON events(status);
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