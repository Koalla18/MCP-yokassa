"""Shared pytest fixtures for isolated real PostgreSQL integration & infrastructure tests."""

import os

import pytest
from sqlalchemy import text

from tests.isolated_postgres import temporary_database
from backend.app.infrastructure.persistence.database import create_pg_engine, run_migrations

TRUNCATE_ALL_SQL = text(
    """TRUNCATE TABLE
        obligation_revisions,
        obligations,
        payment_snapshots,
        refund_snapshots,
        recovery_actions,
        fixture_payments,
        audit_events,
        investigations,
        operator_sessions,
        llm_budget_allocations,
        legacy_imports,
        workspaces
       RESTART IDENTITY CASCADE"""
)


def _resolve_test_db_url() -> str:
    raw = os.environ.get("TEST_DATABASE_URL")
    if not raw:
        raise pytest.UsageError("Set TEST_DATABASE_URL for PostgreSQL tests, or run pytest -m 'not postgres'.")
    return raw


@pytest.fixture(scope="session")
def pg_engine_session():
    with temporary_database(_resolve_test_db_url()) as url:
        engine = create_pg_engine(url, pool_size=8, max_overflow=16)
        try:
            run_migrations(url)
            yield url, engine
        finally:
            engine.dispose()


@pytest.fixture
def pg_database_url(pg_engine_session):
    """Yield a clean, migrated PostgreSQL URL isolated per test via TRUNCATE ... CASCADE."""
    url, engine = pg_engine_session
    with engine.begin() as conn:
        conn.execute(TRUNCATE_ALL_SQL)
    return url


@pytest.fixture
def pg_engine(pg_engine_session, pg_database_url):
    """Yield the shared SQLAlchemy Engine pointed at the cleaned test PostgreSQL database."""
    _url, engine = pg_engine_session
    return engine
