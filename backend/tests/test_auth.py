"""Tests for authentication, Argon2id hashing, JWT, CSRF, refresh rotation, and rate limits."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import (
    TokenValidationError,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    validate_auth_secrets,
    verify_password,
)
from app.db.session import get_db
from app.main import create_app
from app.models import MembershipRole, RefreshToken, User

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"


def _build_auth_test_settings(**overrides: object) -> Settings:
    """Create isolated Settings with distinct high-entropy test secrets."""
    params: dict[str, object] = {
        "app_name": "OpsPilot Auth Test API",
        "app_env": "test",
        "log_level": "WARNING",
        "cors_origins": ["http://127.0.0.1:5173"],
        "auth_jwt_secret_key": TEST_JWT_SECRET,
        "auth_csrf_secret_key": TEST_CSRF_SECRET,
        "auth_access_token_expire_minutes": 15,
        "auth_refresh_token_expire_days": 7,
        "auth_refresh_grace_seconds": 10,
        "auth_cookie_secure": False,
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
    }
    params.update(overrides)
    return Settings(**params)  # type: ignore[arg-type]


@pytest.fixture
def auth_settings() -> Settings:
    """Provide default auth test settings."""
    return _build_auth_test_settings()


@pytest.fixture
def auth_client(db_session: Session, auth_settings: Settings) -> Iterator[TestClient]:
    """Provide a TestClient wired to the isolated PostgreSQL savepoint session."""
    app = create_app(settings=auth_settings)
    app.dependency_overrides[get_db] = lambda: db_session
    with TestClient(app) as client:
        yield client


def _fetch_csrf_token(client: TestClient) -> str:
    """Call /api/v1/auth/csrf and return the issued CSRF token."""
    resp = client.get("/api/v1/auth/csrf")
    assert resp.status_code == 200
    token = resp.json()["csrf_token"]
    assert isinstance(token, str) and "." in token
    return token


def test_argon2id_password_hashing_and_verification() -> None:
    """Argon2id hashes passwords uniquely and verifies correctly."""
    hashed = hash_password("StrongPass!2026")
    assert hashed.startswith("$argon2id$")
    assert hashed != "StrongPass!2026"
    assert verify_password("StrongPass!2026", hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_jwt_creation_and_strict_claim_validation(auth_settings: Settings) -> None:
    """Access JWT enforces signature, issuer, audience, type, and expiration."""
    user_id = uuid.uuid4()
    token = create_access_token(user_id, auth_settings)
    assert decode_access_token(token, auth_settings) == user_id

    # Wrong issuer rejected
    wrong_iss_token = jwt.encode(
        {
            "sub": str(user_id),
            "jti": str(uuid.uuid4()),
            "type": "access",
            "iss": "other-issuer",
            "aud": auth_settings.auth_jwt_audience,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    with pytest.raises(TokenValidationError):
        decode_access_token(wrong_iss_token, auth_settings)

    # Wrong audience rejected
    wrong_aud_token = jwt.encode(
        {
            "sub": str(user_id),
            "jti": str(uuid.uuid4()),
            "type": "access",
            "iss": auth_settings.auth_jwt_issuer,
            "aud": "wrong-audience",
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    with pytest.raises(TokenValidationError):
        decode_access_token(wrong_aud_token, auth_settings)

    # Wrong token type rejected
    wrong_type_token = jwt.encode(
        {
            "sub": str(user_id),
            "jti": str(uuid.uuid4()),
            "type": "refresh",
            "iss": auth_settings.auth_jwt_issuer,
            "aud": auth_settings.auth_jwt_audience,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    with pytest.raises(TokenValidationError):
        decode_access_token(wrong_type_token, auth_settings)

    # Expired token rejected
    expired_token = jwt.encode(
        {
            "sub": str(user_id),
            "jti": str(uuid.uuid4()),
            "type": "access",
            "iss": auth_settings.auth_jwt_issuer,
            "aud": auth_settings.auth_jwt_audience,
            "iat": datetime.now(UTC) - timedelta(minutes=20),
            "exp": datetime.now(UTC) - timedelta(minutes=1),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    with pytest.raises(TokenValidationError):
        decode_access_token(expired_token, auth_settings)

    # Identical JWT and CSRF secrets rejected
    same_secrets = _build_auth_test_settings(
        auth_jwt_secret_key=TEST_JWT_SECRET,
        auth_csrf_secret_key=TEST_JWT_SECRET,
    )
    with pytest.raises(RuntimeError):
        validate_auth_secrets(same_secrets)


def test_register_creates_user_org_owner_membership_and_cookies(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    """Registration creates user + default org + 'owner' membership and sets HttpOnly cookies."""
    csrf = _fetch_csrf_token(auth_client)
    resp = auth_client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "Alice@OpsPilot.example",
            "password": "StrongPassword!123",
            "full_name": "Alice Engineer",
            "organization_name": "Acme Labs",
        },
    )

    assert resp.status_code == 201
    data = resp.json()
    assert data["email"] == "alice@opspilot.example"
    assert data["full_name"] == "Alice Engineer"
    assert "password_hash" not in data
    assert "access_token" not in data
    assert "refresh_token" not in data
    assert len(data["organizations"]) == 1
    assert data["organizations"][0]["organization_name"] == "Acme Labs"
    assert data["organizations"][0]["role"] == MembershipRole.OWNER.value

    # Verify HttpOnly cookies were issued
    set_cookie_headers = resp.headers.get_list("set-cookie")
    joined_cookies = "\n".join(set_cookie_headers)
    assert "opspilot_access_token=" in joined_cookies
    assert "opspilot_refresh_token=" in joined_cookies
    assert "HttpOnly" in joined_cookies

    # Duplicate registration fails with 409
    csrf_after = auth_client.cookies.get("opspilot_csrf") or csrf
    dup_resp = auth_client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf_after},
        json={
            "email": "alice@opspilot.example",
            "password": "StrongPassword!123",
            "full_name": "Alice Two",
        },
    )
    assert dup_resp.status_code == 409

    # Stored refresh token is hashed (never plaintext)
    tokens = db_session.scalars(select(RefreshToken)).all()
    assert len(tokens) == 1
    raw_refresh = auth_client.cookies.get("opspilot_refresh_token")
    assert raw_refresh is not None
    assert tokens[0].token_hash == hash_refresh_token(raw_refresh)


def test_csrf_protection_enforced_on_all_auth_mutations(auth_client: TestClient) -> None:
    """Missing, mismatched, or forged CSRF tokens are rejected with 403."""
    no_csrf = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "nocsrf@opspilot.example",
            "password": "StrongPassword!123",
            "full_name": "No CSRF",
        },
    )
    assert no_csrf.status_code == 403

    csrf = _fetch_csrf_token(auth_client)
    mismatch = auth_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": "wrong-token"},
        json={"email": "nobody@opspilot.example", "password": "Password123!"},
    )
    assert mismatch.status_code == 403

    # Forged cookie + matching header (invalid HMAC signature) rejected
    auth_client.cookies.set("opspilot_csrf", "forged.signature")
    forged = auth_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": "forged.signature"},
        json={"email": "nobody@opspilot.example", "password": "Password123!"},
    )
    assert forged.status_code == 403
    assert csrf != "forged.signature"


def test_login_me_and_protected_dependency(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    """Login authenticates, /me returns current user, and inactive/unauth requests fail."""
    # Unauthenticated /me fails
    assert auth_client.get("/api/v1/auth/me").status_code == 401

    csrf = _fetch_csrf_token(auth_client)
    reg = auth_client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "bob@opspilot.example",
            "password": "StrongPassword!123",
            "full_name": "Bob Builder",
        },
    )
    assert reg.status_code == 201

    # Logout, then test wrong password and valid login
    csrf = auth_client.cookies.get("opspilot_csrf") or csrf
    logout_resp = auth_client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout_resp.status_code == 200
    assert auth_client.get("/api/v1/auth/me").status_code == 401

    csrf = _fetch_csrf_token(auth_client)
    bad_login = auth_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": "bob@opspilot.example", "password": "WrongPassword!"},
    )
    assert bad_login.status_code == 401

    ok_login = auth_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": "bob@opspilot.example", "password": "StrongPassword!123"},
    )
    assert ok_login.status_code == 200

    me = auth_client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "bob@opspilot.example"
    assert me.json()["organizations"][0]["role"] == "owner"

    # Deactivating user blocks /me and login
    user = db_session.scalar(select(User).where(User.email == "bob@opspilot.example"))
    assert user is not None
    user.is_active = False
    db_session.commit()

    assert auth_client.get("/api/v1/auth/me").status_code == 403
    csrf = auth_client.cookies.get("opspilot_csrf") or _fetch_csrf_token(auth_client)
    inactive_login = auth_client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": "bob@opspilot.example", "password": "StrongPassword!123"},
    )
    assert inactive_login.status_code == 403


def test_refresh_rotation_and_reuse_detection(
    auth_client: TestClient,
    db_session: Session,
) -> None:
    """Rotating refresh tokens works, and replaying an old token revokes the entire family."""
    csrf = _fetch_csrf_token(auth_client)
    reg = auth_client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "rotate@opspilot.example",
            "password": "StrongPassword!123",
            "full_name": "Rotate User",
        },
    )
    assert reg.status_code == 201

    rt1 = auth_client.cookies.get("opspilot_refresh_token")
    csrf = auth_client.cookies.get("opspilot_csrf") or csrf
    assert rt1 is not None

    # Rotate rt1 -> rt2
    refresh_resp = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert refresh_resp.status_code == 200
    rt2 = auth_client.cookies.get("opspilot_refresh_token")
    assert rt2 is not None and rt2 != rt1

    # Simulate rt1 being replayed AFTER the concurrent refresh grace window expired
    rt1_record = db_session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(rt1))
    )
    assert rt1_record is not None
    rt1_record.revoked_at = datetime.now(UTC) - timedelta(seconds=60)
    db_session.commit()

    # Attacker replays rt1 -> triggers reuse detection & revokes rt2's family
    auth_client.cookies.set(
        "opspilot_refresh_token",
        rt1,
        domain="testserver.local",
        path="/api/v1/auth",
    )
    reuse_resp = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert reuse_resp.status_code == 401

    # Legitimate rt2 is now also revoked!
    auth_client.cookies.set(
        "opspilot_refresh_token",
        rt2,
        domain="testserver.local",
        path="/api/v1/auth",
    )
    blocked_rt2 = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert blocked_rt2.status_code == 401


def test_concurrent_multi_tab_refresh_within_grace_window(
    auth_client: TestClient,
) -> None:
    """Simultaneous refresh calls within grace window succeed without revoking token family."""
    csrf = _fetch_csrf_token(auth_client)
    reg = auth_client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": "tabs@opspilot.example",
            "password": "StrongPassword!123",
            "full_name": "Multi Tab",
        },
    )
    assert reg.status_code == 201

    rt1 = auth_client.cookies.get("opspilot_refresh_token")
    csrf = auth_client.cookies.get("opspilot_csrf") or csrf
    assert rt1 is not None

    # Tab 1 refreshes first -> rotates rt1 to rt2
    tab1 = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert tab1.status_code == 200
    rt2 = auth_client.cookies.get("opspilot_refresh_token")
    assert rt2 is not None and rt2 != rt1

    # Tab 2 was in flight with rt1 within the 10s grace window
    auth_client.cookies.set(
        "opspilot_refresh_token",
        rt1,
        domain="testserver.local",
        path="/api/v1/auth",
    )
    tab2 = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert tab2.status_code == 200
    # Grace hit issues access token without overwriting rt2
    tab2_cookies = "\n".join(tab2.headers.get_list("set-cookie"))
    assert "opspilot_access_token=" in tab2_cookies
    assert "opspilot_refresh_token=" not in tab2_cookies

    # rt2 remains valid for subsequent normal rotation
    auth_client.cookies.set(
        "opspilot_refresh_token",
        rt2,
        domain="testserver.local",
        path="/api/v1/auth",
    )
    next_refresh = auth_client.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert next_refresh.status_code == 200

    # After logout, replaying the just-revoked token is rejected even within 1s
    rt3 = next_refresh.cookies.get("opspilot_refresh_token")
    assert rt3 is not None
    logout_resp = auth_client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout_resp.status_code == 200
    csrf_after_logout = _fetch_csrf_token(auth_client)
    auth_client.cookies.set(
        "opspilot_refresh_token",
        rt3,
        domain="testserver.local",
        path="/api/v1/auth",
    )
    after_logout = auth_client.post(
        "/api/v1/auth/refresh",
        headers={"X-CSRF-Token": csrf_after_logout},
    )
    assert after_logout.status_code == 401


def test_redis_rate_limiting_on_login_and_register(db_session: Session) -> None:
    """Excessive login and registration requests return 429 Too Many Requests via local Redis."""
    base_settings = get_settings()
    rate_settings = _build_auth_test_settings(
        auth_rate_limit_enabled=True,
        auth_login_rate_limit=3,
        auth_register_rate_limit=2,
        auth_rate_limit_window_seconds=60,
        redis_host=base_settings.redis_host,
        redis_port=base_settings.redis_port,
        redis_db=15,
    )

    redis_client = Redis(
        host=rate_settings.redis_host,
        port=rate_settings.redis_port,
        db=15,
        decode_responses=True,
        socket_connect_timeout=2,
    )
    redis_client.flushdb()

    app = create_app(settings=rate_settings)
    app.dependency_overrides[get_db] = lambda: db_session

    try:
        with TestClient(app) as client:
            csrf = _fetch_csrf_token(client)

            # Registration limit = 2
            for idx in range(2):
                resp = client.post(
                    "/api/v1/auth/register",
                    headers={"X-CSRF-Token": csrf},
                    json={
                        "email": f"rl{idx}@opspilot.example",
                        "password": "StrongPassword!123",
                        "full_name": f"Rate User {idx}",
                    },
                )
                assert resp.status_code == 201
                csrf = client.cookies.get("opspilot_csrf") or csrf

            blocked_reg = client.post(
                "/api/v1/auth/register",
                headers={"X-CSRF-Token": csrf},
                json={
                    "email": "rl2@opspilot.example",
                    "password": "StrongPassword!123",
                    "full_name": "Rate User 2",
                },
            )
            assert blocked_reg.status_code == 429
            assert "Retry-After" in blocked_reg.headers

            # Login limit = 3
            for _ in range(3):
                login_resp = client.post(
                    "/api/v1/auth/login",
                    headers={"X-CSRF-Token": csrf},
                    json={"email": "rl0@opspilot.example", "password": "WrongPassword!"},
                )
                assert login_resp.status_code == 401

            blocked_login = client.post(
                "/api/v1/auth/login",
                headers={"X-CSRF-Token": csrf},
                json={"email": "rl0@opspilot.example", "password": "WrongPassword!"},
            )
            assert blocked_login.status_code == 429
            assert "Retry-After" in blocked_login.headers
    finally:
        redis_client.flushdb()
        redis_client.close()
