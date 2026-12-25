import difflib
import hmac
import json
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles

from app.auth import AuthenticatedUser, get_current_user, require_roles
from app.azure_authorization import get_accessible_resource_scopes
from app.azure_client import AzureGraph
from app.config import settings
from app.database import (
    add_iac_principal,
    add_webhook,
    clear_events,
    get_baseline,
    get_baseline_snapshot,
    get_effective_iac_principal_ids,
    get_event,
    get_event_stats,
    get_webhook,
    initialize_database,
    list_audit_logs,
    list_events,
    list_iac_principals,
    list_suppressed_iac_principals,
    list_webhooks,
    record_audit_log,
    remove_iac_principal,
    remove_webhook,
    replace_baselines,
    suppress_iac_principal,
    unsuppress_iac_principal,
    update_event_status,
)
from app.event_processor import (
    is_approved_iac_event,
    normalize_event_resource_id,
    process_resource_event,
)
from app.licensing import evaluate_license, require_valid_license
from app.notifications import (
    dispatch_drift_notifications,
    format_notification_payload,
    mask_webhook_url,
    send_webhook,
    validate_webhook_url,
)
from app.remote_state import extract_remote_baselines, remote_state_configured
from app.resource_scope import resource_is_in_scopes
from app.schemas import (
    BaselineImport,
    EventStatusUpdate,
    IacPrincipalCreate,
    WebhookCreate,
)


logger = logging.getLogger(__name__)
RESOURCE_CHANGE_EVENTS = {
    "Microsoft.Resources.ResourceWriteSuccess",
    "Microsoft.Resources.ResourceDeleteSuccess",
    "Microsoft.Resources.ResourceActionSuccess",
}
WATCHER_EVENT_SUBSCRIPTIONS = {
    ("eg-azure-drift-watch-prod", "azure-drift-watch"),
    ("driftwatch-changes", "driftwatch-events"),
}
APP_DIR = Path(__file__).parent
DEVELOPER_ACCESS = require_roles("Developer", "Admin")
ADMIN_ACCESS = require_roles("Admin")
EMAIL_PATTERN = re.compile(
    r"[A-Z0-9.!$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+",
    re.IGNORECASE,
)
RESOURCE_TYPE_LABELS = {
    "azurerm_linux_virtual_machine": "Virtual machine",
    "azurerm_windows_virtual_machine": "Virtual machine",
    "azurerm_managed_disk": "Managed disk",
    "azurerm_network_security_group": "Network security group",
    "microsoft.compute/disks": "Managed disk",
    "microsoft.compute/virtualmachines": "Virtual machine",
    "microsoft.network/networkinterfaces": "Network interface",
    "microsoft.network/networksecuritygroups": "Network security group",
    "microsoft.network/virtualnetworks": "Virtual network",
}
DRIFT_STATE_LABELS = {
    "approved_iac": "Terraform change",
    "baseline_missing": "No baseline",
    "current_state_unavailable": "Could not verify",
    "drift": "Drift detected",
    "in_sync": "Matches baseline",
}


def _display_actor(actor: str | None) -> str:
    if not actor:
        return "Email unavailable"
    match = EMAIL_PATTERN.search(actor)
    return match.group(0) if match else "Email unavailable"


def _display_resource_type(resource_type: str | None) -> str:
    if not resource_type:
        return "Azure resource"
    return RESOURCE_TYPE_LABELS.get(
        resource_type.casefold(),
        resource_type.rsplit("/", 1)[-1].replace("_", " ").title(),
    )


