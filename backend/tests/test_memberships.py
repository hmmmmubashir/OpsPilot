"""Tests for membership RBAC, anti-escalation, last-owner protection, and concurrency."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import get_db
from app.main import create_app
from app.models import Membership, MembershipRole, Organization, User
from app.schemas.organization import MemberRoleUpdateRequest
from app.services.membership_service import LastOwnerError, MembershipService

TEST_JWT_SECRET = "test-jwt-secret-key-at-least-32-characters-long-12345"
TEST_CSRF_SECRET = "test-csrf-secret-key-different-from-jwt-secret-67890"


def _make_client(db_session: Session) -> TestClient:
    settings = Settings(
        app_name="OpsPilot Membership Test API",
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


def _register(
    db_session: Session,
    *,
    email: str,
    full_name: str,
    org_name: str | None = None,
) -> tuple[str, str]:
    with _make_client(db_session) as client:
        csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
        payload: dict[str, object] = {
            "email": email,
            "password": "StrongPassword!123",
            "full_name": full_name,
        }
        if org_name is not None:
            payload["organization_name"] = org_name
        reg = client.post("/api/v1/auth/register", headers={"X-CSRF-Token": csrf}, json=payload)
        assert reg.status_code == 201
        data = reg.json()
        return data["id"], data["organizations"][0]["organization_id"]


def _login_client(db_session: Session, email: str) -> tuple[TestClient, str]:
    client = _make_client(db_session)
    csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    resp = client.post(
        "/api/v1/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": email, "password": "StrongPassword!123"},
    )
    assert resp.status_code == 200
    return client, (client.cookies.get("opspilot_csrf") or csrf)


def test_admin_cannot_grant_or_modify_admin_or_owner_roles(db_session: Session) -> None:
    """Admins manage members/viewers only; only owners grant or modify admin/owner roles."""
    _, org_id = _register(
        db_session,
        email="own@opspilot.example",
        full_name="Owner",
        org_name="RBAC Org",
    )
    admin_id, _ = _register(db_session, email="adm@opspilot.example", full_name="Admin One")
    admin2_id, _ = _register(db_session, email="adm2@opspilot.example", full_name="Admin Two")
    mem_id, _ = _register(db_session, email="mem@opspilot.example", full_name="Member One")
    extra_id, _ = _register(db_session, email="ext@opspilot.example", full_name="Extra User")

    owner_client, owner_csrf = _login_client(db_session, "own@opspilot.example")
    with owner_client:
        for email, role in [
            ("adm@opspilot.example", "admin"),
            ("adm2@opspilot.example", "admin"),
            ("mem@opspilot.example", "member"),
        ]:
            r = owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                headers={"X-CSRF-Token": owner_csrf},
                json={"email": email, "role": role},
            )
            assert r.status_code == 201

    admin_client, admin_csrf = _login_client(db_session, "adm@opspilot.example")
    with admin_client:
        # Admin can add viewer/member
        ok_add = admin_client.post(
            f"/api/v1/organizations/{org_id}/members",
            headers={"X-CSRF-Token": admin_csrf},
            json={"email": "ext@opspilot.example", "role": "viewer"},
        )
        assert ok_add.status_code == 201

        # Admin CANNOT add someone as admin or owner (403)
        _register(db_session, email="ext2@opspilot.example", full_name="Extra Two")
        for forbidden_role in ("admin", "owner"):
            bad_add = admin_client.post(
                f"/api/v1/organizations/{org_id}/members",
                headers={"X-CSRF-Token": admin_csrf},
                json={"email": "ext2@opspilot.example", "role": forbidden_role},
            )
            assert bad_add.status_code == 403

        # Admin can toggle viewer <-> member
        ok_patch = admin_client.patch(
            f"/api/v1/organizations/{org_id}/members/{extra_id}",
            headers={"X-CSRF-Token": admin_csrf},
            json={"role": "member"},
        )
        assert ok_patch.status_code == 200
        assert ok_patch.json()["role"] == "member"

        # Admin CANNOT promote member to admin or owner (403)
        for forbidden_role in ("admin", "owner"):
            escalate = admin_client.patch(
                f"/api/v1/organizations/{org_id}/members/{mem_id}",
                headers={"X-CSRF-Token": admin_csrf},
                json={"role": forbidden_role},
            )
            assert escalate.status_code == 403

        # Admin CANNOT modify or remove another admin (403)
        mod_admin = admin_client.patch(
            f"/api/v1/organizations/{org_id}/members/{admin2_id}",
            headers={"X-CSRF-Token": admin_csrf},
            json={"role": "member"},
        )
        assert mod_admin.status_code == 403
        del_admin = admin_client.delete(
            f"/api/v1/organizations/{org_id}/members/{admin2_id}",
            headers={"X-CSRF-Token": admin_csrf},
        )
        assert del_admin.status_code == 403

        # Admin CANNOT modify or remove an owner (403)
        owner_user = db_session.scalar(select(User).where(User.email == "own@opspilot.example"))
        assert owner_user is not None
        mod_owner = admin_client.patch(
            f"/api/v1/organizations/{org_id}/members/{owner_user.id}",
            headers={"X-CSRF-Token": admin_csrf},
            json={"role": "member"},
        )
        assert mod_owner.status_code == 403
        del_owner = admin_client.delete(
            f"/api/v1/organizations/{org_id}/members/{owner_user.id}",
            headers={"X-CSRF-Token": admin_csrf},
        )
        assert del_owner.status_code == 403

        # Admin CAN remove a regular member
        del_mem = admin_client.delete(
            f"/api/v1/organizations/{org_id}/members/{mem_id}",
            headers={"X-CSRF-Token": admin_csrf},
        )
        assert del_mem.status_code == 204

    # Member and viewer cannot add/update/remove other members (403)
    mem_client, mem_csrf = _login_client(db_session, "ext@opspilot.example")
    with mem_client:
        assert (
            mem_client.post(
                f"/api/v1/organizations/{org_id}/members",
                headers={"X-CSRF-Token": mem_csrf},
                json={"email": "ext2@opspilot.example", "role": "viewer"},
            ).status_code
            == 403
        )
        assert (
            mem_client.delete(
                f"/api/v1/organizations/{org_id}/members/{admin_id}",
                headers={"X-CSRF-Token": mem_csrf},
            ).status_code
            == 403
        )
        # Member CAN leave the organization (self-removal)
        assert (
            mem_client.delete(
                f"/api/v1/organizations/{org_id}/members/{extra_id}",
                headers={"X-CSRF-Token": mem_csrf},
            ).status_code
            == 204
        )
        # Once removed, org returns 404
        assert mem_client.get(f"/api/v1/organizations/{org_id}").status_code == 404


def test_last_owner_invariant_and_ownership_transfer(db_session: Session) -> None:
    """Sole owner cannot be demoted or leave; ownership transfer updates roles atomically."""
    owner_id, org_id = _register(
        db_session,
        email="sole@opspilot.example",
        full_name="Sole Owner",
        org_name="Transfer Org",
    )
    target_id, _ = _register(db_session, email="next@opspilot.example", full_name="Next Owner")

    owner_client, owner_csrf = _login_client(db_session, "sole@opspilot.example")
    with owner_client:
        assert (
            owner_client.post(
                f"/api/v1/organizations/{org_id}/members",
                headers={"X-CSRF-Token": owner_csrf},
                json={"email": "next@opspilot.example", "role": "member"},
            ).status_code
            == 201
        )

        # Sole owner cannot demote self (409)
        demote_self = owner_client.patch(
            f"/api/v1/organizations/{org_id}/members/{owner_id}",
            headers={"X-CSRF-Token": owner_csrf},
            json={"role": "admin"},
        )
        assert demote_self.status_code == 409

        # Sole owner cannot leave (409)
        leave_self = owner_client.delete(
            f"/api/v1/organizations/{org_id}/members/{owner_id}",
            headers={"X-CSRF-Token": owner_csrf},
        )
        assert leave_self.status_code == 409

        # Transfer ownership to target_id
        transfer = owner_client.post(
            f"/api/v1/organizations/{org_id}/transfer-ownership",
            headers={"X-CSRF-Token": owner_csrf},
            json={"target_user_id": target_id, "demote_current_owner_to": "admin"},
        )
        assert transfer.status_code == 200
        roles_by_user = {m["user_id"]: m["role"] for m in transfer.json()}
        assert roles_by_user[target_id] == "owner"
        assert roles_by_user[owner_id] == "admin"


def test_add_member_validation_errors(db_session: Session) -> None:
    """Unknown user returns 404, duplicate member returns 409, inactive user returns 400."""
    _, org_id = _register(
        db_session,
        email="vowner@opspilot.example",
        full_name="Val Owner",
        org_name="Val Org",
    )
    inactive_id, _ = _register(
        db_session,
        email="inactive@opspilot.example",
        full_name="Inactive User",
    )
    inactive_user = db_session.get(User, uuid.UUID(inactive_id))
    assert inactive_user is not None
    inactive_user.is_active = False
    db_session.commit()

    owner_client, owner_csrf = _login_client(db_session, "vowner@opspilot.example")
    with owner_client:
        missing = owner_client.post(
            f"/api/v1/organizations/{org_id}/members",
            headers={"X-CSRF-Token": owner_csrf},
            json={"email": "nobody@opspilot.example", "role": "member"},
        )
        assert missing.status_code == 404

        inactive_resp = owner_client.post(
            f"/api/v1/organizations/{org_id}/members",
            headers={"X-CSRF-Token": owner_csrf},
            json={"email": "inactive@opspilot.example", "role": "member"},
        )
        assert inactive_resp.status_code == 400

        dup_resp = owner_client.post(
            f"/api/v1/organizations/{org_id}/members",
            headers={"X-CSRF-Token": owner_csrf},
            json={"email": "vowner@opspilot.example", "role": "member"},
        )
        assert dup_resp.status_code == 409


def test_concurrent_owner_demotions_preserve_last_owner_invariant(
    db_engine: Engine,
) -> None:
    """Two simultaneous owner demotions serialize via FOR UPDATE so one owner always remains."""
    # Committed setup in isolated opspilot_test DB (cleaned up in finally)
    with Session(db_engine) as setup_sess:
        u1 = User(email="conc1@opspilot.example", password_hash="h", full_name="Conc One")
        u2 = User(email="conc2@opspilot.example", password_hash="h", full_name="Conc Two")
        org = Organization(name="Concurrent Org", slug=f"conc-{uuid.uuid4().hex[:8]}")
        setup_sess.add_all([u1, u2, org])
        setup_sess.flush()
        m1 = Membership(user_id=u1.id, organization_id=org.id, role=MembershipRole.OWNER.value)
        m2 = Membership(user_id=u2.id, organization_id=org.id, role=MembershipRole.OWNER.value)
        setup_sess.add_all([m1, m2])
        setup_sess.commit()
        org_id, u1_id, u2_id = org.id, u1.id, u2.id

    barrier = Barrier(2)

    def _demote(actor_id: uuid.UUID, target_id: uuid.UUID) -> str:
        with Session(db_engine) as sess:
            org_obj = sess.get(Organization, org_id)
            actor_m = sess.scalar(
                select(Membership).where(
                    Membership.organization_id == org_id,
                    Membership.user_id == actor_id,
                )
            )
            assert org_obj is not None and actor_m is not None
            service = MembershipService(sess)
            barrier.wait(timeout=5)
            try:
                service.update_role(
                    organization=org_obj,
                    actor_membership=actor_m,
                    target_user_id=target_id,
                    payload=MemberRoleUpdateRequest(role=MembershipRole.ADMIN),
                )
                return "ok"
            except LastOwnerError:
                sess.rollback()
                return "last_owner_blocked"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_demote, u1_id, u1_id)
            f2 = pool.submit(_demote, u2_id, u2_id)
            outcomes = sorted([f1.result(), f2.result()])

        assert outcomes == ["last_owner_blocked", "ok"]

        with Session(db_engine) as verify_sess:
            remaining_owners = list(
                verify_sess.scalars(
                    select(Membership).where(
                        Membership.organization_id == org_id,
                        Membership.role == MembershipRole.OWNER.value,
                    )
                ).all()
            )
            assert len(remaining_owners) == 1
    finally:
        with Session(db_engine) as cleanup_sess:
            cleanup_sess.execute(delete(Organization).where(Organization.id == org_id))
            cleanup_sess.execute(delete(User).where(User.id.in_([u1_id, u2_id])))
            cleanup_sess.commit()
