"""Shared Pydantic validation helpers for URL-safe slugs."""

import re

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def validate_slug_value(value: str) -> str:
    """Normalize and validate a lowercase hyphenated slug."""
    normalized = value.strip().lower()
    if len(normalized) < 2 or len(normalized) > 120 or not SLUG_PATTERN.match(normalized):
        raise ValueError(
            "Slug must be 2-120 characters using lowercase letters, numbers, and single hyphens."
        )
    return normalized


def slugify_label(label: str, *, fallback: str = "item") -> str:
    """Generate a URL-safe base slug from an arbitrary display name."""
    normalized = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    if len(normalized) < 2:
        normalized = fallback
    return normalized[:80]
