"""Versioned prompt templates and untrusted-context delimiters for OpsPilot agents."""

from app.ai.prompts.investigation_prompts import (
    ANALYST_SYSTEM_PROMPT,
    PLANNER_SYSTEM_PROMPT,
    REPORT_COMPOSER_SYSTEM_PROMPT,
    VERIFIER_SYSTEM_PROMPT,
    format_evidence_catalog_for_prompt,
    sanitize_untrusted_text,
)

__all__ = [
    "ANALYST_SYSTEM_PROMPT",
    "PLANNER_SYSTEM_PROMPT",
    "REPORT_COMPOSER_SYSTEM_PROMPT",
    "VERIFIER_SYSTEM_PROMPT",
    "format_evidence_catalog_for_prompt",
    "sanitize_untrusted_text",
]
