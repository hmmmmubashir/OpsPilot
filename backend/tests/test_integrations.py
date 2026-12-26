"""Comprehensive tests for two-stage GitHub App OAuth/PKCE, token cache, DB FKs, and errors."""

import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_github_client, get_github_redis_client
from app.core.config import Settings
from app.core.logging import redact_sensitive_text
from app.db.session import get_db
from app.integrations.github import (
    GitHubAppClient,
    GitHubInstallationRevokedError,
    GitHubInstallationSuspendedError,
    GitHubInsufficientPermissionsError,
    GitHubInvalidAppJWTError,
    GitHubNetworkError,
    GitHubPrimaryRateLimitError,
    GitHubPullRequestAlreadyExistsError,
    GitHubRefAlreadyExistsError,
    GitHubSecondaryRateLimitError,
    GitHubUnprocessableEntityError,
    GitHubUpstreamServerError,
    compute_pkce_s256_challenge,
)
from app.main import create_app
from app.models import (
    Integration,
    IntegrationStatus,
    Membership,
    MembershipRole,
    Organization,
    Project,
    Repository,
    User,
)
from app.services.github_token_service import GitHubTokenService

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"
TEST_ENCRYPTION_KEY_V1 = "v1:MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="


@pytest.fixture(scope="module")
def ephemeral_rsa_pem() -> tuple[str, str]:
    """Generate an isolated RSA private/public PEM keypair in memory for App JWT tests."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return priv_pem, pub_pem


@pytest.fixture
def redis_test_client() -> Iterator[Redis]:
    """Provide an isolated Redis DB 15 connection flushed before and after each test."""
    client = Redis(
        host="127.0.0.1",
        port=6379,
        db=15,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


def _build_github_settings(private_key_pem: str, **overrides: object) -> Settings:
    params: dict[str, object] = {
        "app_name": "OpsPilot Integration Test API",
        "app_env": "test",
        "log_level": "INFO",
        "cors_origins": ["http://127.0.0.1:5173"],
        "auth_jwt_secret_key": TEST_JWT_SECRET,
        "auth_csrf_secret_key": TEST_CSRF_SECRET,
        "auth_rate_limit_enabled": False,
        "redis_db": 15,
        "frontend_base_url": "http://127.0.0.1:5173",
        "github_app_id": "123456",
        "github_app_slug": "opspilot-test-app",
        "github_app_client_id": "Iv1.testclientid",
        "github_app_client_secret": "test-oauth-client-secret-value",
        "github_app_private_key": private_key_pem,
        "github_app_setup_url": (
            "http://127.0.0.1:8000/api/v1/integrations/github/installation-callback"
        ),
        "github_app_oauth_callback_url": (
            "http://127.0.0.1:8000/api/v1/integrations/github/oauth-callback"
        ),
        "integration_encryption_key": TEST_ENCRYPTION_KEY_V1,
    }
    params.update(overrides)
    return Settings(**params)  # type: ignore[arg-type]


def _make_client_and_user(
    db_session: Session,
    settings: Settings,
    redis_client: Redis,
    transport: httpx.BaseTransport,
    *,
    email: str = "owner@opspilot.example",
) -> tuple[TestClient, User, Organization, str]:
    app = create_app(settings=settings)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_github_redis_client] = lambda: redis_client
    app.dependency_overrides[get_github_client] = lambda: GitHubAppClient(
        settings=settings,
        transport=transport,
    )

    client = TestClient(app, follow_redirects=False)
    csrf_resp = client.get("/api/v1/auth/csrf")
    csrf = csrf_resp.json()["csrf_token"]
    reg_resp = client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": "Org Owner",
            "organization_name": f"Org-{uuid.uuid4().hex[:6]}",
        },
    )
    assert reg_resp.status_code == 201
    user_id = uuid.UUID(reg_resp.json()["id"])
    org_id = uuid.UUID(reg_resp.json()["organizations"][0]["organization_id"])
    user = db_session.get(User, user_id)
    org = db_session.get(Organization, org_id)
    assert user is not None and org is not None
    csrf = client.cookies.get("opspilot_csrf") or csrf
    return client, user, org, csrf


def test_database_composite_fk_constraints_and_set_null_disconnect(
    db_session: Session,
) -> None:
    """Repositories reject cross-org references and survive integration disconnect via SET NULL."""
    org_a = Organization(name="Org Alpha", slug=f"org-a-{uuid.uuid4().hex[:6]}")
    org_b = Organization(name="Org Beta", slug=f"org-b-{uuid.uuid4().hex[:6]}")
    db_session.add_all([org_a, org_b])
    db_session.flush()

    proj_a = Project(organization_id=org_a.id, name="Project A", slug="proj-a")
    db_session.add(proj_a)
    db_session.flush()

    integ_a1 = Integration(
        organization_id=org_a.id,
        installation_id=1001,
        external_account_id=501,
        external_account_login="alpha-gh",
        external_account_type="Organization",
        repository_selection="selected",
        permissions_json={"contents": "read", "metadata": "read"},
    )
    integ_a2 = Integration(
        organization_id=org_a.id,
        installation_id=1002,
        external_account_id=502,
        external_account_login="alpha-user-gh",
        external_account_type="User",
        repository_selection="all",
        permissions_json={"contents": "read", "metadata": "read"},
    )
    integ_b = Integration(
        organization_id=org_b.id,
        installation_id=2001,
        external_account_id=601,
        external_account_login="beta-gh",
        external_account_type="Organization",
        repository_selection="selected",
        permissions_json={"contents": "read", "metadata": "read"},
    )
    # Multiple distinct installations inside org_a succeed cleanly.
    db_session.add_all([integ_a1, integ_a2, integ_b])
    db_session.flush()

    # Cross-org composite FK attempt (org_a project pointing to org_b integration) must fail!
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            bad_repo = Repository(
                organization_id=org_a.id,
                project_id=proj_a.id,
                integration_id=integ_b.id,
                github_repo_id=9001,
                owner_name="beta",
                repo_name="secret-repo",
                full_name="beta/secret-repo",
                default_branch="main",
                is_private=True,
                html_url="https://github.com/beta/secret-repo",
            )
            db_session.add(bad_repo)
            db_session.flush()

    # Valid repository linked to org_a integration
    repo = Repository(
        organization_id=org_a.id,
        project_id=proj_a.id,
        integration_id=integ_a1.id,
        github_repo_id=777,
        owner_name="alpha",
        repo_name="service",
        full_name="alpha/service",
        default_branch="main",
        is_private=True,
        html_url="https://github.com/alpha/service",
    )
    db_session.add(repo)
    db_session.commit()

    # Deleting integ_a1 must preserve repo with organization_id intact and integration_id=None
    db_session.delete(integ_a1)
    db_session.commit()
    db_session.expire_all()

    refreshed_repo = db_session.get(Repository, repo.id)
    assert refreshed_repo is not None
    assert refreshed_repo.organization_id == org_a.id
    assert refreshed_repo.project_id == proj_a.id
    assert refreshed_repo.integration_id is None


def test_two_stage_github_app_pkce_flow_and_multi_installations(
    db_session: Session,
    redis_test_client: Redis,
    ephemeral_rsa_pem: tuple[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Tests Stage 1 install, Stage 2 PKCE verification, App JWT, and multi-installation."""
    priv_pem, pub_pem = ephemeral_rsa_pem
    settings = _build_github_settings(priv_pem)
    captured_verifiers: list[str] = []
    captured_auth_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            form = parse_qs(request.content.decode("utf-8"))
            assert form.get("client_id") == [settings.github_app_client_id]
            assert form.get("client_secret") == [settings.github_app_client_secret]
            assert form.get("redirect_uri") == [settings.github_app_oauth_callback_url]
            captured_verifiers.extend(form.get("code_verifier", []))
            return httpx.Response(200, json={"access_token": "ghu_ephemeral_user_token_xyz"})

        if request.url.path == "/user/installations":
            assert request.headers.get("Authorization") == "Bearer ghu_ephemeral_user_token_xyz"
            return httpx.Response(
                200,
                json={
                    "total_count": 2,
                    "installations": [
                        {
                            "id": 55501,
                            "account": {"id": 11, "login": "acme-gh", "type": "Organization"},
                        },
                        {
                            "id": 55502,
                            "account": {"id": 12, "login": "octocat", "type": "User"},
                        },
                    ],
                },
            )

        if request.url.path in ("/app/installations/55501", "/app/installations/55502"):
            auth_hdr = request.headers.get("Authorization", "")
            captured_auth_headers.append(auth_hdr)
            token_str = auth_hdr.removeprefix("Bearer ")
            decoded = jwt.decode(token_str, pub_pem, algorithms=["RS256"])
            assert decoded["iss"] == "123456"

            inst_id = int(request.url.path.rsplit("/", 1)[-1])
            login = "acme-gh" if inst_id == 55501 else "octocat"
            acc_type = "Organization" if inst_id == 55501 else "User"
            return httpx.Response(
                200,
                json={
                    "id": inst_id,
                    "app_id": 123456,
                    "account": {"id": inst_id - 55000, "login": login, "type": acc_type},
                    "repository_selection": "selected",
                    "permissions": {"contents": "read", "metadata": "read"},
                    "suspended_at": None,
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    transport = httpx.MockTransport(handler)
    caplog.set_level(logging.INFO)
    client, _user, org, csrf = _make_client_and_user(
        db_session,
        settings,
        redis_test_client,
        transport,
    )
    with client:
        for idx, inst_id in enumerate((55501, 55502)):
            # Stage 1 authorize
            auth_resp = client.post(
                f"/api/v1/organizations/{org.id}/integrations/github/authorize",
                headers={"X-CSRF-Token": csrf},
            )
            assert auth_resp.status_code == 200
            install_url = urlparse(auth_resp.json()["authorize_url"])
            install_state = parse_qs(install_url.query)["state"][0]
            assert install_url.path == "/apps/opspilot-test-app/installations/new"

            # Stage 1 callback -> Stage 2 OAuth PKCE redirect
            stage1_cb = client.get(
                "/api/v1/integrations/github/installation-callback",
                params={
                    "installation_id": str(inst_id),
                    "setup_action": "install",
                    "state": install_state,
                },
            )
            assert stage1_cb.status_code == 302
            assert stage1_cb.headers["cache-control"] == "no-store"
            assert stage1_cb.headers["referrer-policy"] == "no-referrer"

            oauth_loc = urlparse(stage1_cb.headers["location"])
            oauth_params = parse_qs(oauth_loc.query)
            assert oauth_loc.path == "/login/oauth/authorize"
            assert oauth_params["code_challenge_method"] == ["S256"]
            assert oauth_params["redirect_uri"] == [settings.github_app_oauth_callback_url]
            oauth_state = oauth_params["state"][0]
            stored_oauth_json = redis_test_client.get(f"opspilot:gh:oauth_state:{oauth_state}")
            assert stored_oauth_json is not None
            stored_verifier = json.loads(stored_oauth_json)["code_verifier"]
            assert oauth_params["code_challenge"][0] == compute_pkce_s256_challenge(stored_verifier)

            # Replaying install_state must fail cleanly
            replay_stage1 = client.get(
                "/api/v1/integrations/github/installation-callback",
                params={
                    "installation_id": str(inst_id),
                    "setup_action": "install",
                    "state": install_state,
                },
            )
            assert replay_stage1.status_code == 302
            assert "error" in replay_stage1.headers["location"]

            # Stage 2 OAuth callback
            stage2_cb = client.get(
                "/api/v1/integrations/github/oauth-callback",
                params={"code": f"oauth-code-{idx}", "state": oauth_state},
            )
            assert stage2_cb.status_code == 302
            assert stage2_cb.headers["cache-control"] == "no-store"
            assert stage2_cb.headers["referrer-policy"] == "no-referrer"
            assert "github=connected" in stage2_cb.headers["location"]
            assert captured_verifiers[-1] == stored_verifier

            # Stage 2 oauth_state is consumed (replay rejected)
            replay_stage2 = client.get(
                "/api/v1/integrations/github/oauth-callback",
                params={"code": f"oauth-code-{idx}", "state": oauth_state},
            )
            assert replay_stage2.status_code == 302
            assert "error" in replay_stage2.headers["location"]

        # Verify both installations persisted cleanly without token columns or leaked secrets
        list_resp = client.get(f"/api/v1/organizations/{org.id}/integrations")
        assert list_resp.status_code == 200
        body = list_resp.json()
        assert len(body) == 2
        assert {item["installation_id"] for item in body} == {55501, 55502}
        serialized = json.dumps(body)
        assert "ghu_ephemeral_user_token_xyz" not in serialized
        assert "test-oauth-client-secret-value" not in serialized
        assert "BEGIN PRIVATE KEY" not in serialized

        # Ensure ephemeral user token was never persisted in Redis
        all_keys = redis_test_client.keys("*")
        for k in all_keys:
            val = redis_test_client.get(k) or ""
            assert "ghu_ephemeral_user_token_xyz" not in val

        # Ensure logs contain no sensitive tokens/codes/verifiers/PEM keys
        for record in caplog.records:
            msg = record.getMessage()
            assert "ghu_ephemeral_user_token_xyz" not in msg
            assert "oauth-code-" not in msg
            assert "BEGIN PRIVATE KEY" not in msg
            for v in captured_verifiers:
                assert v not in msg


def test_callback_security_boundaries_and_edge_cases(
    db_session: Session,
    redis_test_client: Redis,
    ephemeral_rsa_pem: tuple[str, str],
) -> None:
    """Tests pending approval, cross-user callbacks, unowned install, and PKCE errors."""
    priv_pem, _ = ephemeral_rsa_pem
    settings = _build_github_settings(priv_pem)

    oauth_error_mode = "none"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/oauth/access_token":
            if oauth_error_mode == "bad_verifier":
                # GitHub returns HTTP 200 with error payload on PKCE/code failure
                return httpx.Response(
                    200,
                    json={
                        "error": "bad_verification_code",
                        "error_description": "The code passed is incorrect or expired.",
                    },
                )
            return httpx.Response(200, json={"access_token": "ghu_user_other_installs"})
        if request.url.path == "/user/installations":
            # User ONLY has access to installation 111, NOT 999!
            return httpx.Response(
                200,
                json={
                    "total_count": 1,
                    "installations": [
                        {"id": 111, "account": {"id": 1, "login": "u1", "type": "User"}}
                    ],
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    transport = httpx.MockTransport(handler)
    client_a, _user_a, org_a, csrf_a = _make_client_and_user(
        db_session,
        settings,
        redis_test_client,
        transport,
        email="alice@opspilot.example",
    )
    client_b, user_b, _org_b, _csrf_b = _make_client_and_user(
        db_session,
        settings,
        redis_test_client,
        transport,
        email="bob@opspilot.example",
    )

    with client_a, client_b:
        # Non-admin member cannot call /authorize (403)
        db_session.add(
            Membership(
                organization_id=org_a.id,
                user_id=user_b.id,
                role=MembershipRole.MEMBER.value,
            )
        )
        db_session.commit()
        csrf_b = client_b.cookies.get("opspilot_csrf") or ""
        assert (
            client_b.post(
                f"/api/v1/organizations/{org_a.id}/integrations/github/authorize",
                headers={"X-CSRF-Token": csrf_b},
            ).status_code
            == 403
        )

        # Missing CSRF rejected (403)
        assert (
            client_a.post(
                f"/api/v1/organizations/{org_a.id}/integrations/github/authorize",
            ).status_code
            == 403
        )

        # 1. setup_action=request returns pending_approval and creates zero rows
        st1 = parse_qs(
            urlparse(
                client_a.post(
                    f"/api/v1/organizations/{org_a.id}/integrations/github/authorize",
                    headers={"X-CSRF-Token": csrf_a},
                ).json()["authorize_url"]
            ).query
        )["state"][0]
        pending_cb = client_a.get(
            "/api/v1/integrations/github/installation-callback",
            params={"setup_action": "request", "state": st1},
        )
        assert pending_cb.status_code == 302
        assert "github=pending_approval" in pending_cb.headers["location"]
        assert db_session.scalars(select(Integration)).all() == []

        # 2. Cross-user Stage 1 callback rejected
        st_cross = parse_qs(
            urlparse(
                client_a.post(
                    f"/api/v1/organizations/{org_a.id}/integrations/github/authorize",
                    headers={"X-CSRF-Token": csrf_a},
                ).json()["authorize_url"]
            ).query
        )["state"][0]
        cross_cb = client_b.get(
            "/api/v1/integrations/github/installation-callback",
            params={"installation_id": "999", "setup_action": "install", "state": st_cross},
        )
        assert "github=error" in cross_cb.headers["location"]

        # 3. Expired/missing Stage 1 and Stage 2 states rejected
        assert (
            "github=error"
            in client_a.get(
                "/api/v1/integrations/github/installation-callback",
                params={
                    "installation_id": "999",
                    "setup_action": "install",
                    "state": "expired-state",
                },
            ).headers["location"]
        )
        assert (
            "github=error"
            in client_a.get(
                "/api/v1/integrations/github/oauth-callback",
                params={"code": "abc", "state": "expired-oauth-state"},
            ).headers["location"]
        )

        # 4. Installation 999 absent from user's /user/installations is rejected
        st_unowned = parse_qs(
            urlparse(
                client_a.post(
                    f"/api/v1/organizations/{org_a.id}/integrations/github/authorize",
                    headers={"X-CSRF-Token": csrf_a},
                ).json()["authorize_url"]
            ).query
        )["state"][0]
        s1 = client_a.get(
            "/api/v1/integrations/github/installation-callback",
            params={"installation_id": "999", "setup_action": "install", "state": st_unowned},
        )
        oauth_st = parse_qs(urlparse(s1.headers["location"]).query)["state"][0]
        s2 = client_a.get(
            "/api/v1/integrations/github/oauth-callback",
            params={"code": "c1", "state": oauth_st},
        )
        assert "reason=OAuthPermissionDeniedError" in s2.headers["location"]
        assert db_session.scalars(select(Integration)).all() == []

        # 5. HTTP 200 {"error": ...} from PKCE /access_token exchange rejected cleanly
        oauth_error_mode = "bad_verifier"
        st_pkce = parse_qs(
            urlparse(
                client_a.post(
                    f"/api/v1/organizations/{org_a.id}/integrations/github/authorize",
                    headers={"X-CSRF-Token": csrf_a},
                ).json()["authorize_url"]
            ).query
        )["state"][0]
        s1_pkce = client_a.get(
            "/api/v1/integrations/github/installation-callback",
            params={"installation_id": "111", "setup_action": "install", "state": st_pkce},
        )
        oauth_st_pkce = parse_qs(urlparse(s1_pkce.headers["location"]).query)["state"][0]
        s2_pkce = client_a.get(
            "/api/v1/integrations/github/oauth-callback",
            params={"code": "wrong-code", "state": oauth_st_pkce},
        )
        assert "reason=oauth_callback_failed" in s2_pkce.headers["location"]


def test_token_service_encrypted_redis_cache_safe_lock_and_outage_fallback(
    redis_test_client: Redis,
    ephemeral_rsa_pem: tuple[str, str],
) -> None:
    """Verifies encrypted Redis cache, repo scoping, safe lock release, and outage fallback."""
    priv_pem, _ = ephemeral_rsa_pem
    settings = _build_github_settings(priv_pem)
    mint_calls: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app/installations/888/access_tokens"
        body = json.loads(request.content.decode("utf-8"))
        mint_calls.append(body)
        return httpx.Response(
            201,
            json={
                "token": f"ghs_inst_opaque_{len(mint_calls)}",
                "expires_at": (datetime.now(UTC) + timedelta(minutes=59)).isoformat(),
                "permissions": {"contents": "read", "metadata": "read"},
            },
        )

    gh_client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(handler))
    svc = GitHubTokenService(
        settings=settings,
        github_client=gh_client,
        redis_client=redis_test_client,
    )

    org_id = uuid.uuid4()
    integ_id = uuid.uuid4()

    # First call mints & caches encrypted value in Redis
    t1 = svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=888,
    )
    assert t1.token == "ghs_inst_opaque_1"
    assert mint_calls[0] == {"permissions": {"contents": "read", "metadata": "read"}}

    cached_raw = redis_test_client.get(f"opspilot:gh:inst_token:{org_id}:{integ_id}")
    assert cached_raw is not None
    assert cached_raw.startswith("v1:")
    assert "ghs_inst_opaque_1" not in cached_raw

    # Second call hits Redis cache without invoking GitHub
    t2 = svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=888,
    )
    assert t2.token == "ghs_inst_opaque_1"
    assert len(mint_calls) == 1

    # Repository-scoped token forwards repository_ids cleanly & bypasses org cache
    t_repo = svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=888,
        repository_ids=[42],
    )
    assert t_repo.token == "ghs_inst_opaque_2"
    assert mint_calls[1]["repository_ids"] == [42]

    # Safe lock release: foreign caller cannot delete another owner's lock
    redis_test_client.set("opspilot:gh:test_lock", "owner-token-A", ex=30)
    assert svc.release_lock("opspilot:gh:test_lock", "wrong-owner-B") is False
    assert redis_test_client.get("opspilot:gh:test_lock") == "owner-token-A"
    assert svc.release_lock("opspilot:gh:test_lock", "owner-token-A") is True
    assert redis_test_client.get("opspilot:gh:test_lock") is None

    # Eviction clears cache immediately
    svc.invalidate_cached_token(org_id, integ_id)
    assert redis_test_client.get(f"opspilot:gh:inst_token:{org_id}:{integ_id}") is None

    # Graceful Redis outage fallback
    class BrokenRedis:
        def get(self, *_a: object, **_kw: object) -> None:
            raise RedisError("Connection refused")

        def set(self, *_a: object, **_kw: object) -> None:
            raise RedisError("Connection refused")

        def setex(self, *_a: object, **_kw: object) -> None:
            raise RedisError("Connection refused")

        def delete(self, *_a: object, **_kw: object) -> None:
            raise RedisError("Connection refused")

    fallback_svc = GitHubTokenService(
        settings=settings,
        github_client=gh_client,
        redis_client=BrokenRedis(),  # type: ignore[arg-type]
    )
    t_fallback = fallback_svc.get_installation_token(
        organization_id=org_id,
        integration_id=integ_id,
        installation_id=888,
    )
    assert t_fallback.token == "ghs_inst_opaque_3"


