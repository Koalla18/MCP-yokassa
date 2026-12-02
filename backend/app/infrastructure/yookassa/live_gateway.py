"""Async dedicated test-shop PaymentGateway adapter over official YooKassa MCP."""

import asyncio
from datetime import UTC, datetime
import logging
from typing import Callable

from ...application.ports import Clock, UnitOfWorkFactory
from ...domain.errors import ConflictError, ExternalGatewayUnavailableError, NotFoundError
from ...domain.models import ClaimedPayment, ProviderPayment, RecoveryAction
from ..clock import SystemClock
from ..config import TestShopSettings, live_writes_flag_enabled
from ..observability import log_event
from .mcp_client import GatewayError, yookassa_session

logger = logging.getLogger(__name__)


def correlation_marker(action_id: str) -> str:
    return "ops-" + action_id.removeprefix("act_")


def _to_dict(record) -> dict:
    return record.to_dict() if hasattr(record, "to_dict") else dict(record)


class YooKassaPaymentGateway:
    """Implements async PaymentGateway without asyncio.run(), HTTPException, or direct action table writes."""

    mode = "LIVE MCP"

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        settings: TestShopSettings,
        *,
        session_factory=yookassa_session,
        clock: Clock | None = None,
        writes_check: Callable[[], bool] | None = None,
    ):
        self._uow = uow_factory
        self._settings = settings
        self._session = session_factory
        self._clock = clock or SystemClock()
        self._writes_check = writes_check or (lambda: self._settings.writes_enabled or live_writes_flag_enabled())
        self._refresh_lock = asyncio.Lock()

    def writes_enabled(self) -> bool:
        return bool(self._writes_check())

    async def refresh_history(self, profile: str) -> None:
        if self._settings.profile != profile:
            raise NotFoundError("Профиль не найден", code="profile_not_found")
        async with self._refresh_lock:
            end = self._clock.utc_iso()
            try:
                async with self._session(self._settings.shop_id) as gateway:
                    raw_payments = await gateway.payments(self._settings.history_start, end)
                    raw_refunds = await gateway.refunds(self._settings.history_start, end)
                    tools = sorted(gateway.schemas)
            except Exception as exc:
                log_event(
                    logger,
                    logging.WARNING,
                    "live_history_refresh_failed",
                    profile=profile,
                    error_code=str(exc) if isinstance(exc, GatewayError) else type(exc).__name__,
                )
                with self._uow.begin(write=True) as uow:
                    ws = uow.workspaces.get(profile)
                    src = ws.source
                    src["coverage"].update(payments_complete=False, refunds_complete=False)
                    uow.workspaces.save_source(profile, src)
                    uow.audits.record(
                        profile,
                        "mcp_error",
                        "Чтение истории MCP не завершено. Создание заблокировано.",
                    )
                raise ExternalGatewayUnavailableError(
                    "Не удалось полностью прочитать платежи и возвраты ЮKassa",
                    code="mcp_history_unavailable",
                ) from None

            payments = [_to_dict(p) for p in raw_payments]
            refunds = [_to_dict(r) for r in raw_refunds]
            stable = True
            with self._uow.begin(write=True) as uow:
                ws = uow.workspaces.get(profile)
                src = ws.source
                actions = {correlation_marker(a.id): a for a in uow.actions.list_for_profile(profile)}
                listed = {p["id"]: p for p in payments}
                previous = {p["id"]: p for p in src["payments"]}
                for prior in previous.values():
                    new = listed.get(prior["id"])
                    if (
                        not new
                        or prior["currency"] != new["currency"]
                        or prior["amount_minor"] != new["amount_minor"]
                        or (prior["status"] in ("succeeded", "canceled") and new["status"] != prior["status"])
                    ):
                        stable = False

                refund_index = {r["id"]: r for r in refunds}
                for prior in src["refunds"]:
                    new = refund_index.get(prior["id"])
                    if (
                        not new
                        or any(prior[k] != new[k] for k in ("currency", "amount_minor", "payment_id"))
                        or (prior["status"] in ("succeeded", "canceled") and new["status"] != prior["status"])
                    ):
                        stable = False

                for action in actions.values():
                    if action.provider_id and action.status in ("pending", "canceled", "succeeded"):
                        p = listed.get(action.provider_id)
                        if (
                            not p
                            or p.get("correlation") != correlation_marker(action.id)
                            or p["amount_minor"] != action.amount_minor
                            or p["currency"] != action.currency
                            or (action.status in ("canceled", "succeeded") and p["status"] != action.status)
                        ):
                            stable = False

                if not stable:
                    src["coverage"].update(payments_complete=False, refunds_complete=False)
                    uow.workspaces.save_source(profile, src)
                    uow.audits.record(
                        profile,
                        "history_conflict",
                        "История MCP расходится с ранее подтверждёнными платежами.",
                    )
                else:
                    self._store_snapshot(uow, profile, src, actions, payments, refunds, tools, end)

            if not stable:
                log_event(logger, logging.WARNING, "live_history_regression_detected", profile=profile)
                raise ConflictError(
                    "Новый срез расходится с проверенной историей. Действия заблокированы.",
                    code="history_regression",
                )

    def _store_snapshot(self, uow, profile, src, actions, payments, refunds, tools, end) -> None:
        observations = []
        unknown = False
        for item in payments:
            rec = {k: item[k] for k in ("id", "currency", "amount_minor", "status")}
            rec.update(profile=profile, merchant_id=self._settings.shop_id)
            action = actions.get(item.get("correlation"))
            if (
                action is not None
                and action.provider_id == item["id"]
                and action.amount_minor == item["amount_minor"]
                and action.currency == item["currency"]
            ):
                rec.update(entity_id=action.entity_id, stage=action.stage)
            elif item["status"] != "canceled":
                unknown = True
            observations.append(rec)

        src.update(
            payments=observations,
            refunds=[
                {
                    **{k: r[k] for k in ("id", "payment_id", "amount_minor", "currency", "status")},
                    "profile": profile,
                    "merchant_id": self._settings.shop_id,
                }
                for r in refunds
            ],
            as_of=end,
            tools=tools,
            unassigned_funds=unknown,
            writes_enabled=self.writes_enabled(),
        )
        src["coverage"].update(payments_complete=True, refunds_complete=True)
        uow.workspaces.save_source(profile, src)

    async def create_payment(self, action: RecoveryAction) -> ProviderPayment:
        """Create a single payment via MCP and return normalized ProviderPayment without mutating local DB."""
        async with self._session(self._settings.shop_id) as gateway:
            claim = ClaimedPayment(
                shop_id=self._settings.shop_id,
                correlation=correlation_marker(action.id),
                amount_minor=action.amount_minor,
                currency=action.currency,
                expires_at=datetime.fromtimestamp(action.expires, UTC),
            )
            answer = _to_dict(await gateway.create_claimed(claim))
            return ProviderPayment(
                id=answer["id"],
                status=answer["status"],
                amount_minor=answer["amount_minor"],
                currency=answer["currency"],
                profile=self._settings.profile,
                merchant_id=self._settings.shop_id,
                entity_id=action.entity_id,
                stage=action.stage,
                correlation=action.id,
                confirmation_url=answer.get("confirmation_url"),
            )

    async def read_payment(self, action: RecoveryAction) -> ProviderPayment | None:
        """Independently look up a payment by provider_id or recover via unique correlation marker."""
        async with self._session(self._settings.shop_id) as gateway:
            identifier = action.provider_id
            marker = correlation_marker(action.id)
            if not identifier:
                history = [_to_dict(p) for p in await gateway.payments(self._settings.history_start, self._clock.utc_iso())]
                matches = [p["id"] for p in history if p.get("correlation") == marker]
                if len(matches) != 1:
                    log_event(
                        logger,
                        logging.WARNING,
                        "live_payment_recovery_ambiguous",
                        action_id=action.id,
                        candidate_count=len(matches),
                    )
                    return None
                identifier = matches[0]
            observed = _to_dict(await gateway.payment(identifier))
            if observed.get("correlation") != marker:
                raise GatewayError("identity_mismatch")
            return ProviderPayment(
                id=observed["id"],
                status=observed["status"],
                amount_minor=observed["amount_minor"],
                currency=observed["currency"],
                profile=self._settings.profile,
                merchant_id=self._settings.shop_id,
                entity_id=action.entity_id,
                stage=action.stage,
                correlation=action.id,
                created_at=observed.get("created_at"),
                confirmation_url=observed.get("confirmation_url"),
            )
