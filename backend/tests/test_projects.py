"""Tests for tenant-scoped Project CRUD, RBAC matrix, CSRF, and cross-tenant IDOR defense."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import get_db
from app.main import create_app
from app.models import Project

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"


def _make_client(db_session: Session) -> TestClient:
    settings = Settings(
        app_name="OpsPilot Project Test API",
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


def _register_user(
    db_session: Session,
    *,
    email: str,
    full_name: str,
    org_name: str,
) -> tuple[TestClient, str, str]:
    client = _make_client(db_session)
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "email": email,
            "password": "StrongPassword!123",
            "full_name": full_name,
            "organization_name": org_name,
        },
    )
    assert resp.status_code == 201
    org_id = resp.json()["organizations"][0]["organization_id"]
    next_csrf = client.cookies.get("opspilot_csrf") or csrf
    return client, org_id, next_csrf


def test_project_crud_filtering_search_pagination_and_slugs(db_session: Session) -> None:
    """Projects support create, list/filter/search/paginate, get, update, archive, and delete."""
    client_a, org_a_id, csrf_a = _register_user(
        db_session,
        email="proj-a@opspilot.example",
        full_name="Alice",
        org_name="Org Alpha",
    )
    client_b, org_b_id, csrf_b = _register_user(
        db_session,
        email="proj-b@opspilot.example",
        full_name="Bob",
        org_name="Org Beta",
    )

    with client_a, client_b:
        # Create project with explicit slug and description
        p1 = client_a.post(
            f"/api/v1/organizations/{org_a_id}/projects",
            headers={"X-CSRF-Token": csrf_a},
            json={
                "name": "Core API Service",
                "slug": "core-api",
                "description": "Primary FastAPI service",
            },
        )
        assert p1.status_code == 201
        p1_data = p1.json()
        p1_id = p1_data["id"]
        assert p1_data["organization_id"] == org_a_id
        assert p1_data["status"] == "active"

        # Duplicate slug in the SAME organization returns 409
        dup = client_a.post(
            f"/api/v1/organizations/{org_a_id}/projects",
            headers={"X-CSRF-Token": csrf_a},
            json={"name": "Duplicate Core", "slug": "core-api"},
        )
        assert dup.status_code == 409

        # Identical slug in a DIFFERENT organization IS permitted (201)
        same_slug_other_org = client_b.post(
            f"/api/v1/organizations/{org_b_id}/projects",
            headers={"X-CSRF-Token": csrf_b},
            json={"name": "Beta Core API", "slug": "core-api"},
        )
        assert same_slug_other_org.status_code == 201

        # Create two more projects for filter/search/pagination (including '%' wildcard in name)
        p2 = client_a.post(
            f"/api/v1/organizations/{org_a_id}/projects",
            headers={"X-CSRF-Token": csrf_a},
            json={"name": "100% Search Engine"},
        )
        assert p2.status_code == 201
        p2_id = p2.json()["id"]

        p3 = client_a.post(
            f"/api/v1/organizations/{org_a_id}/projects",
            headers={"X-CSRF-Token": csrf_a},
            json={"name": "Worker Pipeline"},
        )
        assert p3.status_code == 201
        p3_id = p3.json()["id"]

        # Retrieve single project
        get_resp = client_a.get(f"/api/v1/organizations/{org_a_id}/projects/{p1_id}")
        assert get_resp.status_code == 200
        assert get_resp.json()["slug"] == "core-api"

        # Update name, clear description to null, and archive p3
        upd_p1 = client_a.patch(
            f"/api/v1/organizations/{org_a_id}/projects/{p1_id}",
            headers={"X-CSRF-Token": csrf_a},
            json={"name": "Core API v2", "description": None},
        )
        assert upd_p1.status_code == 200
        assert upd_p1.json()["name"] == "Core API v2"
        assert upd_p1.json()["description"] is None

        # Updating slug to an already taken slug inside the same org returns 409
        p2_slug = p2.json()["slug"]
        slug_conflict = client_a.patch(
            f"/api/v1/organizations/{org_a_id}/projects/{p1_id}",
            headers={"X-CSRF-Token": csrf_a},
            json={"slug": p2_slug},
        )
        assert slug_conflict.status_code == 409

        archive_p3 = client_a.patch(
            f"/api/v1/organizations/{org_a_id}/projects/{p3_id}",
            headers={"X-CSRF-Token": csrf_a},
            json={"status": "archived"},
        )
        assert archive_p3.status_code == 200
        assert archive_p3.json()["status"] == "archived"

        # Status filtering
        active_list = client_a.get(
            f"/api/v1/organizations/{org_a_id}/projects",
            params={"status": "active"},
        )
        assert active_list.status_code == 200
        assert active_list.json()["total"] == 2

        archived_list = client_a.get(
            f"/api/v1/organizations/{org_a_id}/projects",
            params={"status": "archived"},
        )
        assert archived_list.status_code == 200
        assert archived_list.json()["total"] == 1
        assert archived_list.json()["items"][0]["id"] == p3_id

        # Literal '%' wildcard search should match only "100% Search Engine", not all projects
        search_pct = client_a.get(
            f"/api/v1/organizations/{org_a_id}/projects",
            params={"search": "100%"},
        )
        assert search_pct.status_code == 200
        assert search_pct.json()["total"] == 1
        assert search_pct.json()["items"][0]["id"] == p2_id

        # Pagination
        page_1 = client_a.get(
            f"/api/v1/organizations/{org_a_id}/projects",
            params={"limit": 2, "offset": 0},
        )
        page_2 = client_a.get(
            f"/api/v1/organizations/{org_a_id}/projects",
            params={"limit": 2, "offset": 2},
        )
        assert page_1.json()["total"] == 3
        assert len(page_1.json()["items"]) == 2
        assert len(page_2.json()["items"]) == 1

        # Delete p2 and verify it returns 404 afterward
        del_resp = client_a.delete(
            f"/api/v1/organizations/{org_a_id}/projects/{p2_id}",
            headers={"X-CSRF-Token": csrf_a},
        )
        assert del_resp.status_code == 204
        assert (
            client_a.get(f"/api/v1/organizations/{org_a_id}/projects/{p2_id}").status_code == 404
        )


def test_cross_tenant_idor_and_enumeration_protection(db_session: Session) -> None:
    """Cross-tenant access and wrong-org project UUIDs strictly return 404."""
    client_a, org_a_id, csrf_a = _register_user(
        db_session,
        email="idor-a@opspilot.example",
        full_name="Tenant A",
        org_name="Tenant A Org",
    )
    client_b, org_b_id, csrf_b = _register_user(
        db_session,
        email="idor-b@opspilot.example",
        full_name="Tenant B",
        org_name="Tenant B Org",
    )

    with client_a, client_b:
        proj_b = client_b.post(
            f"/api/v1/organizations/{org_b_id}/projects",
            headers={"X-CSRF-Token": csrf_b},
            json={"name": "Secret Repo Project", "slug": "secret-proj"},
        )
        assert proj_b.status_code == 201
        proj_b_id = proj_b.json()["id"]

        # 1. User A cannot list Org B's projects (404)
        assert client_a.get(f"/api/v1/organizations/{org_b_id}/projects").status_code == 404

        # 2. User A cannot get Org B's project via Org B URL (404)
        assert (
            client_a.get(f"/api/v1/organizations/{org_b_id}/projects/{proj_b_id}").status_code
            == 404
        )

        # 3. User A cannot update Org B's project via Org B URL (404)
        assert (
            client_a.patch(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b_id}",
                headers={"X-CSRF-Token": csrf_a},
                json={"name": "Tampered"},
            ).status_code
            == 404
        )

        # 4. User A cannot delete Org B's project via Org B URL (404)
        assert (
            client_a.delete(
                f"/api/v1/organizations/{org_b_id}/projects/{proj_b_id}",
                headers={"X-CSRF-Token": csrf_a},
            ).status_code
            == 404
        )

        # 5. Valid Project B UUID supplied under User A's own Org A returns 404 (IDOR blocked!)
        assert (
            client_a.get(f"/api/v1/organizations/{org_a_id}/projects/{proj_b_id}").status_code
            == 404
        )
        assert (
            client_a.patch(
                f"/api/v1/organizations/{org_a_id}/projects/{proj_b_id}",
                headers={"X-CSRF-Token": csrf_a},
                json={"name": "Cross-tenant hijack"},
            ).status_code
            == 404
        )
        assert (
            client_a.delete(
                f"/api/v1/organizations/{org_a_id}/projects/{proj_b_id}",
                headers={"X-CSRF-Token": csrf_a},
            ).status_code
            == 404
        )

        # Verify Project B remained completely untouched
        verify_b = client_b.get(f"/api/v1/organizations/{org_b_id}/projects/{proj_b_id}")
        assert verify_b.status_code == 200
        assert verify_b.json()["name"] == "Secret Repo Project"

    # Unauthenticated requests return 401
    with _make_client(db_session) as anon:
        assert anon.get(f"/api/v1/organizations/{org_a_id}/projects").status_code == 401


def test_project_rbac_matrix_and_csrf_across_all_four_roles(db_session: Session) -> None:
    """Enforces owner/admin full access, member create/edit only, viewer read-only, and CSRF."""
    owner_client, org_id, owner_csrf = _register_user(
        db_session,
        email="powner@opspilot.example",
        full_name="Owner",
        org_name="Matrix Org",
    )
    admin_client, _, admin_csrf = _register_user(
        db_session,
        email="padmin@opspilot.example",
        full_name="Admin",
        org_name="Admin Personal",
    )
    member_client, _, member_csrf = _register_user(
        db_session,
        email="pmember@opspilot.example",
        full_name="Member",
        org_name="Member Personal",
    )
    viewer_client, _, viewer_csrf = _register_user(
        db_session,
        email="pviewer@opspilot.example",
        full_name="Viewer",
        org_name="Viewer Personal",
    )

    with owner_client, admin_client, member_client, viewer_client:
        for email, role in [
            ("padmin@opspilot.example", "admin"),
            ("pmember@opspilot.example", "member"),
            ("pviewer@opspilot.example", "viewer"),
        ]:
            add_resp = owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                headers={"X-CSRF-Token": owner_csrf},
                json={"email": email, "role": role},
            )
            assert add_resp.status_code == 201

        # Missing CSRF rejected even for owner (403)
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/projects",
                json={"name": "No CSRF Project"},
            ).status_code
            == 403
        )

        # Member can create and update, but CANNOT delete (403)
        mem_create = member_client.post(
            f"/api/v1/organizations/{org_id}/projects",
            headers={"X-CSRF-Token": member_csrf},
            json={"name": "Member Project"},
        )
        assert mem_create.status_code == 201
        mem_proj_id = mem_create.json()["id"]

        mem_update = member_client.patch(
            f"/api/v1/organizations/{org_id}/projects/{mem_proj_id}",
            headers={"X-CSRF-Token": member_csrf},
            json={"name": "Member Project Updated"},
        )
        assert mem_update.status_code == 200

        mem_delete = member_client.delete(
            f"/api/v1/organizations/{org_id}/projects/{mem_proj_id}",
            headers={"X-CSRF-Token": member_csrf},
        )
        assert mem_delete.status_code == 403

        # Viewer can read list & detail (200), but CANNOT create, update, or delete (403)
        assert viewer_client.get(f"/api/v1/organizations/{org_id}/projects").status_code == 200
        assert (
            viewer_client.get(
                f"/api/v1/organizations/{org_id}/projects/{mem_proj_id}"
            ).status_code
            == 200
        )
        assert (
            viewer_client.post(
                f"/api/v1/organizations/{org_id}/projects",
                headers={"X-CSRF-Token": viewer_csrf},
                json={"name": "Viewer Attempt"},
            ).status_code
            == 403
        )
        assert (
            viewer_client.patch(
                f"/api/v1/organizations/{org_id}/projects/{mem_proj_id}",
                headers={"X-CSRF-Token": viewer_csrf},
                json={"name": "Viewer Edit"},
            ).status_code
            == 403
        )
        assert (
            viewer_client.delete(
                f"/api/v1/organizations/{org_id}/projects/{mem_proj_id}",
                headers={"X-CSRF-Token": viewer_csrf},
            ).status_code
            == 403
        )

        # Admin can create, update, and delete (204)
        adm_create = admin_client.post(
            f"/api/v1/organizations/{org_id}/projects",
            headers={"X-CSRF-Token": admin_csrf},
            json={"name": "Admin Project"},
        )
        assert adm_create.status_code == 201
        adm_proj_id = adm_create.json()["id"]

        assert (
            admin_client.delete(
                f"/api/v1/organizations/{org_id}/projects/{adm_proj_id}",
                headers={"X-CSRF-Token": admin_csrf},
            ).status_code
            == 204
        )

        # Owner can delete remaining project (204)
        assert (
            owner_client.delete(
                f"/api/v1/organizations/{org_id}/projects/{mem_proj_id}",
                headers={"X-CSRF-Token": owner_csrf},
            ).status_code
            == 204
        )


def test_project_composite_fk_constraint_and_org_cascade_preserved(
    db_session: Session,
) -> None:
    """Verifies projects composite unique key (organization_id, id) exists for child FKs."""
    inspector = inspect(db_session.get_bind())
    unique_constraints = inspector.get_unique_constraints("projects")
    col_sets = {tuple(uc["column_names"]) for uc in unique_constraints}
    assert ("organization_id", "id") in col_sets
    assert ("organization_id", "slug") in col_sets

    # Deleting organization cascades its projects
    client, org_id, csrf = _register_user(
        db_session,
        email="fkcheck@opspilot.example",
        full_name="FK Owner",
        org_name="FK Cascade Org",
    )
    with client:
        p = client.post(
            f"/api/v1/organizations/{org_id}/projects",
            headers={"X-CSRF-Token": csrf},
            json={"name": "Cascade Child"},
        )
        assert p.status_code == 201
        p_id = uuid.UUID(p.json()["id"])

        del_org = client.request(
            "DELETE",
            f"/api/v1/organizations/{org_id}",
            headers={"X-CSRF-Token": csrf},
            json={"confirm_slug": "fk-cascade-org"},
        )
        assert del_org.status_code == 204
        assert db_session.scalar(select(Project).where(Project.id == p_id)) is None
