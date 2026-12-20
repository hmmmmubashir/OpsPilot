"""High-confidence content-level secret detection for ingested files."""

import re
from dataclasses import dataclass

_PLACEHOLDER_MARKERS = (
    "example",
    "sample",
    "placeholder",
    "change_me",
    "changeme",
    "your_",
    "your-",
    "<secret",
    "<token",
    "<password",
    "dummy",
    "redacted",
    "replace-with",
)

_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private_key_block",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    ),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    (
        "aws_access_key_id",
        re.compile(r"\b(?:A3T[A-Z0-9]|AKIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASIA)[A-Z0-9]{16}\b"),
    ),
    (
        "aws_secret_access_key",
        re.compile(
            r"(?i)\baws_secret_access_key\s*[:=]\s*['\"]?([A-Za-z0-9/+=]{40})['\"]?"
        ),
    ),
    (
        "anthropic_api_key",
        re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    ),
    (
        "openai_api_key",
        re.compile(r"\bsk-(?:proj-)?(?!ant-)[A-Za-z0-9_-]{24,}\b"),
    ),
    (
        "google_api_key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    ),
    (
        "slack_token",
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{12,}\b"),
    ),
    (
        "stripe_live_key",
        re.compile(r"\bsk_live_[0-9a-zA-Z]{24,}\b"),
    ),
    (
        "connection_string_credentials",
        re.compile(
            r"\b[a-zA-Z][a-zA-Z0-9+.-]{1,20}://[^:\s/@'\"]+:([^@\s'\"]{8,})@[^\s/'\"]+"
        ),
    ),
    (
        "credential_assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|secret_key|api_key|access_token|private_key|"
            r"client_secret|auth_secret)\s*[:=]\s*['\"]([^'\"\s]{12,})['\"]"
        ),
    ),
)


@dataclass(frozen=True)
class SecretScanResult:
    """Sanitized result of secret scanning (never carries matched secret text)."""

    detected: bool
    rule_id: str | None = None
    line_number: int | None = None
    reason: str | None = None


def _looks_like_placeholder(candidate: str) -> bool:
    lowered = candidate.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    # Repeated characters like "xxxxxxxxxxxx" or "************"
    if len(set(candidate)) <= 2:
        return True
    return False


def scan_content_for_secrets(content: str) -> SecretScanResult:
    """Scan normalized text for high-confidence credentials without exposing matches."""
    if not content:
        return SecretScanResult(detected=False)

    for line_idx, line in enumerate(content.splitlines(), start=1):
        for rule_id, pattern in _SECRET_RULES:
            match = pattern.search(line)
            if not match:
                continue

            if rule_id in ("connection_string_credentials", "credential_assignment"):
                captured = match.group(1)
                if _looks_like_placeholder(captured):
                    continue

            return SecretScanResult(
                detected=True,
                rule_id=rule_id,
                line_number=line_idx,
                reason=f"secret_content_detected:{rule_id}",
            )

    return SecretScanResult(detected=False)
