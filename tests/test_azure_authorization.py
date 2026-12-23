import pytest
from fastapi import HTTPException

import app.azure_authorization as azure_authorization
from app.auth import AuthenticatedUser


def test_visible_resource_scopes_use_the_signed_in_users_token(monkeypatch):
    captured = {}

    class Credential:
        def __init__(self, **kwargs):
            captured["credential"] = kwargs

        def close(self):
            captured["credential_closed"] = True

    class Graph:
        def __init__(self, credential):
            captured["graph_credential"] = credential

        def query(self, query, subscription_ids):
            captured["query"] = query
            captured["subscriptions"] = subscription_ids
            return [
                {"id": "/subscriptions/sub/resourceGroups/rg1"},
                {"id": "/subscriptions/sub/resourceGroups/rg1/providers/Microsoft.Compute/virtualMachines/vm"},
                {"id": None},
            ]

        def close(self):
            captured["graph_closed"] = True

    monkeypatch.setattr(azure_authorization, "OnBehalfOfCredential", Credential)
    monkeypatch.setattr(azure_authorization, "AzureGraph", Graph)
    monkeypatch.setattr(azure_authorization.settings, "entra_tenant_id", "tenant-id")
    monkeypatch.setattr(azure_authorization.settings, "entra_api_client_id", "api-id")
    monkeypatch.setattr(azure_authorization.settings, "entra_api_client_secret", "app-secret")
    monkeypatch.setattr(azure_authorization.settings, "azure_subscription_ids", "sub")
    user = AuthenticatedUser("oid", "person@example.com", "Person", frozenset(), "delegated-token")

    scopes = azure_authorization.get_accessible_resource_scopes(user)

    assert captured["credential"] == {
        "tenant_id": "tenant-id",
        "client_id": "api-id",
        "client_secret": "app-secret",
        "user_assertion": "delegated-token",
    }
    assert captured["subscriptions"] == ["sub"]
    assert "Resources\n| union ResourceContainers" in captured["query"]
    assert scopes == {
        "/subscriptions/sub/resourcegroups/rg1",
        "/subscriptions/sub/resourcegroups/rg1/providers/microsoft.compute/virtualmachines/vm",
    }
    assert captured["graph_closed"]


def test_missing_obo_configuration_fails_closed(monkeypatch):
    monkeypatch.setattr(azure_authorization.settings, "entra_api_client_secret", "")
    monkeypatch.setattr(azure_authorization.settings, "azure_subscription_ids", "")
    user = AuthenticatedUser("oid", "person@example.com", "Person", frozenset(), "delegated-token")

    with pytest.raises(HTTPException) as error:
        azure_authorization.get_accessible_resource_scopes(user)

    assert error.value.status_code == 503


def test_resource_graph_failure_does_not_fall_back_to_app_permissions(monkeypatch):
    class Credential:
        def __init__(self, **_kwargs):
            pass

        def close(self):
            return None

    class Graph:
        def __init__(self, _credential):
            pass

        def query(self, *_args, **_kwargs):
            raise ValueError("delegated access unavailable")

        def close(self):
            return None

    monkeypatch.setattr(azure_authorization, "OnBehalfOfCredential", Credential)
    monkeypatch.setattr(azure_authorization, "AzureGraph", Graph)
    monkeypatch.setattr(azure_authorization.settings, "entra_tenant_id", "tenant-id")
    monkeypatch.setattr(azure_authorization.settings, "entra_api_client_id", "api-id")
    monkeypatch.setattr(azure_authorization.settings, "entra_api_client_secret", "app-secret")
    monkeypatch.setattr(azure_authorization.settings, "azure_subscription_ids", "sub")
    user = AuthenticatedUser("oid", "person@example.com", "Person", frozenset(), "delegated-token")

    with pytest.raises(HTTPException) as error:
        azure_authorization.get_accessible_resource_scopes(user)

    assert error.value.status_code == 503
