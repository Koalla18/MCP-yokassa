"""Shared pytest fixtures for isolated real PostgreSQL integration & infrastructure tests."""

import os

import pytest
from sqlalchemy import text

from backend.app.infrastructure.config import normalize_database_url
from backend.app.infrastructure.persistence.database import create_pg_engine, run_migrations

DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://paymentops:paymentops@127.0.0.1:54329/paymentops_test"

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
        workspaces
       RESTART IDENTITY CASCADE"""
)


def _resolve_test_db_url() -> str:
    raw = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or DEFAULT_TEST_DATABASE_URL
    return normalize_database_url(raw)


@pytest.fixture(scope="session")
def pg_engine_session():
    url = _resolve_test_db_url()
    engine = create_pg_engine(url, pool_size=8, max_overflow=16)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"PostgreSQL test database unavailable ({url}): {type(exc).__name__}")
    run_migrations(url)
    try:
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
