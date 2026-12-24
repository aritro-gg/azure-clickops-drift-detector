import pytest

import app.notifications as notifications


def test_mask_webhook_url_hides_secret_path_segments():
    masked = notifications.mask_webhook_url(
        "https://hooks.slack.com/services/T00000/B00000/SUPERSECRETTOKEN"
    )
    assert "SUPERSECRETTOKEN" not in masked
    assert masked.startswith("https://hooks.slack.com/")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://hooks.slack.com/services/a/b/c",
        "https://localhost/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/metadata/instance",
        "https://10.0.0.5/internal",
        "https://192.168.1.1/router",
    ],
)
def test_validate_webhook_url_blocks_non_https_and_private_targets(bad_url):
    with pytest.raises(ValueError):
        notifications.validate_webhook_url(bad_url)


def test_payload_formats_for_slack_teams_and_generic():
    alert = {
        "event_id": "evt-1",
        "resource_id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Network/networkSecurityGroups/nsg-prod",
        "severity": "high",
        "drift_state": "drift",
        "actor": "alice@example.com",
        "actor_classification": "out_of_band",
        "operation": "Update NSG",
        "differences": {"security_rules": {"expected": [], "actual": ["allow-ssh"]}},
    }

    slack = notifications.format_notification_payload(alert, "slack")
    assert "nsg-prod" in slack["text"]
    assert "HIGH" in slack["text"]

    teams = notifications.format_notification_payload(alert, "teams")
    assert teams["type"] == "message"
    assert teams["attachments"][0]["content"]["type"] == "AdaptiveCard"

    generic = notifications.format_notification_payload(alert, "generic")
    assert generic["event"] == "drift_detected"
    assert generic["severity"] == "high"
    assert generic["resource_name"] == "nsg-prod"


def test_dispatch_filters_by_drift_state_and_severity_and_swallows_errors(monkeypatch):
    sent = []

    def fake_send(url, payload, timeout=5.0):
        sent.append((url, payload))
        if "fail" in url:
            return False, "HTTP 500"
        return True, "HTTP 200"

    monkeypatch.setattr(notifications, "send_webhook", fake_send)
    webhooks = [
        {"name": "high-only", "url": "https://example.com/high", "channel_type": "generic", "min_severity": "high", "enabled": True},
        {"name": "moderate-fail", "url": "https://example.com/fail", "channel_type": "slack", "min_severity": "moderate", "enabled": True},
        {"name": "moderate-ok", "url": "https://example.com/ok", "channel_type": "teams", "min_severity": "moderate", "enabled": True},
        {"name": "disabled", "url": "https://example.com/off", "channel_type": "generic", "min_severity": "informational", "enabled": False},
    ]

    approved = {"drift_state": "approved_iac", "actor_classification": "approved_iac", "severity": "high"}
    assert notifications.dispatch_drift_notifications(approved, webhooks) == 0
    assert sent == []

    moderate_drift = {
        "resource_id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Compute/disks/d1",
        "drift_state": "drift",
        "actor_classification": "out_of_band",
        "severity": "moderate",
    }
    assert notifications.dispatch_drift_notifications(moderate_drift, webhooks) == 1
    assert [item[0] for item in sent] == ["https://example.com/fail", "https://example.com/ok"]
