"""Shared pytest fixtures for isolated real PostgreSQL integration & infrastructure tests."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from backend.app.infrastructure.config import normalize_database_url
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
    return normalize_database_url(raw)


@pytest.fixture(scope="session")
def pg_engine_session():
    # Only the database successfully created by this session may be migrated or truncated.
    try:
        admin_url = make_url(_resolve_test_db_url())
    except (ValueError, SQLAlchemyError):
        raise pytest.UsageError("Invalid PostgreSQL TEST_DATABASE_URL.") from None
    if {"dbname", "service"} & admin_url.query.keys():
        raise pytest.UsageError("Specify the test database in the URL path.")
    name = f"paymentops_test_{uuid4().hex}"
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
    except SQLAlchemyError as error:
        admin.dispose()
        pytest.fail(
            f"Cannot create an isolated test database ({type(error).__name__}). Check TEST_DATABASE_URL and CREATEDB.",
            pytrace=False,
        )

    try:
        url = admin_url.set(database=name).render_as_string(hide_password=False)
        engine = create_pg_engine(url, pool_size=8, max_overflow=16)
        try:
            with engine.connect() as conn:
                if conn.scalar(text("SELECT current_database()")) != name:
                    pytest.fail("Test connection did not reach the new database.", pytrace=False)
            run_migrations(url)
            yield url, engine
        finally:
            engine.dispose()
    finally:
        try:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
        finally:
            admin.dispose()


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
