from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

import jwt
from fastapi import HTTPException

from app.config import settings


@dataclass(frozen=True)
class LicenseStatus:
    valid: bool
    enforced: bool
    mode: str
    customer: str | None = None
    plan: str | None = None
    tenant_id: str | None = None
    expires_at: str | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_pem(value: str) -> str:
    return value.strip().replace("\\n", "\n")


def evaluate_license(
    *,
    license_key: str | None = None,
    public_key_pem: str | None = None,
    tenant_id: str | None = None,
) -> LicenseStatus:
    effective_public_key = (
        settings.license_public_key if public_key_pem is None else public_key_pem
    ).strip()
    if not effective_public_key:
        return LicenseStatus(
            valid=True,
            enforced=False,
            mode="community",
            plan="Community",
        )

    effective_license_key = (
        settings.license_key if license_key is None else license_key
    ).strip()
    if not effective_license_key:
        return LicenseStatus(
            valid=False,
            enforced=True,
            mode="invalid",
            reason="LICENSE_KEY is required when LICENSE_PUBLIC_KEY is configured.",
        )

    expected_tenant = (
        settings.entra_tenant_id if tenant_id is None else tenant_id
    ).strip()
    try:
        claims = jwt.decode(
            effective_license_key,
            _normalize_pem(effective_public_key),
            algorithms=["RS256"],
            options={"require": ["exp"]},
        )
    except jwt.ExpiredSignatureError:
        return LicenseStatus(
            valid=False,
            enforced=True,
            mode="invalid",
            reason="License key has expired.",
        )
    except (jwt.PyJWTError, ValueError):
        return LicenseStatus(
            valid=False,
            enforced=True,
            mode="invalid",
            reason="License key signature or format is invalid.",
        )

    licensed_tenant = claims.get("tenant_id")
    if (
        licensed_tenant
        and expected_tenant
        and str(licensed_tenant).casefold() != expected_tenant.casefold()
    ):
        return LicenseStatus(
            valid=False,
            enforced=True,
            mode="invalid",
            tenant_id=str(licensed_tenant),
            reason="License key is not issued for this Entra tenant.",
        )

    exp_raw = claims.get("exp")
    expires_at = (
        datetime.fromtimestamp(int(exp_raw), tz=timezone.utc).isoformat()
        if isinstance(exp_raw, (int, float))
        else None
    )
    return LicenseStatus(
        valid=True,
        enforced=True,
        mode="licensed",
        customer=str(claims["customer"]) if claims.get("customer") else None,
        plan=str(claims["plan"]) if claims.get("plan") else "Enterprise",
        tenant_id=str(licensed_tenant) if licensed_tenant else None,
        expires_at=expires_at,
    )


def require_valid_license() -> LicenseStatus:
    status = evaluate_license()
    if not status.valid:
        raise HTTPException(
            status_code=402,
            detail=status.reason or "A valid enterprise license is required.",
        )
    return status
