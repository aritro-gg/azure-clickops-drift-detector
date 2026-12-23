import logging

from azure.core.exceptions import AzureError, ClientAuthenticationError
from azure.identity import OnBehalfOfCredential
from fastapi import HTTPException

from app.azure_client import AzureGraph
from app.auth import AuthenticatedUser
from app.config import settings


logger = logging.getLogger(__name__)
ACCESSIBLE_SCOPE_QUERY = """
Resources
| union ResourceContainers
| project id
| distinct id
"""


def get_accessible_resource_scopes(user: AuthenticatedUser) -> set[str]:
    if (
        not settings.entra_api_client_secret
        or not settings.subscription_ids
    ):
        raise HTTPException(
            status_code=503,
            detail="Delegated Azure access is not configured for this deployment",
        )

    credential = OnBehalfOfCredential(
        tenant_id=settings.entra_tenant_id,
        client_id=settings.entra_api_client_id,
        client_secret=settings.entra_api_client_secret,
        user_assertion=user.access_token,
    )
    graph: AzureGraph | None = None
    try:
        graph = AzureGraph(credential)
        rows = graph.query(
            ACCESSIBLE_SCOPE_QUERY,
            subscription_ids=settings.subscription_ids,
        )
    except (AzureError, ClientAuthenticationError, ValueError) as exc:
        logger.exception(
            "Could not evaluate Azure RBAC scopes for Entra user %s",
            user.object_id,
        )
        raise HTTPException(
            status_code=503,
            detail="Unable to evaluate your Azure permissions. Try again later.",
        ) from exc
    finally:
        if graph is not None:
            graph.close()
        else:
            credential.close()

    return {
        resource_id.rstrip("/").casefold()
        for row in rows
        if isinstance((resource_id := row.get("id")), str) and resource_id.strip("/")
    }
