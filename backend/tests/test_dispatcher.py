"""PostgreSQL and Redis integration tests for the durable job dispatcher and lease recovery."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from redis import Redis
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models import Organization, Project, Repository
from app.models.ingestion_job import IngestionJob, IngestionJobStatus, IngestionJobType
from app.repositories.ingestion_job_repository import IngestionJobRepository
from app.workers.celery_app import create_celery_app
from app.workers.dispatcher import IngestionDispatcher


def _build_dispatcher_settings(*, broker_db: int = 15) -> Settings:
    return Settings(
        app_env="test",
        log_level="WARNING",
        redis_host="127.0.0.1",
        redis_port=6379,
        redis_db=broker_db,
        celery_broker_db=broker_db,
        ingestion_dispatcher_claim_ttl_seconds=30,
        ingestion_dispatch_reconcile_timeout_seconds=60,
        ingestion_stale_job_timeout_seconds=120,
    )


@pytest.fixture
def redis_broker_db15() -> Iterator[Redis]:
    """Flush Redis DB 15 cleanly for Celery broker enqueue tests."""
    client = Redis(
        host="127.0.0.1",
        port=6379,
        db=15,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


@pytest.fixture
def seeded_repo_graph(
    db_engine: Engine,
) -> Iterator[tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID]]:
    """Create committed org/project/repo rows for real multi-session dispatcher tests."""
    factory = sessionmaker(
        bind=db_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    suffix = uuid.uuid4().hex[:8]
    with factory() as session:
        org = Organization(name=f"Dispatch Org {suffix}", slug=f"disp-org-{suffix}")
        session.add(org)
        session.flush()
        project = Project(organization_id=org.id, name="Dispatch Proj", slug=f"disp-proj-{suffix}")
        session.add(project)
        session.flush()
        repo = Repository(
            organization_id=org.id,
            project_id=project.id,
            integration_id=None,
            github_repo_id=int(uuid.uuid4().int % 1_000_000_000) + 1000,
            owner_name="acme",
            repo_name="disp-repo",
            full_name="acme/disp-repo",
            default_branch="main",
            is_private=True,
            html_url="https://github.com/acme/disp-repo",
        )
        session.add(repo)
        session.commit()
        org_id, proj_id, repo_id = org.id, project.id, repo.id

    try:
        yield factory, org_id, proj_id, repo_id
    finally:
        with factory() as cleanup:
            cleanup.execute(delete(Organization).where(Organization.id == org_id))
            cleanup.commit()


def test_dispatcher_claims_dispatches_to_real_redis_and_records_state(
    seeded_repo_graph: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
    redis_broker_db15: Redis,
) -> None:
    factory, org_id, proj_id, repo_id = seeded_repo_graph
    settings = _build_dispatcher_settings(broker_db=15)
    celery_client = create_celery_app(settings)

    with factory() as session:
        job = IngestionJobRepository(session).create_repo_sync_job(
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
            force_sync=True,
            idempotency_key=f"disp:{uuid.uuid4().hex}",
        )
        session.commit()
        job_id = job.id

    dispatcher = IngestionDispatcher(
        session_factory=factory,
        celery_client=celery_client,
        settings=settings,
        dispatcher_id="dispatcher-test-1",
    )
    stats = dispatcher.run_once()

    assert stats.claimed == 1
    assert stats.dispatched == 1
    assert stats.dispatch_failed == 0
    assert redis_broker_db15.llen("ingestion") == 1

    with factory() as session:
        persisted = IngestionJobRepository(session).get_by_id(org_id, job_id)
        assert persisted is not None
        assert persisted.status == IngestionJobStatus.QUEUED.value
        assert persisted.dispatched_at is not None
        assert persisted.celery_task_id is not None
        assert persisted.dispatch_claimed_by is None
        assert persisted.dispatch_claim_expires_at is None
        assert persisted.force_sync is True

    # Immediate follow-up run must NOT double-dispatch within reconcile timeout
    stats_again = dispatcher.run_once()
    assert stats_again.claimed == 0
    assert redis_broker_db15.llen("ingestion") == 1


def test_dispatcher_recovers_expired_claims_and_reconciles_lost_broker_messages(
    seeded_repo_graph: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
) -> None:
    factory, org_id, proj_id, repo_id = seeded_repo_graph
    settings = _build_dispatcher_settings()
    mock_celery = MagicMock()

    now = datetime.now(UTC)
    with factory() as session:
        repo = IngestionJobRepository(session)
        # Job A: simulated dispatcher crash while holding an expired claim lease
        job_expired = repo.create_repo_sync_job(
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
        )
        job_expired.dispatch_claimed_by = "dead-dispatcher"
        job_expired.dispatch_claim_expires_at = now - timedelta(seconds=5)
        session.commit()
        expired_id = job_expired.id

    dispatcher = IngestionDispatcher(
        session_factory=factory,
        celery_client=mock_celery,
        settings=settings,
        dispatcher_id="live-dispatcher",
    )
    stats = dispatcher.run_once(now=now)
    assert stats.claimed == 1
    assert stats.dispatched == 1
    assert mock_celery.send_task.call_count == 1

    # Simulate broker message loss after dispatched_at was recorded -> reconcile timeout recovers it
    later = now + timedelta(seconds=settings.ingestion_dispatch_reconcile_timeout_seconds + 5)
    stats_reconcile = dispatcher.run_once(now=later)
    assert stats_reconcile.claimed == 1
    assert stats_reconcile.dispatched == 1
    assert mock_celery.send_task.call_count == 2

    with factory() as session:
        persisted = IngestionJobRepository(session).get_by_id(org_id, expired_id)
        assert persisted is not None
        assert persisted.dispatch_claimed_by is None


def test_dispatcher_handles_redis_outage_and_recovers_cleanly(
    seeded_repo_graph: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
) -> None:
    factory, org_id, proj_id, repo_id = seeded_repo_graph
    settings = _build_dispatcher_settings()
    mock_celery = MagicMock()
    mock_celery.send_task.side_effect = ConnectionError("Redis broker unreachable")

    with factory() as session:
        job = IngestionJobRepository(session).create_repo_sync_job(
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
        )
        session.commit()
        job_id = job.id

    t0 = datetime.now(UTC)
    dispatcher = IngestionDispatcher(
        session_factory=factory,
        celery_client=mock_celery,
        settings=settings,
    )
    failed_stats = dispatcher.run_once(now=t0)
    assert failed_stats.claimed == 1
    assert failed_stats.dispatched == 0
    assert failed_stats.dispatch_failed == 1

    with factory() as session:
        persisted = IngestionJobRepository(session).get_by_id(org_id, job_id)
        assert persisted is not None
        assert persisted.status == IngestionJobStatus.QUEUED.value
        assert persisted.dispatched_at is None
        assert persisted.dispatch_claimed_by is None
        assert persisted.error_code == "broker_dispatch_failed"
        assert persisted.dispatch_claim_expires_at is not None

    # Within backoff window -> skipped cleanly; once Redis recovers & backoff passes -> dispatched
    assert dispatcher.run_once(now=t0 + timedelta(seconds=1)).claimed == 0
    mock_celery.send_task.side_effect = None
    recovered_stats = dispatcher.run_once(now=t0 + timedelta(seconds=10))
    assert recovered_stats.dispatched == 1


def test_dispatcher_recovers_stale_running_jobs_and_fails_retry_exhaustion(
    seeded_repo_graph: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
) -> None:
    factory, org_id, proj_id, repo_id = seeded_repo_graph
    settings = _build_dispatcher_settings()
    mock_celery = MagicMock()
    stale_time = datetime.now(UTC) - timedelta(
        seconds=settings.ingestion_stale_job_timeout_seconds + 30
    )

    with factory() as session:
        job = IngestionJob(
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
            job_type=IngestionJobType.REPO_SYNC.value,
            status=IngestionJobStatus.RUNNING.value,
            attempt_count=1,
            max_attempts=3,
            started_at=stale_time,
            last_heartbeat_at=stale_time,
        )
        session.add(job)
        session.commit()
        job_id = job.id

    dispatcher = IngestionDispatcher(
        session_factory=factory,
        celery_client=mock_celery,
        settings=settings,
    )
    stats_retry = dispatcher.run_once()
    assert stats_retry.requeued_stale == 1
    assert stats_retry.dispatched == 1

    # Now simulate stale running job that already exhausted max_attempts (3 of 3)
    with factory() as session:
        persisted = IngestionJobRepository(session).get_by_id(org_id, job_id)
        assert persisted is not None
        persisted.status = IngestionJobStatus.RUNNING.value
        persisted.attempt_count = 3
        persisted.last_heartbeat_at = stale_time
        repo_row = session.get(Repository, repo_id)
        assert repo_row is not None
        repo_row.index_status = "indexing"
        session.commit()

    stats_exhausted = dispatcher.run_once()
    assert stats_exhausted.failed_exhausted == 1
    assert stats_exhausted.dispatched == 0

    with factory() as session:
        persisted = IngestionJobRepository(session).get_by_id(org_id, job_id)
        repo_row = session.get(Repository, repo_id)
        assert persisted is not None and repo_row is not None
        assert persisted.status == IngestionJobStatus.FAILED.value
        assert persisted.error_code == "retry_exhausted"
        assert repo_row.index_status == "failed"


def test_skip_locked_prevents_double_claim_between_concurrent_dispatchers(
    seeded_repo_graph: tuple[sessionmaker[Session], uuid.UUID, uuid.UUID, uuid.UUID],
) -> None:
    factory, org_id, proj_id, repo_id = seeded_repo_graph
    with factory() as session:
        job = IngestionJobRepository(session).create_repo_sync_job(
            organization_id=org_id,
            project_id=proj_id,
            repository_id=repo_id,
        )
        session.commit()
        job_id = job.id

    with factory() as s1, factory() as s2:
        c1 = IngestionJobRepository(s1).claim_jobs_for_dispatch(dispatcher_id="d1")
        # While s1 holds row lock inside open transaction, s2 SKIP LOCKED returns empty
        c2 = IngestionJobRepository(s2).claim_jobs_for_dispatch(dispatcher_id="d2")
        assert [j.id for j in c1] == [job_id]
        assert c2 == []
        s1.commit()
        s2.commit()