def test_upstream_error_classification_and_refresh_does_not_revoke_on_bad_app_jwt(
    db_session: Session,
    redis_test_client: Redis,
    ephemeral_rsa_pem: tuple[str, str],
) -> None:
    """Verifies granular error classification and preserves status on App JWT errors."""
    priv_pem, _ = ephemeral_rsa_pem
    settings = _build_github_settings(priv_pem)
    scenario = "invalid_jwt"

    def handler(_request: httpx.Request) -> httpx.Response:
        if scenario == "invalid_jwt":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if scenario == "insufficient_perm":
            return httpx.Response(403, json={"message": "Resource not accessible by integration"})
        if scenario == "primary_rl":
            reset_ts = str(int(datetime.now(UTC).timestamp()) + 30)
            return httpx.Response(
                403,
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset_ts},
                json={"message": "API rate limit exceeded"},
            )
        if scenario == "secondary_rl":
            return httpx.Response(
                403,
                headers={"Retry-After": "45"},
                json={"message": "You have exceeded a secondary rate limit."},
            )
        if scenario == "suspended":
            return httpx.Response(403, json={"message": "This installation has been suspended"})
        if scenario == "revoked":
            return httpx.Response(404, json={"message": "Not Found"})
        if scenario == "server_500":
            return httpx.Response(502, json={"message": "Bad Gateway"})
        raise httpx.ConnectTimeout("timed out")

    transport = httpx.MockTransport(handler)
    gh_client = GitHubAppClient(settings=settings, transport=transport)

    with pytest.raises(GitHubInvalidAppJWTError):
        gh_client.get_installation(123)
    scenario = "insufficient_perm"
    with pytest.raises(GitHubInsufficientPermissionsError):
        gh_client.get_installation(123)
    scenario = "primary_rl"
    with pytest.raises(GitHubPrimaryRateLimitError) as prl:
        gh_client.get_installation(123)
    assert prl.value.retry_after_seconds >= 1
    scenario = "secondary_rl"
    with pytest.raises(GitHubSecondaryRateLimitError) as srl:
        gh_client.get_installation(123)
    assert srl.value.retry_after_seconds == 45
    scenario = "suspended"
    with pytest.raises(GitHubInstallationSuspendedError):
        gh_client.get_installation(123)
    scenario = "revoked"
    with pytest.raises(GitHubInstallationRevokedError):
        gh_client.get_installation(123)
    scenario = "server_500"
    with pytest.raises(GitHubUpstreamServerError):
        gh_client.get_installation(123)
    scenario = "timeout"
    with pytest.raises(GitHubNetworkError):
        gh_client.get_installation(123)

    # Now test /refresh HTTP route: invalid_jwt MUST NOT mark integration as revoked!
    scenario = "invalid_jwt"
    client, _user, org, csrf = _make_client_and_user(
        db_session,
        settings,
        redis_test_client,
        transport,
        email="refresh@opspilot.example",
    )
    integ = Integration(
        organization_id=org.id,
        installation_id=9876,
        external_account_id=44,
        external_account_login="refresh-org",
        external_account_type="Organization",
        repository_selection="all",
        permissions_json={"contents": "read", "metadata": "read"},
        status=IntegrationStatus.ACTIVE.value,
    )
    db_session.add(integ)
    db_session.commit()

    with client:
        resp_jwt = client.post(
            f"/api/v1/organizations/{org.id}/integrations/{integ.id}/refresh",
            headers={"X-CSRF-Token": csrf},
        )
        assert resp_jwt.status_code == 502
        db_session.refresh(integ)
        assert integ.status == IntegrationStatus.ACTIVE.value

        # Uninstalled installation (404) marks revoked (409)
        scenario = "revoked"
        resp_revoked = client.post(
            f"/api/v1/organizations/{org.id}/integrations/{integ.id}/refresh",
            headers={"X-CSRF-Token": csrf},
        )
        assert resp_revoked.status_code == 409
        db_session.refresh(integ)
        assert integ.status == IntegrationStatus.REVOKED.value

        # Disconnect returns 204 and clears record
        del_resp = client.delete(
            f"/api/v1/organizations/{org.id}/integrations/{integ.id}",
            headers={"X-CSRF-Token": csrf},
        )
        assert del_resp.status_code == 204
        assert db_session.get(Integration, integ.id) is None


