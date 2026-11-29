"""Authentication business workflows, session issuance, and refresh rotation."""

import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_dummy_password,
    verify_password,
)
from app.models.user import User
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AuthenticatedUserResponse,
    LoginRequest,
    OrganizationMembershipSummary,
    RegisterRequest,
)

logger = logging.getLogger(__name__)


class AuthError(Exception):
    """Base domain exception for authentication failures."""


class EmailAlreadyExistsError(AuthError):
    """Raised when attempting to register with an already-used email."""


class InvalidCredentialsError(AuthError):
    """Raised when login credentials are invalid."""


class InactiveUserError(AuthError):
    """Raised when an inactive account attempts authentication."""


class InvalidRefreshTokenError(AuthError):
    """Raised when refresh token validation, rotation, or reuse detection fails."""


@dataclass(frozen=True)
class AuthSessionResult:
    """Result returned upon registration, login, or refresh."""

    user: AuthenticatedUserResponse
    access_token: str
    refresh_token: str | None


def _slugify_workspace_name(name: str) -> str:
    """Convert an organization name into a clean URL-safe slug."""
    normalized = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (normalized or "workspace")[:80]


def to_authenticated_user_response(user: User) -> AuthenticatedUserResponse:
    """Map a User ORM model and its memberships to a safe Pydantic DTO."""
    organizations = [
        OrganizationMembershipSummary(
            organization_id=membership.organization_id,
            organization_name=membership.organization.name,
            organization_slug=membership.organization.slug,
            role=membership.role,
        )
        for membership in user.memberships
        if membership.organization is not None
    ]
    return AuthenticatedUserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        created_at=user.created_at,
        organizations=organizations,
    )


