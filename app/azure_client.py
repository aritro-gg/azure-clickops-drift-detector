import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from azure.identity import DefaultAzureCredential
from azure.mgmt.resourcegraph import ResourceGraphClient
from azure.mgmt.resourcegraph.models import QueryRequest
from app.config import settings


RESOURCE_LABELS = {
    "microsoft.compute/disks": "Managed disk",
    "microsoft.compute/virtualmachines": "Virtual machine",
    "microsoft.network/networkinterfaces": "Network interface",
    "microsoft.network/virtualnetworks": "Virtual network",
    "microsoft.network/virtualnetworks/subnets": "Subnet",
}


class AzureGraph:
    def __init__(self):
        self.credential = DefaultAzureCredential()
        self.client = ResourceGraphClient(self.credential)

    def query(self, kusto_query: str, subscription_ids: list[str] | None = None) -> list[dict]:
        subs = subscription_ids or settings.subscription_ids
        if not subs:
            raise ValueError("Set AZURE_SUBSCRIPTION_IDS or pass subscription_ids.")
        request = QueryRequest(
            subscriptions=subs,
            query=kusto_query,
            options={"$top": settings.arg_result_limit}
        )
        response = self.client.resources(request)
        data = response.data
        return data.get("data", []) if isinstance(data, dict) else (data or [])

    def get_resource(
        self, resource_id: str, subscription_ids: list[str] | None = None
    ) -> dict | None:
        token = self.credential.get_token(
            "https://management.azure.com/.default"
        ).token
        request = Request(
            f"https://management.azure.com{resource_id}?api-version=2021-04-01",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=10) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def get_affected_resources(
        self, resource_id: str, subscription_ids: list[str] | None = None
    ) -> list[dict[str, str]]:
        escaped_id = resource_id.replace("\\", "\\\\").replace("'", "\\'")
        lowered_id = escaped_id.lower()
        if "/providers/microsoft.network/networksecuritygroups/" in resource_id.lower():
            query = f"""
let targetId = tolower('{escaped_id}');
let subnets = Resources
| where type =~ 'microsoft.network/virtualnetworks'
| mv-expand subnet = properties.subnets
| where tolower(tostring(subnet.properties.networkSecurityGroup.id)) == targetId
| project id=tostring(subnet.id), name=tostring(subnet.name),
    type='microsoft.network/virtualnetworks/subnets',
    relationship='Subnet associated with this NSG';
let directNics = Resources
| where type =~ 'microsoft.network/networkinterfaces'
| where tolower(tostring(properties.networkSecurityGroup.id)) == targetId
| project id, name, type, relationship='Network interface associated with this NSG';
let subnetNics = Resources
| where type =~ 'microsoft.network/networkinterfaces'
| mv-expand ipConfig = properties.ipConfigurations
| extend subnetId = tolower(tostring(ipConfig.properties.subnet.id))
| where subnetId in~ (subnets | project id)
| project id, name, type, relationship='Network interface on an associated subnet';
let nics = union directNics, subnetNics
| summarize name=any(name), type=any(type), relationship=any(relationship) by id;
let vms = Resources
| where type =~ 'microsoft.compute/virtualmachines'
| mv-expand nic = properties.networkProfile.networkInterfaces
| extend nicId = tolower(tostring(nic.id))
| where nicId in~ (nics | project id)
| project id, name, type, relationship='Virtual machine using an affected interface';
let directReferences = Resources
| where tolower(id) != targetId
| where type !~ 'microsoft.network/virtualnetworks'
| where tostring(properties) contains targetId
| project id, name, type, relationship='Directly references this NSG';
union subnets, nics, vms, directReferences
| summarize name=any(name), type=any(type), relationship=any(relationship) by id
| take 50
"""
        else:
            query = f"""
Resources
| where tolower(id) != tolower('{escaped_id}')
| where tostring(properties) contains '{escaped_id}'
| project id, name, type, relationship='Directly references this resource'
| take 50
"""
        rows = self.query(query, subscription_ids)
        affected = []
        for row in rows:
            affected_id = row.get("id")
            if not affected_id or affected_id.casefold() == lowered_id:
                continue
            affected.append({
                "id": affected_id,
                "name": row.get("name") or affected_id.rstrip("/").split("/")[-1],
                "type": row.get("type") or "Azure resource",
                "label": RESOURCE_LABELS.get(
                    (row.get("type") or "").casefold(),
                    (row.get("type") or "Azure resource").split("/")[-1],
                ),
                "relationship": row.get("relationship") or "References this resource",
            })
        return affected
