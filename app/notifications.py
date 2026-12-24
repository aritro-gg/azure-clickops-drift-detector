import ipaddress
import json
import logging
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


logger = logging.getLogger(__name__)
SEVERITY_RANK = {
    "informational": 1,
    "moderate": 2,
    "high": 3,
}


def mask_webhook_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or ""
    if len(path) > 16:
        masked_path = f"{path[:12]}...{path[-4:]}"
    elif path:
        masked_path = "/****"
    else:
        masked_path = ""
    return f"{parsed.scheme}://{parsed.netloc}{masked_path}"


def validate_webhook_url(url: str) -> str:
    candidate = url.strip()
    parsed = urlparse(candidate)
    if parsed.scheme.casefold() != "https" or not parsed.hostname:
        raise ValueError("Webhook URL must use HTTPS with a valid hostname.")

    hostname = parsed.hostname.casefold()
    if hostname == "localhost" or hostname.endswith(".local"):
        raise ValueError("Webhook URL cannot target localhost.")

    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, parsed.port or 443, type=socket.SOCK_STREAM)
            ips = [ipaddress.ip_address(info[4][0]) for info in infos]
        except OSError as exc:
            raise ValueError("Webhook hostname could not be resolved.") from exc
    else:
        ips = [ip]

    for resolved_ip in ips:
        if (
            resolved_ip.is_private
            or resolved_ip.is_loopback
            or resolved_ip.is_link_local
            or resolved_ip.is_reserved
            or resolved_ip.is_multicast
            or resolved_ip.is_unspecified
        ):
            raise ValueError("Webhook URL must resolve to a public HTTPS endpoint.")

    return candidate


def _severity_meets_minimum(severity: str, min_severity: str) -> bool:
    return SEVERITY_RANK.get(severity.casefold(), 1) >= SEVERITY_RANK.get(
        min_severity.casefold(), 2
    )


def format_notification_payload(
    alert: dict[str, Any], channel_type: str
) -> dict[str, Any]:
    resource_id = str(alert.get("resource_id") or "Unknown resource")
    resource_name = resource_id.rstrip("/").split("/")[-1] or resource_id
    severity = str(alert.get("severity") or "informational").upper()
    actor = str(alert.get("actor") or "Unknown actor")
    operation = str(alert.get("operation") or alert.get("event_type") or "Change event")
    drift_state = str(alert.get("drift_state") or "drift")
    event_time = str(alert.get("event_time") or alert.get("received_at") or "")
    differences = alert.get("differences") or {}
    diff_keys = ", ".join(sorted(differences.keys())) if differences else "See dashboard"

    title = f"[{severity}] Azure Drift Detected: {resource_name}"
    summary = (
        f"{operation} by {actor} ({drift_state}). "
        f"Changed fields: {diff_keys}."
    )

    if channel_type == "slack":
        return {
            "text": f"*{title}*\n{summary}\n`{resource_id}`",
        }
    if channel_type == "teams":
        return {
            "type": "message",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "content": {
                        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                        "type": "AdaptiveCard",
                        "version": "1.4",
                        "body": [
                            {
                                "type": "TextBlock",
                                "text": title,
                                "weight": "Bolder",
                                "size": "Medium",
                                "color": "Attention" if severity == "HIGH" else "Warning",
                                "wrap": True,
                            },
                            {
                                "type": "TextBlock",
                                "text": summary,
                                "wrap": True,
                            },
                            {
                                "type": "FactSet",
                                "facts": [
                                    {"title": "Resource", "value": resource_id},
                                    {"title": "Actor", "value": actor},
                                    {"title": "Severity", "value": severity},
                                    {"title": "Fields", "value": diff_keys},
                                    {"title": "Time", "value": event_time or "Now"},
                                ],
                            },
                        ],
                    },
                }
            ],
        }
    return {
        "event": "drift_detected",
        "severity": severity.lower(),
        "drift_state": drift_state,
        "resource_id": resource_id,
        "resource_name": resource_name,
        "operation": operation,
        "actor": actor,
        "actor_id": alert.get("actor_id"),
        "actor_classification": alert.get("actor_classification"),
        "event_time": event_time,
        "differences": differences,
        "affected_resources": alert.get("affected_resources") or [],
        "event_id": alert.get("event_id"),
        "summary": summary,
    }


def send_webhook(
    url: str, payload: dict[str, Any], *, timeout: float = 5.0
) -> tuple[bool, str]:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "DriftDetector/1.0"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            return (200 <= status < 300), f"HTTP {status}"
    except HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (URLError, OSError, ValueError) as exc:
        return False, str(exc)


def dispatch_drift_notifications(
    alert: dict[str, Any], webhooks: list[dict[str, Any]]
) -> int:
    if (
        alert.get("drift_state") != "drift"
        or alert.get("actor_classification") != "out_of_band"
    ):
        return 0

    severity = str(alert.get("severity") or "informational")
    delivered = 0
    for webhook in webhooks:
        if not webhook.get("enabled", True):
            continue
        if not _severity_meets_minimum(
            severity, str(webhook.get("min_severity") or "moderate")
        ):
            continue
        payload = format_notification_payload(
            alert, str(webhook.get("channel_type") or "generic")
        )
        ok, detail = send_webhook(webhook["url"], payload)
        if ok:
            delivered += 1
        else:
            logger.warning(
                "Webhook notification '%s' failed: %s",
                webhook.get("name"),
                detail,
            )
    return delivered
