"""Business workflows for two-stage GitHub App installation and PKCE verification."""

import json
import logging
import secrets
import uuid
from datetime import UTC, datetime

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.github import (
    GitHubAppClient,
    GitHubInstallationMetadata,
    GitHubInstallationRevokedError,
    GitHubInstallationSuspendedError,
    GitHubInsufficientPermissionsError,
    GitHubInvalidAppJWTError,
    compute_pkce_s256_challenge,
    generate_pkce_verifier,
)
from app.models.integration import Integration, IntegrationStatus
from app.models.membership import MembershipRole
from app.models.organization import Organization
from app.models.user import User
from app.repositories.integration_repository import IntegrationRepository
from app.repositories.membership_repository import MembershipRepository
from app.schemas.integration import IntegrationResponse
from app.services.github_token_service import GitHubTokenService

logger = logging.getLogger(__name__)

_ADMIN_ROLES = {MembershipRole.OWNER, MembershipRole.ADMIN}


class IntegrationError(Exception):
    """Base domain error for GitHub integration operations."""


class IntegrationNotFoundError(IntegrationError):
    """Raised when an integration does not exist inside the organization."""


class InvalidOAuthStateError(IntegrationError):
    """Raised when Stage 1 or Stage 2 state is missing, expired, replayed, or mismatched."""


class OAuthPermissionDeniedError(IntegrationError):
    """Raised when the user no longer holds owner/admin role or owns the installation."""


class GitHubPendingApprovalError(IntegrationError):
    """Raised when setup_action=request indicates GitHub org admin approval is pending."""


class GitHubOAuthCancelledError(IntegrationError):
    """Raised when the user cancels OAuth authorization on GitHub."""


def to_integration_response(
    integration: Integration,
    *,
    repository_count: int = 0,
) -> IntegrationResponse:
    """Serialize an Integration ORM row safely (zero tokens or secrets)."""
    permissions = (
        {str(k): str(v) for k, v in integration.permissions_json.items()}
        if isinstance(integration.permissions_json, dict)
        else {}
    )
    return IntegrationResponse(
        id=integration.id,
        organization_id=integration.organization_id,
        provider=integration.provider,
        installation_id=integration.installation_id,
        external_account_id=integration.external_account_id,
        external_account_login=integration.external_account_login,
        external_account_type=integration.external_account_type,
        repository_selection=integration.repository_selection,
        permissions=permissions,
        status=integration.status,
        last_validated_at=integration.last_validated_at,
        repository_count=repository_count,
        created_at=integration.created_at,
        updated_at=integration.updated_at,
    )


def _has_required_read_permissions(metadata: GitHubInstallationMetadata) -> bool:
    """Ensure GitHub granted at least read access to metadata and contents."""
    return (
        metadata.permissions.get("metadata") in ("read", "write")
        and metadata.permissions.get("contents") in ("read", "write")
    )


