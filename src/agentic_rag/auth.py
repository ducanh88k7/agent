"""Xác thực JWT và tạo Principal bất biến cho ranh giới HTTP."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Literal

import jwt
from fastapi import HTTPException, Request


class AuthConfigurationError(RuntimeError):
    """Cấu hình xác thực thiếu hoặc không an toàn; thông báo không chứa secret."""


@dataclass(frozen=True)
class Principal:
    """Danh tính đã xác thực; role/permission sẽ được bổ sung trong M1-002."""

    user_id: str
    issuer: str | None
    auth_method: Literal["jwt", "dev_header"]
    roles: tuple[str, ...] = ()
    permissions: frozenset[str] = frozenset()


@dataclass(frozen=True)
class AuthSettings:
    mode: str
    app_env: str | None
    secret: str | None = field(default=None, repr=False)
    issuer: str | None = None
    audience: str | None = None

    @classmethod
    def from_env(cls) -> "AuthSettings":
        mode = (os.getenv("AUTH_MODE") or "jwt").strip().lower()
        app_env = os.getenv("APP_ENV")
        return cls(
            mode=mode,
            app_env=app_env.strip().lower() if app_env and app_env.strip() else None,
            secret=os.getenv("AUTH_SECRET"),
            issuer=(os.getenv("AUTH_ISSUER") or "").strip() or None,
            audience=(os.getenv("AUTH_AUDIENCE") or "").strip() or None,
        )


_PLACEHOLDER_SECRETS = {
    "secret",
    "changeme",
    "change-me",
    "change_me",
    "replace-me",
    "replace_me",
    "your-secret",
    "your_secret",
    "example",
}


def validate_auth_settings(settings: AuthSettings) -> None:
    """Validate auth config before serving, without echoing configured values."""
    if settings.mode not in {"jwt", "dev_header"}:
        raise AuthConfigurationError("AUTH_MODE must be either 'jwt' or 'dev_header'.")

    if settings.mode == "dev_header":
        if settings.app_env not in {"development", "test"}:
            raise AuthConfigurationError(
                "AUTH_MODE=dev_header is only allowed when APP_ENV is development or test."
            )
        return

    if not settings.secret or not settings.secret.strip() or settings.secret != settings.secret.strip():
        raise AuthConfigurationError("AUTH_SECRET is required when AUTH_MODE=jwt.")
    secret_bytes = settings.secret.encode("utf-8")
    frequencies = {char: settings.secret.count(char) / len(settings.secret) for char in set(settings.secret)}
    entropy = -sum(probability * math.log2(probability) for probability in frequencies.values())
    if (
        len(secret_bytes) < 32
        or settings.secret.lower() in _PLACEHOLDER_SECRETS
        or len(frequencies) < 16
        or entropy < 3.5
    ):
        raise AuthConfigurationError(
            "AUTH_SECRET must be a non-placeholder value of at least 32 UTF-8 bytes with sufficient character diversity."
        )
    if not settings.issuer:
        raise AuthConfigurationError("AUTH_ISSUER is required when AUTH_MODE=jwt.")
    if not settings.audience:
        raise AuthConfigurationError("AUTH_AUDIENCE is required when AUTH_MODE=jwt.")


def _valid_numeric_date(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _jwt_principal(token: str, settings: AuthSettings) -> Principal:
    assert settings.secret and settings.issuer and settings.audience
    try:
        claims = jwt.decode(
            token,
            settings.secret,
            algorithms=["HS256"],
            issuer=settings.issuer,
            audience=settings.audience,
            options={
                "require": ["exp", "iss", "aud", "sub"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iss": True,
                "verify_aud": True,
                "verify_nbf": True,
                "verify_iat": True,
            },
        )
        subject = claims.get("sub")
        audience = claims.get("aud")
        issuer = claims.get("iss")
        if not isinstance(subject, str) or not subject or subject.strip() != subject:
            raise jwt.InvalidTokenError("invalid subject")
        if not isinstance(issuer, str) or not issuer:
            raise jwt.InvalidTokenError("invalid issuer claim")
        if isinstance(audience, str):
            audience_valid = bool(audience)
        elif isinstance(audience, list):
            audience_valid = bool(audience) and all(
                isinstance(item, str) and bool(item) for item in audience
            )
        else:
            audience_valid = False
        if not audience_valid:
            raise jwt.InvalidTokenError("invalid audience claim")
        if not _valid_numeric_date(claims.get("exp")):
            raise jwt.InvalidTokenError("invalid expiration claim")
        for time_claim in ("iat", "nbf"):
            if time_claim in claims and not _valid_numeric_date(claims[time_claim]):
                raise jwt.InvalidTokenError("invalid time claim")
        return Principal(user_id=subject, issuer=issuer, auth_method="jwt")
    except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError):
        # Không đính exception/token vào HTTPException hoặc log.
        raise HTTPException(401, "Token không hợp lệ hoặc đã hết hạn.") from None


def authenticate_request(request: Request, settings: AuthSettings | None = None) -> Principal:
    """Xác thực request; header identity thô không bao giờ thay thế JWT."""
    settings = settings or AuthSettings.from_env()
    try:
        validate_auth_settings(settings)
    except AuthConfigurationError as exc:
        raise HTTPException(503, str(exc)) from None

    user_header_present = "x-user-id" in request.headers
    authorization = request.headers.get("authorization")

    if settings.mode == "dev_header":
        if authorization is not None:
            raise HTTPException(400, "Chỉ sử dụng một phương thức xác thực trong dev_header mode.")
        user_id = request.headers.get("x-user-id", "").strip()
        if not user_id:
            raise HTTPException(401, "Cần X-User-Id trong dev_header mode.")
        return Principal(user_id=user_id, issuer=None, auth_method="dev_header")

    if not authorization:
        raise HTTPException(401, "Cần Bearer token.")
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "Cần Bearer token hợp lệ.")

    principal = _jwt_principal(parts[1], settings)
    if user_header_present:
        raise HTTPException(400, "Không chấp nhận X-User-Id cùng với Bearer token.")
    return principal
