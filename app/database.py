import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config import settings
from app.drift import classify_severity


def _connect(database_path: str | None = None) -> sqlite3.Connection:
    path = database_path or settings.database_path
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database(database_path: str | None = None) -> None:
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
    resources: list[dict[str, Any]], database_path: str | None = None
) -> int:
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
    return len(records)


def upsert_baseline(
    resource_id: str,
    resource_type: str,
    source_address: str,
    expected: dict[str, Any],
    database_path: str | None = None,
) -> None:
    if not expected:
        raise ValueError("A baseline must include comparable expected values.")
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
    with _connect(database_path) as connection:
        connection.execute(
            "DELETE FROM baselines WHERE resource_id = ? COLLATE NOCASE",
            (resource_id,),
        )


def get_baseline(
    resource_id: str, database_path: str | None = None
) -> dict[str, Any] | None:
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
) -> list[dict[str, Any]]:
    limit = min(max(limit, 1), 1000)
    query = "SELECT * FROM events"
    parameters: list[Any] = []
    if status and status != "all":
        query += " AND status = ?"
        parameters.append(status)
    query += " ORDER BY received_at DESC LIMIT ?"
    parameters.append(limit)
    with _connect(database_path) as connection:
        rows = connection.execute(query, parameters).fetchall()
    return [_decode_event(row) for row in rows]


def get_event_stats(database_path: str | None = None) -> dict[str, int]:
    with _connect(database_path) as connection:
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


def update_event_status(
    event_id: str, status: str, database_path: str | None = None
) -> bool:
    with _connect(database_path) as connection:
        cursor = connection.execute(
            "UPDATE events SET status = ? WHERE event_id = ?",
            (status, event_id),
        )
    return cursor.rowcount > 0


def clear_events(database_path: str | None = None) -> int:
    with _connect(database_path) as connection:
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