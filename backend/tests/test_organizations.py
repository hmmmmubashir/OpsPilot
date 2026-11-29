"""Tests for organization CRUD, tenant isolation (404 vs 403), N+1 queries, and deletion."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import get_db
from app.main import create_app
from app.models import Membership, MembershipRole, Organization, Project, User

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"


def _make_client(db_session: Session) -> TestClient:
    settings = Settings(
        app_name="OpsPilot Org Test API",
        app_env="test",
        log_level="WARNING",
        auth_jwt_secret_key=TEST_JWT_SECRET,
        auth_csrf_secret_key=TEST_CSRF_SECRET,
        auth_cookie_secure=False,
        auth_rate_limit_enabled=False,
    )
    app = create_app(settings=settings)
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app)


def _register_and_get_csrf(
    client: TestClient,
    *,
    email: str,
    full_name: str,
    organization_name: str | None = None,
) -> tuple[dict[str, object], str]:
    csrf_resp = client.get("/api/v1/auth/csrf")
    assert csrf_resp.status_code == 200
    csrf = csrf_resp.json()["csrf_token"]
    payload: dict[str, object] = {
        "email": email,
        "password": "StrongPassword!123",
        "full_name": full_name,
    }
    if organization_name is not None:
        payload["organization_name"] = organization_name
    reg = client.post("/api/v1/auth/register", headers={"X-CSRF-Token": csrf}, json=payload)
    assert reg.status_code == 201
    next_csrf = client.cookies.get("opspilot_csrf") or csrf
    return reg.json(), next_csrf


@pytest.fixture
def org_client(db_session: Session) -> Iterator[TestClient]:
    """Provide an isolated TestClient sharing the rolled-back DB session."""
    with _make_client(db_session) as client:
        yield client


def test_list_organizations_scoped_to_user_and_avoids_n_plus_one(
    org_client: TestClient,
    db_session: Session,
) -> None:
    """GET /organizations lists only caller's orgs with accurate project counts in 1 query."""
    user_data, csrf = _register_and_get_csrf(
        org_client,
        email="orglist@opspilot.example",
        full_name="Org Lister",
        organization_name="Alpha Org",
    )
    alpha_org_id = uuid.UUID(user_data["organizations"][0]["organization_id"])  # type: ignore[index]

    # Create two additional orgs for this user and one unrelated org for another user
    beta = org_client.post(
        "/api/v1/organizations",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Beta Org", "slug": "beta-org"},
    )
    assert beta.status_code == 201
    beta_id = uuid.UUID(beta.json()["id"])

    gamma = org_client.post(
        "/api/v1/organizations",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Gamma Org"},
    )
    assert gamma.status_code == 201

    other_user = User(email="other@opspilot.example", password_hash="hash", full_name="Other")
    other_org = Organization(name="Outsider Org", slug="outsider-org")
    db_session.add_all([other_user, other_org])
    db_session.flush()
    db_session.add(
        Membership(
            user_id=other_user.id,
            organization_id=other_org.id,
            role=MembershipRole.OWNER.value,
        )
    )
    db_session.add_all(
        [
            Project(organization_id=alpha_org_id, name="P1", slug="p1"),
            Project(organization_id=alpha_org_id, name="P2", slug="p2"),
            Project(organization_id=beta_id, name="B1", slug="b1"),
            Project(organization_id=other_org.id, name="O1", slug="o1"),
        ]
    )
    db_session.commit()

    # Count SQL SELECT queries executed during GET /api/v1/organizations
    executed_sql: list[str] = []

    def _count_queries(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            executed_sql.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _count_queries)
    try:
        resp = org_client.get("/api/v1/organizations")
    finally:
        event.remove(engine, "before_cursor_execute", _count_queries)

    assert resp.status_code == 200
    orgs = resp.json()
    assert [item["name"] for item in orgs] == ["Alpha Org", "Beta Org", "Gamma Org"]
    counts = {item["name"]: item["project_count"] for item in orgs}
    assert counts == {"Alpha Org": 2, "Beta Org": 1, "Gamma Org": 0}
    # 1 query for auth user lookup + 1 query for list_for_user (no N+1 per org)
    assert len(executed_sql) <= 2


def test_create_organization_slug_conflict_and_csrf(org_client: TestClient) -> None:
    """Creating an organization requires CSRF and enforces unique slugs."""
    _, csrf = _register_and_get_csrf(
        org_client,
        email="creator@opspilot.example",
        full_name="Creator",
    )

    no_csrf = org_client.post("/api/v1/organizations", json={"name": "No CSRF Org"})
    assert no_csrf.status_code == 403

    ok = org_client.post(
        "/api/v1/organizations",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Platform Core", "slug": "platform-core"},
    )
    assert ok.status_code == 201
    assert ok.json()["role"] == "owner"
    assert ok.json()["member_count"] == 1
    assert ok.json()["project_count"] == 0

    dup = org_client.post(
        "/api/v1/organizations",
        headers={"X-CSRF-Token": csrf},
        json={"name": "Duplicate Core", "slug": "platform-core"},
    )
    assert dup.status_code == 409


def test_organization_tenant_isolation_returns_404_not_403(
    org_client: TestClient,
    db_session: Session,
) -> None:
    """Inaccessible or nonexistent organizations return 404 to prevent tenant enumeration."""
    _register_and_get_csrf(
        org_client,
        email="tenant1@opspilot.example",
        full_name="Tenant One",
    )

    outsider_org = Organization(name="Secret Org", slug="secret-org")
    db_session.add(outsider_org)
    db_session.commit()

    assert org_client.get(f"/api/v1/organizations/{outsider_org.id}").status_code == 404
    assert org_client.get(f"/api/v1/organizations/{uuid.uuid4()}").status_code == 404
    assert org_client.get(f"/api/v1/organizations/{outsider_org.id}/members").status_code == 404


