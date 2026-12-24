import app.main as main
from app.auth import AuthenticatedUser
from app.main import _comparison_rows, _display_actor


def test_display_actor_shows_only_email_address():
    assert _display_actor("live.com#anusreepal1@gmail.com") == "anusreepal1@gmail.com"
    assert _display_actor("operator name") == "Email unavailable"


def test_comparison_rows_highlight_replacements_and_additions():
    rows = _comparison_rows(
        {"disk_size_gb": 128, "sku": "Standard_LRS"},
        {"disk_size_gb": 256, "sku": "Standard_LRS", "zone": "1"},
    )

    changed_disk_line = next(row for row in rows if "128" in (row["expected"] or ""))
    assert changed_disk_line["expected_change"] == "removed"
    assert changed_disk_line["actual_change"] == "added"
    added_key_line = next(row for row in rows if '"zone"' in (row["actual"] or ""))
    assert added_key_line["expected"] is None
    assert added_key_line["actual_change"] == "added"


def test_dashboard_api_prepares_event_display_fields(monkeypatch):
    event = {
        "event_id": "iac-event",
        "resource_id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app",
        "resource_type": "microsoft.network/networkSecurityGroups",
        "operation": "Update Network Security Group",
        "event_type": "Microsoft.Resources.ResourceWriteSuccess",
        "actor": "person@example.com",
        "actor_id": "person-id",
        "actor_classification": "unclassified",
        "caller_ip": None,
        "event_time": "2026-12-09T17:10:56Z",
        "received_at": "2026-12-09T17:10:57Z",
        "drift_state": "drift",
        "differences": {},
        "expected": {"setting": "old"},
        "actual": {"setting": "new"},
        "affected_resources": [{
            "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/virtualMachines/app-vm",
            "name": "app-vm",
            "type": "microsoft.compute/virtualmachines",
            "label": "Virtual machine",
            "relationship": "Virtual machine using an affected interface",
        }],
        "billing_sensitive": False,
        "billing_note": None,
        "severity": "moderate",
        "status": "open",
    }
    stats = {
        "total": 9,
        "confirmed_drift": 2,
        "iac_changes": 3,
        "non_iac_changes": 6,
    }
    snapshot = {
        "imported_at": "2026-12-09T17:00:00Z",
        "source_revision": "abcdef123456",
        "pipeline_run_id": "42",
        "resource_count": 12,
    }
    scope_ids = {
        "/subscriptions/s/resourcegroups/r",
        "/subscriptions/s/resourcegroups/r/providers/microsoft.compute/virtualmachines/app-vm",
    }
    monkeypatch.setattr(main, "list_events", lambda **_: [event.copy()])
    monkeypatch.setattr(main, "get_event_stats", lambda **_: stats)
    monkeypatch.setattr(main, "get_baseline_snapshot", lambda: snapshot)
    monkeypatch.setattr(main, "get_accessible_resource_scopes", lambda _: scope_ids)

    result = main.get_dashboard(
        AuthenticatedUser("oid", "person@example.com", "Person", frozenset(), "token")
    )
    dashboard_event = result["events"][0]

    assert result["stats"] == stats
    assert result["baseline"] == {"imported_at": snapshot["imported_at"]}
    assert dashboard_event["display_actor"] == "person@example.com"
    assert dashboard_event["display_resource_type"] == "Network security group"
    assert dashboard_event["display_drift_state"] == "Mismatch (source unconfirmed)"
    assert dashboard_event["comparison_rows"]
    assert dashboard_event["affected_resources"][0]["name"] == "app-vm"
