"""Installation access token minting and AES-256-GCM Redis caching service."""

import json
import logging
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.crypto import DecryptionError, VersionedAESGCMCipher
from app.integrations.github import (
    GitHubAppClient,
    GitHubInstallationToken,
)

logger = logging.getLogger(__name__)

_CACHE_SAFETY_MARGIN_SECONDS = 300
_LOCK_TTL_SECONDS = 10
_LOCK_WAIT_ATTEMPTS = 8
_LOCK_WAIT_SLEEP_SECONDS = 0.05

# Atomic compare-and-delete Lua script: only deletes the lock if owned by caller.
_RELEASE_LOCK_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
else
    return 0
end
"""


def build_token_aad(organization_id: uuid.UUID, integration_id: uuid.UUID) -> bytes:
    """Bind cached ciphertext AAD strictly to tenant organization and integration IDs."""
    return f"org:{organization_id}:integration:{integration_id}".encode()


class GitHubTokenService:
    """Manages short-lived installation access tokens with encrypted Redis caching."""

    def __init__(
        self,
        settings: Settings,
        github_client: GitHubAppClient,
        redis_client: Redis | None = None,
    ) -> None:
        self._settings = settings
        self._github = github_client
        self._redis = redis_client

    def _get_cipher(self) -> VersionedAESGCMCipher:
        return VersionedAESGCMCipher.from_config(
            self._settings.integration_encryption_key,
            self._settings.integration_encryption_previous_keys,
        )

    @staticmethod
    def _cache_key(organization_id: uuid.UUID, integration_id: uuid.UUID) -> str:
        return f"opspilot:gh:inst_token:{organization_id}:{integration_id}"

    @staticmethod
    def _lock_key(organization_id: uuid.UUID, integration_id: uuid.UUID) -> str:
        return f"opspilot:gh:inst_lock:{organization_id}:{integration_id}"

    def _read_cached_token(
        self,
        *,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
        cipher: VersionedAESGCMCipher,
    ) -> GitHubInstallationToken | None:
        if self._redis is None:
            return None
        key = self._cache_key(organization_id, integration_id)
        try:
            raw_cached = self._redis.get(key)
        except RedisError:
            logger.warning(
                "Redis unavailable while reading installation token cache for org=%s",
                organization_id,
            )
            return None

        if not raw_cached:
            return None

        aad = build_token_aad(organization_id, integration_id)
        try:
            raw_text = (
                raw_cached.decode("utf-8")
                if isinstance(raw_cached, bytes | bytearray)
                else str(raw_cached)
            )
            decrypted_json = cipher.decrypt(raw_text, aad=aad)
            data = json.loads(decrypted_json)
            expires_at = datetime.fromisoformat(data["expires_at"])
            if expires_at <= datetime.now(UTC) + timedelta(seconds=60):
                self.invalidate_cached_token(organization_id, integration_id)
                return None
            return GitHubInstallationToken(
                token=str(data["token"]),
                expires_at=expires_at,
                permissions=dict(data.get("permissions", {})),
            )
        except (DecryptionError, KeyError, ValueError, TypeError):
            logger.warning(
                "Evicting corrupted/unreadable cached installation token for integration=%s",
                integration_id,
            )
            self.invalidate_cached_token(organization_id, integration_id)
            return None

    def _write_cached_token(
        self,
        *,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
        token: GitHubInstallationToken,
        cipher: VersionedAESGCMCipher,
    ) -> None:
        if self._redis is None:
            return
        raw_ttl = int((token.expires_at - datetime.now(UTC)).total_seconds())
        ttl_seconds = raw_ttl - _CACHE_SAFETY_MARGIN_SECONDS
        if ttl_seconds <= 0:
            return

        payload = json.dumps(
            {
                "token": token.token,
                "expires_at": token.expires_at.isoformat(),
                "permissions": token.permissions,
            }
        )
        aad = build_token_aad(organization_id, integration_id)
        encrypted = cipher.encrypt(payload, aad=aad)
        try:
            self._redis.setex(
                self._cache_key(organization_id, integration_id),
                ttl_seconds,
                encrypted,
            )
        except RedisError:
            logger.warning(
                "Redis unavailable while caching installation token for org=%s",
                organization_id,
            )

    def invalidate_cached_token(
        self,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
    ) -> None:
        """Immediately remove any cached installation token for an integration."""
        if self._redis is None:
            return
        try:
            self._redis.delete(self._cache_key(organization_id, integration_id))
        except RedisError:
            logger.warning(
                "Redis unavailable while evicting token cache for integration=%s",
                integration_id,
            )

    def release_lock(self, lock_key: str, lock_owner: str) -> bool:
        """Safely release a Redis lock only if the caller still owns it."""
        if self._redis is None:
            return False
        try:
            released = self._redis.eval(_RELEASE_LOCK_LUA, 1, lock_key, lock_owner)
            return bool(released)
        except RedisError:
            logger.warning("Redis unavailable while releasing lock key=%s", lock_key)
            return False

    def get_installation_token(
        self,
        *,
        organization_id: uuid.UUID,
        integration_id: uuid.UUID,
        installation_id: int,
        repository_ids: list[int] | None = None,
        permissions: dict[str, str] | None = None,
        force_refresh: bool = False,
    ) -> GitHubInstallationToken:
        """Obtain a short-lived least-privilege installation token cleanly."""
        # Narrowed repository-scoped or custom-permission tokens bypass the shared
        # read-only org cache so elevated execution tokens are never cached/reused
        # outside the exact execution that requested them.
        if repository_ids or permissions is not None:
            return self._github.mint_installation_token(
                installation_id,
                repository_ids=repository_ids,
                permissions=permissions,
            )

        cipher = self._get_cipher()

        if force_refresh:
            self.invalidate_cached_token(organization_id, integration_id)
        else:
            cached = self._read_cached_token(
                organization_id=organization_id,
                integration_id=integration_id,
                cipher=cipher,
            )
            if cached is not None:
                return cached

        if self._redis is None:
            return self._github.mint_installation_token(installation_id)

        lock_key = self._lock_key(organization_id, integration_id)
        lock_owner = secrets.token_urlsafe(16)
        acquired = False
        try:
            acquired = bool(self._redis.set(lock_key, lock_owner, nx=True, ex=_LOCK_TTL_SECONDS))
        except RedisError:
            logger.warning(
                "Redis unavailable acquiring token lock for integration=%s; falling back uncached",
                integration_id,
            )
            return self._github.mint_installation_token(installation_id)

        if not acquired:
            for _ in range(_LOCK_WAIT_ATTEMPTS):
                time.sleep(_LOCK_WAIT_SLEEP_SECONDS)
                cached = self._read_cached_token(
                    organization_id=organization_id,
                    integration_id=integration_id,
                    cipher=cipher,
                )
                if cached is not None:
                    return cached

            # Lock holder timed out or Redis cache wasn't populated; mint safely uncached.
            return self._github.mint_installation_token(installation_id)

        try:
            if not force_refresh:
                cached = self._read_cached_token(
                    organization_id=organization_id,
                    integration_id=integration_id,
                    cipher=cipher,
                )
                if cached is not None:
                    return cached

            fresh = self._github.mint_installation_token(installation_id)
            self._write_cached_token(
                organization_id=organization_id,
                integration_id=integration_id,
                token=fresh,
                cipher=cipher,
            )
            return fresh
        finally:
            self.release_lock(lock_key, lock_owner)
