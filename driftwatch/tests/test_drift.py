from app.drift import (
    compare_baseline,
    is_billing_sensitive,
    normalize_baseline,
    normalize_live_resource,
)


def test_managed_disk_size_change_is_reported_as_billing_sensitive():
    actual = normalize_live_resource({
        "type": "microsoft.compute/disks",
        "sku": {"name": "Premium_LRS"},
        "properties": {"diskSizeGB": 256},
    })

    differences = compare_baseline(
        {"disk_size_gb": 128, "sku": "Premium_LRS"}, actual
    )

    assert differences == {
        "disk_size_gb": {"expected": 128, "actual": 256}
    }
    assert is_billing_sensitive(differences)


def test_unchanged_vm_has_no_drift():
    actual = normalize_live_resource({
        "type": "microsoft.compute/virtualmachines",
        "properties": {"hardwareProfile": {"vmSize": "Standard_D2s_v5"}},
    })

    assert compare_baseline({"vm_size": "Standard_D2s_v5"}, actual) == {}


def test_deleted_baselined_resource_is_drift():
    assert compare_baseline({"disk_size_gb": 128}, None, deleted=True) == {
        "resource_exists": {"expected": True, "actual": False}
    }


def test_nsg_inline_rule_matches_and_changed_priority_is_drift():
    expected = normalize_baseline("azurerm_network_security_group", {
        "security_rule": [{
            "name": "Allow-HTTPS",
            "priority": 200,
            "direction": "Inbound",
            "access": "Allow",
            "protocol": "Tcp",
            "source_address_prefix": "*",
            "source_port_range": "*",
            "destination_address_prefix": "10.0.1.0/24",
            "destination_port_range": "443",
        }],
    })
    live = normalize_live_resource({
        "type": "microsoft.network/networkSecurityGroups",
        "properties": {"securityRules": [{
            "name": "allow-https",
            "properties": {
                "priority": 200,
                "direction": "inbound",
                "access": "allow",
                "protocol": "tcp",
                "sourceAddressPrefix": "*",
                "sourcePortRange": "*",
                "destinationAddressPrefix": "10.0.1.0/24",
                "destinationPortRange": "443",
            },
        }]},
    })

    assert compare_baseline(expected, live) == {}
    live["security_rules"][0]["priority"] = 210
    rule_difference = compare_baseline(expected, live)["security_rules"]
    assert rule_difference["expected"][0]["priority"] == 200
    assert rule_difference["actual"][0]["priority"] == 210