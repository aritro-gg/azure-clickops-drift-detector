import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.azure_client import AzureGraph
from app.config import settings
from app.database import (
    clear_events,
    get_baseline,
    initialize_database,
    list_events,
    replace_baselines,
    update_event_status,
)
from app.event_processor import normalize_event_resource_id, process_resource_event
from app.schemas import BaselineImport, EventStatusUpdate


logger = logging.getLogger(__name__)
RESOURCE_CHANGE_EVENTS = {
    "Microsoft.Resources.ResourceWriteSuccess",
    "Microsoft.Resources.ResourceDeleteSuccess",
    "Microsoft.Resources.ResourceActionSuccess",
}
APP_DIR = Path(__file__).parent


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(title="Azure Drift Watch", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")


def _authorize(expected_key: str, authorization: str | None) -> None:
    if expected_key and not hmac.compare_digest(
        authorization or "", f"Bearer {expected_key}"
    ):
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    events = list_events(limit=1000, status="all")
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "events": events,
            "stats": {
                "total": len(events),
                "drift": sum(item["drift_state"] == "drift" for item in events),
                "out_of_band": sum(
                    item["actor_classification"] == "out_of_band" for item in events
                ),
                "billing": sum(item["billing_sensitive"] for item in events),
            },
        },
    )


@app.get("/api/alerts")
def get_alerts(
    limit: int = Query(default=250, ge=1, le=1000),
    status: str = Query(default="all"),
) -> list[dict[str, Any]]:
    if status not in {"all", "open", "resolved"}:
        raise HTTPException(status_code=400, detail="status must be all, open, or resolved")
    return list_events(limit=limit, status=status)


@app.patch("/api/alerts/{event_id}")
def set_alert_status(event_id: str, update: EventStatusUpdate) -> dict[str, str]:
    if not update_event_status(event_id, update.status):
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"event_id": event_id, "status": update.status}


@app.delete("/api/alerts")
def delete_alerts() -> dict[str, int]:
    return {"cleared": clear_events()}


@app.put("/api/baselines")
def import_baselines(
    payload: BaselineImport,
    authorization: str | None = Header(default=None),
) -> dict[str, int]:
    _authorize(settings.baseline_api_key, authorization)
    resources = [item.model_dump() for item in payload.resources]
    if any(not item["expected"] for item in resources):
        raise HTTPException(status_code=422, detail="Each baseline must include comparable expected values")
    count = replace_baselines(resources)
    logger.info("Replaced Terraform baseline snapshot with %s resources", count)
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
        if not (data.get("resourceUri") or event.get("subject")):
            ignored += 1
            continue

        try:
            resource_id = data.get("resourceUri") or event.get("subject")
            baseline_resource_id, is_nsg_security_rule_event = normalize_event_resource_id(
                resource_id
            )
            if (
                graph is None
                and (
                    event_type != "Microsoft.Resources.ResourceDeleteSuccess"
                    or is_nsg_security_rule_event
                )
                and get_baseline(baseline_resource_id) is not None
            ):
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
        if alert is None:
            ignored += 1
        elif created:
            alerts.append(alert)
        else:
            duplicates += 1

    return {
        "processed": len(alerts),
        "duplicates": duplicates,
        "ignored": ignored,
        "alerts": alerts,
    }
