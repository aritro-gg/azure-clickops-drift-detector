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
from fastapi.staticfiles import StaticFiles

from app.auth import AuthenticatedUser, get_current_user, require_roles
from app.azure_authorization import get_accessible_resource_scopes
from app.azure_client import AzureGraph
from app.config import settings
from app.database import (
    clear_events,
    get_baseline,
    get_baseline_snapshot,
    get_event,
    get_event_stats,
    initialize_database,
    list_events,
    replace_baselines,
    update_event_status,
)
from app.event_processor import (
    is_approved_iac_event,
    normalize_event_resource_id,
    process_resource_event,
)
from app.resource_scope import resource_is_in_scopes
from app.schemas import BaselineImport, EventStatusUpdate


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


def _authorize(expected_key: str, authorization: str | None) -> None:
    if not expected_key:
        raise HTTPException(status_code=503, detail="Baseline pipeline key is not configured")
    if not hmac.compare_digest(authorization or "", f"Bearer {expected_key}"):
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")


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
    }


@app.get("/api/dashboard")
def get_dashboard(
    user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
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
    event = get_event(event_id)
    scopes = get_accessible_resource_scopes(user)
    if event is None or not resource_is_in_scopes(event["resource_id"], scopes):
        raise HTTPException(status_code=404, detail="Alert not found")
    if not update_event_status(event_id, update.status):
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"event_id": event_id, "status": update.status}


@app.delete("/api/alerts")
def delete_alerts(
    user: AuthenticatedUser = Depends(ADMIN_ACCESS),
) -> dict[str, int]:
    scopes = get_accessible_resource_scopes(user)
    return {"cleared": clear_events(resource_scope_ids=scopes)}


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
) -> dict[str, Any]:
    if settings.event_grid_webhook_key and not hmac.compare_digest(
        code or "", settings.event_grid_webhook_key
    ):
        raise HTTPException(status_code=401, detail="Invalid Event Grid endpoint key")

    alerts = []
    ignored = 0
    duplicates = 0
    graph = None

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

            try:
                baseline_resource_id, _ = normalize_event_resource_id(resource_id)
                has_baseline = get_baseline(baseline_resource_id) is not None
                approved_iac_event = is_approved_iac_event(
                    event, settings.iac_id_set
                )
                if graph is None and (has_baseline or approved_iac_event):
                    graph = AzureGraph()
                alert, created = process_resource_event(
                    event,
                    graph,
                    subscription_ids=settings.subscription_ids or None,
                    iac_principal_ids=settings.iac_id_set,
                )
            except Exception as exc:
                logger.exception("Unable to process Azure management event")
                raise HTTPException(status_code=502, detail=f"Unable to process Azure event: {exc}") from exc
            if created:
                alerts.append(alert)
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