def _comparison_rows(expected: Any, actual: Any) -> list[dict[str, Any]]:
    expected_lines = json.dumps(expected, indent=2, sort_keys=True).splitlines()
    actual_lines = json.dumps(actual, indent=2, sort_keys=True).splitlines()
    rows = []

    def append_row(
        expected_line: str | None,
        actual_line: str | None,
        expected_change: str = "",
        actual_change: str = "",
        expected_number: int | None = None,
        actual_number: int | None = None,
    ) -> None:
        rows.append({
            "expected": expected_line,
            "actual": actual_line,
            "expected_change": expected_change,
            "actual_change": actual_change,
            "expected_number": expected_number,
            "actual_number": actual_number,
        })

    matcher = difflib.SequenceMatcher(
        a=expected_lines, b=actual_lines, autojunk=False
    )
    expected_number = 1
    actual_number = 1
    for (
        operation,
        expected_start,
        expected_end,
        actual_start,
        actual_end,
    ) in matcher.get_opcodes():
        removed = expected_lines[expected_start:expected_end]
        added = actual_lines[actual_start:actual_end]
        if operation == "equal":
            for expected_line, actual_line in zip(removed, added):
                append_row(
                    expected_line,
                    actual_line,
                    expected_number=expected_number,
                    actual_number=actual_number,
                )
                expected_number += 1
                actual_number += 1
        elif operation == "replace":
            for index in range(max(len(removed), len(added))):
                expected_line = removed[index] if index < len(removed) else None
                actual_line = added[index] if index < len(added) else None
                append_row(
                    expected_line,
                    actual_line,
                    "removed" if expected_line is not None else "",
                    "added" if actual_line is not None else "",
                    expected_number if expected_line is not None else None,
                    actual_number if actual_line is not None else None,
                )
                expected_number += expected_line is not None
                actual_number += actual_line is not None
        elif operation == "delete":
            for expected_line in removed:
                append_row(
                    expected_line,
                    None,
                    "removed",
                    expected_number=expected_number,
                )
                expected_number += 1
        else:
            for actual_line in added:
                append_row(
                    None,
                    actual_line,
                    actual_change="added",
                    actual_number=actual_number,
                )
                actual_number += 1
    return rows


def _is_watcher_subscription_resource(resource_id: str) -> bool:
    segments = [segment.casefold() for segment in resource_id.strip("/").split("/") if segment]
    for index, segment in enumerate(segments):
        if (
            segment == "providers"
            and index + 6 == len(segments)
            and segments[index + 1] == "microsoft.eventgrid"
            and segments[index + 2] == "systemtopics"
            and segments[index + 4] == "eventsubscriptions"
            and (segments[index + 3], segments[index + 5])
            in WATCHER_EVENT_SUBSCRIPTIONS
        ):
            return True
    return False


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(title="Azure Drift Watch", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


def _bearer_token(authorization: str | None) -> str | None:
    if not isinstance(authorization, str):
        return None
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].casefold() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def _authorize(expected_key: str, authorization: str | None) -> None:
    if not expected_key:
        raise HTTPException(status_code=503, detail="Baseline pipeline key is not configured")
    token = _bearer_token(authorization) or ""
    if not hmac.compare_digest(token, expected_key):
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")


def _authorize_event_grid(
    code: str | None,
    x_eventgrid_key: str | None,
    authorization: str | None,
) -> None:
    if not settings.event_grid_webhook_key:
        return
    candidates: list[str] = []
    if isinstance(x_eventgrid_key, str) and x_eventgrid_key:
        candidates.append(x_eventgrid_key)
    bearer = _bearer_token(authorization)
    if bearer:
        candidates.append(bearer)
    if isinstance(code, str) and code:
        candidates.append(code)
    if not any(
        hmac.compare_digest(candidate, settings.event_grid_webhook_key)
        for candidate in candidates
    ):
        raise HTTPException(status_code=401, detail="Invalid Event Grid endpoint key")


def _public_webhook(webhook: dict[str, Any]) -> dict[str, Any]:
    return {
        "webhook_id": webhook["webhook_id"],
        "name": webhook["name"],
        "url_preview": mask_webhook_url(webhook["url"]),
        "channel_type": webhook["channel_type"],
        "min_severity": webhook["min_severity"],
        "enabled": webhook["enabled"],
        "created_by": webhook.get("created_by"),
        "created_at": webhook["created_at"],
    }


def _actor_label(user: AuthenticatedUser) -> str:
    return user.username or user.name or user.object_id


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
def dashboard() -> FileResponse:
    return FileResponse(APP_DIR / "static" / "index.html")


@app.get("/api/auth/config")
def get_auth_config() -> dict[str, Any]:
    configured = all(
        (
            settings.entra_tenant_id,
            settings.entra_spa_client_id,
            settings.entra_api_client_id,
            settings.entra_api_scope,
            settings.entra_api_client_secret,
            settings.subscription_ids,
        )
    )
    return {
        "enabled": configured,
        "tenant_id": settings.entra_tenant_id,
        "spa_client_id": settings.entra_spa_client_id,
        "api_scope": settings.entra_api_scope,
    }