def test_log_redaction_helper_scrubs_oauth_secrets() -> None:
    """Log filter scrubs OAuth query params, verifier, bearer tokens, and PEM keys."""
    line = (
        "GET /api/v1/integrations/github/oauth-callback?code=secretcode123&state=xyz789 "
        "Authorization: Bearer ghs_secret999 "
        "-----BEGIN RSA PRIVATE KEY-----\nABC\n-----END RSA PRIVATE KEY-----"
    )
    clean = redact_sensitive_text(line)
    assert "secretcode123" not in clean
    assert "xyz789" not in clean
    assert "ghs_secret999" not in clean
    assert "BEGIN RSA PRIVATE KEY" not in clean


def test_github_422_classification_distinguishes_permissions_refs_prs_and_payloads(
    ephemeral_rsa_pem: tuple[str, str],
) -> None:
    """HTTP 422 maps ungranted token permissions cleanly without swallowing other 422 cases."""
    priv_pem, _ = ephemeral_rsa_pem
    settings = _build_github_settings(priv_pem)
    case = "token_ungranted_message"

    def handler(_request: httpx.Request) -> httpx.Response:
        if case == "token_ungranted_message":
            return httpx.Response(
                422,
                json={"message": "The permissions requested are not granted to this installation."},
            )
        if case == "token_ungranted_errors_array":
            return httpx.Response(
                422,
                json={
                    "message": "Validation Failed",
                    "errors": [
                        {
                            "resource": "InstallationToken",
                            "field": "permissions",
                            "message": "Requested permissions are not granted",
                        }
                    ],
                },
            )
        if case == "token_bad_repo_ids":
            return httpx.Response(
                422,
                json={
                    "message": "Validation Failed",
                    "errors": [{"resource": "InstallationToken", "field": "repository_ids"}],
                },
            )
        if case == "ref_exists":
            return httpx.Response(422, json={"message": "Reference already exists"})
        if case == "pr_exists_in_errors":
            return httpx.Response(
                422,
                json={
                    "message": "Validation Failed",
                    "errors": [
                        {
                            "resource": "PullRequest",
                            "code": "custom",
                            "message": (
                                "A pull request already exists for acme:opspilot/proposal-1."
                            ),
                        }
                    ],
                },
            )
        return httpx.Response(422, json={"message": "Commit parent SHA is not valid"})

    gh_client = GitHubAppClient(settings=settings, transport=httpx.MockTransport(handler))

    case = "token_ungranted_message"
    with pytest.raises(GitHubInsufficientPermissionsError):
        gh_client.mint_installation_token(
            123,
            repository_ids=[42],
            permissions={"contents": "write", "pull_requests": "write", "metadata": "read"},
        )

    case = "token_ungranted_errors_array"
    with pytest.raises(GitHubInsufficientPermissionsError):
        gh_client.mint_installation_token(
            123,
            repository_ids=[42],
            permissions={"contents": "write", "pull_requests": "write", "metadata": "read"},
        )

    case = "token_bad_repo_ids"
    with pytest.raises(GitHubUnprocessableEntityError):
        gh_client.mint_installation_token(
            123,
            repository_ids=[999999],
            permissions={"contents": "write", "pull_requests": "write", "metadata": "read"},
        )

    case = "ref_exists"
    with pytest.raises(GitHubRefAlreadyExistsError):
        gh_client.create_ref(
            "ghs_tok",
            owner="acme",
            repo="app-service",
            full_ref="refs/heads/opspilot/proposal-1",
            sha="a" * 40,
        )

    case = "pr_exists_in_errors"
    with pytest.raises(GitHubPullRequestAlreadyExistsError):
        gh_client.create_pull_request(
            "ghs_tok",
            owner="acme",
            repo="app-service",
            title="Test PR",
            body="Body",
            head="opspilot/proposal-1",
            base="main",
        )

    case = "other_invalid_payload"
    with pytest.raises(GitHubUnprocessableEntityError):
        gh_client.create_commit(
            "ghs_tok",
            owner="acme",
            repo="app-service",
            message="Msg",
            tree_sha="b" * 40,
            parents=["c" * 40],
        )
