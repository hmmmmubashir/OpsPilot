"""Versioned AES-256-GCM authenticated encryption utilities with AAD binding."""

import base64
import binascii
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class EncryptionConfigError(Exception):
    """Raised when the configured integration encryption keys are missing or malformed."""


class DecryptionError(Exception):
    """Raised when ciphertext fails format, key-version, or AEAD integrity checks."""


def _parse_versioned_key(raw_entry: str) -> tuple[str, bytes]:
    """Parse '<version>:<urlsafe_b64_32byte_key>' or bare base64 key (defaults to 'v1')."""
    entry = raw_entry.strip()
    if not entry:
        raise EncryptionConfigError("Encryption key entry must not be empty.")

    if ":" in entry:
        version, encoded_key = entry.split(":", 1)
        version = version.strip()
        if not version or any(ch.isspace() for ch in version):
            raise EncryptionConfigError("Encryption key version identifier is invalid.")
    else:
        version = "v1"
        encoded_key = entry

    padded = encoded_key.strip()
    padding_needed = (-len(padded)) % 4
    if padding_needed:
        padded += "=" * padding_needed

    try:
        key_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError) as exc:
        raise EncryptionConfigError(
            f"Encryption key for version '{version}' is not valid URL-safe base64."
        ) from exc

    if len(key_bytes) != 32:
        raise EncryptionConfigError(
            f"Encryption key for version '{version}' must decode to 32 bytes (AES-256)."
        )
    return version, key_bytes


@dataclass(frozen=True)
class VersionedAESGCMCipher:
    """AES-256-GCM AEAD cipher supporting key rotation and tenant/record AAD binding."""

    active_version: str
    keyring: dict[str, bytes]

    @classmethod
    def from_config(
        cls,
        primary_key: str | None,
        previous_keys: list[str] | tuple[str, ...] = (),
    ) -> "VersionedAESGCMCipher":
        """Build a cipher from an active versioned key and optional retired keys."""
        if not primary_key or not primary_key.strip():
            raise EncryptionConfigError("INTEGRATION_ENCRYPTION_KEY is not configured.")

        active_version, active_bytes = _parse_versioned_key(primary_key)
        keyring: dict[str, bytes] = {active_version: active_bytes}

        for raw_prev in previous_keys:
            if not raw_prev or not raw_prev.strip():
                continue
            prev_version, prev_bytes = _parse_versioned_key(raw_prev)
            if prev_version in keyring:
                raise EncryptionConfigError(
                    f"Duplicate encryption key version '{prev_version}' configured."
                )
            keyring[prev_version] = prev_bytes

        return cls(active_version=active_version, keyring=keyring)

    def encrypt(self, plaintext: str, *, aad: bytes) -> str:
        """Encrypt UTF-8 plaintext using AES-256-GCM and a fresh 96-bit nonce."""
        if not aad:
            raise ValueError("Associated authenticated data (aad) must be non-empty.")

        nonce = os.urandom(12)
        aesgcm = AESGCM(self.keyring[self.active_version])
        ciphertext = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), aad)
        nonce_b64 = base64.urlsafe_b64encode(nonce).decode("ascii")
        ct_b64 = base64.urlsafe_b64encode(ciphertext).decode("ascii")
        return f"{self.active_version}:{nonce_b64}:{ct_b64}"

    def decrypt(self, token: str, *, aad: bytes) -> str:
        """Decrypt and authenticate ciphertext against the matching key version and AAD."""
        if not aad:
            raise ValueError("Associated authenticated data (aad) must be non-empty.")

        parts = token.split(":", 2)
        if len(parts) != 3:
            raise DecryptionError("Malformed encrypted payload format.")

        version, nonce_b64, ct_b64 = parts
        key_bytes = self.keyring.get(version)
        if key_bytes is None:
            raise DecryptionError(f"Unknown encryption key version '{version}'.")

        try:
            nonce = base64.urlsafe_b64decode(nonce_b64.encode("ascii"))
            ciphertext = base64.urlsafe_b64decode(ct_b64.encode("ascii"))
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise DecryptionError("Corrupted base64 encoding in encrypted payload.") from exc

        if len(nonce) != 12:
            raise DecryptionError("Invalid AES-GCM nonce length.")

        try:
            plaintext_bytes = AESGCM(key_bytes).decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise DecryptionError("Encrypted payload failed authentication.") from exc

        return plaintext_bytes.decode("utf-8")
