from typing import Any


def _rule_values(rule: dict[str, Any], *, live: bool) -> dict[str, Any]:
    properties = rule.get("properties") or {} if live else rule
    name = rule.get("name") or properties.get("name")
    field_pairs = {
        "priority": "priority",
        "direction": "direction",
        "access": "access",
        "protocol": "protocol",
    }
    normalized = {"name": str(name).casefold()} if name else {}
    for output, source in field_pairs.items():
        value = properties.get(source)
        if value is not None:
            normalized[output] = value.casefold() if isinstance(value, str) else value

    field_groups = {
        "source_ports": ("source_port_ranges", "source_port_range", "sourcePortRanges", "sourcePortRange"),
        "destination_ports": ("destination_port_ranges", "destination_port_range", "destinationPortRanges", "destinationPortRange"),
        "source_prefixes": ("source_address_prefixes", "source_address_prefix", "sourceAddressPrefixes", "sourceAddressPrefix"),
        "destination_prefixes": ("destination_address_prefixes", "destination_address_prefix", "destinationAddressPrefixes", "destinationAddressPrefix"),
        "source_application_security_groups": ("source_application_security_group_ids", None, "sourceApplicationSecurityGroups", None),
        "destination_application_security_groups": ("destination_application_security_group_ids", None, "destinationApplicationSecurityGroups", None),
    }
    for output, (plural_key, singular_key, live_plural_key, live_singular_key) in field_groups.items():
        plural_key = live_plural_key if live else plural_key
        singular_key = live_singular_key if live else singular_key
        plural = properties.get(plural_key) if plural_key else None
        singular = properties.get(singular_key) if singular_key else None
        values = plural if plural else singular
        if values is None:
            continue
        if not isinstance(values, list):
            values = [values]
        if live and output.endswith("application_security_groups"):
            values = [item.get("id", "") if isinstance(item, dict) else item for item in values]
        normalized[output] = sorted(
            (str(value).casefold() for value in values if value is not None),
        )
    return normalized


def _normalize_nsg_rules(rules: Any, *, live: bool) -> list[dict[str, Any]]:
    if not isinstance(rules, list):
        return []
    normalized = [_rule_values(rule, live=live) for rule in rules if isinstance(rule, dict)]
    return sorted(normalized, key=lambda rule: rule.get("name", ""))


def normalize_baseline(resource_type: str, values: dict[str, Any]) -> dict[str, Any]:
    normalized_type = resource_type.lower()
    if normalized_type == "azurerm_managed_disk":
        fields = {
            "disk_size_gb": values.get("disk_size_gb"),
            "sku": values.get("storage_account_type"),
        }
    elif normalized_type in {
        "azurerm_linux_virtual_machine",
        "azurerm_windows_virtual_machine",
    }:
        fields = {"vm_size": values.get("size")}
    elif normalized_type == "azurerm_network_security_group":
        fields = {"security_rules": _normalize_nsg_rules(values.get("security_rule") or [], live=False)}
    else:
        return {}
    return {key: value for key, value in fields.items() if value is not None}


def normalize_live_resource(resource: dict[str, Any]) -> dict[str, Any]:
    resource_type = str(resource.get("type", "")).lower()
    properties = resource.get("properties") or {}
    if resource_type == "microsoft.compute/disks":
        fields = {
            "disk_size_gb": properties.get("diskSizeGB"),
            "sku": (resource.get("sku") or {}).get("name"),
        }
    elif resource_type == "microsoft.compute/virtualmachines":
        hardware_profile = properties.get("hardwareProfile") or {}
        fields = {"vm_size": hardware_profile.get("vmSize")}
    elif resource_type == "microsoft.network/networksecuritygroups":
        if "securityRules" in properties:
            fields = {"security_rules": _normalize_nsg_rules(properties.get("securityRules"), live=True)}
        else:
            fields = {}
    else:
        return {}
    return {key: value for key, value in fields.items() if value is not None}


def compare_baseline(
    expected: dict[str, Any],
    actual: dict[str, Any] | None,
    *,
    deleted: bool = False,
) -> dict[str, dict[str, Any]] | None:
    if not expected:
        return None
    if deleted:
        return {"resource_exists": {"expected": True, "actual": False}}
    if actual is None:
        return None

    differences = {}
    for key, expected_value in expected.items():
        actual_value = actual.get(key)
        if isinstance(expected_value, str) and isinstance(actual_value, str):
            changed = expected_value.casefold() != actual_value.casefold()
        else:
            changed = expected_value != actual_value
        if changed:
            differences[key] = {"expected": expected_value, "actual": actual_value}
    return differences


def is_billing_sensitive(differences: dict[str, Any]) -> bool:
    return bool({"disk_size_gb", "sku", "vm_size"} & differences.keys())


def classify_severity(
    drift_state: str,
    actor_classification: str,
    resource_type: str | None,
    differences: dict[str, Any],
) -> str:
    if drift_state != "drift" or actor_classification == "approved_iac":
        return "informational"

    normalized_type = (resource_type or "").casefold()
    is_data_resource = normalized_type in {
        "azurerm_linux_virtual_machine",
        "azurerm_windows_virtual_machine",
        "azurerm_managed_disk",
        "microsoft.compute/virtualmachines",
        "microsoft.compute/disks",
    }
    existence_difference = differences.get("resource_exists")
    deleted = (
        isinstance(existence_difference, dict)
        and existence_difference.get("actual") is False
    )
    if deleted and is_data_resource:
        return "high"
    if "disk_size_gb" in differences:
        return "high"
    return "moderate"