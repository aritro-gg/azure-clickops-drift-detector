from typing import Any

from app.drift import normalize_baseline


SUPPORTED_TERRAFORM_TYPES = {
    "azurerm_managed_disk",
    "azurerm_network_security_group",
    "azurerm_linux_virtual_machine",
    "azurerm_windows_virtual_machine",
}


def _extract_from_tfstate_v4(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract comparable values directly from raw Terraform state v4 JSON (.tfstate)."""
    baselines: dict[str, dict[str, Any]] = {}
    for resource in state.get("resources") or []:
        if resource.get("mode") != "managed":
            continue
        resource_type = resource.get("type", "")
        if resource_type not in SUPPORTED_TERRAFORM_TYPES:
            continue
        module_prefix = f"{resource['module']}." if resource.get("module") else ""
        base_address = f"{module_prefix}{resource_type}.{resource.get('name', 'unknown')}"
        for instance in resource.get("instances") or []:
            attributes = instance.get("attributes") or {}
            resource_id = attributes.get("id")
            expected = normalize_baseline(resource_type, attributes)
            if not resource_id or not expected:
                continue
            index_key = instance.get("index_key")
            address = (
                f"{base_address}[{index_key!r}]"
                if index_key is not None
                else base_address
            )
            baselines[resource_id.casefold()] = {
                "resource_id": resource_id,
                "resource_type": resource_type,
                "source_address": address,
                "expected": expected,
            }
    return list(baselines.values())


def extract_baselines(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract comparable Azure disk, VM, and NSG values from Terraform state JSON.

    Supports both `terraform show -json` (`values.root_module`) and raw
    `.tfstate` v4 blobs downloaded directly from Azure Blob Storage.
    """
    if "values" not in state and isinstance(state.get("resources"), list):
        return _extract_from_tfstate_v4(state)

    values = state.get("values") or {}
    root_module = values.get("root_module") or {}
    baselines: dict[str, dict[str, Any]] = {}

    def visit_module(module: dict[str, Any]) -> None:
        for resource in module.get("resources", []) or []:
            if resource.get("mode") != "managed":
                continue
            resource_type = resource.get("type", "")
            if resource_type not in SUPPORTED_TERRAFORM_TYPES:
                continue
            attributes = resource.get("values") or {}
            resource_id = attributes.get("id")
            expected = normalize_baseline(resource_type, attributes)
            if not resource_id or not expected:
                continue
            baselines[resource_id.casefold()] = {
                "resource_id": resource_id,
                "resource_type": resource_type,
                "source_address": resource.get("address", "unknown"),
                "expected": expected,
            }
        for child in module.get("child_modules", []) or []:
            visit_module(child)

    visit_module(root_module)
    return list(baselines.values())