class IntegrationService:
    """Coordinates two-stage GitHub App installation, PKCE verification, and lifecycle."""

    def __init__(
        self,
        db: Session,
        settings: Settings,
        github_client: GitHubAppClient,
        redis_client: Redis | None,
        token_service: GitHubTokenService | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._github = github_client
        self._redis = redis_client
        self._integrations = IntegrationRepository(db)
        self._memberships = MembershipRepository(db)
        self._token_service = token_service or GitHubTokenService(
            settings=settings,
            github_client=github_client,
            redis_client=redis_client,
        )

    @staticmethod
    def _install_state_key(state: str) -> str:
        return f"opspilot:gh:install_state:{state}"

    @staticmethod
    def _oauth_state_key(state: str) -> str:
        return f"opspilot:gh:oauth_state:{state}"

    def _require_redis(self) -> Redis:
        if self._redis is None:
            raise IntegrationError("Redis state store is required for GitHub App callbacks.")
        return self._redis

    def _consume_state(self, key: str) -> dict[str, str]:
        """Atomically consume a single-use Redis state payload."""
        redis = self._require_redis()
        try:
            raw = redis.getdel(key)
        except RedisError as exc:
            raise IntegrationError("Unable to verify installation session state.") from exc

        if not raw:
            raise InvalidOAuthStateError("GitHub session state is missing or expired.")
        try:
            data = json.loads(str(raw))
        except Exception as exc:
            raise InvalidOAuthStateError("Malformed GitHub session state.") from exc
        if not isinstance(data, dict):
            raise InvalidOAuthStateError("Invalid GitHub session state payload.")
        return {str(k): str(v) for k, v in data.items()}

    def _verify_admin_membership(self, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Revalidate caller holds active owner or admin membership inside org_id."""
        membership = self._memberships.get_membership(org_id, user_id)
        if membership is None:
            raise OAuthPermissionDeniedError("You are no longer a member of this organization.")
        if MembershipRole(membership.role) not in _ADMIN_ROLES:
            raise OAuthPermissionDeniedError(
                "Owner or admin role in this organization is required."
            )

    def start_github_installation(
        self,
        organization: Organization,
        actor_user: User,
    ) -> str:
        """Stage 1 initiation: generate single-use state and return GitHub App install URL."""
        self._github.ensure_app_configured()
        redis = self._require_redis()

        install_state = secrets.token_urlsafe(32)
        state_payload = json.dumps(
            {
                "user_id": str(actor_user.id),
                "organization_id": str(organization.id),
                "created_at": datetime.now(UTC).isoformat(),
            }
        )
        try:
            redis.setex(
                self._install_state_key(install_state),
                self._settings.github_state_ttl_seconds,
                state_payload,
            )
        except RedisError as exc:
            raise IntegrationError("Unable to initiate GitHub installation state.") from exc

        return self._github.build_installation_url(install_state)

    def handle_installation_callback(
        self,
        *,
        current_user: User,
        state: str | None,
        installation_id: int | None,
        setup_action: str | None,
    ) -> str:
        """Stage 1 callback -> Stage 2 PKCE authorization redirect URL."""
        if not state:
            raise InvalidOAuthStateError("Missing GitHub installation state.")

        state_data = self._consume_state(self._install_state_key(state))
        if state_data.get("user_id") != str(current_user.id):
            raise OAuthPermissionDeniedError(
                "Authenticated user does not match installation initiator."
            )

        try:
            org_id = uuid.UUID(state_data["organization_id"])
        except (KeyError, ValueError) as exc:
            raise InvalidOAuthStateError("Invalid organization binding in state.") from exc

        self._verify_admin_membership(org_id, current_user.id)

        if setup_action == "request":
            raise GitHubPendingApprovalError(
                "GitHub organization administrator approval is required before this "
                "installation becomes active."
            )

        if setup_action not in (None, "install", "update"):
            raise InvalidOAuthStateError("Unsupported GitHub setup action.")

        if installation_id is None or installation_id <= 0:
            raise InvalidOAuthStateError("Missing or invalid GitHub installation ID.")

        oauth_state = secrets.token_urlsafe(32)
        code_verifier = generate_pkce_verifier()
        code_challenge = compute_pkce_s256_challenge(code_verifier)

        oauth_payload = json.dumps(
            {
                "user_id": str(current_user.id),
                "organization_id": str(org_id),
                "installation_id": str(installation_id),
                "code_verifier": code_verifier,
                "created_at": datetime.now(UTC).isoformat(),
            }
        )
        redis = self._require_redis()
        try:
            redis.setex(
                self._oauth_state_key(oauth_state),
                self._settings.github_state_ttl_seconds,
                oauth_payload,
            )
        except RedisError as exc:
            raise IntegrationError("Unable to store OAuth PKCE state.") from exc

        return self._github.build_oauth_authorize_url(
            state=oauth_state,
            code_challenge=code_challenge,
        )

    def handle_oauth_callback(
        self,
        *,
        current_user: User,
        state: str | None,
        code: str | None,
        error: str | None = None,
    ) -> IntegrationResponse:
        """Stage 2 callback: consume OAuth state, exchange PKCE code, verify ownership & persist."""
        if not state:
            raise InvalidOAuthStateError("Missing GitHub OAuth state.")

        # Always atomically consume state even on GitHub cancellation/error.
        state_data = self._consume_state(self._oauth_state_key(state))

        if error:
            raise GitHubOAuthCancelledError(f"GitHub authorization declined: {error}")

        if state_data.get("user_id") != str(current_user.id):
            raise OAuthPermissionDeniedError(
                "Authenticated user does not match OAuth initiator."
            )

        try:
            org_id = uuid.UUID(state_data["organization_id"])
            installation_id = int(state_data["installation_id"])
        except (KeyError, ValueError) as exc:
            raise InvalidOAuthStateError("Invalid OAuth state payload.") from exc

        code_verifier = state_data.get("code_verifier", "")
        if not code or not code_verifier:
            raise InvalidOAuthStateError("Missing authorization code or PKCE verifier.")

        self._verify_admin_membership(org_id, current_user.id)

        # Exchange code + PKCE verifier -> temporary in-memory user token (never persisted).
        user_access_token = self._github.exchange_oauth_code(
            code=code,
            code_verifier=code_verifier,
        )
        try:
            accessible = self._github.list_user_installations(user_access_token)
        finally:
            user_access_token = ""

        if installation_id not in {item.installation_id for item in accessible}:
            raise OAuthPermissionDeniedError(
                "The GitHub user does not have access to the requested installation."
            )

        # Authoritatively inspect installation using the backend GitHub App RS256 JWT.
        metadata = self._github.get_installation(installation_id)
        if (
            self._settings.github_app_id
            and metadata.app_id is not None
            and str(metadata.app_id) != str(self._settings.github_app_id)
        ):
            raise OAuthPermissionDeniedError(
                "Returned installation does not belong to this GitHub App."
            )

        if not _has_required_read_permissions(metadata):
            raise GitHubInsufficientPermissionsError(
                "GitHub App installation is missing required read-only Contents "
                "or Metadata permissions."
            )

        now = datetime.now(UTC)
        integration = self._integrations.upsert_github_installation(
            organization_id=org_id,
            installation_id=metadata.installation_id,
            external_account_id=metadata.account_id,
            external_account_login=metadata.account_login,
            external_account_type=metadata.account_type,
            repository_selection=metadata.repository_selection,
            permissions_json=metadata.permissions,
            status=IntegrationStatus.ACTIVE,
            connected_by_user_id=current_user.id,
            validated_at=now,
        )
        self._db.commit()
        repo_count = self._integrations.count_linked_repositories(org_id, integration.id)
        logger.info(
            "Connected GitHub installation_id=%s for org_id=%s by user_id=%s",
            integration.installation_id,
            org_id,
            current_user.id,
        )
        return to_integration_response(integration, repository_count=repo_count)

    def list_integrations(self, organization: Organization) -> list[IntegrationResponse]:
        """List all GitHub App installations linked to an organization."""
        rows = self._integrations.list_with_repository_counts(organization.id)
        return [
            to_integration_response(integration, repository_count=repo_count)
            for integration, repo_count in rows
        ]

    def refresh_integration(
        self,
        organization: Organization,
        integration_id: uuid.UUID,
    ) -> IntegrationResponse:
        """Re-validate an installation's status and permissions via GitHub App JWT."""
        integration = self._integrations.get_by_org_and_id(organization.id, integration_id)
        if integration is None:
            raise IntegrationNotFoundError("Integration not found.")

        now = datetime.now(UTC)
        try:
            metadata = self._github.get_installation(integration.installation_id)
        except GitHubInvalidAppJWTError:
            # App JWT failure indicates backend key/config clock issue — never revoke installation!
            raise
        except GitHubInstallationRevokedError:
            self._integrations.update_status(
                integration,
                status=IntegrationStatus.REVOKED,
                validated_at=now,
            )
            self._db.commit()
            self._token_service.invalidate_cached_token(organization.id, integration.id)
            raise
        except GitHubInstallationSuspendedError:
            self._integrations.update_status(
                integration,
                status=IntegrationStatus.SUSPENDED,
                validated_at=now,
            )
            self._db.commit()
            self._token_service.invalidate_cached_token(organization.id, integration.id)
            raise

        next_status = (
            IntegrationStatus.ACTIVE
            if _has_required_read_permissions(metadata)
            else IntegrationStatus.ERROR
        )
        integration.external_account_id = metadata.account_id
        integration.external_account_login = metadata.account_login
        integration.external_account_type = metadata.account_type
        integration.repository_selection = metadata.repository_selection
        integration.permissions_json = metadata.permissions
        self._integrations.update_status(integration, status=next_status, validated_at=now)
        self._db.commit()

        if next_status != IntegrationStatus.ACTIVE:
            self._token_service.invalidate_cached_token(organization.id, integration.id)

        repo_count = self._integrations.count_linked_repositories(organization.id, integration.id)
        return to_integration_response(integration, repository_count=repo_count)

    def disconnect_integration(
        self,
        organization: Organization,
        integration_id: uuid.UUID,
    ) -> None:
        """Remove an organization integration while preserving linked repository records."""
        integration = self._integrations.get_by_org_and_id(organization.id, integration_id)
        if integration is None:
            raise IntegrationNotFoundError("Integration not found.")

        self._integrations.delete(integration)
        self._db.commit()
        self._token_service.invalidate_cached_token(organization.id, integration_id)
        logger.info(
            "Disconnected integration_id=%s from org_id=%s",
            integration_id,
            organization.id,
        )
