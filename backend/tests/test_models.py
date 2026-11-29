"""Database ORM model, relationship, and constraint tests against PostgreSQL."""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Membership,
    MembershipRole,
    Organization,
    Project,
    ProjectStatus,
    User,
)


def test_create_models_and_relationships(db_session: Session) -> None:
    """User, Organization, Membership, and Project persist and traverse relationships."""
    user = User(
        email="architect@opspilot.local",
        password_hash="not-a-real-hash-placeholder",
        full_name="Lead Architect",
    )
    org = Organization(name="Acme Engineering", slug="acme-eng")
    membership = Membership(
        user=user,
        organization=org,
        role=MembershipRole.OWNER.value,
    )
    project = Project(
        organization=org,
        name="Core Platform",
        slug="core-platform",
        description="Primary repository investigation workspace.",
        status=ProjectStatus.ACTIVE.value,
    )

    db_session.add_all([user, org, membership, project])
    db_session.commit()
    db_session.refresh(user)
    db_session.refresh(org)
    db_session.refresh(project)

    assert user.id is not None
    assert user.is_active is True
    assert user.created_at is not None
    assert len(user.memberships) == 1
    assert user.memberships[0].organization.slug == "acme-eng"

    assert len(org.memberships) == 1
    assert org.memberships[0].user.email == "architect@opspilot.local"
    assert len(org.projects) == 1
    assert org.projects[0].slug == "core-platform"
    assert project.organization.id == org.id


def test_unique_email_constraint(db_session: Session) -> None:
    """Duplicate user email addresses are rejected by PostgreSQL."""
    u1 = User(email="dup@opspilot.local", password_hash="hash1", full_name="User One")
    u2 = User(email="dup@opspilot.local", password_hash="hash2", full_name="User Two")
    db_session.add(u1)
    db_session.commit()

    db_session.add(u2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_unique_organization_slug_constraint(db_session: Session) -> None:
    """Duplicate organization slugs are rejected by PostgreSQL."""
    o1 = Organization(name="Org One", slug="shared-slug")
    o2 = Organization(name="Org Two", slug="shared-slug")
    db_session.add(o1)
    db_session.commit()

    db_session.add(o2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_duplicate_membership_prevented(db_session: Session) -> None:
    """A user cannot hold duplicate memberships in the same organization."""
    user = User(email="member@opspilot.local", password_hash="hash", full_name="Member")
    org = Organization(name="Tenant A", slug="tenant-a")
    m1 = Membership(user=user, organization=org, role=MembershipRole.MEMBER.value)
    db_session.add_all([user, org, m1])
    db_session.commit()

    m2 = Membership(
        user_id=user.id,
        organization_id=org.id,
        role=MembershipRole.ADMIN.value,
    )
    db_session.add(m2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_invalid_membership_role_rejected(db_session: Session) -> None:
    """Membership role check constraint rejects unsupported role names."""
    user = User(email="role@opspilot.local", password_hash="hash", full_name="Role Test")
    org = Organization(name="Tenant Role", slug="tenant-role")
    db_session.add_all([user, org])
    db_session.commit()

    bad_membership = Membership(user_id=user.id, organization_id=org.id, role="superadmin")
    db_session.add(bad_membership)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_project_scoping_and_safe_cascade_behavior(db_session: Session) -> None:
    """Projects scope uniquely per organization and org deletion preserves users."""
    user = User(email="owner@opspilot.local", password_hash="hash", full_name="Owner")
    org_a = Organization(name="Org A", slug="org-a")
    org_b = Organization(name="Org B", slug="org-b")
    db_session.add_all([user, org_a, org_b])
    db_session.commit()

    db_session.add(Membership(user_id=user.id, organization_id=org_a.id, role="owner"))
    p_a = Project(organization_id=org_a.id, name="API", slug="api")
    p_b = Project(organization_id=org_b.id, name="API", slug="api")
    db_session.add_all([p_a, p_b])
    db_session.commit()

    p_a_id = p_a.id
    p_b_id = p_b.id

    # Duplicate slug within the same organization is rejected.
    dup_project = Project(organization_id=org_a.id, name="API Duplicate", slug="api")
    db_session.add(dup_project)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Deleting org_a removes its membership and project, while preserving the user.
    db_session.delete(org_a)
    db_session.commit()

    surviving_user = db_session.get(User, user.id)
    surviving_project = db_session.get(Project, p_b_id)
    assert surviving_user is not None
    assert surviving_project is not None
    assert db_session.get(Project, p_a_id) is None
