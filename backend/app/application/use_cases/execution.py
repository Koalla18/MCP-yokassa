"""Financial execution, independent verification, polling, and fixture settlement use cases."""

from ...domain.errors import ConflictError, NotFoundError, PermissionDeniedError, PolicyViolationError
from ...domain.policy import (
    CLAIM_TIMEOUT_SECONDS,
    evaluate_collection_policy,
    investigation_fingerprint,
    verify_observed_payment,
)
from ...domain.reconciliation import reconcile_snapshot
from ..dto import ExecuteActionCommand
from ..ports import Clock, FixtureSettlementPort, PaymentGateway, UnitOfWork, UnitOfWorkFactory


def expire_stale_actions(uow: UnitOfWork, profile: str, clock: Clock) -> int:
    changed = uow.actions.expire_stale(profile, clock.timestamp(), CLAIM_TIMEOUT_SECONDS)
    for action_id, new_state in changed:
        uow.audits.record(
            profile,
            new_state,
            "Истёк срок согласия."
            if new_state == "expired"
            else "Исполнитель не подтвердил результат. Нужна проверка у провайдера.",
            action_id,
        )
    return len(changed)


class VerifyPayment:
    """Independently read provider payment state and reconcile it into local workspace & action."""

    def __init__(self, uow_factory: UnitOfWorkFactory, gateway: PaymentGateway, clock: Clock):
        self._uow = uow_factory
        self._gateway = gateway
        self._clock = clock

    async def execute(self, profile: str, action_id: str) -> None:
        with self._uow.begin(write=True) as uow:
            expire_stale_actions(uow, profile, self._clock)
            action = uow.actions.get(profile, action_id)
        if action.status not in ("executing", "uncertain", "pending", "succeeded", "canceled"):
            raise ConflictError("Сначала требуется исполнение согласованного действия", code="action_not_executed")

        # Perform external read strictly outside the database write lock.
        try:
            observed = await self._gateway.read_payment(action)
        except Exception:
            observed = None
        if observed is None:
            return

        with self._uow.begin(write=True) as uow:
            current = uow.actions.get(profile, action_id)
            if current.status in ("succeeded", "canceled"):
                return
            if not verify_observed_payment(current, observed):
                uow.actions.mark_uncertain(action_id)
                uow.audits.record(
                    profile,
                    "uncertain",
                    "Проверка принадлежности и состояния платежа не пройдена.",
                    action_id,
                )
                return

            ws = uow.workspaces.get(profile)
            source = ws.source
            observed_record = {
                "profile": observed.profile,
                "merchant_id": observed.merchant_id,
                "entity_id": observed.entity_id,
                "stage": observed.stage,
                "amount_minor": observed.amount_minor,
                "currency": observed.currency,
                "id": observed.id,
                "status": observed.status,
            }
            source["payments"] = [p for p in source["payments"] if p["id"] != observed.id] + [observed_record]
            uow.workspaces.save_source(profile, source)

            observed_status = "pending" if observed.status == "waiting_for_capture" else observed.status
            uow.actions.mark_verified(
                action_id,
                status=observed_status,
                provider_id=observed.id,
                verified_at=self._clock.utc_iso(),
                confirmation_url=observed.confirmation_url,
            )
            if current.status != observed_status:
                uow.audits.record(
                    profile,
                    "verified",
                    f"Независимое чтение подтвердило состояние {observed.status}.",
                    action_id,
                )


class PollPendingActions:
    """Poll up to 10 in-flight actions for a profile and verify them independently."""

    def __init__(self, uow_factory: UnitOfWorkFactory, verify_payment: VerifyPayment, clock: Clock):
        self._uow = uow_factory
        self._verify = verify_payment
        self._clock = clock

    async def execute(self, profile: str, *, limit: int = 10) -> int:
        with self._uow.begin(write=True) as uow:
            uow.workspaces.get(profile)
            action_ids = uow.actions.claim_poll_batch(profile, self._clock.timestamp(), limit=limit)
        for action_id in action_ids:
            await self._verify.execute(profile, action_id)
        return len(action_ids)


