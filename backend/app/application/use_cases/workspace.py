"""Workspace overview, policy management, synthetic business import, and custom profile use cases."""

from dataclasses import replace
from datetime import UTC, datetime
import hashlib

from ...domain.errors import ConflictError, PermissionDeniedError
from ...domain.models import ReconciledItem, RecoveryAction
from ...domain.policy import (
    CLAIM_TIMEOUT_SECONDS,
    canonical_encode,
    compute_action_capabilities,
    compute_case_capabilities,
    investigation_fingerprint,
)
from ...domain.reconciliation import reconcile_snapshot
from ..dto import CreateProfileCommand, ImportBusinessDataCommand, UpdatePolicyCommand
from ..ports import Clock, LLMProvider, UnitOfWork, UnitOfWorkFactory
from .execution import expire_stale_actions


def _needs_expiration(actions: list[RecoveryAction], now_ts: float) -> bool:
    for action in actions:
        if action.status == "approved" and action.expires <= now_ts:
            return True
        if action.status == "executing" and action.claimed_at is not None and action.claimed_at <= now_ts - CLAIM_TIMEOUT_SECONDS:
            return True
    return False


class GetBusinessOverview:
    """Build complete workspace overview with reconciliation, metrics, server capabilities, and audit."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        *,
        base_profiles: dict[str, str],
        monitor_interval_seconds: int = 60,
        llm_provider: LLMProvider | None = None,
        model_tag: str | None = None,
    ):
        self._uow = uow_factory
        self._clock = clock
        self._base_profiles = dict(base_profiles)
        self._monitor_interval = monitor_interval_seconds
        self._llm = llm_provider
        self._model_tag = model_tag

    def _model_allows(self, uow: UnitOfWork, profile: str, case: ReconciledItem) -> bool:
        if not self._model_tag or case.disposition != "collect":
            return True
        fp = investigation_fingerprint(case, self._model_tag)
        record = uow.investigations.find_by_fingerprint(profile, case.id, fp)
        return bool(record and not record.get("failure")
                    and record.get("investigation", {}).get("proposed_action") == "request_payment_approval")

    def preview_policy(self, cmd: UpdatePolicyCommand) -> dict:
        with self._uow.begin(write=False) as uow:
            ws = uow.workspaces.get(cmd.profile)
            proposed = replace(ws.policy, mode=cmd.mode, limit_minor=cmd.limit_minor)
            now = self._clock.timestamp()
            actions = [a for a in uow.actions.list_for_profile(cmd.profile)
                       if a.status != "approved" or a.expires > now]
            after = [a for a in actions if a.status != "approved"] if proposed != ws.policy else actions
            totals = {"current": {"count": 0, "amount_minor": 0}, "proposed": {"count": 0, "amount_minor": 0}}
            for case in reconcile_snapshot(ws.source).cases:
                if case.disposition != "collect":
                    continue
                model_allows = self._model_allows(uow, cmd.profile, case)
                for name, policy, open_actions in (("current", ws.policy, actions), ("proposed", proposed, after)):
                    caps = compute_case_capabilities(
                        case=case, source=ws.source, policy=policy, actions=open_actions,
                        model_tag=self._model_tag, has_approved_model_investigation=model_allows,
                    )
                    if caps.can_approve:
                        totals[name]["count"] += 1
                        totals[name]["amount_minor"] += case.balance_minor
            return {
                "profile": cmd.profile, "currency": ws.policy.currency, "version": ws.policy.version,
                "current_mode": ws.policy.mode, "current_limit_minor": ws.policy.limit_minor,
                "revoked_approvals": len(actions) - len(after), **totals,
            }

    def execute(self, profile: str, *, csrf_token: str = "") -> dict:
        # Read-only fast path: only open a write transaction if stale actions actually need expiring.
        with self._uow.begin(write=False) as uow:
            actions = uow.actions.list_for_profile(profile)
            need_expire = _needs_expiration(actions, self._clock.timestamp())

        if need_expire:
            with self._uow.begin(write=True) as uow:
                expire_stale_actions(uow, profile, self._clock)

        with self._uow.begin(write=False) as uow:
            ws = uow.workspaces.get(profile)
            source = ws.source
            reconciled = reconcile_snapshot(source)
            actions = uow.actions.list_for_profile(profile)
            activity = uow.audits.list_recent(profile, limit=200)
            investigations = uow.investigations.list_recent(profile, limit=100)
            profiles = uow.workspaces.list_profiles(self._base_profiles)
            estimates, model_runs = uow.investigations.metering(profile)
            blocked_count = uow.audits.count_blocked_subjects(profile)

            source_mode = source.get("mode", "FIXTURE")
            live = source_mode == "LIVE MCP"

            case_dicts: list[dict] = []
            for case in reconciled.cases:
                caps = compute_case_capabilities(
                    case=case, source=source, policy=ws.policy, actions=actions, model_tag=self._model_tag,
                    has_approved_model_investigation=self._model_allows(uow, profile, case),
                )
                row = case.to_dict()
                row["capabilities"] = caps.to_dict()
                case_dicts.append(row)

        action_dicts: list[dict] = []
        for action in actions:
            row = action.to_public_dict()
            row["capabilities"] = compute_action_capabilities(action, source_mode).to_dict()
            action_dicts.append(row)

        verified = [
            a for a in actions if a.currency == "RUB" and a.status == "succeeded" and a.verified_at
        ]
        usd = estimates.get("USD")
        obligations = [ob.to_dict() for ob in reconciled.obligations]
        open_stages = {(c.entity_id, c.stage) for c in reconciled.cases}
        exposed = [
            ob
            for ob in reconciled.obligations
            if (ob.entity_id, ob.stage) in open_stages
            and ob.currency == "RUB"
            and ob.kind in {"unpaid", "partial", "active_attempt"}
        ]
        collectible = [
            c
            for c in reconciled.cases
            if c.disposition == "collect"
            and c.currency == "RUB"
            and ws.policy.mode == "assisted"
            and not source.get("unassigned_funds")
            and (not live or ("create_payment" in source.get("tools", []) and source.get("writes_enabled")))
            and not any(
                a.entity_id == c.entity_id and a.status in ("executing", "uncertain", "pending")
                for a in actions
            )
            and 0 < c.balance_minor <= ws.policy.limit_minor
        ]

        return {
            "profiles": profiles,
            "profile": profile,
            "mode": source_mode,
            "obligations": obligations,
            "cases": case_dicts,
            "actions": action_dicts,
            "activity": activity,
            "payments": [
                {k: p.get(k) for k in ("id", "status", "amount_minor", "currency", "entity_id", "stage")}
                for p in source["payments"]
                if p["profile"] == profile and p["merchant_id"] == source["merchant_id"]
            ],
            "investigations": investigations,
            "as_of": source["as_of"],
            "scanned_at": ws.scanned_at,
            "metrics": {
                "currency": "RUB",
                "exposure_minor": sum(max(0, ob.due_minor - ob.paid_minor) for ob in exposed),
                "recoverable_minor": sum(c.balance_minor for c in collectible),
                "recovered_minor": sum(a.amount_minor for a in verified),
                "recovered_count": len(verified),
                "prevented_count": blocked_count,
                "model_cost": usd / 1_000_000 if usd is not None else None,
                "model_cost_microusd": usd,
                "model_cost_by_currency": estimates,
                "model_cost_unit": "USD (верхняя оценка)",
                "model_runs": model_runs,
            },
            "policy": {
                "mode": ws.policy.mode,
                "limit_minor": ws.policy.limit_minor,
                "currency": ws.policy.currency,
                "version": ws.policy.version,
                "monitor_interval_seconds": self._monitor_interval,
            },
            "integrations": [
                {
                    "name": "Бизнес-реестр",
                    "status": "FIXTURE",
                    "detail": "Локальные синтетические обязательства и версии смет.",
                },
                {
                    "name": "Платёжный реестр",
                    "status": "TEST SHOP" if live else "FIXTURE",
                    "detail": (
                        "История выделенного тестового магазина."
                        if live
                        else "Тестовый журнал. Создание, проверка и оплата изолированы от магазина."
                    ),
                },
                {
                    "name": "ЮKassa MCP",
                    "status": (
                        ("LIVE MCP" if source["coverage"]["payments_complete"] else "AWAITING SCAN")
                        if live
                        else "OFFLINE"
                    ),
                    "detail": (
                        "Инструменты: " + ", ".join(source.get("tools", []))
                        if live
                        else "В этом профиле нет подключения к официальному магазину."
                    ),
                },
                {
                    "name": "Модель расследований",
                    "status": "CONFIGURED" if self._llm else "RULES",
                    "detail": (
                        f"{self._llm.name} · {self._llm.model}"
                        if self._llm
                        else "Локальные правила. Внешний вызов модели не выполнялся."
                    ),
                },
            ],
            "csrf_token": csrf_token,
        }


class UpdatePolicy:
    """Update workspace autonomy mode & limit, revoking prior unexecuted approvals on change."""

    def __init__(self, uow_factory: UnitOfWorkFactory):
        self._uow = uow_factory

    def execute(self, cmd: UpdatePolicyCommand) -> bool:
        with self._uow.begin(write=True) as uow:
            if cmd.expected_version is not None and uow.workspaces.get(cmd.profile).policy.version != cmd.expected_version:
                raise ConflictError("Политика уже изменилась. Повторите предварительный расчёт.", code="stale_policy")
            changed = uow.workspaces.update_policy(cmd.profile, cmd.mode, cmd.limit_minor)
            if changed:
                uow.actions.expire_approved_for_profile(cmd.profile)
                uow.audits.record(
                    cmd.profile,
                    "policy",
                    "Оператор изменил политику. Прежние согласия отозваны.",
                )
            return changed


class ImportBusinessData:
    """Import attested synthetic business obligations and new estimate revisions."""

    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock):
        self._uow = uow_factory
        self._clock = clock

    def execute(self, cmd: ImportBusinessDataCommand) -> int:
        with self._uow.begin(write=True) as uow:
            ws = uow.workspaces.get(cmd.profile)
            source = ws.source
            entries = {(o["entity_id"], o["stage"]): o for o in source["obligations"]}
            changed = 0
            now_dt = self._clock.now()
            now_iso = self._clock.utc_iso()
            is_live = source.get("mode") == "LIVE MCP"

            for row in cmd.rows:
                key = (row.entity_id, row.stage)
                record_id = hashlib.sha256(canonical_encode(list(key)).encode()).hexdigest()[:32]
                current = entries.get(key)
                due = row.due_at.astimezone(UTC).isoformat()

                if is_live:
                    start = datetime.fromisoformat(source["history_start"])
                    if (
                        row.earliest_payment_at is None
                        or row.earliest_payment_at < start
                        or row.earliest_payment_at > row.due_at
                        or row.earliest_payment_at > now_dt
                    ):
                        raise ConflictError(
                            "Подтвердите начало платёжной истории этапа в пределах полного окна магазина",
                            code="invalid_history_window",
                        )
                    if current and (not current.get("earliest_payment_at")
                                    or datetime.fromisoformat(current["earliest_payment_at"]) != row.earliest_payment_at):
                        raise ConflictError(
                            "Начало истории этапа расходится с исходной записью",
                            code="history_start_mismatch",
                        )

                if current is not None:
                    rev = max(current["revisions"], key=lambda r: r["revision"])
                    if (
                        rev["revision"],
                        rev["amount_minor"],
                        current["currency"],
                        current["title"],
                        datetime.fromisoformat(current["due_at"]),
                    ) == (row.revision, row.amount_minor, row.currency, row.title, row.due_at):
                        continue
                    if row.revision <= rev["revision"]:
                        raise ConflictError(
                            "Импорт содержит устаревшую или противоречивую версию",
                            code="stale_import_revision",
                        )
                    if current["currency"] != row.currency:
                        raise ConflictError(
                            "Смена валюты требует отдельной сверки",
                            code="currency_change_forbidden",
                        )
                else:
                    current = {
                        "id": f"import-{record_id}",
                        "profile": cmd.profile,
                        "merchant_id": source["merchant_id"],
                        "entity_id": row.entity_id,
                        "stage": row.stage,
                        "status": "active",
                        "revisions": [],
                    }
                    entries[key] = current
                    source["obligations"].append(current)

                current.update(title=row.title, due_at=due, currency=row.currency)
                if row.earliest_payment_at is not None:
                    current["earliest_payment_at"] = row.earliest_payment_at.astimezone(UTC).isoformat()
                current["revisions"].append(
                    {
                        "revision": row.revision,
                        "amount_minor": row.amount_minor,
                        "effective_at": now_iso if is_live else source["as_of"],
                        "source": "approved_estimate",
                        "actor": "manager",
                        "attested_by": cmd.principal,
                        "evidence_id": f"operator-{record_id}-{row.revision}",
                    }
                )
                changed += 1

            if changed:
                uow.workspaces.save_source(cmd.profile, source)
                uow.audits.record(
                    cmd.profile,
                    "import",
                    f"Оператор подтвердил синтетические записи бизнес-источника: {changed}.",
                )
            return changed


class CreateProfile:
    """Create a new custom synthetic FIXTURE profile in shadow mode."""

    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock, *, live_mode: bool):
        self._uow = uow_factory
        self._clock = clock
        self._live_mode = live_mode

    def execute(self, cmd: CreateProfileCommand) -> None:
        if self._live_mode:
            raise PermissionDeniedError(
                "Профиль тестового магазина закреплён серверной конфигурацией",
                code="live_profile_locked",
            )
        with self._uow.begin(write=True) as uow:
            uow.workspaces.get(cmd.current_profile)
            if uow.workspaces.exists(cmd.profile_id):
                raise ConflictError("Такой профиль уже существует", code="profile_exists")
            seed = {
                "profile": cmd.profile_id,
                "display_name": cmd.display_name,
                "business_type": cmd.business_type,
                "custom_profile": True,
                "mode": "FIXTURE",
                "merchant_id": f"fixture-{cmd.profile_id}",
                "as_of": self._clock.utc_iso(),
                "coverage": {
                    "payments_complete": True,
                    "refunds_complete": True,
                    "business_complete": True,
                },
                "obligations": [],
                "payments": [],
                "refunds": [],
            }
            uow.workspaces.create(cmd.profile_id, seed, mode="shadow")
            uow.audits.record(
                cmd.profile_id,
                "onboarding",
                "Создан профиль с пустым синтетическим реестром.",
            )
