"""Human approval and rejection use cases with deterministic policy enforcement."""

from uuid import uuid4

from ...domain.errors import ConflictError, PermissionDeniedError, PolicyViolationError
from ...domain.models import RecoveryAction
from ...domain.policy import (
    APPROVAL_TTL_SECONDS,
    evaluate_collection_policy,
    investigation_fingerprint,
)
from ...domain.reconciliation import reconcile_snapshot
from ..dto import ApproveActionCommand, RejectActionCommand
from ..ports import Clock, PaymentGateway, UnitOfWorkFactory
from .execution import expire_stale_actions


class ApproveRecoveryAction:
    """Create a cryptographically fingerprinted, time-bounded approval for a verified collectible residual."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        gateway: PaymentGateway,
        clock: Clock,
        *,
        model_tag: str | None = None,
    ):
        self._uow = uow_factory
        self._gateway = gateway
        self._clock = clock
        self._model_tag = model_tag

    async def execute(self, cmd: ApproveActionCommand) -> str:
        if self._gateway.mode == "LIVE MCP":
            await self._gateway.refresh_history(cmd.profile)
            if not self._gateway.writes_enabled():
                raise PermissionDeniedError(
                    "Подключение тестового магазина разрешает только чтения",
                    code="live_writes_disabled",
                )

        try:
            with self._uow.begin(write=True) as uow:
                ws = uow.workspaces.get(cmd.profile)
                expire_stale_actions(uow, cmd.profile, self._clock)
                latest_inv = None
                if self._model_tag:
                    reconciled = reconcile_snapshot(ws.source)
                    case = reconciled.case_by_id(cmd.case_id)
                    if case is not None:
                        fp = investigation_fingerprint(case, self._model_tag)
                        latest_inv = uow.investigations.find_by_fingerprint(cmd.profile, cmd.case_id, fp)

                evaluation = evaluate_collection_policy(
                    profile=cmd.profile,
                    source=ws.source,
                    policy=ws.policy,
                    case_id=cmd.case_id,
                    revision=cmd.revision,
                    amount_minor=cmd.amount_minor,
                    currency=cmd.currency,
                    now_timestamp=self._clock.timestamp(),
                    model_tag=self._model_tag,
                    latest_investigation=latest_inv,
                )
                case = evaluation.case
                existing = uow.actions.find_open_for_entity(cmd.profile, case.entity_id)
                if existing is not None:
                    if (
                        existing.status == "approved"
                        and existing.fingerprint == evaluation.fingerprint
                        and existing.principal == cmd.principal
                    ):
                        return existing.id
                    raise ConflictError(
                        "У обязательства уже есть действие. Сначала проверьте его результат",
                        code="open_action_exists",
                    )

                action_id = "act_" + uuid4().hex
                action = RecoveryAction(
                    id=action_id,
                    profile=cmd.profile,
                    case_id=cmd.case_id,
                    entity_id=case.entity_id,
                    stage=case.stage,
                    revision=cmd.revision,
                    amount_minor=cmd.amount_minor,
                    currency=cmd.currency,
                    merchant_id=ws.source["merchant_id"],
                    policy_version=ws.policy.version,
                    fingerprint=evaluation.fingerprint,
                    principal=cmd.principal,
                    created_at=self._clock.utc_iso(),
                    expires=self._clock.timestamp() + APPROVAL_TTL_SECONDS,
                    status="approved",
                    model_tag=self._model_tag,
                )
                uow.actions.create(action)
                uow.audits.record(
                    cmd.profile,
                    "approved",
                    f"Оператор согласовал точную сумму по {case.entity_id}.",
                    action_id,
                )
                return action_id
        except PolicyViolationError as exc:
            with self._uow.begin(write=True) as uow:
                ws = uow.workspaces.get(cmd.profile)
                if reconcile_snapshot(ws.source).case_by_id(cmd.case_id) is not None:
                    uow.audits.record(cmd.profile, "blocked", exc.message, cmd.case_id)
            raise


class RejectRecoveryAction:
    """Revoke a previously approved, unexecuted action owned by the same operator session."""

    def __init__(self, uow_factory: UnitOfWorkFactory):
        self._uow = uow_factory

    def execute(self, cmd: RejectActionCommand) -> None:
        with self._uow.begin(write=True) as uow:
            action = uow.actions.get(cmd.profile, cmd.action_id)
            if action.principal != cmd.principal:
                raise PermissionDeniedError("Согласие принадлежит другой сессии оператора", code="foreign_principal")
            if action.status != "approved":
                raise ConflictError("Можно отозвать только неисполненное согласие", code="action_not_approved")
            uow.actions.mark_expired(cmd.action_id)
            uow.audits.record(cmd.profile, "rejected", "Оператор отозвал согласие.", cmd.action_id)
