"""Unit tests for versioned AES-256-GCM authenticated encryption and key rotation."""

import base64
import os

import pytest

from app.core.crypto import (
    DecryptionError,
    EncryptionConfigError,
    VersionedAESGCMCipher,
)


def _gen_key(version: str) -> str:
    raw = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    return f"{version}:{raw}"


def test_aes_gcm_round_trip_fresh_nonces_and_aad_binding() -> None:
    """Plaintext encrypts with unique nonces per call and enforces AAD equality."""
    key = _gen_key("v1")
    cipher = VersionedAESGCMCipher.from_config(key)
    aad = b"org:1111:integration:2222"

    ct1 = cipher.encrypt("opaque-gh-token-value", aad=aad)
    ct2 = cipher.encrypt("opaque-gh-token-value", aad=aad)

    assert ct1.startswith("v1:")
    assert ct1 != ct2
    assert "opaque-gh-token-value" not in ct1
    assert cipher.decrypt(ct1, aad=aad) == "opaque-gh-token-value"
    assert cipher.decrypt(ct2, aad=aad) == "opaque-gh-token-value"

    # Cross-tenant AAD mismatch fails authentication
    with pytest.raises(DecryptionError):
        cipher.decrypt(ct1, aad=b"org:9999:integration:2222")

    # Tampered ciphertext fails authentication
    version, nonce_b64, body_b64 = ct1.split(":", 2)
    tampered_body = ("A" if body_b64[0] != "A" else "B") + body_b64[1:]
    with pytest.raises(DecryptionError):
        cipher.decrypt(f"{version}:{nonce_b64}:{tampered_body}", aad=aad)


def test_key_version_rotation_and_config_validation() -> None:
    """Old ciphertexts remain readable after rotating to a new active key version."""
    key_v1 = _gen_key("v1")
    key_v2 = _gen_key("v2")
    aad = b"org:abc:integration:def"

    cipher_v1 = VersionedAESGCMCipher.from_config(key_v1)
    old_ciphertext = cipher_v1.encrypt("secret-token-payload", aad=aad)

    cipher_v2 = VersionedAESGCMCipher.from_config(key_v2, previous_keys=[key_v1])
    assert cipher_v2.decrypt(old_ciphertext, aad=aad) == "secret-token-payload"

    new_ciphertext = cipher_v2.encrypt("secret-token-payload", aad=aad)
    assert new_ciphertext.startswith("v2:")
    assert cipher_v2.decrypt(new_ciphertext, aad=aad) == "secret-token-payload"

    with pytest.raises(EncryptionConfigError):
        VersionedAESGCMCipher.from_config(None)

    with pytest.raises(EncryptionConfigError):
        VersionedAESGCMCipher.from_config("v1:too-short")
