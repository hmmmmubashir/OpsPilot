"""GitHub App HTTP adapter, RS256 App JWT builder, PKCE helpers, and error taxonomy."""

import base64
import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from app.core.config import Settings

logger = logging.getLogger(__name__)


class GitHubAPIError(Exception):
    """Base error for sanitized GitHub App and upstream API failures."""

    code: str = "github_upstream_error"
    http_status: int = 502


class GitHubConfigurationError(GitHubAPIError):
    """Raised when GitHub App credentials or private key are missing/invalid."""

    code = "github_not_configured"
    http_status = 503


class GitHubInvalidAppJWTError(GitHubAPIError):
    """Raised when GitHub rejects the App's RS256 JWT (must not revoke installations)."""

    code = "github_invalid_app_jwt"
    http_status = 502


class GitHubTokenExpiredError(GitHubAPIError):
    """Raised when an installation access token receives 401 Unauthorized."""

    code = "github_token_expired"
    http_status = 401


class GitHubInstallationRevokedError(GitHubAPIError):
    """Raised when an installation was uninstalled or removed on GitHub (404)."""

    code = "github_installation_revoked"
    http_status = 409


class GitHubInstallationSuspendedError(GitHubAPIError):
    """Raised when an organization/user suspended the GitHub App installation."""

    code = "github_installation_suspended"
    http_status = 409


class GitHubInsufficientPermissionsError(GitHubAPIError):
    """Raised when GitHub denies access or required read-only scopes are absent."""

    code = "github_insufficient_permissions"
    http_status = 403


class GitHubRateLimitError(GitHubAPIError):
    """Base class for primary and secondary GitHub rate limits."""

    http_status = 429

    def __init__(self, message: str, retry_after_seconds: int = 60) -> None:
        self.retry_after_seconds = max(1, retry_after_seconds)
        super().__init__(message)


class GitHubPrimaryRateLimitError(GitHubRateLimitError):
    """Raised when GitHub X-RateLimit-Remaining reaches 0."""

    code = "github_primary_rate_limit"


class GitHubSecondaryRateLimitError(GitHubRateLimitError):
    """Raised when GitHub triggers abuse/secondary rate limiting."""

    code = "github_secondary_rate_limit"


class GitHubUpstreamServerError(GitHubAPIError):
    """Raised when GitHub returns HTTP 5xx."""

    code = "github_upstream_server_error"
    http_status = 502


class GitHubNetworkError(GitHubAPIError):
    """Raised on network timeouts or transport connectivity errors."""

    code = "github_network_error"
    http_status = 503


class GitHubOAuthExchangeError(GitHubAPIError):
    """Raised when OAuth code exchange returns an error (even on HTTP 200)."""

    code = "github_oauth_exchange_failed"
    http_status = 400


class GitHubRepositoryNotAccessibleError(GitHubAPIError):
    """Raised when a repository does not exist or is not granted to the installation."""

    code = "github_repository_not_accessible"
    http_status = 404


class GitHubBlobTooLargeError(GitHubAPIError):
    """Raised when a repository Git blob exceeds configured maximum file size."""

    code = "github_blob_too_large"
    http_status = 422


class GitHubRefAlreadyExistsError(GitHubAPIError):
    """Raised when attempting to create a Git reference that already exists remotely."""

    code = "github_ref_already_exists"
    http_status = 409


class GitHubUnprocessableEntityError(GitHubAPIError):
    """Raised when GitHub rejects a Git Data or Pull Request payload with HTTP 422."""

    code = "github_unprocessable_entity"
    http_status = 422


class GitHubPullRequestAlreadyExistsError(GitHubAPIError):
    """Raised when GitHub reports a Pull Request already exists for head -> base."""

    code = "github_pull_request_already_exists"
    http_status = 409


GITHUB_READ_ONLY_PERMISSIONS: dict[str, str] = {
    "contents": "read",
    "metadata": "read",
}

GITHUB_EXECUTION_WRITE_PERMISSIONS: dict[str, str] = {
    "contents": "write",
    "pull_requests": "write",
    "metadata": "read",
}


@dataclass(frozen=True)
class GitHubBranchHead:
    """Authoritative branch HEAD commit and root tree SHA."""

    branch: str
    commit_sha: str
    tree_sha: str


@dataclass(frozen=True)
class GitHubTreeEntry:
    """Single node returned by GitHub Git Trees API."""

    path: str
    mode: str
    entry_type: str
    sha: str
    size: int


@dataclass(frozen=True)
class GitHubTreeResult:
    """Parsed response from GitHub Git Trees API."""

    sha: str
    entries: list[GitHubTreeEntry]
    truncated: bool


@dataclass(frozen=True)
class GitHubRepositoryMetadata:
    """Authoritative read-only GitHub repository metadata."""

    github_repo_id: int
    owner_name: str
    repo_name: str
    full_name: str
    default_branch: str
    is_private: bool
    description: str | None
    html_url: str


