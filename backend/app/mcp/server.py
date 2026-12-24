"""STDIO entry point for OpsPilot's read-only Model Context Protocol server.

Launch via:
    python -m app.mcp.server
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from app.core.config import Settings, get_settings
from app.db.session import get_session_factory
from app.mcp.servers.stdio_server import create_opspilot_mcp_server

MCP_TOKEN_ENV_VAR = "OPSPILOT_MCP_TOKEN"


def _configure_stderr_logging(log_level: str) -> None:
    """Route all Python logging strictly to stderr so stdout remains clean JSON-RPC."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, log_level.upper(), logging.WARNING))
    # Prevent verbose third-party loggers from polluting MCP client logs.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _read_env_token() -> str:
    return os.environ.get(MCP_TOKEN_ENV_VAR, "").strip()


async def _serve_stdio(settings: Settings) -> None:
    server = create_opspilot_mcp_server(
        session_factory=get_session_factory(),
        settings=settings,
        token_supplier=_read_env_token,
    )
    await server.run_stdio_async()


def main() -> int:
    """Run OpsPilot's read-only MCP server over STDIO."""
    settings = get_settings()
    _configure_stderr_logging(settings.log_level)
    logger = logging.getLogger(__name__)

    if not _read_env_token():
        logger.error(
            "Missing %s environment variable. Set a project-scoped OpsPilot MCP token to start.",
            MCP_TOKEN_ENV_VAR,
        )
        return 1

    try:
        asyncio.run(_serve_stdio(settings))
    except KeyboardInterrupt:
        logger.info("OpsPilot MCP server stopped cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
