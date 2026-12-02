"""Typed domain entities, value objects, payment intent graph, and provider projections."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from .money import Currency, Minor

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")]
Text = Annotated[str, Field(min_length=1, max_length=500)]
PaymentState = Literal["succeeded", "pending", "waiting_for_capture", "canceled"]
RefundState = Literal["pending", "succeeded", "canceled"]
ObligationStatus = Literal["active", "canceled", "closed", "draft"]
BusinessPaymentStatus = Literal["unknown", "unpaid", "paid"]
SourceMode = Literal["FIXTURE", "MOCK", "REPLAY", "LIVE MCP"]
PolicyMode = Literal["assisted", "shadow", "monitor"]
Disposition = Literal["collect", "review", "observe", "clear"]
Severity = Literal["high", "medium", "low"]
ActionStatus = Literal["approved", "executing", "uncertain", "pending", "succeeded", "canceled", "expired"]
ProposedAction = Literal["request_payment_approval", "request_clarification", "monitor", "none"]

ACTIVE_PAYMENT_STATES = frozenset({"pending", "waiting_for_capture"})
OPEN_ACTION_STATES = ("approved", "executing", "uncertain", "pending")
TERMINAL_ACTION_STATES = frozenset({"succeeded", "canceled"})


def utc_time(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps require a timezone")
    return value


class Record(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Scope(Record):
    profile: Identifier
    merchant_id: Identifier


class Revision(Record):
    revision: Annotated[StrictInt, Field(gt=0)]
    amount_minor: Minor
    effective_at: datetime
    source: Text
    actor: Text
    evidence_id: Identifier
    _aware = field_validator("effective_at")(utc_time)

    @property
    def authorized(self) -> bool:
        return self.actor in {"manager", "owner"} and self.source in {
            "approved_estimate",
            "signed_contract",
        }


class Obligation(Scope):
    id: Identifier
    entity_id: Identifier
    stage: Identifier
    title: Text
    currency: Currency
    due_at: datetime
    status: ObligationStatus
    revisions: Annotated[list[Revision], Field(min_length=1)]
    business_status: BusinessPaymentStatus = "unknown"
    price_review: StrictBool = False
    comment: Annotated[str, Field(max_length=2048)] = ""
    _aware = field_validator("due_at")(utc_time)


class Payment(Scope):
    id: Identifier
    entity_id: Identifier | None = None
    stage: Identifier | None = None
    amount_minor: Minor
    currency: Currency
    status: PaymentState
    candidate_entity_ids: list[Identifier] = Field(default_factory=list)
    description: Annotated[str, Field(max_length=2048)] = ""


class Refund(Scope):
    id: Identifier
    payment_id: Identifier
    amount_minor: Minor
    currency: Currency
    status: RefundState


class Coverage(Record):
    payments_complete: StrictBool
    refunds_complete: StrictBool
    business_complete: StrictBool

    @property
    def complete(self) -> bool:
        return bool(self.payments_complete and self.refunds_complete and self.business_complete)


class Header(Scope):
    as_of: datetime
    coverage: Coverage
    mode: SourceMode = "FIXTURE"
    _aware = field_validator("as_of")(utc_time)


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    id: str
    label: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "label": self.label, "detail": self.detail}


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: str
    type: str
    label: str
    detail: str | None = None

    def to_dict(self) -> dict[str, str]:
        result = {"id": self.id, "type": self.type, "label": self.label}
        if self.detail is not None:
            result["detail"] = self.detail
        return result


@dataclass(frozen=True, slots=True)
class GraphEdge:
    source: str
    target: str
    relation: str

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source, "target": self.target, "relation": self.relation}


@dataclass(frozen=True, slots=True)
class PaymentIntentGraph:
    """Directed subgraph linking an obligation stage (or unallocated payment) to verified evidence."""

    nodes: tuple[GraphNode, ...]
    edges: tuple[GraphEdge, ...]

    def __post_init__(self) -> None:
        node_ids = {n.id for n in self.nodes}
        for edge in self.edges:
            if edge.source not in node_ids or edge.target not in node_ids:
                raise ValueError(f"dangling graph edge: {edge.source} -> {edge.target}")

    def to_dict(self) -> dict[str, list[dict[str, str]]]:
        return {
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
        }


@dataclass(frozen=True, slots=True)
class InvestigationSummary:
    incident_type: str
    obligation_id: str | None
    obligation_revision: int
    candidate_payment_ids: tuple[str, ...]
    confirmed_payment_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    conflicting_evidence_ids: tuple[str, ...]
    missing_information: tuple[str, ...]
    current_obligation_amount_minor: int | None
    confirmed_allocated_amount_minor: int
    outstanding_amount_minor: int | None
    currency: str
    refund_ids: tuple[str, ...]
    proposed_action: ProposedAction
    risk_flags: tuple[str, ...]
    confidence_label: str
    requires_human_review: bool
    concise_explanation: str

    def to_dict(self) -> dict:
        return {
            "incident_type": self.incident_type,
            "obligation_id": self.obligation_id,
            "obligation_revision": self.obligation_revision,
            "candidate_payment_ids": list(self.candidate_payment_ids),
            "confirmed_payment_ids": list(self.confirmed_payment_ids),
            "evidence_ids": list(self.evidence_ids),
            "conflicting_evidence_ids": list(self.conflicting_evidence_ids),
            "missing_information": list(self.missing_information),
            "current_obligation_amount_minor": self.current_obligation_amount_minor,
            "confirmed_allocated_amount_minor": self.confirmed_allocated_amount_minor,
            "outstanding_amount_minor": self.outstanding_amount_minor,
            "currency": self.currency,
            "refund_ids": list(self.refund_ids),
            "proposed_action": self.proposed_action,
            "risk_flags": list(self.risk_flags),
            "confidence_label": self.confidence_label,
            "requires_human_review": self.requires_human_review,
            "concise_explanation": self.concise_explanation,
        }


@dataclass(frozen=True, slots=True)
class ReconciledItem:
    id: str
    obligation_id: str | None
    entity_id: str
    stage: str
    title: str
    currency: str
    revision: int
    due_minor: int
    paid_minor: int
    balance_minor: int
    kind: str
    disposition: Disposition
    severity: Severity
    explanation: str
    evidence: tuple[EvidenceItem, ...]
    origin: str
    investigation: InvestigationSummary
    graph: PaymentIntentGraph
    overpaid_minor: int | None = None
    observed_minor: int | None = None

    def to_dict(self) -> dict:
        row: dict = {
            "id": self.id,
            "obligation_id": self.obligation_id,
            "entity_id": self.entity_id,
            "stage": self.stage,
            "title": self.title,
            "currency": self.currency,
            "revision": self.revision,
            "due_minor": self.due_minor,
            "paid_minor": self.paid_minor,
            "balance_minor": self.balance_minor,
            "kind": self.kind,
            "disposition": self.disposition,
            "severity": self.severity,
            "explanation": self.explanation,
            "evidence": [e.to_dict() for e in self.evidence],
            "origin": self.origin,
            "investigation": self.investigation.to_dict(),
            "graph": self.graph.to_dict(),
        }
        if self.overpaid_minor is not None:
            row["overpaid_minor"] = self.overpaid_minor
        if self.observed_minor is not None:
            row["observed_minor"] = self.observed_minor
        return row


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    obligations: tuple[ReconciledItem, ...]
    cases: tuple[ReconciledItem, ...]

    def case_by_id(self, case_id: str) -> ReconciledItem | None:
        return next((c for c in self.cases if c.id == case_id), None)

    def to_dict(self) -> dict[str, list[dict]]:
        return {
            "obligations": [o.to_dict() for o in self.obligations],
            "cases": [c.to_dict() for c in self.cases],
        }


@dataclass(frozen=True, slots=True)
class BusinessPolicy:
    mode: PolicyMode
    limit_minor: int
    currency: str = "RUB"
    version: int = 1
    monitor_interval_seconds: int = 60


@dataclass(frozen=True, slots=True)
class RecoveryAction:
    id: str
    profile: str
    case_id: str
    entity_id: str
    stage: str
    revision: int
    amount_minor: int
    currency: str
    merchant_id: str
    policy_version: int
    fingerprint: str
    principal: str
    created_at: str
    expires: float
    status: ActionStatus
    provider_id: str | None = None
    verified_at: str | None = None
    claimed_at: float | None = None
    confirmation_url: str | None = None
    last_polled: float = 0.0
    model_tag: str | None = None

    def to_public_dict(self) -> dict:
        row: dict = {
            "id": self.id,
            "case_id": self.case_id,
            "entity_id": self.entity_id,
            "stage": self.stage,
            "revision": self.revision,
            "amount_minor": self.amount_minor,
            "currency": self.currency,
            "status": self.status,
            "provider_id": self.provider_id,
            "verified_at": self.verified_at,
            "created_at": self.created_at,
            "expires": self.expires,
            "policy_version": self.policy_version,
        }
        if self.status == "pending" and self.confirmation_url:
            row["confirmation_url"] = self.confirmation_url
        return row


@dataclass(frozen=True, slots=True)
class ClaimedPayment:
    """Projection of an already-consumed durable, shop-bound approval."""

    shop_id: str
    correlation: str
    amount_minor: int
    currency: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ProviderPayment:
    """Normalized payment record from an external or fixture payment gateway."""

    id: str
    status: PaymentState
    amount_minor: int
    currency: str
    profile: str | None = None
    merchant_id: str | None = None
    entity_id: str | None = None
    stage: str | None = None
    correlation: str | None = None
    created_at: str | None = None
    confirmation_url: str | None = None

    def to_dict(self) -> dict:
        result: dict = {
            "id": self.id,
            "status": self.status,
            "amount_minor": self.amount_minor,
            "currency": self.currency,
        }
        for key in ("profile", "merchant_id", "entity_id", "stage", "correlation", "created_at", "confirmation_url"):
            value = getattr(self, key)
            if value is not None:
                result[key] = value
        return result


@dataclass(frozen=True, slots=True)
class ProviderRefund:
    """Normalized refund record from an external or fixture payment gateway."""

    id: str
    payment_id: str
    status: RefundState
    amount_minor: int
    currency: str
    created_at: str | None = None

    def to_dict(self) -> dict:
        result: dict = {
            "id": self.id,
            "payment_id": self.payment_id,
            "status": self.status,
            "amount_minor": self.amount_minor,
            "currency": self.currency,
        }
        if self.created_at is not None:
            result["created_at"] = self.created_at
        return result


@dataclass(frozen=True, slots=True)
class WorkspaceState:
    """Persisted workspace metadata plus raw scoped source snapshot."""

    profile: str
    source: dict
    policy: BusinessPolicy
    scanned_at: str | None = None


@dataclass(frozen=True, slots=True)
class CaseCapabilities:
    """Server-computed operator capabilities for an open case."""

    can_approve: bool
    reason: str | None = None
    can_investigate: bool = True

    def to_dict(self) -> dict:
        return {
            "can_approve": self.can_approve,
            "can_investigate": self.can_investigate,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class ActionCapabilities:
    """Server-computed operator capabilities for a recovery action."""

    execute: bool
    reject: bool
    verify: bool
    settle: bool

    def to_dict(self) -> dict[str, bool]:
        return {
            "execute": self.execute,
            "reject": self.reject,
            "verify": self.verify,
            "settle": self.settle,
        }


@dataclass(frozen=True, slots=True)
class ParsedSnapshot:
    """Validated, tenant-isolated domain snapshot ready for reconciliation or agent inspection."""

    header: Header
    obligations: tuple[Obligation, ...]
    payments: tuple[Payment, ...]
    refunds: tuple[Refund, ...]
    raw_metadata: dict = field(default_factory=dict)