@dataclass(frozen=True)
class GitHubRepositoryPage:
    """Paginated slice of repositories granted to a GitHub App installation."""

    items: list[GitHubRepositoryMetadata]
    total_count: int
    page: int
    per_page: int


@dataclass(frozen=True)
class GitHubInstallationMetadata:
    """Authoritative GitHub App installation metadata returned by GitHub."""

    installation_id: int
    app_id: int | None
    account_id: int
    account_login: str
    account_type: str
    repository_selection: str
    permissions: dict[str, str]
    suspended_at: datetime | None


@dataclass(frozen=True)
class GitHubInstallationToken:
    """Ephemeral installation access token minted by GitHub (opaque string)."""

    token: str
    expires_at: datetime
    permissions: dict[str, str]


@dataclass(frozen=True)
class GitHubPathContent:
    """Single-path metadata from GitHub Repository Contents API."""

    path: str
    entry_type: str
    sha: str
    size: int


@dataclass(frozen=True)
class GitHubGitCommit:
    """Git commit metadata returned by GitHub Git Data API."""

    sha: str
    tree_sha: str
    parents: list[str]
    message: str


@dataclass(frozen=True)
class GitHubRef:
    """Git reference object returned by GitHub Git Refs API."""

    ref: str
    sha: str
    node_id: str | None = None


@dataclass(frozen=True)
class GitHubPullRequest:
    """GitHub Pull Request metadata returned by Pull Requests API."""

    number: int
    url: str
    html_url: str
    state: str
    title: str
    body: str
    head_ref: str
    head_sha: str
    base_ref: str
    draft: bool


def generate_pkce_verifier() -> str:
    """Generate a high-entropy RFC 7636 PKCE code verifier (43..128 chars)."""
    return secrets.token_urlsafe(64)


def compute_pkce_s256_challenge(code_verifier: str) -> str:
    """Calculate the unpadded base64url SHA-256 PKCE S256 challenge."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _parse_github_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 GitHub timestamp safely into UTC datetime."""
    if not isinstance(value, str) or not value:
        return None
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _compute_retry_after(headers: httpx.Headers) -> int:
    """Extract Retry-After or X-RateLimit-Reset seconds cleanly."""
    retry_after_raw = headers.get("retry-after")
    if retry_after_raw and retry_after_raw.isdigit():
        return max(1, int(retry_after_raw))

    reset_raw = headers.get("x-ratelimit-reset")
    if reset_raw and reset_raw.isdigit():
        delta = int(reset_raw) - int(datetime.now(UTC).timestamp())
        return max(1, delta)
    return 60


def _extract_github_message(response: httpx.Response) -> str:
    """Safely extract message string from a GitHub error JSON response."""
    try:
        payload = response.json()
        if isinstance(payload, dict) and isinstance(payload.get("message"), str):
            return payload["message"]
    except Exception:
        pass
    return ""


def _extract_github_error_details(response: httpx.Response) -> str:
    """Collect top-level message and nested errors strings for accurate 422 classification."""
    parts: list[str] = []
    try:
        payload = response.json()
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    msg = payload.get("message")
    if isinstance(msg, str) and msg:
        parts.append(msg)
    errors = payload.get("errors")
    if isinstance(errors, list):
        for item in errors:
            if isinstance(item, str) and item:
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("message", "field", "code", "resource"):
                    val = item.get(key)
                    if isinstance(val, str) and val:
                        parts.append(val)
    return " ".join(parts)


