"""Persistent SQLite prepaid spend ledger with 0o600 permissions, WAL, and atomic reservations."""

from pathlib import Path
import re
import threading

from ...application.ports import ModelError
from ..persistence.sqlite import connect_sqlite, ensure_private_file


class SqliteBudgetLedger:
    """Amounts in millionths of the billing currency. Legacy allocation keys belong to USD."""

    def __init__(self, path: str | Path, allocation: str, limit: int, *, currency: str = "USD"):
        if (
            currency not in {"USD", "RUB"}
            or type(limit) is not int
            or not 0 < limit < 2**63
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", allocation)
        ):
            raise ModelError("invalid_budget")
        self.path = Path(path)
        self.allocation = allocation if currency == "USD" else f"{currency}:{allocation}"
        self.limit = limit
        self.currency = currency
        self._initialized = False
        self._init_lock = threading.Lock()

    def _ensure_ready(self) -> None:
        if self._initialized and self.path.exists():
            return
        with self._init_lock:
            if self._initialized and self.path.exists():
                return
            ensure_private_file(self.path)
            db = connect_sqlite(self.path)
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS ai_spend (allocation TEXT PRIMARY KEY, used INTEGER NOT NULL)")
                db.commit()
                self._initialized = True
            finally:
                db.close()

    def debit(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            raise ModelError("invalid_budget")
        self._ensure_ready()
        db = connect_sqlite(self.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO ai_spend VALUES (?,0)", (self.allocation,))
            cur = db.execute(
                "UPDATE ai_spend SET used=used+? WHERE allocation=? AND used<=?",
                (amount, self.allocation, self.limit - amount),
            )
            if cur.rowcount != 1:
                db.rollback()
                raise ModelError("budget_exhausted")
            db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def release(self, amount: int) -> None:
        if type(amount) is not int or amount <= 0:
            return
        self._ensure_ready()
        db = connect_sqlite(self.path)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE ai_spend SET used=MAX(0, used-?) WHERE allocation=?",
                (amount, self.allocation),
            )
            db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def spent(self) -> int:
        self._ensure_ready()
        db = connect_sqlite(self.path)
        try:
            row = db.execute("SELECT used FROM ai_spend WHERE allocation=?", (self.allocation,)).fetchone()
            return int(row["used"]) if row is not None else 0
        finally:
            db.close()

    def remaining(self) -> int:
        return max(0, self.limit - self.spent())

