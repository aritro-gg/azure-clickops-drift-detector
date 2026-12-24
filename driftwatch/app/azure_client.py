import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from azure.core.credentials import TokenCredential
from azure.identity import DefaultAzureCredential
from azure.mgmt.resourcegraph import ResourceGraphClient
from azure.mgmt.resourcegraph.models import QueryRequest, QueryRequestOptions
from app.config import settings


RESOURCE_LABELS = {
    "microsoft.compute/disks": "Managed disk",
    "microsoft.compute/virtualmachines": "Virtual machine",
    "microsoft.network/networkinterfaces": "Network interface",
    "microsoft.network/virtualnetworks": "Virtual network",
    "microsoft.network/virtualnetworks/subnets": "Subnet",
}


class AzureGraph:
    def __init__(self, credential: TokenCredential | None = None):
        self.credential = credential or DefaultAzureCredential()
        self.client = ResourceGraphClient(self.credential)

    def close(self) -> None:
        self.client.close()

    def query(self, kusto_query: str, subscription_ids: list[str] | None = None) -> list[dict]:
        subs = subscription_ids or settings.subscription_ids
        if not subs:
            raise ValueError("Set AZURE_SUBSCRIPTION_IDS or pass subscription_ids.")
        rows = []
        skip_token = None
        seen_skip_tokens = set()
        while True:
            options = QueryRequestOptions(
                top=min(max(settings.arg_result_limit, 1), 1000),
                skip_token=skip_token,
            )
            request = QueryRequest(
                subscriptions=subs,
                query=kusto_query,
                options=options,
            )
            response = self.client.resources(request)
            data = response.data
            rows.extend(data.get("data", []) if isinstance(data, dict) else (data or []))
            next_skip_token = getattr(response, "skip_token", None)
            if not next_skip_token:
                return rows
            if next_skip_token in seen_skip_tokens:
                raise RuntimeError("Azure Resource Graph repeated a pagination token.")
            seen_skip_tokens.add(next_skip_token)
            skip_token = next_skip_token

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
        escaped_id = resource_id.replace("'", "''")
        lowered_id = resource_id.casefold()
        if "/providers/microsoft.network/networksecuritygroups/" in resource_id.lower():
            target_id = lowered_id.replace("'", "''")
            subnet_rows = self.query(f"""
Resources
| where type =~ 'microsoft.network/virtualnetworks'
| mv-expand subnet = properties.subnets
| where tolower(tostring(subnet.properties.networkSecurityGroup.id)) == '{target_id}'
| project id=tostring(subnet.id), name=tostring(subnet.name),
    type='microsoft.network/virtualnetworks/subnets',
    relationship='Subnet associated with this NSG'
""", subscription_ids)
            direct_nics = self.query(f"""
Resources
| where type =~ 'microsoft.network/networkinterfaces'
| where tolower(tostring(properties.networkSecurityGroup.id)) == '{target_id}'
| project id, name, type, relationship='Network interface directly associated with this NSG'
""", subscription_ids)

            subnet_ids = [row["id"] for row in subnet_rows if row.get("id")]
            subnet_nics = []
            if subnet_ids:
                subnet_list = ", ".join(
                    "'" + subnet_id.casefold().replace("'", "''") + "'"
                    for subnet_id in subnet_ids
                )
                subnet_nics = self.query(f"""
Resources
| where type =~ 'microsoft.network/networkinterfaces'
| mv-expand ipConfig = properties.ipConfigurations
| where tolower(tostring(ipConfig.properties.subnet.id)) in~ ({subnet_list})
| project id, name, type, relationship='Network interface on an associated subnet'
""", subscription_ids)

            nics_by_id = {}
            for nic in direct_nics + subnet_nics:
                nic_id = nic.get("id")
                if nic_id:
                    nics_by_id.setdefault(nic_id.casefold(), nic)
            nic_ids = list(nics_by_id)
            vm_rows = []
            if nic_ids:
                nic_list = ", ".join(
                    "'" + nic_id.replace("'", "''") + "'" for nic_id in nic_ids
                )
                vm_rows = self.query(f"""
Resources
| where type =~ 'microsoft.compute/virtualmachines'
| mv-expand nic = properties.networkProfile.networkInterfaces
| where tolower(tostring(nic.id)) in~ ({nic_list})
| project id, name, type, relationship='Virtual machine using an affected interface'
""", subscription_ids)
            rows = subnet_rows + list(nics_by_id.values()) + vm_rows
        else:
            rows = self.query(f"""
Resources
| where tolower(id) != tolower('{escaped_id}')
| where tostring(properties) contains '{escaped_id}'
| project id, name, type, relationship='Directly references this resource'
""", subscription_ids)

        affected = []
        seen_ids = set()
        for row in rows:
            affected_id = row.get("id")
            if not affected_id or affected_id.casefold() == lowered_id:
                continue
            if affected_id.casefold() in seen_ids:
                continue
            seen_ids.add(affected_id.casefold())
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
