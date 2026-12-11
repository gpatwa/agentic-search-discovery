"""Sign-up protection: the OIDC verifier, the three sign-up modes, one account per sign-in, and rate limits."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.accounts import AccountExists, SqliteAccountStore
from app.config import DiscoverySettings, Environment, settings_from_env
from app.routes import catalog
from app.security import AuthError, rate_limit
from app.security.signup_identity import SignupIdentityVerifier

ISS = "https://idp.example.test/realm"
AUD = "catalogue-signup"
NOW = float(int(time.time()))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Keys:
    def __init__(self, kid: str) -> None:
        self.kid = kid
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.private_pem = private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        self.public_pem = private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        numbers = private.public_key().public_numbers()
        self.jwk = {
            "kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256",
            "n": _b64(numbers.n.to_bytes(256, "big")), "e": _b64(numbers.e.to_bytes(3, "big")),
        }

    def token(self, **over) -> str:
        claims = {
            "iss": ISS, "aud": AUD, "sub": "user-1", "email": "a@example.test", "email_verified": True,
            "iat": NOW, "exp": NOW + 3600,
        }
        claims.update(over)
        return jwt.encode(
            {k: v for k, v in claims.items() if v is not None}, self.private_pem, "RS256", headers={"kid": self.kid}
        )


KEYS = Keys("key-1")


class Jwks:
    def __init__(self, *keys: Keys) -> None:
        self.keys = list(keys)
        self.fail = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            return httpx.Response(500)
        return httpx.Response(200, json={"keys": [k.jwk for k in self.keys]})


def _verifier(jwks: Jwks | None = None, **kw) -> SignupIdentityVerifier:
    return SignupIdentityVerifier(
        ISS, AUD, "https://idp.example.test/keys", transport=httpx.MockTransport(jwks or Jwks(KEYS)), **kw
    )


def _refuses(verifier: SignupIdentityVerifier, token: str, status: int = 401) -> None:
    with pytest.raises(AuthError) as raised:
        verifier.verify(token)
    assert raised.value.status == status


# ---- the verifier -------------------------------------------------------------------------------------------


def test_a_valid_token_yields_issuer_and_subject_and_email() -> None:
    identity = _verifier().verify(KEYS.token())
    assert (identity.subject, identity.email) == (f"{ISS}|user-1", "a@example.test")


def test_an_id_token_with_an_at_hash_claim_is_accepted() -> None:
    # Keycloak's ID tokens carry at_hash; the API gets no access token to compare it with.
    identity = _verifier().verify(KEYS.token(at_hash="Zq0xHh9nQ4vR8K2m1wYb2g"))
    assert identity.subject == f"{ISS}|user-1"


@pytest.mark.parametrize(
    "over",
    [
        {"iss": "https://evil.test"}, {"aud": "other"}, {"exp": NOW - 3600}, {"exp": None}, {"sub": None}, {"sub": ""},
        {"aud": None}, {"iss": None}, {"nbf": NOW + 3600}, {"sub": 5}, {"iat": "yesterday"},
    ],
)
def test_bad_claims_are_refused(over: dict) -> None:
    _refuses(_verifier(), KEYS.token(**over))


def test_alg_none_and_hmac_with_the_public_key_are_refused() -> None:
    claims = _b64(json.dumps({"iss": ISS, "aud": AUD, "sub": "x", "exp": NOW + 600}).encode())
    none_header = _b64(json.dumps({"alg": "none", "kid": "key-1"}).encode())
    _refuses(_verifier(), f"{none_header}.{claims}.")
    hs_header = _b64(json.dumps({"alg": "HS256", "kid": "key-1"}).encode())
    signature = _b64(hmac.new(KEYS.public_pem, f"{hs_header}.{claims}".encode(), hashlib.sha256).digest())
    _refuses(_verifier(), f"{hs_header}.{claims}.{signature}")


def test_garbage_unknown_kid_and_forged_signature_are_refused() -> None:
    _refuses(_verifier(), "not-a-jwt")
    _refuses(_verifier(), Keys("other-kid").token())
    _refuses(_verifier(), Keys("key-1").token())  # same kid, different key


@pytest.mark.parametrize("over", [{"email_verified": False}, {"email_verified": None}, {"email_verified": "false"}])
def test_unverified_email_is_refused_unless_not_required(over: dict) -> None:
    _refuses(_verifier(), KEYS.token(**over))
    assert _verifier(require_email_verified=False).verify(KEYS.token(**over)).subject.endswith("|user-1")


def test_email_verified_may_be_the_string_true() -> None:
    assert _verifier().verify(KEYS.token(email_verified="true")).email == "a@example.test"


def test_required_scope() -> None:
    verifier = _verifier(required_scope="signup")
    _refuses(verifier, KEYS.token(scp="read"))
    _refuses(verifier, KEYS.token())
    assert verifier.verify(KEYS.token(scp="read signup")).subject


def test_unreachable_jwks_with_no_keys_is_503() -> None:
    jwks = Jwks(KEYS)
    jwks.fail = True
    _refuses(_verifier(jwks), KEYS.token(), status=503)


# ---- the route ----------------------------------------------------------------------------------------------


@pytest.fixture
def signup(tmp_path, monkeypatch):
    """A bare app with the catalogue router, a real account store and a verifier; yields (client, jwks)."""
    jwks = Jwks(KEYS)
    monkeypatch.setattr(catalog, "store", SqliteAccountStore(tmp_path / "accounts.db"))
    monkeypatch.setattr(catalog, "client", object())  # _store() only needs it to be set
    monkeypatch.setattr(catalog, "signup_mode", "verified")
    monkeypatch.setattr(catalog, "signup_verifier", _verifier(jwks))
    app = FastAPI()
    app.include_router(catalog.router)
    rate_limit.install(app)
    return TestClient(app), jwks


def _post(client: TestClient, token: str | None = None, name: str = "Acme"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/v1/accounts", json={"name": name}, headers=headers)


def test_off_is_404(signup, monkeypatch) -> None:
    client, _ = signup
    monkeypatch.setattr(catalog, "signup_mode", "off")
    assert _post(client, KEYS.token()).status_code == 404


def test_open_needs_no_token_and_stores_no_owner(signup, monkeypatch, tmp_path) -> None:
    client, _ = signup
    monkeypatch.setattr(catalog, "signup_mode", "open")
    assert _post(client).status_code == 201
    assert _post(client, name="Second").status_code == 201  # no owner, so no one-per-sign-in rule
    owners = sqlite3.connect(tmp_path / "accounts.db").execute("SELECT owner_subject FROM accounts").fetchall()
    assert owners == [(None,), (None,)]


def test_verified_without_or_with_a_bad_token_is_401(signup) -> None:
    client, _ = signup
    for response in (_post(client), _post(client, "garbage")):
        assert response.status_code == 401
        assert response.json() == {"detail": "authentication required"}
        assert response.headers["www-authenticate"] == "Bearer"


def test_verified_with_a_valid_token_creates_an_account_without_leaking_the_owner(signup) -> None:
    client, _ = signup
    response = _post(client, KEYS.token())
    assert response.status_code == 201
    assert response.json()["api_key"].startswith("dsk_")
    assert "owner" not in response.text and "user-1" not in response.text and "example.test" not in response.text


@pytest.mark.parametrize(
    "over",
    [{"iss": "https://evil.test"}, {"aud": "other"}, {"exp": NOW - 3600}, {"sub": None}, {"email_verified": False}],
)
def test_verified_refuses_bad_tokens(signup, over: dict) -> None:
    client, _ = signup
    assert _post(client, KEYS.token(**over)).status_code == 401


def test_same_sign_in_twice_is_409_and_different_sign_ins_get_their_own_account(signup) -> None:
    client, _ = signup
    assert _post(client, KEYS.token(sub="a")).status_code == 201
    again = _post(client, KEYS.token(sub="a"))
    assert (again.status_code, again.json()) == (409, {"detail": "an account already exists for this sign-in"})
    second = _post(client, KEYS.token(sub="b"))
    assert second.status_code == 201


def test_jwks_down_is_503(signup) -> None:
    client, jwks = signup
    jwks.fail = True
    response = _post(client, KEYS.token())
    assert (response.status_code, response.json()) == (503, {"detail": "authentication unavailable"})


# ---- rate limits --------------------------------------------------------------------------------------------


def test_signup_is_limited_per_ip_and_counts_refused_attempts(signup) -> None:
    client, _ = signup
    rate_limit.configure(signup="2/minute", key_create="20/hour", storage_uri="memory://")
    assert _post(client).status_code == 401  # refused, still counted
    assert _post(client, KEYS.token(sub="a")).status_code == 201
    limited = _post(client, KEYS.token(sub="b"))
    assert (limited.status_code, limited.json()) == (429, {"detail": "rate limit exceeded"})
    assert 1 <= int(limited.headers["retry-after"]) <= 60


def test_key_creation_is_limited_per_account(signup, monkeypatch) -> None:
    client, _ = signup
    monkeypatch.setattr(catalog, "signup_mode", "open")
    a = _post(client, name="A").json()["api_key"]
    b = _post(client, name="B").json()["api_key"]
    rate_limit.configure(signup="5/hour", key_create="2/minute", storage_uri="memory://")
    for _ in range(2):
        assert client.post("/v1/account/keys", headers={"X-API-Key": a}).status_code == 201
    over = client.post("/v1/account/keys", headers={"X-API-Key": a})
    assert over.status_code == 429 and "retry-after" in over.headers
    assert client.post("/v1/account/keys", headers={"X-API-Key": b}).status_code == 201
    assert client.post("/v1/account/keys", headers={"X-API-Key": "dsk_bad"}).status_code == 401  # not counted as a key


def test_a_new_key_does_not_reset_the_account_count(signup, monkeypatch) -> None:
    client, _ = signup
    monkeypatch.setattr(catalog, "signup_mode", "open")
    first = _post(client).json()["api_key"]
    rate_limit.configure(signup="5/hour", key_create="2/minute", storage_uri="memory://")
    second = client.post("/v1/account/keys", headers={"X-API-Key": first}).json()["api_key"]
    assert client.post("/v1/account/keys", headers={"X-API-Key": second}).status_code == 201
    assert client.post("/v1/account/keys", headers={"X-API-Key": second}).status_code == 429


def test_raw_api_keys_are_not_in_the_limiter_storage(signup, monkeypatch) -> None:
    client, _ = signup
    monkeypatch.setattr(catalog, "signup_mode", "open")
    key = _post(client).json()["api_key"]
    client.post("/v1/account/keys", headers={"X-API-Key": key})
    storage = rate_limit.limiter._storage  # noqa: SLF001
    assert not any(key in str(k) for k in storage.storage)


# ---- the store ----------------------------------------------------------------------------------------------


def test_duplicate_owner_raises_account_exists(tmp_path) -> None:
    store = SqliteAccountStore(tmp_path / "a.db")
    store.create_account("One", owner_subject="iss|1")
    with pytest.raises(AccountExists):
        store.create_account("Two", owner_subject="iss|1")
    store.create_account("Three", owner_subject="iss|2")
    store.create_account("No owner")
    store.create_account("No owner either")


def test_a_database_from_before_owner_subject_is_migrated(tmp_path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE accounts (account_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, "
        "vector_profile TEXT NOT NULL DEFAULT 'accurate');"
        "INSERT INTO accounts VALUES ('acct-old', 'Old', '2026-01-01T00:00:00+00:00', 'accurate');"
    )
    db.commit()
    db.close()
    store = SqliteAccountStore(path)
    assert store.get("acct-old") is not None
    store.create_account("New", owner_subject="iss|1")
    with pytest.raises(AccountExists):
        store.create_account("Again", owner_subject="iss|1")


# ---- settings -----------------------------------------------------------------------------------------------

_OIDC = {
    "signup_oidc_issuer": "https://idp.example.test/realm",
    "signup_oidc_audience": "aud",
    "signup_oidc_jwks_url": "https://idp.example.test/keys",
}


def test_defaults_and_env() -> None:
    default = DiscoverySettings()
    assert (default.signup_mode, default.signup_rate_limit, default.key_create_rate_limit) == ("off", "5/hour", "20/hour")
    assert default.rate_limit_storage_uri == "memory://" and default.signup_require_email_verified is True
    settings = settings_from_env(
        {
            "DISCOVERY_SIGNUP_MODE": "Verified",
            "DISCOVERY_SIGNUP_OIDC_ISSUER": _OIDC["signup_oidc_issuer"],
            "DISCOVERY_SIGNUP_OIDC_AUDIENCE": "aud",
            "DISCOVERY_SIGNUP_OIDC_JWKS_URL": _OIDC["signup_oidc_jwks_url"],
            "DISCOVERY_SIGNUP_REQUIRE_EMAIL_VERIFIED": "false",
            "DISCOVERY_SIGNUP_RATE_LIMIT": "3/minute",
            "DISCOVERY_RATE_LIMIT_STORAGE_URI": "redis://localhost:6379",
        }
    )
    assert settings.signup_mode == "verified" and settings.signup_require_email_verified is False
    assert (settings.signup_rate_limit, settings.rate_limit_storage_uri) == ("3/minute", "redis://localhost:6379")


def test_old_signup_enabled_setting_is_gone() -> None:
    with pytest.raises(ValueError):
        DiscoverySettings(signup_enabled=True)  # type: ignore[call-arg]


def test_verified_needs_issuer_audience_and_jwks_url() -> None:
    for missing in _OIDC:
        values = {k: v for k, v in _OIDC.items() if k != missing}
        with pytest.raises(ValueError, match="signup_mode=verified"):
            DiscoverySettings(signup_mode="verified", **values)
    assert DiscoverySettings(signup_mode="verified", **_OIDC).signup_mode == "verified"


_PROD_BASE = {"profile": "azure", "fake_provider": False, "auth_enabled": True, "tls_enabled": True, "audit_logging_enabled": True,
              "entra_tenant_id": "t", "entra_audience": "a", "entra_tenant_map": {"t": "tenant-01"}}


@pytest.mark.parametrize("environment", [Environment.STAGING, Environment.PRODUCTION])
def test_open_signup_is_refused_in_staging_and_production(environment) -> None:
    with pytest.raises(ValueError, match="use verified"):
        DiscoverySettings(environment=environment, signup_mode="open", **_PROD_BASE)
    assert DiscoverySettings(environment=environment, signup_mode="verified", **_OIDC, **_PROD_BASE)


@pytest.mark.parametrize("environment", [Environment.STAGING, Environment.PRODUCTION])
def test_http_oidc_urls_are_refused_in_staging_and_production(environment) -> None:
    for field in ("signup_oidc_jwks_url", "signup_oidc_issuer"):
        values = {**_OIDC, field: "http://idp.example.test/x"}
        with pytest.raises(ValueError, match="https"):
            DiscoverySettings(environment=environment, signup_mode="verified", **values, **_PROD_BASE)
    DiscoverySettings(signup_mode="verified", **{**_OIDC, "signup_oidc_jwks_url": "http://localhost:8080/keys"})


@pytest.mark.parametrize("field", ["signup_rate_limit", "key_create_rate_limit"])
def test_unparsable_limits_are_refused(field: str) -> None:
    for bad in ("lots", "5/fortnight", ""):
        with pytest.raises(ValueError):
            DiscoverySettings(**{field: bad})
    with pytest.raises(ValueError):
        rate_limit.configure(signup="lots", key_create="1/hour", storage_uri="memory://")
