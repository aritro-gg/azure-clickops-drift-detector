from azure.identity import DefaultAzureCredential
from azure.mgmt.resourcegraph import ResourceGraphClient
from azure.mgmt.resourcegraph.models import QueryRequest
from app.config import settings

class AzureGraph:
    def __init__(self):
        self.client = ResourceGraphClient(DefaultAzureCredential())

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
        resource_id = resource_id.replace("\\", "\\\\").replace("'", "\\'")
        query = (
            "Resources "
            f"| where tolower(id) == tolower('{resource_id}') "
            "| project id, type, name, location, sku, properties "
            "| limit 1"
        )
        rows = self.query(query, subscription_ids)
        return rows[0] if rows else None
