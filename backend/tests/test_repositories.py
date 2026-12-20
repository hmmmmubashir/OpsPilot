"""Tests for GitHub repository discovery, project linking, RBAC, IDOR isolation, and errors."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy.orm import Session

from app.api.deps import get_github_client, get_github_redis_client
from app.core.config import Settings
from app.db.session import get_db
from app.integrations.github import GitHubAppClient
from app.main import create_app
from app.models import (
    Integration,
    IntegrationStatus,
    Membership,
    MembershipRole,
    Project,
)

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"
TEST_ENCRYPTION_KEY_V1 = "v1:MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="


@pytest.fixture(scope="module")
def repo_test_rsa_pem() -> str:
    """Generate an isolated RSA private key in memory for test token minting."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


@pytest.fixture
def redis_repo_client() -> Iterator[Redis]:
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


def _build_settings(priv_pem: str) -> Settings:
    return Settings(
        app_name="OpsPilot Repository Test API",
        app_env="test",
        log_level="WARNING",
        cors_origins=["http://127.0.0.1:5173"],
        auth_jwt_secret_key=TEST_JWT_SECRET,
        auth_csrf_secret_key=TEST_CSRF_SECRET,
        auth_rate_limit_enabled=False,
        redis_db=15,
        github_app_id="654321",
        github_app_slug="opspilot-repo-test",
        github_app_client_id="Iv1.repotest",
        github_app_client_secret="test-secret-repo",
        github_app_private_key=priv_pem,
        integration_encryption_key=TEST_ENCRYPTION_KEY_V1,
    )


def _create_app_client(
    db_session: Session,
    settings: Settings,
    redis_client: Redis,
    transport: httpx.BaseTransport,
) -> TestClient:
    app = create_app(settings=settings)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_github_redis_client] = lambda: redis_client
    app.dependency_overrides[get_github_client] = lambda: GitHubAppClient(
        settings=settings,
        transport=transport,
    )
    return TestClient(app)


def _register_user(
    client: TestClient,
    email: str,
    org_name: str,
) -> tuple[uuid.UUID, uuid.UUID, str]:
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": email.split("@")[0].title(),
            "organization_name": org_name,
        },
    )
    assert resp.status_code == 201
    user_id = uuid.UUID(resp.json()["id"])
    org_id = uuid.UUID(resp.json()["organizations"][0]["organization_id"])
    csrf = client.cookies.get("opspilot_csrf") or csrf
    return user_id, org_id, csrf


def _seed_integration(
    db_session: Session,
    org_id: uuid.UUID,
    installation_id: int,
    login: str,
    user_id: uuid.UUID,
) -> Integration:
    integ = Integration(
        organization_id=org_id,
        installation_id=installation_id,
        external_account_id=installation_id + 100,
        external_account_login=login,
        external_account_type="Organization",
        repository_selection="selected",
        permissions_json={"contents": "read", "metadata": "read"},
        status=IntegrationStatus.ACTIVE.value,
        connected_by_user_id=user_id,
    )
    db_session.add(integ)
    db_session.commit()
    return integ


def _seed_project(db_session: Session, org_id: uuid.UUID, name: str, slug: str) -> Project:
    project = Project(organization_id=org_id, name=name, slug=slug)
    db_session.add(project)
    db_session.commit()
    return project


