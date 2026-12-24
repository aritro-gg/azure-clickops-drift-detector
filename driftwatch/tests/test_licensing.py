from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

import app.licensing as licensing


def _keypair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return private_key, public_pem


def test_community_mode_when_public_key_not_configured():
    status = licensing.evaluate_license(license_key="", public_key_pem="")
    assert status.valid is True
    assert status.enforced is False
    assert status.mode == "community"


def test_valid_signed_license_with_matching_tenant():
    private_key, public_pem = _keypair()
    token = jwt.encode(
        {
            "customer": "Acme Corp",
            "plan": "Enterprise",
            "tenant_id": "tenant-123",
            "exp": datetime.now(timezone.utc) + timedelta(days=30),
        },
        private_key,
        algorithm="RS256",
    )

    status = licensing.evaluate_license(
        license_key=token,
        public_key_pem=public_pem.replace("\n", "\\n"),
        tenant_id="TENANT-123",
    )
    assert status.valid is True
    assert status.enforced is True
    assert status.mode == "licensed"
    assert status.customer == "Acme Corp"
    assert status.plan == "Enterprise"


def test_expired_wrong_tenant_and_missing_licenses_are_rejected(monkeypatch):
    private_key, public_pem = _keypair()
    expired = jwt.encode(
        {"exp": datetime.now(timezone.utc) - timedelta(minutes=1)},
        private_key,
        algorithm="RS256",
    )
    wrong_tenant = jwt.encode(
        {
            "tenant_id": "other-tenant",
            "exp": datetime.now(timezone.utc) + timedelta(days=5),
        },
        private_key,
        algorithm="RS256",
    )

    assert licensing.evaluate_license(license_key="", public_key_pem=public_pem).valid is False
    assert "expired" in (
        licensing.evaluate_license(license_key=expired, public_key_pem=public_pem).reason or ""
    ).lower()
    assert licensing.evaluate_license(
        license_key=wrong_tenant,
        public_key_pem=public_pem,
        tenant_id="expected-tenant",
    ).valid is False

    monkeypatch.setattr(licensing.settings, "license_public_key", public_pem)
    monkeypatch.setattr(licensing.settings, "license_key", expired)
    with pytest.raises(HTTPException) as exc:
        licensing.require_valid_license()
    assert exc.value.status_code == 402
