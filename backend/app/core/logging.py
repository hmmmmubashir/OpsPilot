"""Centralized logging configuration and sensitive-data redaction."""

import logging
import logging.config
import re

_QUERY_SECRET_RE = re.compile(
    r"([?&](?:code|state|code_verifier|access_token|refresh_token|client_secret|token)=)([^&\s]+)",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[^\s,;\"']+", re.IGNORECASE)
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----.*?-----END [A-Z0-9 ]+PRIVATE KEY-----",
    re.DOTALL,
)


def redact_sensitive_text(message: str) -> str:
    """Redact OAuth query params, bearer tokens, and PEM keys from log lines."""
    redacted = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", message)
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _PEM_RE.sub("[REDACTED_PRIVATE_KEY]", redacted)
    return redacted


class SensitiveDataRedactionFilter(logging.Filter):
    """Logging filter that scrubs sensitive URL query parameters and tokens."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            return True
        sanitized = redact_sensitive_text(rendered)
        if sanitized != rendered:
            record.msg = sanitized
            record.args = ()
        return True


def configure_logging(log_level: str) -> None:
    """Configure root and application loggers using standard dictConfig."""
    normalized_level = log_level.upper()
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {
                "redact_sensitive": {
                    "()": "app.core.logging.SensitiveDataRedactionFilter",
                },
            },
            "formatters": {
                "standard": {
                    "format": "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                    "datefmt": "%Y-%m-%dT%H:%M:%S",
                },
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "standard",
                    "filters": ["redact_sensitive"],
                    "level": normalized_level,
                },
            },
            "root": {
                "handlers": ["console"],
                "level": normalized_level,
            },
            "loggers": {
                "uvicorn.error": {"level": normalized_level},
                "uvicorn.access": {"level": normalized_level},
            },
        }
    )
