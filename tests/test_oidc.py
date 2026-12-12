from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import oidc
from app.config import settings
from app.errors import AppError


@pytest.fixture
def identity(monkeypatch):
    cfg = settings()
    monkeypatch.setattr(cfg, "google_client_id", "test-client")
    monkeypatch.setattr(cfg, "google_client_secret", "test-secret")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        oidc,
        "jwks",
        lambda: SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(key=key.public_key())),
    )
    claims = {
        "sub": "subject",
        "email": "person@example.com",
        "email_verified": True,
        "nonce": "nonce",
        "iss": "https://accounts.google.com",
        "aud": "test-client",
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(minutes=5),
    }
    return key, claims


def test_google_identity_requires_correct_nonce_and_verified_email(identity):
    key, claims = identity
    assert oidc.verify_identity(jwt.encode(claims, key, algorithm="RS256"), "nonce")["sub"] == "subject"
    with pytest.raises(AppError):
        oidc.verify_identity(jwt.encode(claims, key, algorithm="RS256"), "wrong")
    claims["email_verified"] = False
    with pytest.raises(AppError):
        oidc.verify_identity(jwt.encode(claims, key, algorithm="RS256"), "nonce")


@pytest.mark.parametrize(
    "field,value", [("aud", "wrong-client"), ("iss", "https://attacker.example"), ("azp", "wrong-client")]
)
def test_google_claim_boundaries(identity, field, value):
    key, claims = identity
    claims[field] = value
    with pytest.raises(AppError):
        oidc.verify_identity(jwt.encode(claims, key, algorithm="RS256"), "nonce")
