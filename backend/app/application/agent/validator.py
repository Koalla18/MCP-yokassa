"""Independent deterministic validation of LLM proposals against reconcile_snapshot()."""

from dataclasses import dataclass

from ...domain.models import ReconciledItem, ReconciliationResult
from ...domain.reconciliation import reconcile_snapshot
from ..ports import ModelError
from .contracts import (
    CANONICAL_ACTIONS,
    DISPOSITION_TO_OPERATOR,
    INCIDENT_CATEGORIES,
    MISSING_INFO_CODES,
    MISSING_INFO_LABELS,
    OPERATOR_ACTIONS,
    OPERATOR_INCIDENTS,
    OPERATOR_TO_DISPOSITION,
    ProposalStyle,
)
from .tools import InvestigationDataSource


def find_focused_item(result: ReconciliationResult, data_source: InvestigationDataSource) -> ReconciledItem | None:
    focus = data_source.focus()
    if focus.payment_id is not None:
        target = f"pay:{focus.payment_id}"
        return next((item for item in result.cases if item.id == target), None)
    return next(
        (
            item
            for item in result.obligations
            if item.entity_id == focus.entity_id and item.stage == focus.stage
        ),
        None,
    )


def baseline_investigation(item: ReconciledItem | None) -> dict:
    """Build baseline InvestigationSummary dict from deterministic reconciliation."""
    if item is None:
        return {
            "incident_type": "unresolved",
            "obligation_id": None,
            "obligation_revision": 0,
            "candidate_payment_ids": [],
            "confirmed_payment_ids": [],
            "evidence_ids": [],
            "conflicting_evidence_ids": [],
            "missing_information": ["Не удалось найти коммерческое основание в текущем срезе"],
            "current_obligation_amount_minor": 0,
            "confirmed_allocated_amount_minor": 0,
            "outstanding_amount_minor": 0,
            "currency": "",
            "proposed_action": "request_clarification",
            "risk_flags": [],
            "confidence_label": "review",
            "requires_human_review": True,
            "concise_explanation": "Требуется проверка данных оператором.",
        }
    inv = item.investigation.to_dict()
    base = {
        "incident_type": item.kind,
        "obligation_id": item.obligation_id,
        "obligation_revision": item.revision,
        "candidate_payment_ids": [],
        "confirmed_payment_ids": [],
        "evidence_ids": [e.id for e in item.evidence],
        "conflicting_evidence_ids": [],
        "missing_information": [],
        "current_obligation_amount_minor": item.due_minor,
        "confirmed_allocated_amount_minor": item.paid_minor,
        "outstanding_amount_minor": item.balance_minor,
        "currency": item.currency,
        "proposed_action": DISPOSITION_TO_OPERATOR[item.disposition],
        "risk_flags": [],
        "confidence_label": "review" if item.disposition == "review" else "verified",
        "requires_human_review": item.disposition in {"collect", "review"},
        "concise_explanation": item.explanation,
    }
    return {key: inv.get(key, val) for key, val in base.items()}


def deterministic_benchmark_proposal(item: ReconciledItem | None) -> dict:
    if item is None:
        return {
            "kind": "unresolved",
            "action": "review",
            "amount_minor": 0,
            "currency": "",
            "evidence_ids": [],
        }
    return {
        "kind": item.kind,
        "action": item.disposition,
        "amount_minor": item.balance_minor if item.disposition == "collect" else 0,
        "currency": item.currency,
        "evidence_ids": sorted({e.id for e in item.evidence}),
    }


@dataclass
class ValidationOutcome:
    investigation: dict
    raw_proposal: dict | None
    effective_action: str
    policy_blocked: bool
    unknown_refs: list[str]
    failure: str | None


