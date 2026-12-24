from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import app.auth as auth
import app.main as main
from app.auth import AuthenticatedUser, require_roles


def test_access_token_requires_valid_signature_audience_and_tenant(monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    monkeypatch.setattr(auth.settings, "entra_tenant_id", "tenant-id")
    monkeypatch.setattr(auth.settings, "entra_api_client_id", "api-client-id")
    monkeypatch.setattr(
        auth,
        "_jwks_client",
        lambda: SimpleNamespace(
            get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public_key)
        ),
    )
    claims = {
        "iss": "https://login.microsoftonline.com/tenant-id/v2.0",
        "aud": "api-client-id",
        "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
        "roles": ["Viewer"],
    }
    valid_token = jwt.encode(claims, private_key, algorithm="RS256")

    assert auth._decode_access_token(valid_token)["roles"] == ["Viewer"]

    bad_audience = jwt.encode(
        {**claims, "aud": "another-api"}, private_key, algorithm="RS256"
    )
    with pytest.raises(HTTPException) as error:
        auth._decode_access_token(bad_audience)
    assert error.value.status_code == 401


def test_role_dependencies_enforce_minimum_access_level():
    developer = AuthenticatedUser("id", "dev@example.com", "Developer", frozenset({"developer"}), "token")
    viewer = AuthenticatedUser("id", "view@example.com", "Viewer", frozenset({"viewer"}), "token")

    assert require_roles("Developer", "Admin")(user=developer) is developer
    with pytest.raises(HTTPException) as error:
        require_roles("Developer", "Admin")(user=viewer)
    assert error.value.status_code == 403


def test_api_routes_are_guarded_by_expected_role_dependencies():
    viewer = AuthenticatedUser("id", "view@example.com", "Viewer", frozenset({"viewer"}), "token")
    developer = AuthenticatedUser("id", "dev@example.com", "Developer", frozenset({"developer"}), "token")
    admin = AuthenticatedUser("id", "admin@example.com", "Admin", frozenset({"admin"}), "token")
    routes = {
        (method, route.path): route
        for route in main.app.routes
        for method in getattr(route, "methods", set())
    }

    dashboard_check = routes[("GET", "/api/dashboard")].dependant.dependencies[0].call
    assert dashboard_check is auth.get_current_user
    patch_check = routes[("PATCH", "/api/alerts/{event_id}")].dependant.dependencies[0].call
    delete_check = routes[("DELETE", "/api/alerts")].dependant.dependencies[0].call
    assert patch_check(user=developer) is developer
    assert delete_check(user=admin) is admin
    with pytest.raises(HTTPException) as error:
        patch_check(user=viewer)
    assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        delete_check(user=developer)
    assert error.value.status_code == 403


def test_missing_bearer_token_is_rejected():
    with pytest.raises(HTTPException) as error:
        auth.get_current_user(credentials=None)
    assert error.value.status_code == 401


def test_any_authenticated_tenant_user_can_sign_in_without_an_app_role(monkeypatch):
    monkeypatch.setattr(auth.settings, "entra_api_scope", "api://api-id/access_as_user")
    monkeypatch.setattr(auth.settings, "entra_spa_client_id", "spa-id")
    monkeypatch.setattr(auth, "_decode_access_token", lambda _token: {
        "scp": "access_as_user",
        "azp": "spa-id",
        "oid": "user-object-id",
        "preferred_username": "user@example.com",
    })

    user = auth.get_current_user(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials="user-token")
    )

    assert user.roles == frozenset()
    assert user.access_token == "user-token"
    assert user.object_id == "user-object-id"