def test_update_organization_role_matrix(
    db_session: Session,
) -> None:
    """Owners and admins can update org settings; members and viewers receive 403."""
    with _make_client(db_session) as owner_client:
        owner_data, owner_csrf = _register_and_get_csrf(
            owner_client,
            email="orgowner@opspilot.example",
            full_name="Org Owner",
            organization_name="Initial Name",
        )
        org_id = owner_data["organizations"][0]["organization_id"]  # type: ignore[index]

        # Create admin, member, and viewer users
        with _make_client(db_session) as admin_client:
            _, _ = _register_and_get_csrf(
                admin_client,
                email="orgadmin@opspilot.example",
                full_name="Org Admin",
            )
        with _make_client(db_session) as member_client:
            _, _ = _register_and_get_csrf(
                member_client,
                email="orgmember@opspilot.example",
                full_name="Org Member",
            )
        with _make_client(db_session) as viewer_client:
            _, _ = _register_and_get_csrf(
                viewer_client,
                email="orgviewer@opspilot.example",
                full_name="Org Viewer",
            )

        # Owner adds admin, member, and viewer
        for email, role in [
            ("orgadmin@opspilot.example", "admin"),
            ("orgmember@opspilot.example", "member"),
            ("orgviewer@opspilot.example", "viewer"),
        ]:
            add_resp = owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                headers={"X-CSRF-Token": owner_csrf},
                json={"email": email, "role": role},
            )
            assert add_resp.status_code == 201

        # Owner updates name
        upd_owner = owner_client.patch(
            f"/api/v1/organizations/{org_id}",
            headers={"X-CSRF-Token": owner_csrf},
            json={"name": "Owner Updated Name"},
        )
        assert upd_owner.status_code == 200
        assert upd_owner.json()["name"] == "Owner Updated Name"

    # Admin can update settings; member & viewer cannot (403)
    for email, expected_status in [
        ("orgadmin@opspilot.example", 200),
        ("orgmember@opspilot.example", 403),
        ("orgviewer@opspilot.example", 403),
    ]:
        with _make_client(db_session) as c:
            csrf = c.get("/api/v1/auth/csrf").json()["csrf_token"]
            login_resp = c.post(
                "/api/v1/auth/login",
                headers={"X-CSRF-Token": csrf},
                json={"email": email, "password": "StrongPassword!123"},
            )
            assert login_resp.status_code == 200
            csrf = c.cookies.get("opspilot_csrf") or csrf
            patch_resp = c.patch(
                f"/api/v1/organizations/{org_id}",
                headers={"X-CSRF-Token": csrf},
                json={"name": f"Updated by {email}"},
            )
            assert patch_resp.status_code == expected_status


def test_delete_last_organization_requires_owner_and_preserves_user(
    db_session: Session,
) -> None:
    """Owner can delete even their last org with exact slug; user accounts remain intact."""
    with _make_client(db_session) as owner_client:
        owner_data, owner_csrf = _register_and_get_csrf(
            owner_client,
            email="delowner@opspilot.example",
            full_name="Delete Owner",
            organization_name="Disposable Org",
        )
        org_info = owner_data["organizations"][0]  # type: ignore[index]
        org_id = org_info["organization_id"]
        org_slug = org_info["organization_slug"]

        # Create admin user and add them
        with _make_client(db_session) as admin_client:
            _register_and_get_csrf(
                admin_client,
                email="deladmin@opspilot.example",
                full_name="Delete Admin",
            )
        add_admin = owner_client.post(
            f"/api/v1/organizations/{org_id}/members",
            headers={"X-CSRF-Token": owner_csrf},
            json={"email": "deladmin@opspilot.example", "role": "admin"},
        )
        assert add_admin.status_code == 201

        # Add a project under the org to verify cascade
        db_session.add(
            Project(organization_id=uuid.UUID(org_id), name="Doomed Project", slug="doomed")
        )
        db_session.commit()

        # Admin cannot delete organization (403)
        with _make_client(db_session) as admin_client:
            csrf_a = admin_client.get("/api/v1/auth/csrf").json()["csrf_token"]
            admin_client.post(
                "/api/v1/auth/login",
                headers={"X-CSRF-Token": csrf_a},
                json={"email": "deladmin@opspilot.example", "password": "StrongPassword!123"},
            )
            csrf_a = admin_client.cookies.get("opspilot_csrf") or csrf_a
            denied = admin_client.request(
                "DELETE",
                f"/api/v1/organizations/{org_id}",
                headers={"X-CSRF-Token": csrf_a},
                json={"confirm_slug": org_slug},
            )
            assert denied.status_code == 403

        # Wrong confirmation slug rejected (400)
        wrong_slug = owner_client.request(
            "DELETE",
            f"/api/v1/organizations/{org_id}",
            headers={"X-CSRF-Token": owner_csrf},
            json={"confirm_slug": "wrong-slug"},
        )
        assert wrong_slug.status_code == 400

        # Exact slug confirmation deletes org (204)
        deleted = owner_client.request(
            "DELETE",
            f"/api/v1/organizations/{org_id}",
            headers={"X-CSRF-Token": owner_csrf},
            json={"confirm_slug": org_slug},
        )
        assert deleted.status_code == 204

        # Owner still exists, still authenticated, and now has 0 organizations
        me = owner_client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["organizations"] == []
        assert owner_client.get("/api/v1/organizations").json() == []

        # Admin user still exists too
        surviving_admin = db_session.scalar(
            select(User).where(User.email == "deladmin@opspilot.example")
        )
        assert surviving_admin is not None
        assert db_session.scalar(select(Project).where(Project.slug == "doomed")) is None
