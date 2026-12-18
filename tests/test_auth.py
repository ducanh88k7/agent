from types import SimpleNamespace
import logging

import jwt
import pytest
from fastapi.testclient import TestClient

import agentic_rag.app as api
from agentic_rag.auth import AuthConfigurationError, AuthSettings, Principal, validate_auth_settings
from agentic_rag.ratelimit import client_key


def _token(auth_env, omit=(), **claims):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    payload = {"sub": "SV001", "iss": auth_env["issuer"], "aud": auth_env["audience"],
               "iat": now, "exp": now + timedelta(minutes=5)}
    payload.update(claims)
    for key in omit:
        payload.pop(key, None)
    return jwt.encode(payload, auth_env["secret"], algorithm="HS256")


@pytest.mark.parametrize("claims", [
    {"sub": ""}, {"sub": 1}, {"sub": " SV001"},
    {"iss": "https://wrong.test"}, {"aud": "wrong-api"},
])
def test_rejects_invalid_required_claims(auth_env, claims):
    merged = {"sub": "SV001", "iss": auth_env["issuer"], "aud": auth_env["audience"]}
    merged.update(claims)
    token = _token(auth_env, **merged)
    c = TestClient(api.app)
    r = c.get("/pending", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


@pytest.mark.parametrize("missing", ["sub", "iss", "aud", "exp"])
def test_missing_required_claim_rejected(auth_env, missing):
    token = _token(auth_env, omit=(missing,))
    assert TestClient(api.app).get("/pending", headers={"Authorization": f"Bearer {token}"}).status_code == 401


@pytest.mark.parametrize("claim,value", [
    ("exp", "tomorrow"),
    ("exp", []),
    ("aud", 17),
    ("aud", ["campusops-test", 17]),
    ("aud", []),
    ("iat", "now"),
    ("iat", True),
    ("nbf", "later"),
    ("nbf", False),
])
def test_malformed_claim_types_are_rejected_by_http_boundary(auth_env, claim, value):
    token = _token(auth_env, **{claim: value})
    response = TestClient(api.app, raise_server_exceptions=False).get(
        "/pending", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401


def test_valid_jwt_authenticates_and_missing_token_does_not(auth_env):
    c = TestClient(api.app)
    assert c.get("/pending", headers={"Authorization": f"Bearer {_token(auth_env)}"}).status_code == 200
    assert c.get("/pending").status_code == 401


@pytest.mark.parametrize("token", ["not-a-jwt", "", "bad.signature.value"])
def test_bad_or_missing_signature_rejected_without_header_fallback(auth_env, token):
    c = TestClient(api.app)
    headers = {"X-User-Id": "SV999"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = c.get("/pending", headers=headers)
    assert r.status_code == 401
    assert "SV999" not in r.text
    if token:
        assert token not in r.text


def test_wrong_signature_rejected(auth_env):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    token = jwt.encode({"sub": "SV001", "iss": auth_env["issuer"], "aud": auth_env["audience"],
                        "iat": now, "exp": now + timedelta(minutes=2)}, "different-test-secret-01234567890123456789", algorithm="HS256")
    assert TestClient(api.app).get("/pending", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_invalid_token_response_and_logs_do_not_expose_token_or_secret(auth_env, caplog):
    token = _token(auth_env, exp="not-a-date")
    caplog.set_level(logging.DEBUG)
    response = TestClient(api.app, raise_server_exceptions=False).get(
        "/pending", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401
    assert token not in response.text
    assert auth_env["secret"] not in response.text
    assert token not in caplog.text
    assert auth_env["secret"] not in caplog.text


def test_expired_jwt_rejected(auth_env):
    from datetime import datetime, timedelta, timezone
    token = _token(auth_env, exp=datetime.now(timezone.utc) - timedelta(seconds=5))
    assert TestClient(api.app).get("/pending", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_non_hs256_algorithm_rejected(auth_env):
    token = jwt.encode({"sub": "SV001", "iss": auth_env["issuer"], "aud": auth_env["audience"]},
                       auth_env["secret"], algorithm="HS384")
    assert TestClient(api.app).get("/pending", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_valid_token_and_raw_identity_header_are_rejected_as_ambiguous(auth_env):
    token = _token(auth_env)
    r = TestClient(api.app).get("/pending", headers={"Authorization": f"Bearer {token}", "X-User-Id": "SV999"})
    assert r.status_code == 400


def test_api_key_cannot_authenticate_or_change_rate_limit_identity(auth_env):
    c = TestClient(api.app)
    assert c.get("/pending", headers={"X-Api-Key": "anything"}).status_code == 401
    req1 = SimpleNamespace(headers={"x-api-key": "a", "x-user-id": "SV001", "x-forwarded-for": "1.2.3.4"},
                           client=SimpleNamespace(host="10.0.0.4"))
    req2 = SimpleNamespace(headers={"x-api-key": "b", "x-user-id": "SV999", "x-forwarded-for": "9.8.7.6"},
                           client=SimpleNamespace(host="10.0.0.4"))
    assert client_key(req1) == client_key(req2) == "ip:10.0.0.4"


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_dev_header_allowed_only_in_dev_test(monkeypatch, app_env):
    monkeypatch.setenv("AUTH_MODE", "dev_header")
    monkeypatch.setenv("APP_ENV", app_env)
    monkeypatch.setenv("RBAC_ROLE_BINDINGS", '{"SV001":["student"]}')
    r = TestClient(api.app).get("/pending", headers={"X-User-Id": "SV001"})
    assert r.status_code == 200
    assert TestClient(api.app).get("/pending", headers={"X-User-Id": ""}).status_code == 401


@pytest.mark.parametrize("app_env", ["production", None])
def test_dev_header_fails_closed_outside_dev_test(monkeypatch, app_env):
    monkeypatch.setenv("AUTH_MODE", "dev_header")
    if app_env is None:
        monkeypatch.delenv("APP_ENV", raising=False)
    else:
        monkeypatch.setenv("APP_ENV", app_env)
    r = TestClient(api.app).get("/pending", headers={"X-User-Id": "SV001"})
    assert r.status_code == 503 and "APP_ENV" in r.text


@pytest.mark.parametrize("settings", [
    AuthSettings("jwt", "production", None, "issuer", "aud"),
    AuthSettings("jwt", "production", "short", "issuer", "aud"),
    AuthSettings("jwt", "production", "x" * 40, "issuer", "aud"),
    AuthSettings("jwt", "production", "unit-test-only-secret-not-for-production-0123456789", None, "aud"),
    AuthSettings("jwt", "production", "unit-test-only-secret-not-for-production-0123456789", "issuer", None),
])
def test_jwt_configuration_fails_closed(settings):
    with pytest.raises(AuthConfigurationError):
        validate_auth_settings(settings)


def test_principal_is_immutable():
    principal = Principal("SV001", "issuer", "jwt")
    with pytest.raises((AttributeError, TypeError)):
        principal.user_id = "SV002"


def test_invalid_jwt_configuration_fails_application_startup(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "jwt")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    monkeypatch.delenv("AUTH_ISSUER", raising=False)
    monkeypatch.delenv("AUTH_AUDIENCE", raising=False)
    with pytest.raises(AuthConfigurationError, match="AUTH_SECRET"):
        with TestClient(api.app):
            pass
