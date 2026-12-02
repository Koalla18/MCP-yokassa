"""PostgreSQL prepaid LLM spend ledger with atomic reservations, plus thread-safe in-memory double for unit tests."""

import re
import threading
from typing import Protocol, runtime_checkable

from sqlalchemy import Engine, text

from ...application.ports import ModelError
from ..persistence.database import create_pg_engine


def _validate_allocation(allocation: str, limit: int, currency: str) -> str:
    if (
        currency not in {"USD", "RUB"}
        or type(limit) is not int
        or not 0 < limit < 2**63
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", allocation)
    ):
        raise ModelError("invalid_budget")
    return allocation if currency == "USD" else f"{currency}:{allocation}"


@runtime_checkable
class BudgetLedger(Protocol):
    allocation: str
    limit: int
    currency: str

    def debit(self, amount: int) -> None: ...
    def release(self, amount: int) -> None: ...
    def spent(self) -> int: ...
    def remaining(self) -> int: ...


class InMemoryBudgetLedger:
    """Thread-safe in-memory budget ledger for isolated unit tests without external DB dependencies."""

    def __init__(self, allocation: str, limit: int, *, currency: str = "USD"):
        self.allocation = _validate_allocation(allocation, limit, currency)
        self.limit = limit
        self.currency = currency
        self._used = 0
        self._lock = threading.Lock()

    def debit(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            raise ModelError("invalid_budget")
        with self._lock:
            if self._used > self.limit - amount:
                raise ModelError("budget_exhausted")
            self._used += amount

    def release(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            return
        with self._lock:
            self._used = max(0, self._used - amount)

    def spent(self) -> int:
        with self._lock:
            return self._used

    def remaining(self) -> int:
        return max(0, self.limit - self.spent())


class PostgresBudgetLedger:
    """Atomic PostgreSQL prepaid spend ledger using row-locked conditional UPDATEs."""

    def __init__(
        self,
        database_url_or_engine: str | Engine,
        allocation: str,
        limit: int,
        *,
        currency: str = "USD",
    ):
        self.allocation = _validate_allocation(allocation, limit, currency)
        self.limit = limit
        self.currency = currency
        if isinstance(database_url_or_engine, Engine):
            self.engine = database_url_or_engine
            self._owns_engine = False
        else:
            self.engine = create_pg_engine(database_url_or_engine)
            self._owns_engine = True

    def dispose(self) -> None:
        if self._owns_engine:
            self.engine.dispose()

    def debit(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            raise ModelError("invalid_budget")
        max_allowed = self.limit - amount
        if max_allowed < 0:
            raise ModelError("budget_exhausted")
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """INSERT INTO llm_budget_allocations (allocation, currency, used_micro)
                       VALUES (:allocation, :currency, 0)
                       ON CONFLICT (allocation) DO NOTHING"""
                ),
                {"allocation": self.allocation, "currency": self.currency},
            )
            row = conn.execute(
                text(
                    """UPDATE llm_budget_allocations
                       SET used_micro = used_micro + :amount, updated_at = now()
                       WHERE allocation = :allocation
                         AND currency = :currency
                         AND used_micro <= :max_allowed
                       RETURNING used_micro"""
                ),
                {
                    "amount": amount,
                    "allocation": self.allocation,
                    "currency": self.currency,
                    "max_allowed": max_allowed,
                },
            ).fetchone()
            if row is None:
                raise ModelError("budget_exhausted")

    def release(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            return
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """UPDATE llm_budget_allocations
                       SET used_micro = GREATEST(0, used_micro - :amount), updated_at = now()
                       WHERE allocation = :allocation"""
                ),
                {"amount": amount, "allocation": self.allocation},
            )

    def spent(self) -> int:
        with self.engine.connect() as conn:
            row = conn.execute(
                text("SELECT used_micro FROM llm_budget_allocations WHERE allocation = :allocation"),
                {"allocation": self.allocation},
            ).fetchone()
            return int(row[0]) if row is not None else 0

    def remaining(self) -> int:
        return max(0, self.limit - self.spent())
