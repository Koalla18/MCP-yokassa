"""Pure deterministic financial policy, fingerprint calculation, and action verification rules."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json

from .errors import PolicyViolationError
from .models import (
    ActionCapabilities,
    BusinessPolicy,
    CaseCapabilities,
    OPEN_ACTION_STATES,
    ProviderPayment,
    ReconciledItem,
    RecoveryAction,
)
from .reconciliation import reconcile_snapshot

LIVE_STALENESS_SECONDS = 45
APPROVAL_TTL_SECONDS = 5 * 60
CLAIM_TIMEOUT_SECONDS = 60


def canonical_encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def investigation_fingerprint(case: ReconciledItem | dict, model_tag: str | None) -> str:
    """Stable hash of the reconciled case facts + model tag for investigation caching."""
    data = case.to_dict() if isinstance(case, ReconciledItem) else case
    facts = [
        data["id"],
        data["kind"],
        data["revision"],
        data["currency"],
        data["due_minor"],
        data["paid_minor"],
        [e for e in data["evidence"] if e["id"] != "coverage:snapshot"],
        data["graph"]["edges"],
        model_tag,
    ]
    return hashlib.sha256(canonical_encode(facts).encode()).hexdigest()


def approval_fingerprint(
    *,
    profile: str,
    merchant_id: str,
    case: ReconciledItem,
    revision: int,
    amount_minor: int,
    currency: str,
    policy_version: int,
    coverage: dict,
    model_tag: str | None,
) -> str:
    """Cryptographic binding of an approval to exact commercial, payment, policy, and model facts."""
    evidence_dicts = [e.to_dict() for e in case.evidence if e.id != "coverage:snapshot"]
    facts = [
        profile,
        merchant_id,
        case.id,
        case.entity_id,
        case.stage,
        revision,
        amount_minor,
        currency,
        policy_version,
        coverage,
        model_tag,
        evidence_dicts,
    ]
    return hashlib.sha256(canonical_encode(facts).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class PolicyEvaluation:
    case: ReconciledItem
    fingerprint: str


def evaluate_collection_policy(
    *,
    profile: str,
    source: dict,
    policy: BusinessPolicy,
    case_id: str,
    revision: int,
    amount_minor: int,
    currency: str,
    now_timestamp: float,
    model_tag: str | None = None,
    latest_investigation: dict | None = None,
    live_staleness_seconds: int = LIVE_STALENESS_SECONDS,
) -> PolicyEvaluation:
    """Deterministically validate whether a financial recovery payment may be approved or executed."""
    if source.get("profile") != profile or not source.get("merchant_id"):
        raise PolicyViolationError("Область источника не подтверждена", code="unverified_scope")

    if source.get("mode") == "LIVE MCP":
        if source.get("unassigned_funds") or "create_payment" not in source.get("tools", []):
            raise PolicyViolationError(
                "В магазине есть нераспределённые платежи или недоступен инструмент создания",
                code="live_shop_blocked",
            )
        as_of_ts = datetime.fromisoformat(source["as_of"]).timestamp()
        if now_timestamp - as_of_ts > live_staleness_seconds:
            raise PolicyViolationError(
                "Требуется свежая полная история тестового магазина",
                code="stale_live_history",
            )

    reconciled = reconcile_snapshot(source)
    case = reconciled.case_by_id(case_id)
    if case is None or case.disposition != "collect":
        raise PolicyViolationError(
            "Сверка не подтверждает основание для нового платежа",
            code="not_collectible",
        )

    if policy.mode != "assisted":
        raise PolicyViolationError(
            "Выбранный режим допускает только наблюдение",
            code="mode_forbids_execution",
        )

    coverage = source.get("coverage", {})
    if not all(coverage.get(k) is True for k in ("payments_complete", "business_complete", "refunds_complete")):
        raise PolicyViolationError("История сверки неполна", code="incomplete_coverage")

    if (case.revision, case.balance_minor, case.currency) != (revision, amount_minor, currency):
        raise PolicyViolationError(
            "Сумма, валюта или версия обязательства изменились",
            code="facts_changed",
        )

    if currency != policy.currency or type(amount_minor) is not int or not 0 < amount_minor <= policy.limit_minor:
        raise PolicyViolationError(
            "Сумма или валюта вне лимита политики",
            code="amount_outside_policy",
        )

    if not case.evidence:
        raise PolicyViolationError("Недостаточно доказательств", code="missing_evidence")

    if model_tag:
        if latest_investigation is None:
            raise PolicyViolationError(
                "Нужно расследование модели по актуальным фактам",
                code="model_investigation_required",
            )
        inv_block = latest_investigation.get("investigation", {})
        if (
            latest_investigation.get("failure")
            or inv_block.get("proposed_action") != "request_payment_approval"
        ):
            raise PolicyViolationError(
                "Модель передала дело на ручную сверку",
                code="model_requested_clarification",
            )

    digest = approval_fingerprint(
        profile=profile,
        merchant_id=source["merchant_id"],
        case=case,
        revision=revision,
        amount_minor=amount_minor,
        currency=currency,
        policy_version=policy.version,
        coverage=coverage,
        model_tag=model_tag,
    )
    return PolicyEvaluation(case=case, fingerprint=digest)


def verify_observed_payment(action: RecoveryAction, observed: ProviderPayment) -> bool:
    """Verify that an independently read provider payment strictly matches the claimed action."""
    if not observed.id:
        return False
    if action.provider_id and action.provider_id != observed.id:
        return False
    if observed.correlation != action.id:
        return False
    if (
        observed.profile != action.profile
        or observed.merchant_id != action.merchant_id
        or observed.entity_id != action.entity_id
        or observed.stage != action.stage
        or observed.amount_minor != action.amount_minor
        or observed.currency != action.currency
    ):
        return False
    return observed.status in ("pending", "waiting_for_capture", "succeeded", "canceled")


def compute_case_capabilities(
    *,
    case: ReconciledItem,
    source: dict,
    policy: BusinessPolicy,
    actions: list[RecoveryAction],
    model_tag: str | None = None,
    has_approved_model_investigation: bool = True,
) -> CaseCapabilities:
    """Single server-side source of truth for whether an operator can approve a case."""
    if case.disposition != "collect":
        return CaseCapabilities(can_approve=False, reason="Сверка не допускает выставление оплаты")
    if policy.mode != "assisted":
        return CaseCapabilities(can_approve=False, reason="Режим политики допускает только наблюдение")
    if case.currency != policy.currency or not 0 < case.balance_minor <= policy.limit_minor:
        return CaseCapabilities(can_approve=False, reason="Сумма или валюта вне лимита политики")
    if source.get("mode") == "LIVE MCP":
        if source.get("unassigned_funds"):
            return CaseCapabilities(can_approve=False, reason="В магазине есть нераспределённые платежи")
        if "create_payment" not in source.get("tools", []) or not source.get("writes_enabled"):
            return CaseCapabilities(can_approve=False, reason="Запись в тестовый магазин отключена")
    if any(a.entity_id == case.entity_id and a.status in OPEN_ACTION_STATES for a in actions):
        return CaseCapabilities(can_approve=False, reason="По обязательству уже есть активное действие")
    if model_tag and not has_approved_model_investigation:
        return CaseCapabilities(can_approve=False, reason="Требуется актуальное расследование модели")
    return CaseCapabilities(can_approve=True, reason=None)


def compute_action_capabilities(action: RecoveryAction, source_mode: str) -> ActionCapabilities:
    return ActionCapabilities(
        execute=action.status == "approved",
        reject=action.status == "approved",
        verify=action.status in ("executing", "pending", "uncertain"),
        settle=source_mode == "FIXTURE" and action.status == "pending",
    )
