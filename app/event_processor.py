import logging
from typing import Any

from azure.core.exceptions import AzureError

from app.database import (
    delete_baseline,
    get_baseline,
    record_event,
    upsert_baseline,
)
from app.drift import (
    classify_severity,
    compare_baseline,
    is_billing_sensitive,
    normalize_live_resource,
)


logger = logging.getLogger(__name__)
DELETE_EVENT = "Microsoft.Resources.ResourceDeleteSuccess"
NAME_CLAIMS = (
    "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
    "upn",
    "name",
)
IDENTITY_CLAIMS = (
    "http://schemas.microsoft.com/identity/claims/objectidentifier",
    "oid",
    "appid",
)
ARM_TO_TERRAFORM_TYPES = {
    "microsoft.compute/disks": "azurerm_managed_disk",
    "microsoft.compute/virtualmachines": "azurerm_linux_virtual_machine",
    "microsoft.network/networksecuritygroups": "azurerm_network_security_group",
}


def _claim(claims: dict[str, Any], candidates: tuple[str, ...]) -> str | None:
    for key in candidates:
        value = claims.get(key)
        if value:
            return str(value)
    return None


def _claim_values(claims: dict[str, Any], candidates: tuple[str, ...]) -> set[str]:
    values = set()
    for key in candidates:
        value = claims.get(key)
        if value:
            values.add(str(value).casefold())
    return values


def _actor_identity(data: dict[str, Any]) -> tuple[str | None, set[str]]:
    claims = data.get("claims") or {}
    actor_id = _claim(claims, IDENTITY_CLAIMS)
    actor_ids = _claim_values(claims, IDENTITY_CLAIMS)
    authorization = data.get("authorization") or {}
    evidence = authorization.get("evidence") or {}
    if not actor_id:
        actor_id = evidence.get("principalId")
    if actor_id:
        actor_ids.add(str(actor_id).casefold())
    principal_id = evidence.get("principalId")
    if principal_id:
        actor_ids.add(str(principal_id).casefold())
    return (str(actor_id) if actor_id else None), actor_ids


def is_approved_iac_event(
    event: dict[str, Any], iac_principal_ids: set[str] | None
) -> bool:
    _, actor_ids = _actor_identity(event.get("data") or {})
    approved_ids = {item.casefold() for item in (iac_principal_ids or set())}
    return bool(actor_ids & approved_ids)


def _operation_name(data: dict[str, Any]) -> str | None:
    operation = data.get("operationName")
    if isinstance(operation, dict):
        operation = operation.get("localizedValue") or operation.get("value")
    return str(operation) if operation else None


def _resource_type_from_id(resource_id: str) -> str | None:
    segments = [segment for segment in resource_id.strip("/").split("/") if segment]
    for index, segment in enumerate(segments):
        if segment.casefold() != "providers" or index + 2 >= len(segments):
            continue
        end = next(
            (
                candidate
                for candidate in range(index + 2, len(segments))
                if segments[candidate].casefold() == "providers"
            ),
            len(segments),
        )
        type_segments = segments[index + 2 : end : 2]
        return f"{segments[index + 1]}/{'/'.join(type_segments)}"
    return None


def _nsg_security_rule_parent_id(resource_id: str) -> str | None:
    segments = [segment for segment in resource_id.strip("/").split("/") if segment]
    for index, segment in enumerate(segments):
        if (
            segment.casefold() == "providers"
            and index + 6 == len(segments)
            and segments[index + 1].casefold() == "microsoft.network"
            and segments[index + 2].casefold() == "networksecuritygroups"
            and segments[index + 4].casefold() == "securityrules"
        ):
            return "/" + "/".join(segments[: index + 4])
    return None


def normalize_event_resource_id(resource_id: str) -> tuple[str, bool]:
    parent_nsg_id = _nsg_security_rule_parent_id(resource_id)
    if parent_nsg_id:
        return parent_nsg_id, True
    return resource_id, False


