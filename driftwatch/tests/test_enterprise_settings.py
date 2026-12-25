import pytest
from fastapi import HTTPException

import app.main as main
from app.auth import AuthenticatedUser
from app.database import (
    get_effective_iac_principal_ids,
    initialize_database,
    list_audit_logs,
    record_event,
)
from app.schemas import EventStatusUpdate, IacPrincipalCreate, WebhookCreate


def _admin() -> AuthenticatedUser:
    return AuthenticatedUser(
        "admin-oid", "admin@example.com", "Admin User", frozenset({"admin"}), "tok"
    )


def _viewer() -> AuthenticatedUser:
    return AuthenticatedUser(
        "viewer-oid", "viewer@example.com", "Viewer User", frozenset({"viewer"}), "tok"
    )


def test_admin_routes_reject_viewer_role():
    routes = {
        (method, route.path): route
        for route in main.app.routes
        for method in getattr(route, "methods", set())
    }
    for key in [
        ("GET", "/api/settings/iac-principals"),
        ("POST", "/api/settings/iac-principals"),
        ("DELETE", "/api/settings/iac-principals/{principal_id}"),
        ("GET", "/api/settings/webhooks"),
        ("POST", "/api/settings/webhooks"),
        ("DELETE", "/api/settings/webhooks/{webhook_id}"),
        ("POST", "/api/settings/webhooks/{webhook_id}/test"),
        ("GET", "/api/audit"),
    ]:
        dep = routes[key].dependant.dependencies[0].call
        with pytest.raises(HTTPException) as exc:
            dep(user=_viewer())
        assert exc.value.status_code == 403


def test_iac_principal_whitelist_crud_merges_with_env_and_audits(monkeypatch, tmp_path):
    db_path = str(tmp_path / "settings.db")
    initialize_database(db_path)
    monkeypatch.setattr(main.settings, "database_path", db_path)
    monkeypatch.setattr(main.settings, "iac_principal_ids", "env-spn-id")

    created = main.create_iac_principal(
        IacPrincipalCreate(principal_id="DB-SPN-ID", display_name="prod-tf-spn"),
        user=_admin(),
    )
    assert created["principal_id"] == "db-spn-id"
    assert created["source"] == "database"
    assert get_effective_iac_principal_ids(main.settings.iac_id_set, db_path) == {
        "env-spn-id",
        "db-spn-id",
    }

    with pytest.raises(HTTPException) as dup:
        main.create_iac_principal(
            IacPrincipalCreate(principal_id="db-spn-id", display_name="dup"),
            user=_admin(),
        )
    assert dup.value.status_code == 409

    listing = main.get_iac_principals(_=_admin())["principals"]
    assert {item["principal_id"] for item in listing} == {"env-spn-id", "db-spn-id"}

    assert main.delete_iac_principal("db-spn-id", user=_admin()) == {"removed": "db-spn-id"}
    assert main.delete_iac_principal("env-spn-id", user=_admin()) == {"removed": "env-spn-id"}
    assert get_effective_iac_principal_ids(main.settings.iac_id_set, db_path) == set()
    assert main.get_iac_principals(_=_admin())["principals"] == []

    # Re-adding a previously removed env SPN unsuppresses and persists it cleanly
    readded = main.create_iac_principal(
        IacPrincipalCreate(principal_id="env-spn-id", display_name="restored-tf-spn"),
        user=_admin(),
    )
    assert readded["source"] == "database"
    assert get_effective_iac_principal_ids(main.settings.iac_id_set, db_path) == {"env-spn-id"}

    audit_actions = [entry["action"] for entry in list_audit_logs(database_path=db_path)]
    assert audit_actions == [
        "iac_principal_added",
        "iac_principal_removed",
        "iac_principal_removed",
        "iac_principal_added",
    ]


def test_webhook_crud_masks_url_and_records_audit(monkeypatch, tmp_path):
    db_path = str(tmp_path / "hooks.db")
    initialize_database(db_path)
    monkeypatch.setattr(main.settings, "database_path", db_path)
    monkeypatch.setattr(
        main,
        "validate_webhook_url",
        lambda url: url,
    )

    created = main.create_webhook(
        WebhookCreate(
            name="Teams Alerts",
            url="https://hooks.example.com/services/T1/B1/TOPSECRETVALUE",
            channel_type="teams",
            min_severity="high",
        ),
        user=_admin(),
    )
    assert "TOPSECRETVALUE" not in created["url_preview"]
    assert main.get_webhooks(_=_admin())["webhooks"][0]["name"] == "Teams Alerts"

    assert main.delete_webhook(created["webhook_id"], user=_admin()) == {
        "removed": created["webhook_id"]
    }
    audit_actions = [entry["action"] for entry in list_audit_logs(database_path=db_path)]
    assert audit_actions == ["webhook_removed", "webhook_added"]


def test_alert_status_change_and_clear_record_audit_trail(monkeypatch, tmp_path):
    db_path = str(tmp_path / "audit.db")
    initialize_database(db_path)
    resource_id = "/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Compute/disks/d1"
    record_event(
        {
            "event_id": "evt-audit",
            "resource_id": resource_id,
            "event_type": "Microsoft.Resources.ResourceWriteSuccess",
            "actor_classification": "out_of_band",
            "drift_state": "drift",
            "differences": {"disk_size_gb": {"expected": 64, "actual": 128}},
            "severity": "high",
        },
        db_path,
    )
    monkeypatch.setattr(main.settings, "database_path", db_path)
    monkeypatch.setattr(
        main,
        "get_accessible_resource_scopes",
        lambda _user: {"/subscriptions/sub/resourcegroups/rg1"},
    )

    main.set_alert_status("evt-audit", EventStatusUpdate(status="resolved"), user=_admin())
    main.delete_alerts(user=_admin())

    entries = main.get_audit_trail(limit=5, _=_admin())["entries"]
    assert [e["action"] for e in entries] == ["alerts_cleared", "alert_resolved"]
    assert entries[0]["actor_email"] == "admin@example.com"


def test_audit_trail_retains_only_most_recent_five_entries(monkeypatch, tmp_path):
    db_path = str(tmp_path / "audit-cap.db")
    initialize_database(db_path)
    monkeypatch.setattr(main.settings, "database_path", db_path)

    from app.database import record_audit_log

    for idx in range(7):
        record_audit_log(
            action=f"action_{idx}",
            actor_id="admin-oid",
            actor_name="Admin User",
            actor_email="admin@example.com",
            details=f"entry {idx}",
            database_path=db_path,
        )

    entries = list_audit_logs(limit=100, database_path=db_path)
    assert len(entries) == 5
    assert [e["action"] for e in entries] == [
        "action_6",
        "action_5",
        "action_4",
        "action_3",
        "action_2",
    ]


def test_event_grid_accepts_header_bearer_and_query_keys(monkeypatch):
    monkeypatch.setattr(main.settings, "event_grid_webhook_key", "super-secret")
    main._authorize_event_grid(None, "super-secret", None)
    main._authorize_event_grid(None, None, "Bearer super-secret")
    main._authorize_event_grid("super-secret", None, None)

    with pytest.raises(HTTPException) as exc:
        main._authorize_event_grid(None, "wrong", None)
    assert exc.value.status_code == 401
