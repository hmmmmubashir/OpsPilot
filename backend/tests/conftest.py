"""Shared pytest fixtures for API and PostgreSQL database tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.config import get_settings as load_app_settings
from app.main import create_app

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _ensure_test_database_exists(settings: Settings) -> None:
    """Create the isolated local test database if it does not already exist."""
    if settings.test_database_url:
        return

    admin_url = settings.build_database_url("postgres")
    admin_engine = create_engine(
        admin_url,
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 10},
    )
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
                {"db_name": settings.postgres_test_db},
            ).scalar()
            if not exists:
                safe_name = settings.postgres_test_db.replace('"', '""')
                conn.execute(text(f'CREATE DATABASE "{safe_name}"'))
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    """Migrate the isolated test database to head and yield a shared Engine."""
    settings = load_app_settings()
    _ensure_test_database_exists(settings)
    test_url = settings.sqlalchemy_test_database_url

    alembic_cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    alembic_cfg.set_main_option("prepend_sys_path", str(BACKEND_ROOT))

    db_url_str = (
        test_url.render_as_string(hide_password=False)
        if hasattr(test_url, "render_as_string")
        else str(test_url)
    )
    alembic_cfg.cmd_opts = type("CmdOpts", (), {"x": [f"db_url={db_url_str}"]})()

    engine = create_engine(test_url, pool_pre_ping=True, connect_args={"connect_timeout": 10})
    command.upgrade(alembic_cfg, "head")

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    """Provide a database session wrapped in an outer rolled-back transaction."""
    connection = db_engine.connect()
    outer_tx = connection.begin()
    session = Session(
        bind=connection,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    try:
        yield session
    finally:
        session.close()
        outer_tx.rollback()
        connection.close()


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Provide a FastAPI TestClient configured for isolated health tests."""
    test_settings = Settings(
        app_name="OpsPilot Test API",
        app_version="0.1.0",
        app_env="test",
        debug=False,
        log_level="WARNING",
        auth_rate_limit_enabled=False,
    )
    application = create_app(settings=test_settings)
    with TestClient(application) as test_client:
        yield test_client
