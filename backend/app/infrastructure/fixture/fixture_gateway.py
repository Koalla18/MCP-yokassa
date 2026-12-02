"""Synthetic payment gateway backed by an isolated local SQLite provider table."""

from uuid import uuid4

from ...domain.models import ProviderPayment, RecoveryAction
from ..persistence.sqlite import sqlite_transaction


class FixturePaymentGateway:
    """Implements both PaymentGateway and FixtureSettlementPort for offline FIXTURE profiles."""

    mode = "FIXTURE"

    def __init__(self, db_or_uow):
        self.path = str(db_or_uow.path if hasattr(db_or_uow, "path") else db_or_uow)

    def writes_enabled(self) -> bool:
        return True

    async def refresh_history(self, profile: str) -> None:
        return None

    async def create_payment(self, action: RecoveryAction) -> ProviderPayment:
        provider_id = "fx_" + uuid4().hex
        with sqlite_transaction(self.path, write=True) as db:
            db.execute(
                """INSERT INTO fixture_provider
                   (id,profile,correlation,merchant_id,entity_id,stage,amount_minor,currency,status)
                   VALUES (?,?,?,?,?,?,?,?,'pending')""",
                (
                    provider_id,
                    action.profile,
                    action.id,
                    action.merchant_id,
                    action.entity_id,
                    action.stage,
                    action.amount_minor,
                    action.currency,
                ),
            )
        return ProviderPayment(
            id=provider_id,
            status="pending",
            amount_minor=action.amount_minor,
            currency=action.currency,
            profile=action.profile,
            merchant_id=action.merchant_id,
            entity_id=action.entity_id,
            stage=action.stage,
            correlation=action.id,
        )

    async def read_payment(self, action: RecoveryAction) -> ProviderPayment | None:
        with sqlite_transaction(self.path) as db:
            row = db.execute(
                "SELECT * FROM fixture_provider WHERE profile=? AND correlation=?",
                (action.profile, action.id),
            ).fetchone()
        if row is None:
            return None
        return ProviderPayment(
            id=row["id"],
            status=row["status"],
            amount_minor=row["amount_minor"],
            currency=row["currency"],
            profile=row["profile"],
            merchant_id=row["merchant_id"],
            entity_id=row["entity_id"],
            stage=row["stage"],
            correlation=row["correlation"],
        )

    async def settle_payment(self, action: RecoveryAction) -> bool:
        with sqlite_transaction(self.path, write=True) as db:
            cur = db.execute(
                """UPDATE fixture_provider SET status='succeeded'
                   WHERE profile=? AND correlation=? AND id=? AND status IN ('pending','succeeded')""",
                (action.profile, action.id, action.provider_id),
            )
            return cur.rowcount == 1
