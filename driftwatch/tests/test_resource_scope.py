import pytest
from fastapi import HTTPException

from app.database import (
    clear_events,
    get_event,
    get_event_stats,
    initialize_database,
    list_events,
    record_event,
)
from app.auth import AuthenticatedUser
import app.main as main
from app.schemas import EventStatusUpdate
from app.resource_scope import resource_is_in_scopes


def _event(event_id: str, resource_id: str, classification: str) -> dict:
    return {
        "event_id": event_id,
        "resource_id": resource_id,
        "event_type": "Microsoft.Resources.ResourceWriteSuccess",
        "actor_classification": classification,
        "drift_state": "drift",
        "differences": {"vm_size": {"expected": "small", "actual": "large"}},
        "expected": {"vm_size": "small"},
        "actual": {"vm_size": "large"},
        "severity": "moderate",
    }


def test_resource_scope_matches_exact_resource_and_ancestors():
    scopes = {
        "/subscriptions/sub/resourcegroups/rg1",
        "/subscriptions/sub/resourcegroups/rg2/providers/microsoft.compute/virtualmachines/vm2",
    }

    assert resource_is_in_scopes(
        "/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Compute/virtualMachines/vm1",
        scopes,
    )
    assert resource_is_in_scopes(
        "/subscriptions/sub/resourceGroups/rg2/providers/Microsoft.Compute/virtualMachines/vm2",
        scopes,
    )
    assert not resource_is_in_scopes(
        "/subscriptions/sub/resourceGroups/rg10/providers/Microsoft.Compute/virtualMachines/vm10",
        scopes,
    )
    assert not resource_is_in_scopes("/subscriptions/sub", set())


def test_event_list_stats_and_clear_are_limited_to_user_scopes(tmp_path):
    database_path = str(tmp_path / "events.db")
    initialize_database(database_path)
    rg1 = "/subscriptions/sub/resourceGroups/rg1"
    rg2_resource = (
        "/subscriptions/sub/resourceGroups/rg2/providers/"
        "Microsoft.Compute/virtualMachines/vm2"
    )
    record_event(
        _event(
            "rg1-event",
            f"{rg1}/providers/Microsoft.Compute/virtualMachines/vm1",
            "out_of_band",
        ),
        database_path,
    )
    record_event(
        _event("rg2-event", rg2_resource, "approved_iac"),
        database_path,
    )

    visible = list_events(
        status="all",
        database_path=database_path,
        resource_scope_ids={rg1.casefold()},
    )
    stats = get_event_stats(
        database_path,
        resource_scope_ids={rg1.casefold()},
    )
    cleared = clear_events(
        database_path,
        resource_scope_ids={rg1.casefold()},
    )

    assert [event["event_id"] for event in visible] == ["rg1-event"]
    assert stats == {
        "total": 1,
        "confirmed_drift": 1,
        "iac_changes": 0,
        "non_iac_changes": 1,
    }
    assert cleared == 1
    assert get_event("rg2-event", database_path) is not None
    assert get_event("rg1-event", database_path) is None


def test_alert_status_filter_uses_a_valid_where_clause(tmp_path):
    database_path = str(tmp_path / "status.db")
    initialize_database(database_path)
    event = _event(
        "open-event",
        "/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Compute/virtualMachines/vm",
        "out_of_band",
    )
    record_event(event, database_path)

    assert len(list_events(status="open", database_path=database_path)) == 1
    assert list_events(status="resolved", database_path=database_path) == []


def test_alert_routes_filter_details_and_reject_out_of_scope_mutations(
    monkeypatch, tmp_path
):
    database_path = str(tmp_path / "scoped-routes.db")
    initialize_database(database_path)
    visible_id = "/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Compute/virtualMachines/vm1"
    hidden_id = "/subscriptions/sub/resourceGroups/rg2/providers/Microsoft.Compute/virtualMachines/vm2"
    visible_event = _event("visible", visible_id, "out_of_band")
    visible_event["affected_resources"] = [
        {"id": visible_id, "name": "visible-vm"},
        {"id": hidden_id, "name": "hidden-vm"},
    ]
    record_event(visible_event, database_path)
    record_event(_event("hidden", hidden_id, "out_of_band"), database_path)
    monkeypatch.setattr(main.settings, "database_path", database_path)
    monkeypatch.setattr(
        main,
        "get_accessible_resource_scopes",
        lambda _user: {"/subscriptions/sub/resourcegroups/rg1"},
    )
    user = AuthenticatedUser(
        "oid", "person@example.com", "Person", frozenset({"developer"}), "token"
    )

    alerts = main.get_alerts(limit=10, status="all", user=user)
    assert [alert["event_id"] for alert in alerts] == ["visible"]
    assert [resource["name"] for resource in alerts[0]["affected_resources"]] == [
        "visible-vm"
    ]
    assert main.set_alert_status(
        "visible", EventStatusUpdate(status="resolved"), user=user
    ) == {"event_id": "visible", "status": "resolved"}
    with pytest.raises(HTTPException) as error:
        main.set_alert_status(
            "hidden", EventStatusUpdate(status="resolved"), user=user
        )
    assert error.value.status_code == 404
    assert get_event("hidden", database_path)["status"] == "open"