@app.get("/api/auth/me")
def get_authenticated_user(
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    return {
        "object_id": user.object_id,
        "username": user.username,
        "name": user.name,
        "roles": sorted(user.roles),
        "license": evaluate_license().to_dict(),
    }


@app.get("/api/license")
def get_license_status(
    _: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    return evaluate_license().to_dict()


@app.get("/api/dashboard")
def get_dashboard(
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    require_valid_license()
    scopes = get_accessible_resource_scopes(user)
    events = list_events(
        limit=1000,
        status="all",
        resource_scope_ids=scopes,
    )
    for event in events:
        event["affected_resources"] = [
            resource
            for resource in event["affected_resources"]
            if resource_is_in_scopes(resource["id"], scopes)
        ]
        event["display_actor"] = _display_actor(event["actor"])
        event["display_resource_type"] = _display_resource_type(event["resource_type"])
        event["display_drift_state"] = DRIFT_STATE_LABELS.get(
            event["drift_state"],
            event["drift_state"].replace("_", " ").title(),
        )
        if (
            event["drift_state"] == "drift"
            and event["actor_classification"] == "unclassified"
        ):
            event["display_drift_state"] = "Mismatch (source unconfirmed)"
        event["comparison_rows"] = _comparison_rows(
            event["expected"], event["actual"]
        )
    return {
        "events": events,
        "stats": get_event_stats(resource_scope_ids=scopes),
        "remote_state_configured": remote_state_configured(),
        "baseline": (
            {"imported_at": snapshot["imported_at"]}
            if (snapshot := get_baseline_snapshot())
            else None
        ),
    }


@app.get("/api/alerts")
def get_alerts(
    limit: int = Query(default=250, ge=1, le=1000),
    status: str = Query(default="all"),
    user: AuthenticatedUser = Depends(get_current_user),
) -> list[dict[str, Any]]:
    require_valid_license()
    if status not in {"all", "open", "resolved"}:
        raise HTTPException(status_code=400, detail="status must be all, open, or resolved")
    scopes = get_accessible_resource_scopes(user)
    events = list_events(
        limit=limit,
        status=status,
        resource_scope_ids=scopes,
    )
    for event in events:
        event["affected_resources"] = [
            resource
            for resource in event["affected_resources"]
            if resource_is_in_scopes(resource["id"], scopes)
        ]
    return events


@app.patch("/api/alerts/{event_id}")
def set_alert_status(
    event_id: str,
    update: EventStatusUpdate,
    user: AuthenticatedUser = Depends(DEVELOPER_ACCESS),
) -> dict[str, str]:
    require_valid_license()
    event = get_event(event_id)
    scopes = get_accessible_resource_scopes(user)
    if event is None or not resource_is_in_scopes(event["resource_id"], scopes):
        raise HTTPException(status_code=404, detail="Alert not found")
    if not update_event_status(event_id, update.status):
        raise HTTPException(status_code=404, detail="Alert not found")
    record_audit_log(
        action="alert_resolved" if update.status == "resolved" else "alert_reopened",
        actor_id=user.object_id,
        actor_name=user.name,
        actor_email=user.username,
        event_id=event_id,
        details=f"Status set to {update.status} for {event['resource_id']}",
    )
    return {"event_id": event_id, "status": update.status}


@app.delete("/api/alerts")
def delete_alerts(
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, int]:
    require_valid_license()
    scopes = get_accessible_resource_scopes(user)
    cleared = clear_events(resource_scope_ids=scopes)
    record_audit_log(
        action="alerts_cleared",
        actor_id=user.object_id,
        actor_name=user.name,
        actor_email=user.username,
        details=f"Cleared {cleared} event(s) within user scope",
    )
    return {"cleared": cleared}


@app.get("/api/settings/iac-principals")
def get_iac_principals(
    _: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, Any]:
    require_valid_license()
    suppressed = list_suppressed_iac_principals()
    env_entries = [
        {
            "principal_id": pid,
            "display_name": "Configured via environment (IAC_PRINCIPAL_IDS)",
            "source": "env",
            "added_by": "deployment",
            "created_at": None,
        }
        for pid in sorted(settings.iac_id_set)
        if pid not in suppressed
    ]
    db_entries = [
        {**entry, "source": "database"}
        for entry in list_iac_principals()
    ]
    return {"principals": env_entries + db_entries}


@app.post("/api/settings/iac-principals", status_code=201)
def create_iac_principal(
    payload: IacPrincipalCreate,
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, Any]:
    require_valid_license()
    normalized = payload.principal_id.strip().casefold()
    suppressed = list_suppressed_iac_principals()
    if normalized in settings.iac_id_set and normalized not in suppressed:
        raise HTTPException(
            status_code=409,
            detail="Principal ID is already configured in IAC_PRINCIPAL_IDS",
        )
    if normalized in suppressed:
        unsuppress_iac_principal(normalized)
    entry, created = add_iac_principal(
        normalized,
        payload.display_name,
        _actor_label(user),
    )
    if not created:
        raise HTTPException(
            status_code=409,
            detail="Principal ID is already whitelisted",
        )
    record_audit_log(
        action="iac_principal_added",
        actor_id=user.object_id,
        actor_name=user.name,
        actor_email=user.username,
        details=f"Whitelisted Terraform SPN {entry['display_name']} ({entry['principal_id']})",
    )
    return {**entry, "source": "database"}


@app.delete("/api/settings/iac-principals/{principal_id}")
def delete_iac_principal(
    principal_id: str,
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, str]:
    require_valid_license()
    normalized = principal_id.strip().casefold()
    removed_from_db = remove_iac_principal(normalized)
    suppressed_from_env = False
    if normalized in settings.iac_id_set:
        suppressed_from_env = suppress_iac_principal(normalized, _actor_label(user))
    if not removed_from_db and not suppressed_from_env:
        raise HTTPException(status_code=404, detail="Whitelisted principal not found")
    record_audit_log(
        action="iac_principal_removed",
        actor_id=user.object_id,
        actor_name=user.name,
        actor_email=user.username,
        details=f"Removed Terraform SPN {normalized}",
    )
    return {"removed": normalized}


@app.get("/api/settings/webhooks")
def get_webhooks(
    _: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, Any]:
    require_valid_license()
    return {"webhooks": [_public_webhook(item) for item in list_webhooks()]}


@app.post("/api/settings/webhooks", status_code=201)
def create_webhook(
    payload: WebhookCreate,
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, Any]:
    require_valid_license()
    try:
        validated_url = validate_webhook_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    webhook = add_webhook(
        payload.name,
        validated_url,
        payload.channel_type,
        payload.min_severity,
        _actor_label(user),
    )
    record_audit_log(
        action="webhook_added",
        actor_id=user.object_id,
        actor_name=user.name,
        actor_email=user.username,
        details=f"Added {webhook['channel_type']} webhook '{webhook['name']}'",
    )
    return _public_webhook(webhook)


@app.delete("/api/settings/webhooks/{webhook_id}")
def delete_webhook(
    webhook_id: str,
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, str]:
    require_valid_license()
    if not remove_webhook(webhook_id):
        raise HTTPException(status_code=404, detail="Webhook not found")
    record_audit_log(
        action="webhook_removed",
        actor_id=user.object_id,
        actor_name=user.name,
        actor_email=user.username,
        details=f"Removed webhook {webhook_id}",
    )
    return {"removed": webhook_id}


@app.post("/api/settings/webhooks/{webhook_id}/test")
def test_webhook(
    webhook_id: str,
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, Any]:
    require_valid_license()
    webhook = get_webhook(webhook_id)
    if webhook is None:
        raise HTTPException(status_code=404, detail="Webhook not found")
    sample_alert = {
        "event_id": "test-notification",
        "resource_id": "/subscriptions/example/resourceGroups/demo/providers/Microsoft.Network/networkSecurityGroups/test-nsg",
        "severity": "moderate",
        "drift_state": "drift",
        "actor": _actor_label(user),
        "actor_classification": "out_of_band",
        "operation": "Test drift notification",
        "differences": {"security_rules": {"expected": [], "actual": ["test-rule"]}},
    }
    payload = format_notification_payload(sample_alert, webhook["channel_type"])
    ok, detail = send_webhook(webhook["url"], payload)
    if not ok:
        raise HTTPException(
            status_code=502,
            detail=f"Webhook test failed: {detail}",
        )
    return {"ok": True, "status": detail}


@app.get("/api/audit")
def get_audit_trail(
    limit: int = Query(default=100, ge=1, le=500),
    _: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, Any]:
    require_valid_license()
    return {"entries": list_audit_logs(limit=limit)}


@app.post("/api/baselines/sync")
def sync_remote_baselines(
    authorization: str | None = Header(default=None),
    pipeline_run_id: str | None = Header(default=None, alias="X-Pipeline-Run-Id"),
) -> dict[str, Any]:
    require_valid_license()
    actor_id = "pipeline"
    actor_name = "CI/CD Pipeline"
    actor_email = ""
    token = _bearer_token(authorization)
    if token and settings.baseline_api_key and hmac.compare_digest(
        token, settings.baseline_api_key
    ):
        pass
    else:
        if not token:
            raise HTTPException(
                status_code=401, detail="Invalid or missing bearer token"
            )
        user = get_current_user(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
        )
        if "admin" not in user.roles:
            raise HTTPException(
                status_code=403, detail="Insufficient application role"
            )
        actor_id = user.object_id
        actor_name = user.name
        actor_email = user.username

    if not remote_state_configured():
        raise HTTPException(
            status_code=503,
            detail="Remote Terraform state is not configured. Set TFSTATE_STORAGE_ACCOUNT, TFSTATE_CONTAINER, and TFSTATE_BLOB_NAME.",
        )

    try:
        resources, revision = extract_remote_baselines()
    except (RuntimeError, ValueError) as exc:
        logger.exception("Failed to read remote Terraform state")
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not resources:
        raise HTTPException(
            status_code=422,
            detail="No supported Azure NSG, VM, or managed-disk resources found in remote state.",
        )

    count = replace_baselines(
        resources,
        source_revision=revision,
        pipeline_run_id=pipeline_run_id if isinstance(pipeline_run_id, str) else None,
    )
    record_audit_log(
        action="baseline_synced",
        actor_id=actor_id,
        actor_name=actor_name,
        actor_email=actor_email,
        details=f"Synced {count} resource(s) from remote tfstate ({revision or 'latest'})",
    )
    return {"imported": count, "source_revision": revision}


@app.put("/api/baselines")
def import_baselines(
    payload: BaselineImport,
    authorization: str | None = Header(default=None),
) -> dict[str, int]:
    _authorize(settings.baseline_api_key, authorization)
    resources = [item.model_dump() for item in payload.resources]
    if any(not item["expected"] for item in resources):
        raise HTTPException(status_code=422, detail="Each baseline must include comparable expected values")
    count = replace_baselines(
        resources,
        source_revision=payload.source_revision,
        pipeline_run_id=payload.pipeline_run_id,
    )
    logger.info(
        "Replaced Terraform baseline snapshot with %s resources (revision=%s, run=%s)",
        count,
        payload.source_revision,
        payload.pipeline_run_id,
    )
    return {"imported": count}


@app.post("/events/event-grid")
def receive_event_grid_events(
    events: list[dict[str, Any]],
    code: str | None = None,
    x_eventgrid_key: str | None = Header(default=None, alias="X-EventGrid-Key"),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    _authorize_event_grid(code, x_eventgrid_key, authorization)

    alerts = []
    ignored = 0
    duplicates = 0
    graph = None
    effective_iac_ids: set[str] | None = None
    configured_webhooks: list[dict[str, Any]] | None = None

    try:
        for event in events:
            event_type = event.get("eventType")
            data = event.get("data") or {}
            if event_type == "Microsoft.EventGrid.SubscriptionValidationEvent":
                validation_code = data.get("validationCode")
                if not validation_code:
                    raise HTTPException(status_code=400, detail="Missing Event Grid validation code")
                return {"validationResponse": validation_code}
            if event_type not in RESOURCE_CHANGE_EVENTS:
                ignored += 1
                continue
            resource_id = data.get("resourceUri") or event.get("subject")
            if not isinstance(resource_id, str) or not resource_id:
                ignored += 1
                continue
            if _is_watcher_subscription_resource(resource_id):
                ignored += 1
                continue

            if effective_iac_ids is None:
                effective_iac_ids = get_effective_iac_principal_ids(settings.iac_id_set)

            try:
                baseline_resource_id, _ = normalize_event_resource_id(resource_id)
                has_baseline = get_baseline(baseline_resource_id) is not None
                approved_iac_event = is_approved_iac_event(
                    event, effective_iac_ids
                )
                if graph is None and (has_baseline or approved_iac_event):
                    graph = AzureGraph()
                alert, created = process_resource_event(
                    event,
                    graph,
                    subscription_ids=settings.subscription_ids or None,
                    iac_principal_ids=effective_iac_ids,
                )
            except Exception as exc:
                logger.exception("Unable to process Azure management event")
                raise HTTPException(status_code=502, detail=f"Unable to process Azure event: {exc}") from exc
            if created:
                alerts.append(alert)
                if (
                    alert.get("drift_state") == "drift"
                    and alert.get("actor_classification") == "out_of_band"
                ):
                    if configured_webhooks is None:
                        configured_webhooks = list_webhooks()
                    dispatch_drift_notifications(alert, configured_webhooks)
            else:
                duplicates += 1
    finally:
        if graph is not None and hasattr(graph, "close"):
            graph.close()

    return {
        "processed": len(alerts),
        "duplicates": duplicates,
        "ignored": ignored,
        "alerts": alerts,
    }
