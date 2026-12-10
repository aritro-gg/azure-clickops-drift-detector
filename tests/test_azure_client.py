import json
from types import SimpleNamespace
from urllib.error import HTTPError

from app.azure_client import AzureGraph


def test_get_resource_reads_current_resource_from_arm(monkeypatch):
    resource_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Network/networkSecurityGroups/app"
    )
    expected_resource = {
        "id": resource_id,
        "type": "microsoft.network/networkSecurityGroups",
        "properties": {"securityRules": [{"name": "updated-rule", "properties": {"priority": 210}}]},
    }

    class Credential:
        def get_token(self, scope):
            assert scope == "https://management.azure.com/.default"
            return type("Token", (), {"token": "access-token"})()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return json.dumps(expected_resource).encode()

    def fake_urlopen(request, timeout):
        assert request.full_url == f"https://management.azure.com{resource_id}?api-version=2021-04-01"
        assert request.get_header("Authorization") == "Bearer access-token"
        assert timeout == 10
        return Response()

    monkeypatch.setattr("app.azure_client.urlopen", fake_urlopen)
    graph = object.__new__(AzureGraph)
    graph.credential = Credential()

    assert graph.get_resource(resource_id) == expected_resource


def test_get_resource_returns_none_when_arm_resource_is_missing(monkeypatch):
    class Credential:
        def get_token(self, _):
            return type("Token", (), {"token": "access-token"})()

    def missing_resource(*_, **__):
        raise HTTPError("https://management.azure.com/resource", 404, "Not Found", {}, None)

    monkeypatch.setattr("app.azure_client.urlopen", missing_resource)
    graph = object.__new__(AzureGraph)
    graph.credential = Credential()

    assert graph.get_resource("/subscriptions/s/resourceGroups/r/providers/Microsoft.Compute/disks/missing") is None


def test_query_follows_resource_graph_pagination_tokens():
    requests = []

    class Client:
        def resources(self, request):
            requests.append(request)
            if len(requests) == 1:
                return SimpleNamespace(data=[{"id": "first"}], skip_token="next-page")
            return SimpleNamespace(data=[{"id": "second"}], skip_token=None)

    graph = object.__new__(AzureGraph)
    graph.client = Client()

    rows = graph.query("Resources", ["subscription"])

    assert rows == [{"id": "first"}, {"id": "second"}]
    assert requests[0].options["$top"] <= 1000
    assert requests[1].options["$skipToken"] == "next-page"


def test_nsg_impact_query_includes_subnets_interfaces_and_vms(monkeypatch):
    resource_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Network/networkSecurityGroups/app"
    )
    subnet_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Network/virtualNetworks/vnet/subnets/app"
    )
    direct_nic_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Network/networkInterfaces/direct-nic"
    )
    subnet_nic_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Network/networkInterfaces/subnet-nic"
    )
    vm_id = (
        "/subscriptions/s/resourceGroups/r/providers/"
        "Microsoft.Compute/virtualMachines/app-vm"
    )
    captured = []

    def query(self, kusto_query, subscription_ids):
        captured.append(kusto_query)
        assert subscription_ids == ["subscription"]
        if "type =~ 'microsoft.network/virtualnetworks'" in kusto_query:
            return [{
                "id": subnet_id,
                "name": "app-subnet",
                "type": "microsoft.network/virtualnetworks/subnets",
                "relationship": "Subnet associated with this NSG",
            }]
        if "properties.networkSecurityGroup.id" in kusto_query:
            return [{
                "id": direct_nic_id,
                "name": "direct-nic",
                "type": "microsoft.network/networkinterfaces",
                "relationship": "Network interface directly associated with this NSG",
            }]
        if "ipConfig.properties.subnet.id" in kusto_query:
            return [{
                "id": subnet_nic_id,
                "name": "subnet-nic",
                "type": "microsoft.network/networkinterfaces",
                "relationship": "Network interface on an associated subnet",
            }]
        if "type =~ 'microsoft.compute/virtualmachines'" in kusto_query:
            return [{
                "id": vm_id,
                "name": "app-vm",
                "type": "microsoft.compute/virtualmachines",
                "relationship": "Virtual machine using an affected interface",
            }]
        raise AssertionError(f"Unexpected Resource Graph query: {kusto_query}")

    monkeypatch.setattr(AzureGraph, "query", query)

    graph = object.__new__(AzureGraph)
    resources = graph.get_affected_resources(resource_id, ["subscription"])

    assert len(captured) == 4
    assert [resource["name"] for resource in resources] == [
        "app-subnet",
        "direct-nic",
        "subnet-nic",
        "app-vm",
    ]
    assert [resource["label"] for resource in resources] == [
        "Subnet",
        "Network interface",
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