class GitHubAppClient:
    """GitHub App integration client for read-only discovery/sync and controlled PR execution."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._transport = transport

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self._settings.github_http_timeout_seconds,
            transport=self._transport,
            follow_redirects=False,
        )

    def _load_private_key(self) -> RSAPrivateKey:
        """Load and validate the backend-only GitHub App RSA private key."""
        pem_text: str | None = None
        if self._settings.github_app_private_key:
            pem_text = self._settings.github_app_private_key.replace("\\n", "\n")
        elif self._settings.github_app_private_key_path:
            key_path = Path(self._settings.github_app_private_key_path)
            if not key_path.is_file():
                raise GitHubConfigurationError(
                    "GitHub App private key file is missing or unreadable."
                )
            pem_text = key_path.read_text(encoding="utf-8")

        if not pem_text or not pem_text.strip():
            raise GitHubConfigurationError("GitHub App private key is not configured.")

        try:
            loaded = load_pem_private_key(pem_text.encode("utf-8"), password=None)
        except Exception as exc:
            raise GitHubConfigurationError(
                "GitHub App private key is malformed or cannot be parsed."
            ) from exc

        if not isinstance(loaded, RSAPrivateKey):
            raise GitHubConfigurationError("GitHub App private key must be an RSA key.")
        return loaded

    def ensure_app_configured(self) -> None:
        """Validate all required GitHub App settings before starting flows."""
        missing: list[str] = []
        if not self._settings.github_app_id:
            missing.append("GITHUB_APP_ID")
        if not self._settings.github_app_slug:
            missing.append("GITHUB_APP_SLUG")
        if not self._settings.github_app_client_id:
            missing.append("GITHUB_APP_CLIENT_ID")
        if not self._settings.github_app_client_secret:
            missing.append("GITHUB_APP_CLIENT_SECRET")
        if missing:
            raise GitHubConfigurationError(
                f"GitHub App integration is not configured ({', '.join(missing)} missing)."
            )
        self._load_private_key()

    def build_app_jwt(self) -> str:
        """Mint a short-lived RS256 GitHub App JWT (iat - 60s, exp + 9m)."""
        if not self._settings.github_app_id:
            raise GitHubConfigurationError("GITHUB_APP_ID is not configured.")
        private_key = self._load_private_key()
        now = datetime.now(UTC)
        payload = {
            "iat": int((now - timedelta(seconds=60)).timestamp()),
            "exp": int((now + timedelta(minutes=9)).timestamp()),
            "iss": str(self._settings.github_app_id),
        }
        return jwt.encode(payload, private_key, algorithm="RS256")

    def build_installation_url(self, state: str) -> str:
        """Build Stage 1 GitHub App installation URL with opaque single-use state."""
        if not self._settings.github_app_slug:
            raise GitHubConfigurationError("GITHUB_APP_SLUG is not configured.")
        base = self._settings.github_oauth_base_url.rstrip("/")
        query = urlencode({"state": state})
        return f"{base}/apps/{self._settings.github_app_slug}/installations/new?{query}"

    def build_oauth_authorize_url(self, *, state: str, code_challenge: str) -> str:
        """Build Stage 2 GitHub OAuth authorize URL with PKCE S256 parameters."""
        if not self._settings.github_app_client_id:
            raise GitHubConfigurationError("GITHUB_APP_CLIENT_ID is not configured.")
        base = self._settings.github_oauth_base_url.rstrip("/")
        query = urlencode(
            {
                "client_id": self._settings.github_app_client_id,
                "redirect_uri": self._settings.github_app_oauth_callback_url,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{base}/login/oauth/authorize?{query}"

    def _raise_for_upstream_error(
        self,
        response: httpx.Response,
        *,
        auth_mode: str,
    ) -> None:
        """Classify GitHub HTTP error responses accurately without over-mapping."""
        status = response.status_code
        message = _extract_github_message(response)
        lowered = message.lower()

        if status >= 500:
            raise GitHubUpstreamServerError(f"GitHub API returned upstream error status {status}.")

        if status == 401:
            if auth_mode in ("app_jwt", "app_jwt_token_mint"):
                raise GitHubInvalidAppJWTError(
                    "GitHub rejected the App JWT authentication credential."
                )
            if auth_mode in ("installation_token", "installation_repo_resource"):
                raise GitHubTokenExpiredError(
                    "GitHub installation access token was rejected or expired."
                )
            raise GitHubOAuthExchangeError("GitHub rejected the temporary user access token.")

        if status == 404:
            if auth_mode in ("app_jwt", "app_jwt_token_mint", "installation_token"):
                raise GitHubInstallationRevokedError(
                    "GitHub App installation was uninstalled or is no longer accessible."
                )
            if auth_mode == "installation_repo_resource":
                raise GitHubRepositoryNotAccessibleError(
                    "GitHub repository, branch, tree, or blob was not found or is inaccessible."
                )
            raise GitHubAPIError("Requested GitHub resource was not found.")

        if status in (403, 429):
            # Primary rate limit: remaining == 0
            remaining = response.headers.get("x-ratelimit-remaining")
            if remaining == "0":
                retry_after = _compute_retry_after(response.headers)
                raise GitHubPrimaryRateLimitError(
                    "GitHub API primary rate limit exceeded.",
                    retry_after_seconds=retry_after,
                )

            # Secondary / abuse rate limit
            if (
                status == 429
                or "retry-after" in response.headers
                or "secondary rate limit" in lowered
                or "abuse detection" in lowered
            ):
                retry_after = _compute_retry_after(response.headers)
                raise GitHubSecondaryRateLimitError(
                    "GitHub API secondary rate limit exceeded.",
                    retry_after_seconds=retry_after,
                )

            # Suspended installation
            if "suspended" in lowered:
                raise GitHubInstallationSuspendedError(
                    "GitHub App installation is currently suspended."
                )

            # True permission / access failure (preserve 403, never turn into 429)
            raise GitHubInsufficientPermissionsError(
                "GitHub denied access due to insufficient installation or repository permissions."
            )

        if status == 422:
            details_lower = _extract_github_error_details(response).lower() or lowered
            if "reference already exists" in details_lower:
                raise GitHubRefAlreadyExistsError("Target Git reference already exists on GitHub.")
            if "a pull request already exists" in details_lower:
                raise GitHubPullRequestAlreadyExistsError(
                    "A pull request already exists for this branch on GitHub."
                )
            if (
                auth_mode == "app_jwt_token_mint"
                and "permission" in details_lower
                and any(
                    phrase in details_lower
                    for phrase in (
                        "not granted",
                        "ungranted",
                        "not permitted",
                        "not authorized",
                        "does not have",
                    )
                )
            ):
                raise GitHubInsufficientPermissionsError(
                    "GitHub installation has not been granted the requested permissions."
                )
            raise GitHubUnprocessableEntityError(
                f"GitHub rejected request payload: {message or 'unprocessable entity'}."
            )

        raise GitHubAPIError(f"Unexpected GitHub API response status {status}.")

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        auth_mode: str,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        """Execute a GitHub HTTP call cleanly with classified transport & API errors."""
        try:
            with self._new_client() as client:
                response = client.request(method, url, headers=headers, json=json_body)
        except httpx.RequestError as exc:
            raise GitHubNetworkError("Failed to communicate with GitHub API.") from exc

        if response.status_code >= 400:
            self._raise_for_upstream_error(response, auth_mode=auth_mode)

        try:
            return response.json()
        except Exception as exc:
            raise GitHubUpstreamServerError("GitHub API returned non-JSON payload.") from exc

    def exchange_oauth_code(self, *, code: str, code_verifier: str) -> str:
        """Exchange Stage 2 authorization code + PKCE verifier for a temporary user token."""
        if not self._settings.github_app_client_id or not self._settings.github_app_client_secret:
            raise GitHubConfigurationError("GitHub App OAuth client credentials are missing.")

        url = f"{self._settings.github_oauth_base_url.rstrip('/')}/login/oauth/access_token"
        form_data = {
            "client_id": self._settings.github_app_client_id,
            "client_secret": self._settings.github_app_client_secret,
            "code": code,
            "redirect_uri": self._settings.github_app_oauth_callback_url,
            "code_verifier": code_verifier,
        }
        try:
            with self._new_client() as client:
                response = client.post(
                    url,
                    data=form_data,
                    headers={"Accept": "application/json"},
                )
        except httpx.RequestError as exc:
            raise GitHubNetworkError("Failed to exchange GitHub authorization code.") from exc

        if response.status_code >= 500:
            raise GitHubUpstreamServerError(
                f"GitHub OAuth endpoint failed with status {response.status_code}."
            )
        if response.status_code >= 400:
            raise GitHubOAuthExchangeError("GitHub rejected the authorization code exchange.")

        try:
            payload = response.json()
        except Exception as exc:
            raise GitHubOAuthExchangeError("Invalid OAuth token response payload.") from exc

        # GitHub commonly returns HTTP 200 with {"error": "..."} on invalid code/verifier!
        if not isinstance(payload, dict) or payload.get("error"):
            err_code = payload.get("error") if isinstance(payload, dict) else "invalid_response"
            raise GitHubOAuthExchangeError(f"GitHub OAuth exchange error: {err_code}.")

        token = payload.get("access_token")
        if not isinstance(token, str) or not token:
            raise GitHubOAuthExchangeError("GitHub OAuth response omitted an access token.")
        return token

    def list_user_installations(self, user_access_token: str) -> list[GitHubInstallationMetadata]:
        """List installations accessible to the temporary user token across pages."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        headers = {
            "Authorization": f"Bearer {user_access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        installations: list[GitHubInstallationMetadata] = []
        page = 1
        while page <= 20:
            payload = self._request_json(
                "GET",
                f"{base_api}/user/installations?per_page=100&page={page}",
                headers=headers,
                auth_mode="user_token",
            )
            items = payload.get("installations", []) if isinstance(payload, dict) else []
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if isinstance(item, dict):
                    installations.append(self._parse_installation(item))
            total_count = payload.get("total_count")
            if isinstance(total_count, int) and len(installations) >= total_count:
                break
            if len(items) < 100:
                break
            page += 1
        return installations

    def get_installation(self, installation_id: int) -> GitHubInstallationMetadata:
        """Retrieve authoritative installation details using the GitHub App RS256 JWT."""
        app_jwt = self.build_app_jwt()
        base_api = self._settings.github_api_base_url.rstrip("/")
        payload = self._request_json(
            "GET",
            f"{base_api}/app/installations/{installation_id}",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            auth_mode="app_jwt",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected installation payload from GitHub.")
        parsed = self._parse_installation(payload)
        if parsed.suspended_at is not None:
            raise GitHubInstallationSuspendedError("GitHub App installation is suspended.")
        return parsed

    def mint_installation_token(
        self,
        installation_id: int,
        *,
        repository_ids: list[int] | None = None,
        permissions: dict[str, str] | None = None,
    ) -> GitHubInstallationToken:
        """Mint a short-lived least-privilege installation access token."""
        app_jwt = self.build_app_jwt()
        base_api = self._settings.github_api_base_url.rstrip("/")
        requested_permissions = (
            {str(k): str(v) for k, v in permissions.items()}
            if permissions is not None
            else dict(GITHUB_READ_ONLY_PERMISSIONS)
        )
        body: dict[str, Any] = {
            "permissions": requested_permissions,
        }
        if repository_ids:
            body["repository_ids"] = repository_ids

        payload = self._request_json(
            "POST",
            f"{base_api}/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            auth_mode="app_jwt_token_mint",
            json_body=body,
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("token"), str):
            raise GitHubUpstreamServerError(
                "GitHub failed to return a valid installation access token."
            )
        expires_at = _parse_github_datetime(payload.get("expires_at"))
        if expires_at is None:
            expires_at = datetime.now(UTC) + timedelta(minutes=55)

        perms_raw = payload.get("permissions")
        permissions = (
            {str(k): str(v) for k, v in perms_raw.items()} if isinstance(perms_raw, dict) else {}
        )
        return GitHubInstallationToken(
            token=payload["token"],
            expires_at=expires_at,
            permissions=permissions,
        )

    def list_installation_repositories(
        self,
        installation_token: str,
        *,
        page: int = 1,
        per_page: int = 30,
    ) -> GitHubRepositoryPage:
        """List repositories granted to the installation via GET /installation/repositories."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        payload = self._request_json(
            "GET",
            f"{base_api}/installation/repositories?per_page={per_page}&page={page}",
            headers={
                "Authorization": f"Bearer {installation_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            auth_mode="installation_token",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected repository listing payload from GitHub.")

        raw_repos = payload.get("repositories")
        if not isinstance(raw_repos, list):
            raise GitHubUpstreamServerError("GitHub response omitted repositories list.")

        items = [self._parse_repository(repo) for repo in raw_repos if isinstance(repo, dict)]
        raw_total = payload.get("total_count")
        total_count = int(raw_total) if isinstance(raw_total, int) else len(items)
        return GitHubRepositoryPage(
            items=items,
            total_count=total_count,
            page=page,
            per_page=per_page,
        )

    def get_installation_repository(
        self,
        installation_token: str,
        *,
        github_repo_id: int,
        max_pages: int = 20,
    ) -> GitHubRepositoryMetadata:
        """Verify repo access under this installation and return authoritative metadata."""
        page = 1
        seen = 0
        while page <= max_pages:
            repo_page = self.list_installation_repositories(
                installation_token,
                page=page,
                per_page=100,
            )
            if not repo_page.items:
                break
            for item in repo_page.items:
                if item.github_repo_id == github_repo_id:
                    return item
            seen += len(repo_page.items)
            if seen >= repo_page.total_count or len(repo_page.items) < 100:
                break
            page += 1

        raise GitHubRepositoryNotAccessibleError(
            "Repository was not found or is not accessible through this GitHub installation."
        )

    def get_branch_head(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        branch: str,
    ) -> GitHubBranchHead:
        """Resolve a repository branch HEAD commit SHA and its root Git tree SHA."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        safe_branch = quote(branch, safe="")
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/branches/{safe_branch}",
            headers={
                "Authorization": f"Bearer {installation_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected branch payload from GitHub.")
        commit_obj = payload.get("commit")
        if not isinstance(commit_obj, dict):
            raise GitHubUpstreamServerError("GitHub branch payload omitted commit metadata.")
        commit_sha = commit_obj.get("sha")
        nested_commit = commit_obj.get("commit")
        tree_obj = nested_commit.get("tree") if isinstance(nested_commit, dict) else None
        tree_sha = tree_obj.get("sha") if isinstance(tree_obj, dict) else None
        if not isinstance(commit_sha, str) or not commit_sha:
            raise GitHubUpstreamServerError("GitHub branch payload omitted commit SHA.")
        if not isinstance(tree_sha, str) or not tree_sha:
            raise GitHubUpstreamServerError("GitHub branch payload omitted root tree SHA.")
        return GitHubBranchHead(branch=branch, commit_sha=commit_sha, tree_sha=tree_sha)

    def get_git_tree(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        tree_sha: str,
        recursive: bool = True,
    ) -> GitHubTreeResult:
        """Retrieve a repository Git tree (recursive or single-level) read-only."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        safe_sha = quote(tree_sha, safe="")
        suffix = "?recursive=1" if recursive else ""
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/trees/{safe_sha}{suffix}",
            headers={
                "Authorization": f"Bearer {installation_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("tree"), list):
            raise GitHubUpstreamServerError("Unexpected Git tree payload from GitHub.")

        entries: list[GitHubTreeEntry] = []
        for raw in payload["tree"]:
            if not isinstance(raw, dict):
                continue
            path = raw.get("path")
            entry_type = raw.get("type")
            sha = raw.get("sha")
            if (
                not isinstance(path, str)
                or not isinstance(entry_type, str)
                or not isinstance(sha, str)
            ):
                continue
            raw_size = raw.get("size", 0)
            size_val = int(raw_size) if isinstance(raw_size, int) and raw_size >= 0 else 0
            entries.append(
                GitHubTreeEntry(
                    path=path,
                    mode=str(raw.get("mode", "")),
                    entry_type=entry_type,
                    sha=sha,
                    size=size_val,
                )
            )

        return GitHubTreeResult(
            sha=str(payload.get("sha") or tree_sha),
            entries=entries,
            truncated=bool(payload.get("truncated", False)),
        )

    def get_blob_bytes(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        blob_sha: str,
        max_bytes: int,
        expected_size: int | None = None,
    ) -> bytes:
        """Retrieve and validate raw Git blob bytes without logging source contents."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        safe_sha = quote(blob_sha, safe="")
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/blobs/{safe_sha}",
            headers={
                "Authorization": f"Bearer {installation_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected Git blob payload from GitHub.")

        declared_size = payload.get("size")
        if isinstance(declared_size, int):
            if declared_size > max_bytes:
                raise GitHubBlobTooLargeError("GitHub blob exceeds maximum allowed file size.")
            if expected_size is not None and declared_size != expected_size:
                raise GitHubUpstreamServerError(
                    "GitHub blob size metadata did not match tree entry size."
                )

        encoding = str(payload.get("encoding") or "base64").lower()
        content = payload.get("content")
        if not isinstance(content, str):
            raise GitHubUpstreamServerError("GitHub blob response omitted content field.")

        if encoding == "base64":
            try:
                raw_bytes = base64.b64decode(content, validate=False)
            except Exception as exc:
                raise GitHubUpstreamServerError(
                    "GitHub returned invalid base64 blob data."
                ) from exc
        elif encoding == "utf-8":
            raw_bytes = content.encode("utf-8")
        else:
            raise GitHubUpstreamServerError(f"Unsupported GitHub blob encoding: {encoding}.")

        if len(raw_bytes) > max_bytes:
            raise GitHubBlobTooLargeError("Decoded GitHub blob exceeds maximum allowed file size.")
        if expected_size is not None and len(raw_bytes) != expected_size:
            raise GitHubUpstreamServerError(
                "Decoded GitHub blob byte length did not match tree entry size."
            )
        return raw_bytes

    def _auth_headers(self, installation_token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {installation_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def get_repository(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
    ) -> GitHubRepositoryMetadata:
        """Fetch live repository metadata by owner/name and verify installation access."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected repository payload from GitHub.")
        return self._parse_repository(payload)

    def get_git_commit(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        commit_sha: str,
    ) -> GitHubGitCommit:
        """Fetch commit object metadata (commit SHA, tree SHA, parent SHAs)."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        safe_sha = quote(commit_sha, safe="")
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/commits/{safe_sha}",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected Git commit payload from GitHub.")
        sha = payload.get("sha")
        tree_obj = payload.get("tree")
        tree_sha = tree_obj.get("sha") if isinstance(tree_obj, dict) else None
        raw_parents = payload.get("parents") or []
        parents = [
            str(p["sha"])
            for p in raw_parents
            if isinstance(p, dict) and isinstance(p.get("sha"), str)
        ]
        if not isinstance(sha, str) or not isinstance(tree_sha, str):
            raise GitHubUpstreamServerError("GitHub commit payload omitted sha or tree.sha.")
        return GitHubGitCommit(
            sha=sha,
            tree_sha=tree_sha,
            parents=parents,
            message=str(payload.get("message") or ""),
        )

    def get_path_content_at_ref(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        path: str,
        ref: str,
    ) -> GitHubPathContent | None:
        """Look up a single path at a specific commit/ref, returning None on HTTP 404."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        safe_path = "/".join(quote(seg, safe="") for seg in path.strip("/").split("/"))
        safe_ref = quote(ref, safe="")
        url = f"{base_api}/repos/{safe_owner}/{safe_repo}/contents/{safe_path}?ref={safe_ref}"
        try:
            with self._new_client() as client:
                response = client.request(
                    "GET", url, headers=self._auth_headers(installation_token)
                )
        except httpx.RequestError as exc:
            raise GitHubNetworkError("Failed to communicate with GitHub API.") from exc

        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            self._raise_for_upstream_error(response, auth_mode="installation_repo_resource")

        try:
            payload = response.json()
        except Exception as exc:
            raise GitHubUpstreamServerError("GitHub API returned non-JSON payload.") from exc

        if isinstance(payload, list):
            return GitHubPathContent(path=path, entry_type="dir", sha="", size=0)
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected contents payload from GitHub.")
        entry_type = str(payload.get("type") or "")
        sha = str(payload.get("sha") or "")
        raw_size = payload.get("size", 0)
        size_val = int(raw_size) if isinstance(raw_size, int) and raw_size >= 0 else 0
        return GitHubPathContent(path=path, entry_type=entry_type, sha=sha, size=size_val)

    def create_blob(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        content_utf8: str,
    ) -> str:
        """Create a base64-encoded Git blob object and return its immutable SHA."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        encoded = base64.b64encode(content_utf8.encode("utf-8")).decode("ascii")
        payload = self._request_json(
            "POST",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/blobs",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
            json_body={"content": encoded, "encoding": "base64"},
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("sha"), str):
            raise GitHubUpstreamServerError("GitHub create_blob response omitted blob sha.")
        return payload["sha"]

    def create_tree(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        base_tree_sha: str,
        entries: list[dict[str, Any]],
    ) -> str:
        """Create a Git tree atop base_tree_sha supporting add/modify/delete entries."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        payload = self._request_json(
            "POST",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/trees",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
            json_body={"base_tree": base_tree_sha, "tree": entries},
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("sha"), str):
            raise GitHubUpstreamServerError("GitHub create_tree response omitted tree sha.")
        return payload["sha"]

    def create_commit(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        message: str,
        tree_sha: str,
        parents: list[str],
    ) -> GitHubGitCommit:
        """Create a Git commit pointing to tree_sha with explicit parent commit SHAs."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        payload = self._request_json(
            "POST",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/commits",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
            json_body={"message": message, "tree": tree_sha, "parents": parents},
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("sha"), str):
            raise GitHubUpstreamServerError("GitHub create_commit response omitted commit sha.")
        tree_obj = payload.get("tree")
        returned_tree_sha = tree_obj.get("sha") if isinstance(tree_obj, dict) else tree_sha
        raw_parents = payload.get("parents") or []
        returned_parents = [
            str(p["sha"])
            for p in raw_parents
            if isinstance(p, dict) and isinstance(p.get("sha"), str)
        ] or list(parents)
        return GitHubGitCommit(
            sha=payload["sha"],
            tree_sha=str(returned_tree_sha),
            parents=returned_parents,
            message=str(payload.get("message") or message),
        )

    def get_ref(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        ref_path: str,
    ) -> GitHubRef | None:
        """Fetch an exact Git reference (e.g. 'heads/opspilot/...') returning None if absent."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        clean_ref = ref_path.removeprefix("refs/").lstrip("/")
        safe_ref = "/".join(quote(seg, safe="") for seg in clean_ref.split("/"))
        url = f"{base_api}/repos/{safe_owner}/{safe_repo}/git/ref/{safe_ref}"
        try:
            with self._new_client() as client:
                response = client.request(
                    "GET", url, headers=self._auth_headers(installation_token)
                )
        except httpx.RequestError as exc:
            raise GitHubNetworkError("Failed to communicate with GitHub API.") from exc

        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            self._raise_for_upstream_error(response, auth_mode="installation_repo_resource")

        try:
            payload = response.json()
        except Exception as exc:
            raise GitHubUpstreamServerError("GitHub API returned non-JSON payload.") from exc

        if isinstance(payload, list) or not isinstance(payload, dict):
            return None
        ref_name = payload.get("ref")
        obj = payload.get("object")
        obj_sha = obj.get("sha") if isinstance(obj, dict) else None
        if not isinstance(ref_name, str) or not isinstance(obj_sha, str):
            raise GitHubUpstreamServerError("Unexpected Git ref payload from GitHub.")
        return GitHubRef(
            ref=ref_name,
            sha=obj_sha,
            node_id=str(payload["node_id"]) if isinstance(payload.get("node_id"), str) else None,
        )

    def create_ref(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        full_ref: str,
        sha: str,
    ) -> GitHubRef:
        """Create a brand-new branch reference via POST /git/refs (never force-pushes)."""
        if not full_ref.startswith("refs/heads/"):
            raise ValueError("Controlled execution only permits creating refs under 'refs/heads/'.")
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        payload = self._request_json(
            "POST",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/git/refs",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
            json_body={"ref": full_ref, "sha": sha},
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected create_ref payload from GitHub.")
        ref_name = payload.get("ref") or full_ref
        obj = payload.get("object")
        obj_sha = obj.get("sha") if isinstance(obj, dict) else sha
        return GitHubRef(
            ref=str(ref_name),
            sha=str(obj_sha),
            node_id=str(payload["node_id"]) if isinstance(payload.get("node_id"), str) else None,
        )

    @staticmethod
    def _parse_pull_request(payload: dict[str, Any]) -> GitHubPullRequest:
        number = payload.get("number")
        html_url = payload.get("html_url")
        api_url = payload.get("url")
        head_obj = payload.get("head") or {}
        base_obj = payload.get("base") or {}
        if not isinstance(number, int) or not isinstance(html_url, str):
            raise GitHubUpstreamServerError("GitHub pull request payload omitted required fields.")
        if not isinstance(head_obj, dict) or not isinstance(base_obj, dict):
            raise GitHubUpstreamServerError(
                "GitHub pull request payload omitted head or base metadata."
            )
        return GitHubPullRequest(
            number=number,
            url=str(api_url or html_url),
            html_url=html_url,
            state=str(payload.get("state") or "open"),
            title=str(payload.get("title") or ""),
            body=str(payload.get("body") or ""),
            head_ref=str(head_obj.get("ref") or ""),
            head_sha=str(head_obj.get("sha") or ""),
            base_ref=str(base_obj.get("ref") or ""),
            draft=bool(payload.get("draft", False)),
        )

    def list_pull_requests(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        head: str | None = None,
        base: str | None = None,
        state: str = "all",
    ) -> list[GitHubPullRequest]:
        """List pull requests for a repository filtered by head/base/state."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        params: dict[str, str] = {"state": state, "per_page": "30"}
        if head:
            params["head"] = head
        if base:
            params["base"] = base
        query = urlencode(params)
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/pulls?{query}",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, list):
            raise GitHubUpstreamServerError("Unexpected pull request listing payload from GitHub.")
        return [self._parse_pull_request(item) for item in payload if isinstance(item, dict)]

    def create_pull_request(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        title: str,
        body: str,
        head: str,
        base: str,
        draft: bool = False,
    ) -> GitHubPullRequest:
        """Create a pull request from a dedicated head branch targeting base branch."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        payload = self._request_json(
            "POST",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/pulls",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
            json_body={
                "title": title,
                "body": body,
                "head": head,
                "base": base,
                "draft": draft,
            },
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected create_pull_request payload from GitHub.")
        return self._parse_pull_request(payload)

    def get_pull_request(
        self,
        installation_token: str,
        *,
        owner: str,
        repo: str,
        pull_number: int,
    ) -> GitHubPullRequest:
        """Fetch an exact pull request by number for remote state verification."""
        base_api = self._settings.github_api_base_url.rstrip("/")
        safe_owner = quote(owner, safe="")
        safe_repo = quote(repo, safe="")
        payload = self._request_json(
            "GET",
            f"{base_api}/repos/{safe_owner}/{safe_repo}/pulls/{pull_number}",
            headers=self._auth_headers(installation_token),
            auth_mode="installation_repo_resource",
        )
        if not isinstance(payload, dict):
            raise GitHubUpstreamServerError("Unexpected get_pull_request payload from GitHub.")
        return self._parse_pull_request(payload)

    @staticmethod
    def _parse_repository(data: dict[str, Any]) -> GitHubRepositoryMetadata:
        """Parse GitHub repository JSON into an authoritative read-only metadata DTO."""
        owner = data.get("owner") or {}
        if not isinstance(owner, dict):
            owner = {}
        repo_name = str(data.get("name", ""))
        owner_login = str(owner.get("login", ""))
        full_name = str(data.get("full_name") or f"{owner_login}/{repo_name}")
        raw_desc = data.get("description")
        description = str(raw_desc) if isinstance(raw_desc, str) and raw_desc else None
        return GitHubRepositoryMetadata(
            github_repo_id=int(data["id"]),
            owner_name=owner_login,
            repo_name=repo_name,
            full_name=full_name,
            default_branch=str(data.get("default_branch") or "main"),
            is_private=bool(data.get("private", False)),
            description=description,
            html_url=str(data.get("html_url", "")),
        )

    @staticmethod
    def _parse_installation(data: dict[str, Any]) -> GitHubInstallationMetadata:
        """Parse GitHub installation JSON into a strict typed dataclass."""
        account = data.get("account") or {}
        if not isinstance(account, dict):
            account = {}
        raw_perms = data.get("permissions")
        permissions = (
            {str(k): str(v) for k, v in raw_perms.items()} if isinstance(raw_perms, dict) else {}
        )
        raw_app_id = data.get("app_id")
        return GitHubInstallationMetadata(
            installation_id=int(data["id"]),
            app_id=int(raw_app_id) if raw_app_id is not None else None,
            account_id=int(account.get("id", 0)),
            account_login=str(account.get("login", "")),
            account_type=str(account.get("type", "User")),
            repository_selection=str(data.get("repository_selection", "selected")),
            permissions=permissions,
            suspended_at=_parse_github_datetime(data.get("suspended_at")),
        )
