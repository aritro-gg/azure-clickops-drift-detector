import app.main as main
from starlette.requests import Request

from app.main import _display_actor


def test_display_actor_shows_only_email_address():
    assert _display_actor("live.com#anusreepal1@gmail.com") == "anusreepal1@gmail.com"
    assert _display_actor("operator name") == "Email unavailable"


def test_dashboard_renders_four_event_categories(monkeypatch):
    event = {
        "event_id": "iac-event",
        "resource_id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/app",
        "resource_type": "microsoft.network/networkSecurityGroups",
        "operation": "Update Network Security Group",
        "event_type": "Microsoft.Resources.ResourceWriteSuccess",
        "actor": "person@example.com",
        "actor_id": "person-id",
        "actor_classification": "out_of_band",
        "caller_ip": None,
        "event_time": "2026-12-09T17:10:56Z",
        "received_at": "2026-12-09T17:10:57Z",
        "drift_state": "drift",
        "differences": {},
        "expected": {},
        "actual": None,
        "affected_resources": [{
            "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/virtualMachines/app-vm",
            "name": "app-vm",
            "type": "microsoft.compute/virtualmachines",
            "label": "Virtual machine",
            "relationship": "Virtual machine using an affected interface",
        }],
        "billing_sensitive": False,
        "billing_note": None,
        "severity": "high",
        "status": "open",
    }
    monkeypatch.setattr(main, "list_events", lambda **_: [event.copy()])
    monkeypatch.setattr(main, "get_event_stats", lambda: {
        "total": 9,
        "confirmed_drift": 2,
        "iac_changes": 3,
        "non_iac_changes": 6,
    })
    request = Request({
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
        "client": ("test", 123),
        "server": ("test", 80),
    })

    html = main.dashboard(request).body.decode("utf-8")

    assert "ALL CHANGE EVENTS" in html and ">9</strong>" in html
    assert "CONFIRMED DRIFT" in html and ">2</strong>" in html
    assert "TERRAFORM (IaC) CHANGES" in html and ">3</strong>" in html
    assert "MANUAL (NON-IaC) CHANGES" in html and ">6</strong>" in html
    assert "person@example.com" in html
    assert "POTENTIALLY AFFECTED RESOURCES" in html
    assert "app-vm" in html
    assert "Resolve" not in html

    event["actor_classification"] = "unclassified"
    event["affected_resources"] = [
        {**event["affected_resources"][0], "name": f"vm-{index}"}
        for index in range(6)
    ]
    html = main.dashboard(request).body.decode("utf-8")
    assert "Mismatch (source unconfirmed)" in html
    assert "vm-5" in html
    assert "More resources may be linked; showing the first 5." not in html
