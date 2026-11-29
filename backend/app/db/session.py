"""SQLAlchemy engine, session factory, and FastAPI dependency lifecycle."""

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings


def create_db_engine(database_url: str | URL, settings: Settings) -> Engine:
    """Create a configured SQLAlchemy Engine with connection pooling."""
    return create_engine(
        database_url,
        echo=settings.db_echo,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        connect_args={"connect_timeout": 10},
    )


@lru_cache
def get_engine() -> Engine:
    """Return the cached application SQLAlchemy Engine."""
    settings = get_settings()
    return create_db_engine(settings.sqlalchemy_database_url, settings)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Return a cached SQLAlchemy sessionmaker bound to the application engine."""
    return sessionmaker(
        bind=get_engine(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


def get_db() -> Iterator[Session]:
    """Yield a database session per request with rollback and cleanup guarantees."""
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