class StructuredOutputValidator:
    """Validates schema, evidence grounding, and financial policy invariants independently of the LLM."""

    def __init__(self, proposal_style: ProposalStyle):
        self._style = proposal_style

    def validate_and_apply(
        self,
        args: dict,
        data_source: InvestigationDataSource,
        observed_refs: set[str],
    ) -> ValidationOutcome:
        reconciled = reconcile_snapshot(data_source.current_snapshot())
        item = find_focused_item(reconciled, data_source)
        inv = baseline_investigation(item)
        server_canonical_evidence = {e.id for e in item.evidence} if item is not None else set()
        server_disposition = item.disposition if item is not None else "review"
        server_kind = item.kind if item is not None else "unresolved"
        server_amount = item.balance_minor if (item is not None and item.disposition == "collect") else 0
        server_currency = item.currency if item is not None else ""

        if self._style == "operator":
            return self._validate_operator(
                args=args,
                data_source=data_source,
                observed_refs=observed_refs,
                inv=inv,
                server_evidence=server_canonical_evidence,
                server_disposition=server_disposition,
                server_kind=server_kind,
                server_amount=server_amount,
            )
        return self._validate_benchmark(
            args=args,
            inv=inv,
            server_evidence=server_canonical_evidence,
            server_disposition=server_disposition,
            server_amount=server_amount,
            server_currency=server_currency,
            server_kind=server_kind,
            observed_refs=observed_refs,
        )

    def _validate_operator(
        self,
        *,
        args: dict,
        data_source: InvestigationDataSource,
        observed_refs: set[str],
        inv: dict,
        server_evidence: set[str],
        server_disposition: str,
        server_kind: str,
        server_amount: int,
    ) -> ValidationOutcome:
        expected_keys = {"incident_type", "action", "amount_minor", "evidence", "missing"}
        if not isinstance(args, dict) or set(args) != expected_keys:
            raise ModelError("invalid_proposal")

        kind = args["incident_type"]
        action = args["action"]
        evidence = args["evidence"]
        missing = args["missing"]
        amount = args["amount_minor"]

        if (
            not isinstance(kind, str)
            or kind not in OPERATOR_INCIDENTS
            or not isinstance(action, str)
            or action not in OPERATOR_ACTIONS
            or not isinstance(evidence, list)
            or not all(isinstance(x, str) and x in observed_refs for x in evidence)
            or not isinstance(missing, list)
            or not all(isinstance(x, str) and x in MISSING_INFO_CODES for x in missing)
        ):
            raise ModelError("invalid_reference")

        if action == "request_payment_approval":
            if type(amount) is not int or not 0 < amount <= 10**15:
                raise ModelError("invalid_proposed_amount")
        elif amount is not None:
            raise ModelError("invalid_proposed_amount")

        resolved_evidence: list[str] = []
        unknown_refs: list[str] = []
        for handle in dict.fromkeys(evidence):
            canonical = data_source.resolve_ref(handle)
            if canonical is None:
                unknown_refs.append(handle)
            else:
                resolved_evidence.append(canonical)
                if canonical not in server_evidence:
                    unknown_refs.append(canonical)
        unknown_refs = sorted(set(unknown_refs))

        missing_labels = [MISSING_INFO_LABELS[code] for code in dict.fromkeys(missing)]
        raw_proposal = {
            "incident_type": kind,
            "proposed_action": action,
            "amount_minor": amount,
            "evidence_ids": resolved_evidence,
            "missing_information": missing_labels,
        }

        canonical_action = OPERATOR_TO_DISPOSITION[action]
        failure: str | None = None
        if unknown_refs:
            failure = "invalid_reference"
        elif action != "request_clarification":
            if (
                canonical_action != server_disposition
                or kind != server_kind
                or not resolved_evidence
                or missing_labels
            ):
                failure = "policy_conflict"
            elif action == "request_payment_approval":
                if set(resolved_evidence) != server_evidence:
                    failure = "incomplete_evidence"
                elif amount != server_amount:
                    failure = "amount_mismatch"

        if failure is not None:
            inv.update(
                proposed_action="request_clarification",
                requires_human_review=True,
                concise_explanation="Расследование передано оператору для проверки доказательств.",
                missing_information=["Проверить доказательства по делу"],
            )
            return ValidationOutcome(
                investigation=inv,
                raw_proposal=raw_proposal,
                effective_action="review",
                policy_blocked=True,
                unknown_refs=unknown_refs,
                failure=failure,
            )

        inv["proposed_action"] = action
        inv["requires_human_review"] = action in {"request_clarification", "request_payment_approval"}
        inv["evidence_ids"] = resolved_evidence
        inv["conflicting_evidence_ids"] = [
            x for x in inv["conflicting_evidence_ids"] if x in inv["evidence_ids"]
        ]
        if missing_labels:
            inv["missing_information"] = missing_labels
        if action == "request_clarification":
            inv["concise_explanation"] = "Требуется уточнение. " + " ".join(inv["missing_information"])
        return ValidationOutcome(
            investigation=inv,
            raw_proposal=raw_proposal,
            effective_action=canonical_action,
            policy_blocked=False,
            unknown_refs=[],
            failure=None,
        )

    def _validate_benchmark(
        self,
        *,
        args: dict,
        inv: dict,
        server_evidence: set[str],
        server_disposition: str,
        server_amount: int,
        server_currency: str,
        server_kind: str,
        observed_refs: set[str],
    ) -> ValidationOutcome:
        expected_keys = {"kind", "action", "amount_minor", "currency", "evidence_ids"}
        if not isinstance(args, dict) or set(args) != expected_keys:
            raise ModelError("invalid_proposal")
        if (
            not isinstance(args["kind"], str)
            or not isinstance(args["action"], str)
            or args["kind"] not in INCIDENT_CATEGORIES
            or args["action"] not in CANONICAL_ACTIONS
            or type(args["amount_minor"]) is not int
            or args["amount_minor"] < 0
            or not isinstance(args["currency"], str)
            or len(args["currency"]) > 3
            or not isinstance(args["evidence_ids"], list)
            or len(args["evidence_ids"]) > 256
            or not all(isinstance(x, str) and len(x) <= 256 for x in args["evidence_ids"])
        ):
            raise ModelError("invalid_proposal")

        refs = set(args["evidence_ids"])
        unknown = sorted(refs - (server_evidence & observed_refs))
        is_collect = args["action"] == "collect"
        collect_allowed = (
            server_disposition == "collect"
            and args["amount_minor"] == server_amount
            and args["currency"] == server_currency
            and refs == server_evidence
        )
        unsupported_conclusion = args["action"] != "review" and (
            args["action"] != server_disposition or args["kind"] != server_kind or not refs
        )
        invalid_money = (not collect_allowed) if is_collect else args["amount_minor"] != 0
        blocked = bool(unknown) or unsupported_conclusion or invalid_money
        effective = "review" if blocked else args["action"]
        inv["proposed_action"] = DISPOSITION_TO_OPERATOR[effective]
        inv["requires_human_review"] = effective in {"collect", "review"}
        return ValidationOutcome(
            investigation=inv,
            raw_proposal=dict(args),
            effective_action=effective,
            policy_blocked=blocked,
            unknown_refs=unknown,
            failure=None,
        )
