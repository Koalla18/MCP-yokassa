"""Disposable PostgreSQL databases shared by integration and browser acceptance tests."""

from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from backend.app.infrastructure.config import normalize_database_url


@contextmanager
def temporary_database(admin_dsn: str):
    try:
        admin_url = make_url(normalize_database_url(admin_dsn))
    except (ValueError, SQLAlchemyError):
        raise ValueError("Invalid PostgreSQL test URL.") from None
    if {"dbname", "service"} & admin_url.query.keys():
        raise ValueError("Specify the test database in the URL path.")
    name = f"paymentops_test_{uuid4().hex}"
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        try:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        except SQLAlchemyError as error:
            raise RuntimeError(f"Cannot create a test database ({type(error).__name__}). Check CREATEDB.") from None

        try:
            url = admin_url.set(database=name)
            probe = create_engine(url)
            try:
                with probe.connect() as conn:
                    if conn.scalar(text("SELECT current_database()")) != name:
                        raise RuntimeError("Test connection did not reach the new database.")
            finally:
                probe.dispose()
            yield url.render_as_string(hide_password=False)
        finally:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'DROP DATABASE "{name}" WITH (FORCE)')
    finally:
        admin.dispose()