class ExecuteRecoveryAction:
    """Claim-before-send single-dispatch execution of a human-approved recovery payment."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        gateway: PaymentGateway,
        verify_payment: VerifyPayment,
        clock: Clock,
        *,
        model_tag: str | None = None,
    ):
        self._uow = uow_factory
        self._gateway = gateway
        self._verify = verify_payment
        self._clock = clock
        self._model_tag = model_tag

    async def execute(self, cmd: ExecuteActionCommand) -> None:
        if self._gateway.mode == "LIVE MCP":
            with self._uow.begin(write=False) as uow:
                preview = uow.actions.get(cmd.profile, cmd.action_id)
            if preview.status == "approved":
                if not self._gateway.writes_enabled():
                    raise PermissionDeniedError("Исполнение в тестовом магазине отключено", code="live_writes_disabled")
                await self._gateway.refresh_history(cmd.profile)

        invalid = False
        claimed_action = None
        with self._uow.begin(write=True) as uow:
            expire_stale_actions(uow, cmd.profile, self._clock)
            action = uow.actions.get(cmd.profile, cmd.action_id)
            if action.principal != cmd.principal:
                raise PermissionDeniedError("Согласие принадлежит другой сессии оператора", code="foreign_principal")
            if action.status in ("executing", "uncertain", "pending", "succeeded", "canceled"):
                return
            if action.status != "approved":
                raise ConflictError("Срок или статус согласия не допускает исполнения", code="action_not_approved")

            ws = uow.workspaces.get(cmd.profile)
            latest_inv = None
            if self._model_tag:
                reconciled = reconcile_snapshot(ws.source)
                case = reconciled.case_by_id(action.case_id)
                if case is not None:
                    fp = investigation_fingerprint(case, self._model_tag)
                    latest_inv = uow.investigations.find_by_fingerprint(cmd.profile, action.case_id, fp)

            try:
                evaluation = evaluate_collection_policy(
                    profile=cmd.profile,
                    source=ws.source,
                    policy=ws.policy,
                    case_id=action.case_id,
                    revision=action.revision,
                    amount_minor=action.amount_minor,
                    currency=action.currency,
                    now_timestamp=self._clock.timestamp(),
                    model_tag=self._model_tag,
                    latest_investigation=latest_inv,
                )
                invalid = evaluation.fingerprint != action.fingerprint or action.model_tag != self._model_tag
            except PolicyViolationError:
                invalid = True

            if invalid:
                uow.actions.mark_expired(cmd.action_id)
                uow.audits.record(
                    cmd.profile,
                    "expired",
                    "Изменились данные или политика. Требуется новое согласие.",
                    cmd.action_id,
                )
            else:
                uow.actions.mark_executing(cmd.action_id, self._clock.timestamp())
                uow.audits.record(
                    cmd.profile,
                    "executing",
                    "Начат единственный вызов тестового провайдера.",
                    cmd.action_id,
                )
                claimed_action = action

        if invalid:
            raise ConflictError("Согласие утратило силу после изменения фактов", code="approval_invalidated")

        assert claimed_action is not None
        try:
            created = await self._gateway.create_payment(claimed_action)
        except Exception:
            with self._uow.begin(write=True) as uow:
                uow.actions.mark_uncertain(cmd.action_id, only_if_executing=True)
                uow.audits.record(
                    cmd.profile,
                    "uncertain",
                    "Ответ провайдера потерян. Повторная отправка заблокирована.",
                    cmd.action_id,
                )
            return

        with self._uow.begin(write=True) as uow:
            uow.actions.record_provider_dispatch(
                cmd.action_id,
                created.id,
                confirmation_url=created.confirmation_url,
            )
        await self._verify.execute(cmd.profile, cmd.action_id)


class SettleFixturePayment:
    """Simulate buyer payment completion strictly in FIXTURE mode via dedicated FixtureSettlementPort."""

    def __init__(self, uow_factory: UnitOfWorkFactory, settlement: FixtureSettlementPort | None):
        self._uow = uow_factory
        self._settlement = settlement

    async def execute(self, profile: str, action_id: str) -> None:
        if self._settlement is None:
            raise NotFoundError("Доступно только в синтетическом реестре", code="fixture_only")
        with self._uow.begin(write=False) as uow:
            action = uow.actions.get(profile, action_id)
        if action.status != "pending" or not await self._settlement.settle_payment(action):
            raise ConflictError(
                "Оплата покупателем возможна для ожидающего тестового платежа",
                code="cannot_settle_action",
            )
        with self._uow.begin(write=True) as uow:
            uow.audits.record(
                profile,
                "fixture_buyer",
                "Смоделирована оплата покупателем. Требуется независимое чтение.",
                action_id,
            )