class AuthService:
    """Coordinates user registration, login, refresh rotation, and logout."""

    def __init__(self, db: Session, settings: Settings) -> None:
        self._db = db
        self._settings = settings
        self._users = UserRepository(db)
        self._organizations = OrganizationRepository(db)
        self._refresh_tokens = RefreshTokenRepository(db)

    def _generate_unique_org_slug(self, organization_name: str) -> str:
        """Generate a unique organization slug, appending random entropy on collision."""
        base_slug = _slugify_workspace_name(organization_name)
        if not self._organizations.slug_exists(base_slug):
            return base_slug
        for _ in range(5):
            candidate = f"{base_slug[:70]}-{secrets.token_hex(3)}"
            if not self._organizations.slug_exists(candidate):
                return candidate
        return f"{base_slug[:64]}-{uuid.uuid4().hex[:8]}"

    def _issue_session_tokens(
        self,
        *,
        user: User,
        user_agent: str | None,
        ip_address: str | None,
        token_family_id: uuid.UUID | None = None,
    ) -> tuple[str, str, uuid.UUID]:
        """Create and persist a refresh token row and mint a short-lived access JWT."""
        family_id = token_family_id or uuid.uuid4()
        raw_refresh = generate_refresh_token()
        expires_at = datetime.now(UTC) + timedelta(
            days=self._settings.auth_refresh_token_expire_days
        )
        record = self._refresh_tokens.create(
            user_id=user.id,
            token_family_id=family_id,
            token_hash=hash_refresh_token(raw_refresh),
            expires_at=expires_at,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        access_token = create_access_token(user.id, self._settings)
        return access_token, raw_refresh, record.id

    def register(
        self,
        payload: RegisterRequest,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthSessionResult:
        """Register a user, default organization, and 'owner' membership in one transaction."""
        if self._users.get_by_email(payload.email) is not None:
            raise EmailAlreadyExistsError("An account with this email already exists.")

        workspace_name = payload.organization_name or f"{payload.full_name}'s Workspace"
        workspace_slug = self._generate_unique_org_slug(workspace_name)
        password_hash = hash_password(payload.password)

        try:
            user = self._users.create(
                email=payload.email,
                password_hash=password_hash,
                full_name=payload.full_name,
            )
            self._organizations.create_with_owner(
                name=workspace_name,
                slug=workspace_slug,
                owner_user_id=user.id,
            )
            access_token, raw_refresh, _ = self._issue_session_tokens(
                user=user,
                user_agent=user_agent,
                ip_address=ip_address,
            )
            self._db.commit()
        except IntegrityError as exc:
            self._db.rollback()
            raise EmailAlreadyExistsError("An account with this email already exists.") from exc
        except Exception:
            self._db.rollback()
            raise

        hydrated_user = self._users.get_by_id_with_memberships(user.id)
        if hydrated_user is None:
            raise RuntimeError("Registered user could not be loaded.")

        logger.info("Registered new user id=%s", hydrated_user.id)
        return AuthSessionResult(
            user=to_authenticated_user_response(hydrated_user),
            access_token=access_token,
            refresh_token=raw_refresh,
        )

    def login(
        self,
        payload: LoginRequest,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthSessionResult:
        """Verify user credentials and issue a new session token family."""
        user = self._users.get_by_email(payload.email)
        if user is None:
            verify_dummy_password(payload.password)
            raise InvalidCredentialsError("Invalid email or password.")

        if not verify_password(payload.password, user.password_hash):
            raise InvalidCredentialsError("Invalid email or password.")

        if not user.is_active:
            raise InactiveUserError("User account is inactive.")

        access_token, raw_refresh, _ = self._issue_session_tokens(
            user=user,
            user_agent=user_agent,
            ip_address=ip_address,
        )
        self._db.commit()
        logger.info("Authenticated user id=%s", user.id)
        return AuthSessionResult(
            user=to_authenticated_user_response(user),
            access_token=access_token,
            refresh_token=raw_refresh,
        )

    def refresh_session(
        self,
        raw_refresh_token: str | None,
        *,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> AuthSessionResult:
        """Rotate refresh token with multi-tab grace window and reuse detection."""
        if not raw_refresh_token:
            raise InvalidRefreshTokenError("Missing refresh token.")

        token_hash = hash_refresh_token(raw_refresh_token)
        record = self._refresh_tokens.get_by_token_hash_for_update(token_hash)
        if record is None:
            raise InvalidRefreshTokenError("Invalid refresh token.")

        now = datetime.now(UTC)

        # Handle already-revoked or already-rotated tokens.
        if record.revoked_at is not None:
            grace_delta = timedelta(seconds=self._settings.auth_refresh_grace_seconds)
            within_grace = (
                record.replaced_by_token_id is not None
                and grace_delta.total_seconds() > 0
                and (now - record.revoked_at) <= grace_delta
            )
            if within_grace and record.replaced_by_token_id is not None:
                replacement = self._refresh_tokens.get_by_id(record.replaced_by_token_id)
                if (
                    replacement is not None
                    and replacement.revoked_at is None
                    and replacement.expires_at > now
                ):
                    user = self._users.get_by_id_with_memberships(record.user_id)
                    if user is None or not user.is_active:
                        raise InactiveUserError("User account is inactive.")
                    # Multi-tab concurrent refresh grace hit: return a fresh access token
                    # without overwriting the rotated refresh cookie already held by the browser.
                    access_token = create_access_token(user.id, self._settings)
                    self._db.commit()
                    return AuthSessionResult(
                        user=to_authenticated_user_response(user),
                        access_token=access_token,
                        refresh_token=None,
                    )

            # Outside grace window or family already logged out -> reuse detection!
            self._refresh_tokens.revoke_family(record.token_family_id, now)
            self._db.commit()
            logger.warning(
                "Refresh token reuse detected; revoked family=%s user_id=%s",
                record.token_family_id,
                record.user_id,
            )
            raise InvalidRefreshTokenError("Refresh token has been revoked.")

        if record.expires_at <= now:
            record.revoked_at = now
            self._db.commit()
            raise InvalidRefreshTokenError("Refresh token has expired.")

        user = self._users.get_by_id_with_memberships(record.user_id)
        if user is None:
            raise InvalidRefreshTokenError("User not found.")
        if not user.is_active:
            raise InactiveUserError("User account is inactive.")

        access_token, new_raw_refresh, new_record_id = self._issue_session_tokens(
            user=user,
            user_agent=user_agent,
            ip_address=ip_address,
            token_family_id=record.token_family_id,
        )
        record.revoked_at = now
        record.replaced_by_token_id = new_record_id
        self._db.commit()

        return AuthSessionResult(
            user=to_authenticated_user_response(user),
            access_token=access_token,
            refresh_token=new_raw_refresh,
        )

    def logout(self, raw_refresh_token: str | None) -> None:
        """Revoke the active refresh token family for the current browser session."""
        if not raw_refresh_token:
            return
        token_hash = hash_refresh_token(raw_refresh_token)
        record = self._refresh_tokens.get_by_token_hash_for_update(token_hash)
        if record is None:
            return
        self._refresh_tokens.revoke_family(record.token_family_id, datetime.now(UTC))
        self._db.commit()
        logger.info(
            "Revoked refresh token family=%s for user_id=%s",
            record.token_family_id,
            record.user_id,
        )