def process_resource_event(
    event: dict[str, Any],
    graph: Any,
    *,
    subscription_ids: list[str] | None = None,
    iac_principal_ids: set[str] | None = None,
    database_path: str | None = None,
) -> tuple[dict[str, Any], bool]:
    data = event.get("data") or {}
    resource_id = data.get("resourceUri") or event.get("subject")
    if not resource_id:
        raise ValueError("Resource change event is missing resourceUri and subject.")
    resource_id, is_nsg_security_rule_event = normalize_event_resource_id(resource_id)

    event_type = event.get("eventType") or "unknown"
    baseline = get_baseline(resource_id, database_path)
    is_delete = event_type == DELETE_EVENT and not is_nsg_security_rule_event
    claims = data.get("claims") or {}
    actor = _claim(claims, NAME_CLAIMS) or data.get("caller")
    actor_id, actor_ids = _actor_identity(data)

    approved_ids = {item.casefold() for item in (iac_principal_ids or set())}
    if not actor_ids or not approved_ids:
        actor_classification = "unclassified"
    elif actor_ids & approved_ids:
        actor_classification = "approved_iac"
    else:
        actor_classification = "out_of_band"

    terraform_type = ARM_TO_TERRAFORM_TYPES.get(
        (_resource_type_from_id(resource_id) or "").casefold()
    )
    current_resource = None
    actual = None
    if actor_classification == "approved_iac" and terraform_type:
        if is_delete:
            delete_baseline(resource_id, database_path)
        else:
            if graph is None:
                raise RuntimeError("Azure resource access is required to refresh the IaC baseline.")
            current_resource = graph.get_resource(resource_id, subscription_ids)
            if current_resource is None:
                raise RuntimeError(
                    f"Azure returned no current resource for approved IaC change {resource_id}."
                )
            actual = normalize_live_resource(current_resource)
            if not actual:
                raise RuntimeError(
                    f"Azure returned no comparable values for approved IaC change {resource_id}."
                )
            baseline_resource_type = (baseline or {}).get("resource_type") or terraform_type
            if (
                baseline_resource_type == "azurerm_linux_virtual_machine"
                and terraform_type == "azurerm_linux_virtual_machine"
            ):
                properties = current_resource.get("properties") or {}
                storage_profile = properties.get("storageProfile") or {}
                os_disk = storage_profile.get("osDisk") or {}
                if str(os_disk.get("osType", "")).casefold() == "windows":
                    baseline_resource_type = "azurerm_windows_virtual_machine"
            upsert_baseline(
                resource_id=resource_id,
                resource_type=baseline_resource_type,
                source_address=(baseline or {}).get("source_address", "approved_iac_event"),
                expected=actual,
                database_path=database_path,
            )
            baseline = get_baseline(resource_id, database_path)
    elif baseline and not is_delete:
        current_resource = graph.get_resource(resource_id, subscription_ids)
        actual = normalize_live_resource(current_resource) if current_resource else None
    expected = baseline["expected"] if baseline else None

    if actor_classification == "approved_iac":
        differences = {}
        drift_state = "approved_iac"
    elif not baseline:
        differences = None
        drift_state = "baseline_missing"
    else:
        differences = compare_baseline(expected or {}, actual, deleted=is_delete)
        if differences is None:
            drift_state = "current_state_unavailable"
        else:
            drift_state = "drift" if differences else "in_sync"

    affected_resources = []
    impact_analysis_status = "not_checked"
    if drift_state == "drift":
        if graph is None:
            impact_analysis_status = "unavailable"
        else:
            try:
                affected_resources = graph.get_affected_resources(
                    resource_id, subscription_ids
                )
            except AzureError:
                impact_analysis_status = "unavailable"
                logger.exception(
                    "Could not identify potentially affected resources for %s",
                    resource_id,
                )
            else:
                impact_analysis_status = "checked"
    differences = differences or {}
    billing_sensitive = is_billing_sensitive(differences)
    severity = classify_severity(
        drift_state,
        actor_classification,
        (current_resource or {}).get("type")
        or (baseline or {}).get("resource_type")
        or _resource_type_from_id(resource_id),
        differences,
    )

    billing_note = None
    if billing_sensitive:
        billing_note = (
            "VM size, disk capacity, or disk SKU differs from the approved baseline; "
            "review the Azure pricing impact."
        )

    alert = {
        "event_id": event.get("id"),
        "resource_id": resource_id,
        "resource_type": (current_resource or {}).get("type")
        or (baseline or {}).get("resource_type")
        or _resource_type_from_id(resource_id),
        "event_type": event_type,
        "operation": _operation_name(data),
        "actor": str(actor) if actor else None,
        "actor_id": str(actor_id) if actor_id else None,
        "actor_classification": actor_classification,
        "caller_ip": ((data.get("httpRequest") or {}).get("clientIpAddress")),
        "event_time": event.get("eventTime") or data.get("submissionTimestamp"),
        "drift_state": drift_state,
        "differences": differences,
        "expected": expected,
        "actual": actual,
        "affected_resources": affected_resources,
        "impact_analysis_status": impact_analysis_status,
        "billing_sensitive": billing_sensitive,
        "billing_note": billing_note,
        "severity": severity,
    }
    return record_event(alert, database_path)