def test_discovery_pagination_search_and_multiple_installations(
    db_session: Session,
    redis_repo_client: Redis,
    repo_test_rsa_pem: str,
) -> None:
    """Tests repository discovery, multi-installation separation, search, and pagination."""
    settings = _build_settings(repo_test_rsa_pem)
    repos_by_installation: dict[int, list[dict[str, object]]] = {
        1001: [
            {
                "id": 101,
                "name": "api-gateway",
                "full_name": "acme/api-gateway",
                "owner": {"login": "acme"},
                "default_branch": "main",
                "private": True,
                "description": "Edge API proxy",
                "html_url": "https://github.com/acme/api-gateway",
            },
            {
                "id": 102,
                "name": "billing-worker",
                "full_name": "acme/billing-worker",
                "owner": {"login": "acme"},
                "default_branch": "master",
                "private": True,
                "description": "Async invoice worker",
                "html_url": "https://github.com/acme/billing-worker",
            },
            {
                "id": 103,
                "name": "gateway-sdk",
                "full_name": "acme/gateway-sdk",
                "owner": {"login": "acme"},
                "default_branch": "main",
                "private": False,
                "description": "Public gateway client",
                "html_url": "https://github.com/acme/gateway-sdk",
            },
        ],
        1002: [
            {
                "id": 201,
                "name": "infra-terraform",
                "full_name": "acme-ops/infra-terraform",
                "owner": {"login": "acme-ops"},
                "default_branch": "main",
                "private": True,
                "description": "Cloud IaC manifests",
                "html_url": "https://github.com/acme-ops/infra-terraform",
            }
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/1001/access_tokens":
            return httpx.Response(
                201,
                json={
                    "token": "ghs_tok_1001",
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )
        if request.url.path == "/app/installations/1002/access_tokens":
            return httpx.Response(
                201,
                json={
                    "token": "ghs_tok_1002",
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )
        if request.url.path == "/installation/repositories":
            auth_hdr = request.headers.get("Authorization", "")
            inst_id = 1001 if auth_hdr == "Bearer ghs_tok_1001" else 1002
            all_items = repos_by_installation[inst_id]
            page = int(request.url.params.get("page", "1"))
            per_page = int(request.url.params.get("per_page", "30"))
            start = (page - 1) * per_page
            return httpx.Response(
                200,
                json={
                    "total_count": len(all_items),
                    "repositories": all_items[start : start + per_page],
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    client = _create_app_client(
        db_session,
        settings,
        redis_repo_client,
        httpx.MockTransport(handler),
    )
    with client:
        user_id, org_id, _ = _register_user(client, "disc@opspilot.example", "Acme Org")
        integ1 = _seed_integration(db_session, org_id, 1001, "acme", user_id)
        integ2 = _seed_integration(db_session, org_id, 1002, "acme-ops", user_id)

        # Page 1 of installation 1001
        p1 = client.get(
            f"/api/v1/organizations/{org_id}/integrations/{integ1.id}/repositories",
            params={"page": 1, "per_page": 2},
        )
        assert p1.status_code == 200
        d1 = p1.json()
        assert d1["integration_id"] == str(integ1.id)
        assert d1["total"] == 3
        assert [r["github_repo_id"] for r in d1["items"]] == [101, 102]

        # Page 2 of installation 1001
        p2 = client.get(
            f"/api/v1/organizations/{org_id}/integrations/{integ1.id}/repositories",
            params={"page": 2, "per_page": 2},
        )
        assert p2.status_code == 200
        assert [r["github_repo_id"] for r in p2.json()["items"]] == [103]

        # Search within installation 1001
        search_resp = client.get(
            f"/api/v1/organizations/{org_id}/integrations/{integ1.id}/repositories",
            params={"search": "gateway"},
        )
        assert search_resp.status_code == 200
        assert search_resp.json()["total"] == 2
        assert {r["repo_name"] for r in search_resp.json()["items"]} == {
            "api-gateway",
            "gateway-sdk",
        }

        # Second installation inside the SAME org discovers its own repositories
        inst2_resp = client.get(
            f"/api/v1/organizations/{org_id}/integrations/{integ2.id}/repositories"
        )
        assert inst2_resp.status_code == 200
        assert inst2_resp.json()["total"] == 1
        assert inst2_resp.json()["items"][0]["full_name"] == "acme-ops/infra-terraform"

        # Tokens cached encrypted in Redis, never plaintext
        raw_cache = redis_repo_client.get(f"opspilot:gh:inst_token:{org_id}:{integ1.id}")
        assert raw_cache is not None
        assert "ghs_tok_1001" not in raw_cache
        assert "ghs_tok_1001" not in json.dumps(d1)


def test_connect_authoritative_metadata_listing_filters_duplicates_and_unlink(
    db_session: Session,
    redis_repo_client: Redis,
    repo_test_rsa_pem: str,
) -> None:
    """Verifies authoritative GitHub metadata, multi-project linking, 409 conflicts, and unlink."""
    settings = _build_settings(repo_test_rsa_pem)
    granted_repos = [
        {
            "id": 3001,
            "name": "auth-core",
            "full_name": "acme/auth-core",
            "owner": {"login": "acme"},
            "default_branch": "main",
            "private": True,
            "description": "Authoritative GitHub description",
            "html_url": "https://github.com/acme/auth-core",
        },
        {
            "id": 3002,
            "name": "search_service",
            "full_name": "acme/search_service",
            "owner": {"login": "acme"},
            "default_branch": "develop",
            "private": False,
            "description": "Search pipeline",
            "html_url": "https://github.com/acme/search_service",
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/installations/2001/access_tokens":
            return httpx.Response(
                201,
                json={
                    "token": "ghs_tok_2001",
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )
        if request.url.path == "/installation/repositories":
            return httpx.Response(
                200,
                json={"total_count": len(granted_repos), "repositories": granted_repos},
            )
        return httpx.Response(404, json={"message": "Not Found"})

    client = _create_app_client(
        db_session,
        settings,
        redis_repo_client,
        httpx.MockTransport(handler),
    )
    with client:
        user_id, org_id, csrf = _register_user(client, "link@opspilot.example", "Link Org")
        integ = _seed_integration(db_session, org_id, 2001, "acme", user_id)
        proj1 = _seed_project(db_session, org_id, "Project One", "proj-one")
        proj2 = _seed_project(db_session, org_id, "Project Two", "proj-two")

        # Client tries to inject forged metadata alongside valid integration_id & github_repo_id
        link_resp = client.post(
            f"/api/v1/organizations/{org_id}/projects/{proj1.id}/repositories",
            headers={"X-CSRF-Token": csrf},
            json={
                "integration_id": str(integ.id),
                "github_repo_id": 3001,
                "owner_name": "attacker",
                "full_name": "attacker/evil",
                "html_url": "https://evil.example/repo",
                "is_private": False,
                "default_branch": "hacked",
                "description": "Spoofed",
            },
        )
        assert link_resp.status_code == 201
        linked = link_resp.json()
        assert linked["owner_name"] == "acme"
        assert linked["repo_name"] == "auth-core"
        assert linked["full_name"] == "acme/auth-core"
        assert linked["default_branch"] == "main"
        assert linked["is_private"] is True
        assert linked["html_url"] == "https://github.com/acme/auth-core"
        assert linked["description"] == "Authoritative GitHub description"
        assert linked["index_status"] == "pending"

        # Duplicate in the SAME project returns 409 Conflict
        dup_resp = client.post(
            f"/api/v1/organizations/{org_id}/projects/{proj1.id}/repositories",
            headers={"X-CSRF-Token": csrf},
            json={"integration_id": str(integ.id), "github_repo_id": 3001},
        )
        assert dup_resp.status_code == 409

        # Same repository CAN be linked to a DIFFERENT project in the org
        other_proj_resp = client.post(
            f"/api/v1/organizations/{org_id}/projects/{proj2.id}/repositories",
            headers={"X-CSRF-Token": csrf},
            json={"integration_id": str(integ.id), "github_repo_id": 3001},
        )
        assert other_proj_resp.status_code == 201

        # Link second repo to proj2
        repo2_resp = client.post(
            f"/api/v1/organizations/{org_id}/projects/{proj2.id}/repositories",
            headers={"X-CSRF-Token": csrf},
            json={"integration_id": str(integ.id), "github_repo_id": 3002},
        )
        assert repo2_resp.status_code == 201

        # Unowned / arbitrary github_repo_id not granted to installation returns 404
        ungranted_resp = client.post(
            f"/api/v1/organizations/{org_id}/projects/{proj1.id}/repositories",
            headers={"X-CSRF-Token": csrf},
            json={"integration_id": str(integ.id), "github_repo_id": 999999},
        )
        assert ungranted_resp.status_code == 404

        # Organization repository listing with filtering, underscore literal search & pagination
        org_all = client.get(f"/api/v1/organizations/{org_id}/repositories")
        assert org_all.status_code == 200
        assert org_all.json()["total"] == 3

        by_proj = client.get(
            f"/api/v1/organizations/{org_id}/repositories",
            params={
                "project_id": str(proj2.id),
                "integration_id": str(integ.id),
                "status": "pending",
            },
        )
        assert by_proj.status_code == 200
        assert by_proj.json()["total"] == 2

        by_search = client.get(
            f"/api/v1/organizations/{org_id}/repositories",
            params={"search": "search_service"},
        )
        assert by_search.status_code == 200
        assert by_search.json()["total"] == 1
        assert by_search.json()["items"][0]["full_name"] == "acme/search_service"

        # Project repository listing
        proj1_repos = client.get(
            f"/api/v1/organizations/{org_id}/projects/{proj1.id}/repositories"
        )
        assert proj1_repos.status_code == 200
        assert proj1_repos.json()["total"] == 1

        # Wrong project_id on DELETE -> 404
        wrong_proj_del = client.delete(
            f"/api/v1/organizations/{org_id}/projects/{proj2.id}/repositories/{linked['id']}",
            headers={"X-CSRF-Token": csrf},
        )
        assert wrong_proj_del.status_code == 404

        # Valid unlink deletes only that project link and leaves proj2's link intact
        del_resp = client.delete(
            f"/api/v1/organizations/{org_id}/projects/{proj1.id}/repositories/{linked['id']}",
            headers={"X-CSRF-Token": csrf},
        )
        assert del_resp.status_code == 204
        assert (
            client.get(f"/api/v1/organizations/{org_id}/projects/{proj1.id}/repositories").json()[
                "total"
            ]
            == 0
        )
        assert (
            client.get(f"/api/v1/organizations/{org_id}/projects/{proj2.id}/repositories").json()[
                "total"
            ]
            == 2
        )


def test_cross_tenant_idor_and_four_role_rbac_and_csrf_matrix(
    db_session: Session,
    redis_repo_client: Redis,
    repo_test_rsa_pem: str,
) -> None:
    """Tests cross-tenant IDOR isolation (404), 4-role RBAC (403/200), and CSRF enforcement."""
    settings = _build_settings(repo_test_rsa_pem)
    repos_b = [
        {
            "id": 5001,
            "name": "beta-core",
            "full_name": "beta/beta-core",
            "owner": {"login": "beta"},
            "default_branch": "main",
            "private": True,
            "description": "Beta secret service",
            "html_url": "https://github.com/beta/beta-core",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(
                201,
                json={
                    "token": "ghs_rbac_tok",
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )
        if request.url.path == "/installation/repositories":
            return httpx.Response(200, json={"total_count": 1, "repositories": repos_b})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client_a = _create_app_client(db_session, settings, redis_repo_client, transport)
    client_b = _create_app_client(db_session, settings, redis_repo_client, transport)
    client_member = _create_app_client(db_session, settings, redis_repo_client, transport)
    client_viewer = _create_app_client(db_session, settings, redis_repo_client, transport)
    client_admin = _create_app_client(db_session, settings, redis_repo_client, transport)

    with client_a, client_b, client_member, client_viewer, client_admin:
        user_a_id, org_a_id, csrf_a = _register_user(client_a, "orga@opspilot.example", "Org A")
        user_b_id, org_b_id, csrf_b = _register_user(client_b, "orgb@opspilot.example", "Org B")
        member_id, _, csrf_m = _register_user(client_member, "mem@opspilot.example", "Mem Solo")
        viewer_id, _, csrf_v = _register_user(client_viewer, "view@opspilot.example", "View Solo")
        admin_id, _, csrf_adm = _register_user(client_admin, "adm@opspilot.example", "Adm Solo")

        db_session.add_all(
            [
                Membership(
                    organization_id=org_b_id,
                    user_id=member_id,
                    role=MembershipRole.MEMBER.value,
                ),
                Membership(
                    organization_id=org_b_id,
                    user_id=viewer_id,
                    role=MembershipRole.VIEWER.value,
                ),
                Membership(
                    organization_id=org_b_id,
                    user_id=admin_id,
                    role=MembershipRole.ADMIN.value,
                ),
            ]
        )
        db_session.commit()

        integ_a = _seed_integration(db_session, org_a_id, 4001, "alpha", user_a_id)
        integ_b = _seed_integration(db_session, org_b_id, 4002, "beta", user_b_id)
        proj_a = _seed_project(db_session, org_a_id, "Proj A", "proj-a")
        proj_b = _seed_project(db_session, org_b_id, "Proj B", "proj-b")

        linked_b = client_b.post(
            f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories",
            headers={"X-CSRF-Token": csrf_b},
            json={"integration_id": str(integ_b.id), "github_repo_id": 5001},
        )
        assert linked_b.status_code == 201
        repo_b_id = linked_b.json()["id"]

        # --- Cross-Tenant IDOR Checks (User A targeting Org B or mixing A/B IDs -> 404) ---
        assert client_a.get(f"/api/v1/organizations/{org_b_id}/repositories").status_code == 404
        assert (
            client_a.get(
                f"/api/v1/organizations/{org_b_id}/integrations/{integ_b.id}/repositories"
            ).status_code
            == 404
        )
        assert (
            client_a.post(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories",
                headers={"X-CSRF-Token": csrf_a},
                json={"integration_id": str(integ_b.id), "github_repo_id": 5001},
            ).status_code
            == 404
        )
        assert (
            client_a.delete(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories/{repo_b_id}",
                headers={"X-CSRF-Token": csrf_a},
            ).status_code
            == 404
        )
        # Wrong org wrapper around valid proj_b -> 404
        assert (
            client_a.get(
                f"/api/v1/organizations/{org_a_id}/projects/{proj_b.id}/repositories"
            ).status_code
            == 404
        )
        # Mixing Org B integration_id into Org A project -> 404 (no installation substitution)
        assert (
            client_a.post(
                f"/api/v1/organizations/{org_a_id}/projects/{proj_a.id}/repositories",
                headers={"X-CSRF-Token": csrf_a},
                json={"integration_id": str(integ_b.id), "github_repo_id": 5001},
            ).status_code
            == 404
        )

        # --- Viewer Permissions (Read org/project repos OK; discover/connect/delete -> 403) ---
        assert (
            client_viewer.get(f"/api/v1/organizations/{org_b_id}/repositories").status_code
            == 200
        )
        assert (
            client_viewer.get(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories"
            ).status_code
            == 200
        )
        assert (
            client_viewer.get(
                f"/api/v1/organizations/{org_b_id}/integrations/{integ_b.id}/repositories"
            ).status_code
            == 403
        )
        assert (
            client_viewer.post(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories",
                headers={"X-CSRF-Token": csrf_v},
                json={"integration_id": str(integ_b.id), "github_repo_id": 5001},
            ).status_code
            == 403
        )
        assert (
            client_viewer.delete(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories/{repo_b_id}",
                headers={"X-CSRF-Token": csrf_v},
            ).status_code
            == 403
        )

        # --- CSRF enforced on mutations ---
        assert (
            client_member.post(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories",
                json={"integration_id": str(integ_b.id), "github_repo_id": 5001},
            ).status_code
            == 403
        )
        assert (
            client_member.delete(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories/{repo_b_id}",
            ).status_code
            == 403
        )

        # --- Member & Admin can discover, unlink, and link ---
        assert (
            client_member.get(
                f"/api/v1/organizations/{org_b_id}/integrations/{integ_b.id}/repositories"
            ).status_code
            == 200
        )
        assert (
            client_member.delete(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories/{repo_b_id}",
                headers={"X-CSRF-Token": csrf_m},
            ).status_code
            == 204
        )
        assert (
            client_admin.post(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b.id}/repositories",
                headers={"X-CSRF-Token": csrf_adm},
                json={"integration_id": str(integ_b.id), "github_repo_id": 5001},
            ).status_code
            == 201
        )
        assert integ_a.id != integ_b.id


def test_upstream_errors_token_refresh_rate_limits_and_network_failures(
    db_session: Session,
    redis_repo_client: Redis,
    repo_test_rsa_pem: str,
) -> None:
    """Tests 401 token auto-refresh retry, revoked/suspended/AppJWT errors, rate limits, and 5xx."""
    settings = _build_settings(repo_test_rsa_pem)
    mode = "expired_once"
    mint_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal mint_count
        if request.url.path.endswith("/access_tokens"):
            if mode == "invalid_app_jwt":
                return httpx.Response(401, json={"message": "Bad App JWT credentials"})
            if mode == "revoked":
                return httpx.Response(404, json={"message": "Not Found"})
            if mode == "suspended":
                return httpx.Response(403, json={"message": "This installation has been suspended"})
            mint_count += 1
            return httpx.Response(
                201,
                json={
                    "token": f"ghs_tok_{mint_count}",
                    "expires_at": (datetime.now(UTC) + timedelta(minutes=55)).isoformat(),
                    "permissions": {"contents": "read", "metadata": "read"},
                },
            )

        if request.url.path == "/installation/repositories":
            auth = request.headers.get("Authorization")
            if mode == "expired_once" and auth == "Bearer ghs_tok_1":
                return httpx.Response(401, json={"message": "Bad credentials"})
            if mode == "expired_once":
                return httpx.Response(
                    200,
                    json={
                        "total_count": 1,
                        "repositories": [
                            {
                                "id": 701,
                                "name": "recovered",
                                "full_name": "org/recovered",
                                "owner": {"login": "org"},
                                "default_branch": "main",
                                "private": True,
                                "html_url": "https://github.com/org/recovered",
                            }
                        ],
                    },
                )
            if mode == "insufficient_perm":
                return httpx.Response(
                    403,
                    json={"message": "Resource not accessible by integration"},
                )
            if mode == "primary_rl":
                reset_ts = str(int(datetime.now(UTC).timestamp()) + 20)
                return httpx.Response(
                    403,
                    headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset_ts},
                    json={"message": "API rate limit exceeded"},
                )
            if mode == "secondary_rl":
                return httpx.Response(
                    403,
                    headers={"Retry-After": "18"},
                    json={"message": "You have exceeded a secondary rate limit."},
                )
            if mode == "server_5xx":
                return httpx.Response(503, json={"message": "Service unavailable"})
            if mode == "network_err":
                raise httpx.ReadTimeout("GitHub read timed out")
        return httpx.Response(404)

    client = _create_app_client(
        db_session,
        settings,
        redis_repo_client,
        httpx.MockTransport(handler),
    )
    with client:
        user_id, org_id, _ = _register_user(client, "err@opspilot.example", "Err Org")
        integ = _seed_integration(db_session, org_id, 6001, "err-gh", user_id)
        url = f"/api/v1/organizations/{org_id}/integrations/{integ.id}/repositories"

        # 1. Expired installation token refreshes transparently once and succeeds
        ok_retry = client.get(url)
        assert ok_retry.status_code == 200
        assert ok_retry.json()["items"][0]["repo_name"] == "recovered"
        assert mint_count == 2

        # 2. Insufficient permissions stays 403 (never mapped to 429)
        mode = "insufficient_perm"
        perm_resp = client.get(url)
        assert perm_resp.status_code == 403
        assert perm_resp.json()["detail"]["code"] == "github_insufficient_permissions"

        # 3. Primary & secondary rate limits return 429 + Retry-After
        mode = "primary_rl"
        prl_resp = client.get(url)
        assert prl_resp.status_code == 429
        assert prl_resp.json()["detail"]["code"] == "github_primary_rate_limit"
        assert "retry-after" in prl_resp.headers

        mode = "secondary_rl"
        srl_resp = client.get(url)
        assert srl_resp.status_code == 429
        assert srl_resp.json()["detail"]["code"] == "github_secondary_rate_limit"
        assert srl_resp.headers["retry-after"] == "18"

        # 4. Upstream 5xx -> 502; Network timeout -> 503
        mode = "server_5xx"
        assert client.get(url).status_code == 502
        mode = "network_err"
        assert client.get(url).status_code == 503

        # 5. Invalid App JWT (502) does NOT revoke healthy integration
        redis_repo_client.delete(f"opspilot:gh:inst_token:{org_id}:{integ.id}")
        mode = "invalid_app_jwt"
        jwt_err_resp = client.get(url)
        assert jwt_err_resp.status_code == 502
        db_session.refresh(integ)
        assert integ.status == IntegrationStatus.ACTIVE.value

        # 6. Suspended installation -> 409 and marks integration suspended
        mode = "suspended"
        susp_resp = client.get(url)
        assert susp_resp.status_code == 409
        assert susp_resp.json()["detail"]["code"] == "github_installation_suspended"
        db_session.refresh(integ)
        assert integ.status == IntegrationStatus.SUSPENDED.value

        # Reset active and verify revoked (404 from /access_tokens) -> 409 and marks revoked
        integ.status = IntegrationStatus.ACTIVE.value
        db_session.commit()
        mode = "revoked"
        rev_resp = client.get(url)
        assert rev_resp.status_code == 409
        assert rev_resp.json()["detail"]["code"] == "github_installation_revoked"
        db_session.refresh(integ)
        assert integ.status == IntegrationStatus.REVOKED.value
        assert redis_repo_client.get(f"opspilot:gh:inst_token:{org_id}:{integ.id}") is None
