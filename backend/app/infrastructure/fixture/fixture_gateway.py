"""Synthetic payment gateway backed by an isolated PostgreSQL fixture_payments table."""

from uuid import uuid4

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from ...domain.models import ProviderPayment, RecoveryAction
from ..persistence.database import create_pg_engine
from ..persistence.orm import FixturePaymentModel


class FixturePaymentGateway:
    """Implements both PaymentGateway and FixtureSettlementPort for offline FIXTURE profiles."""

    mode = "FIXTURE"

    def __init__(self, engine_or_uow):
        if hasattr(engine_or_uow, "engine"):
            self._engine: Engine = engine_or_uow.engine
        elif isinstance(engine_or_uow, Engine):
            self._engine = engine_or_uow
        else:
            self._engine = create_pg_engine(str(engine_or_uow))

    def writes_enabled(self) -> bool:
        return True

    async def refresh_history(self, profile: str) -> None:
        return None

    async def create_payment(self, action: RecoveryAction) -> ProviderPayment:
        provider_id = "fx_" + uuid4().hex
        with Session(self._engine) as session:
            session.add(
                FixturePaymentModel(
                    id=provider_id,
                    profile=action.profile,
                    correlation=action.id,
                    merchant_id=action.merchant_id,
                    entity_id=action.entity_id,
                    stage=action.stage,
                    amount_minor=action.amount_minor,
                    currency=action.currency,
                    status="pending",
                )
            )
            session.commit()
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
        with Session(self._engine) as session:
            row = session.execute(
                select(FixturePaymentModel).where(
                    FixturePaymentModel.profile == action.profile,
                    FixturePaymentModel.correlation == action.id,
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return ProviderPayment(
            id=row.id,
            status=row.status,
            amount_minor=row.amount_minor,
            currency=row.currency,
            profile=row.profile,
            merchant_id=row.merchant_id,
            entity_id=row.entity_id,
            stage=row.stage,
            correlation=row.correlation,
        )

    async def settle_payment(self, action: RecoveryAction) -> bool:
        with Session(self._engine) as session:
            result = session.execute(
                update(FixturePaymentModel)
                .where(
                    FixturePaymentModel.profile == action.profile,
                    FixturePaymentModel.correlation == action.id,
                    FixturePaymentModel.id == action.provider_id,
                    FixturePaymentModel.status.in_(("pending", "succeeded")),
                )
                .values(status="succeeded")
            )
            session.commit()
            return result.rowcount == 1
