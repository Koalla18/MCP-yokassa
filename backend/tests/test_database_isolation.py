import re

import pytest
from sqlalchemy import text

from backend.tests.conftest import _resolve_test_db_url


def test_postgres_tests_require_their_own_connection(monkeypatch):
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused/regular")
    with pytest.raises(pytest.UsageError, match="TEST_DATABASE_URL"):
        _resolve_test_db_url()


@pytest.mark.postgres
def test_truncation_uses_a_new_database(pg_engine):
    with pg_engine.connect() as conn:
        assert re.fullmatch(r"paymentops_test_[0-9a-f]{32}", conn.scalar(text("SELECT current_database()")))
