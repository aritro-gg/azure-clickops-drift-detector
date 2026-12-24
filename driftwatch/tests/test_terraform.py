from app.terraform import extract_baselines


def test_extracts_supported_resources_from_nested_terraform_state():
    state = {
        "values": {
            "root_module": {
                "resources": [
                    {
                        "address": "azurerm_managed_disk.data",
                        "mode": "managed",
                        "type": "azurerm_managed_disk",
                        "values": {
                            "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/data",
                            "disk_size_gb": 128,
                            "storage_account_type": "Premium_LRS",
                        },
                    },
                    {
                        "address": "azurerm_network_security_group.web",
                        "mode": "managed",
                        "type": "azurerm_network_security_group",
                        "values": {
                            "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/web",
                            "security_rule": [{"name": "Allow-HTTPS", "priority": 200}],
                        },
                    },
                    {
                        "address": "data.azurerm_network_security_group.web",
                        "mode": "data",
                        "type": "azurerm_network_security_group",
                        "values": {
                            "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Network/networkSecurityGroups/web",
                            "security_rule": [{"name": "Allow-HTTPS", "priority": 250}],
                        },
                    },
                ],
                "child_modules": [
                    {
                        "resources": [
                            {
                                "address": "module.vm.azurerm_linux_virtual_machine.app",
                                "mode": "managed",
                                "type": "azurerm_linux_virtual_machine",
                                "values": {
                                    "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/virtualMachines/app",
                                    "size": "Standard_D2s_v5",
                                },
                            }
                        ]
                    }
                ],
            }
        }
    }

    result = extract_baselines(state)

    assert len(result) == 3
    assert result[0]["expected"] == {"disk_size_gb": 128, "sku": "Premium_LRS"}
    assert result[1]["expected"] == {"security_rules": [{"name": "allow-https", "priority": 200}]}
    assert result[2]["expected"] == {"vm_size": "Standard_D2s_v5"}


def test_ignores_resources_without_supported_values():
    assert extract_baselines({"values": {"root_module": {"resources": []}}}) == []