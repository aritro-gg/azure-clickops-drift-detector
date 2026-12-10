from app.azure_client import AzureGraph


def test_nsg_impact_query_includes_subnets_interfaces_and_vms(monkeypatch):
    resource_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Network/networkSecurityGroups/app"
    )
    captured = {}

    def query(self, kusto_query, subscription_ids):
        captured["query"] = kusto_query
        captured["subscription_ids"] = subscription_ids
        return [
            {
                "id": f"{resource_id}/../subnets/app",
                "name": "app-subnet",
                "type": "microsoft.network/virtualnetworks/subnets",
                "relationship": "Subnet associated with this NSG",
            },
            {
                "id": f"{resource_id}/../networkInterfaces/app",
                "name": "app-nic",
                "type": "microsoft.network/networkinterfaces",
                "relationship": "Network interface on an associated subnet",
            },
            {
                "id": f"{resource_id}/../virtualMachines/app",
                "name": "app-vm",
                "type": "microsoft.compute/virtualmachines",
                "relationship": "Virtual machine using an affected interface",
            },
        ]

    monkeypatch.setattr(AzureGraph, "query", query)

    graph = object.__new__(AzureGraph)
    resources = graph.get_affected_resources(resource_id, ["subscription"])

    assert captured["subscription_ids"] == ["subscription"]
    assert "microsoft.network/virtualnetworks/subnets" in captured["query"]
    assert "microsoft.network/networkinterfaces" in captured["query"]
    assert "microsoft.compute/virtualmachines" in captured["query"]
    assert [resource["label"] for resource in resources] == [
        "Subnet",
        "Network interface",
        "Virtual machine",
    ]


def test_other_resource_impact_query_finds_direct_references(monkeypatch):
    resource_id = "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/data"
    captured = {}

    def query(self, kusto_query, subscription_ids):
        captured["query"] = kusto_query
        return [{
            "id": "/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/virtualMachines/app",
            "name": "app-vm",
            "type": "microsoft.compute/virtualmachines",
            "relationship": "Directly references this resource",
        }]

    monkeypatch.setattr(AzureGraph, "query", query)

    graph = object.__new__(AzureGraph)
    resources = graph.get_affected_resources(resource_id)

    assert resource_id in captured["query"]
    assert "tostring(properties) contains" in captured["query"]
    assert resources[0]["label"] == "Virtual machine"
    assert resources[0]["relationship"] == "Directly references this resource"
