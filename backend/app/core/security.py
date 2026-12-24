"""Cryptographic helpers for password hashing, JWT access tokens, refresh tokens, and CSRF."""

import hashlib
import hmac
import secrets
import uuid
from datetime import UTC, datetime, timedelta

import jwt
from jwt import InvalidTokenError as PyJWTInvalidTokenError
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import Settings

_password_hasher = PasswordHash((Argon2Hasher(),))
# Precomputed dummy hash prevents timing side channels when an email does not exist.
_DUMMY_PASSWORD_HASH = _password_hasher.hash("opspilot-constant-time-dummy-password")


class TokenValidationError(Exception):
    """Raised when an access token is missing, malformed, expired, or invalid."""


def validate_auth_secrets(settings: Settings) -> None:
    """Ensure separate, high-entropy signing secrets are configured."""
    if len(settings.auth_jwt_secret_key) < 32:
        raise RuntimeError(
            "AUTH_JWT_SECRET_KEY must be configured with at least 32 characters."
        )
    if len(settings.auth_csrf_secret_key) < 32:
        raise RuntimeError(
            "AUTH_CSRF_SECRET_KEY must be configured with at least 32 characters."
        )
    if hmac.compare_digest(settings.auth_jwt_secret_key, settings.auth_csrf_secret_key):
        raise RuntimeError("AUTH_JWT_SECRET_KEY and AUTH_CSRF_SECRET_KEY must be distinct.")


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    return _password_hasher.verify(plain_password, password_hash)


def verify_dummy_password(plain_password: str) -> None:
    """Run constant-time Argon2 verification against a dummy hash for unknown emails."""
    _password_hasher.verify(plain_password, _DUMMY_PASSWORD_HASH)


def create_access_token(user_id: uuid.UUID, settings: Settings) -> str:
    """Mint a short-lived HS256 JWT access token with issuer, audience, and type claims."""
    validate_auth_secrets(settings)
    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=settings.auth_access_token_expire_minutes)
    payload = {
        "sub": str(user_id),
        "jti": str(uuid.uuid4()),
        "type": "access",
        "iss": settings.auth_jwt_issuer,
        "aud": settings.auth_jwt_audience,
        "iat": now,
        "exp": expires_at,
    }
    return jwt.encode(
        payload,
        settings.auth_jwt_secret_key,
        algorithm=settings.auth_jwt_algorithm,
    )


def decode_access_token(token: str, settings: Settings) -> uuid.UUID:
    """Decode and strictly validate an access JWT, returning the subject user UUID."""
    validate_auth_secrets(settings)
    try:
        payload = jwt.decode(
            token,
            settings.auth_jwt_secret_key,
            algorithms=[settings.auth_jwt_algorithm],
            issuer=settings.auth_jwt_issuer,
            audience=settings.auth_jwt_audience,
            options={"require": ["sub", "jti", "type", "iss", "aud", "iat", "exp"]},
        )
    except PyJWTInvalidTokenError as exc:
        raise TokenValidationError("Invalid or expired access token.") from exc

    if payload.get("type") != "access":
        raise TokenValidationError("Unexpected token type.")

    subject = payload.get("sub")
    if not isinstance(subject, str):
        raise TokenValidationError("Missing subject claim.")

    try:
        return uuid.UUID(subject)
    except ValueError as exc:
        raise TokenValidationError("Malformed subject UUID.") from exc


def generate_refresh_token() -> str:
    """Generate a high-entropy opaque refresh token."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str) -> str:
    """Hash a raw refresh token using SHA-256 before database persistence."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


MCP_TOKEN_PREFIX = "opmcp_"


def generate_mcp_token() -> tuple[str, str]:
    """Generate a high-entropy read-only project MCP token and its safe public prefix."""
    raw = f"{MCP_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    return raw, raw[:14]


def hash_mcp_token(raw_token: str) -> str:
    """Hash a raw personal MCP token using SHA-256 before database persistence."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_csrf_token(settings: Settings) -> str:
    """Generate an HMAC-signed CSRF token for the double-submit cookie pattern."""
    validate_auth_secrets(settings)
    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(
        settings.auth_csrf_secret_key.encode("utf-8"),
        nonce.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{nonce}.{signature}"


def verify_csrf_tokens(
    cookie_token: str | None,
    header_token: str | None,
    settings: Settings,
) -> bool:
    """Verify matching cookie and header CSRF tokens and validate the HMAC signature."""
    validate_auth_secrets(settings)
    if not cookie_token or not header_token:
        return False
    if not hmac.compare_digest(cookie_token, header_token):
        return False
    if "." not in cookie_token:
        return False

    nonce, provided_sig = cookie_token.split(".", 1)
    if not nonce or not provided_sig:
        return False

    expected_sig = hmac.new(
        settings.auth_csrf_secret_key.encode("utf-8"),
        nonce.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_sig, provided_sig)
