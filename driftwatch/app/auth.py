from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient

from app.config import settings


_bearer_scheme = HTTPBearer(auto_error=False)
_ROLE_ORDER = {"viewer": 1, "developer": 2, "admin": 3}


@dataclass(frozen=True)
class AuthenticatedUser:
    object_id: str
    username: str
    name: str
    roles: frozenset[str]
    access_token: str


@lru_cache(maxsize=1)
def _jwks_client() -> PyJWKClient:
    return PyJWKClient(
        f"https://login.microsoftonline.com/{settings.entra_tenant_id}/discovery/v2.0/keys"
    )


def _decode_access_token(token: str) -> dict[str, Any]:
    if not settings.entra_tenant_id or not settings.entra_api_client_id:
        raise HTTPException(
            status_code=503,
            detail="Microsoft Entra authentication is not configured",
        )

    issuer = (
        f"https://login.microsoftonline.com/{settings.entra_tenant_id}/v2.0"
    )
    try:
        signing_key = _jwks_client().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=settings.entra_api_client_id,
            issuer=issuer,
            options={"require": ["exp", "iss", "aud"]},
        )
    except (jwt.PyJWTError, jwt.PyJWKClientError) as exc:
        raise HTTPException(status_code=401, detail="Invalid access token") from exc
    except OSError as exc:
        raise HTTPException(
            status_code=401, detail="Unable to validate access token"
        ) from exc
    return claims


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.casefold() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="A bearer access token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    claims = _decode_access_token(credentials.credentials)
    scopes = claims.get("scp")
    expected_scope = settings.entra_api_scope.rsplit("/", 1)[-1]
    client_id = claims.get("azp") or claims.get("appid")
    if (
        not isinstance(scopes, str)
        or expected_scope not in scopes.split()
        or not isinstance(client_id, str)
        or client_id.casefold() != settings.entra_spa_client_id.casefold()
    ):
        raise HTTPException(status_code=401, detail="Access token is not authorized for this app")

    roles = claims.get("roles", [])
    if not isinstance(roles, list):
        raise HTTPException(status_code=403, detail="No application role is assigned")
    normalized_roles = frozenset(
        role.casefold() for role in roles if isinstance(role, str)
    )
    return AuthenticatedUser(
        object_id=str(claims.get("oid") or claims.get("sub") or ""),
        username=str(claims.get("preferred_username") or ""),
        name=str(claims.get("name") or claims.get("preferred_username") or ""),
        roles=normalized_roles,
        access_token=credentials.credentials,
    )


def require_roles(*allowed_roles: str) -> Callable[..., AuthenticatedUser]:
    allowed = frozenset(role.casefold() for role in allowed_roles)
    if not allowed or not allowed.issubset(_ROLE_ORDER):
        raise ValueError("Access checks require one or more known app roles")

    def dependency(
        user: AuthenticatedUser = Depends(get_current_user),
    ) -> AuthenticatedUser:
        if user.roles.isdisjoint(allowed):
            raise HTTPException(status_code=403, detail="Insufficient application role")
        return user

    return dependency
