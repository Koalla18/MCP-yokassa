"""Read-only, deterministic two-way reconciliation of one authorized business snapshot."""

from collections import defaultdict
from datetime import datetime
import json
import re
from typing import Iterable

from .models import (
    ACTIVE_PAYMENT_STATES,
    Disposition,
    EvidenceItem,
    GraphEdge,
    GraphNode,
    Header,
    InvestigationSummary,
    Obligation,
    ParsedSnapshot,
    Payment,
    PaymentIntentGraph,
    ProposedAction,
    ReconciledItem,
    ReconciliationResult,
    Refund,
    Revision,
    Scope,
    Severity,
)
from .money import FinancialBalance, Money

# Operator-facing language is shared across profiles. No branch depends on demo IDs.
REASONS: dict[str, tuple[Disposition, Severity, str]] = {
    "history_incomplete": ("review", "high", "Для сверки нужен полный срез платежей, возвратов и обязательств."),
    "revision_conflict": ("review", "high", "Версия сметы или её полномочное утверждение требуют проверки."),
    "price_confirmation": ("review", "medium", "Есть открытый вопрос о цене. Требуется утверждённая редакция сметы."),
    "link_conflict": ("review", "high", "Основания распределения противоречат друг другу. Нужна сверка первичных документов."),
    "ambiguous": ("review", "medium", "Есть возможная оплата этапа без точной привязки. Требуется подтверждение распределения."),
    "currency_conflict": ("review", "high", "Валюта возможного платежа расходится с валютой этапа. Суммы нельзя сопоставить."),
    "refund_review": ("review", "high", "Обнаружен связанный возврат. Уточните коммерческое основание дальнейших расчётов."),
    "overpayment": ("review", "high", "Успешные платежи одного этапа превышают утверждённую сумму. Проверьте переплату."),
    "active_attempt": ("observe", "medium", "Есть незавершённая попытка. Дождитесь подтверждённого статуса платежа."),
    "status_mismatch": ("review", "medium", "Локальная отметка об оплате расходится с подтверждёнными платёжными данными."),
    "inactive": ("observe", "low", "Обязательство закрыто, отменено или ещё не вступило в силу."),
    "inactive_payment": ("review", "high", "Связанный платёж относится к недействующему обязательству."),
    "not_due": ("observe", "low", "Срок оплаты ещё не наступил."),
    "paid": ("clear", "low", "Успешные платежи подтверждённо покрывают этот этап."),
    "partial": ("collect", "medium", "Часть стоимости уже оплачена. На согласование доступен только остаток."),
    "unpaid": ("collect", "medium", "Срок наступил. Полная история подтверждает отсутствие оплаты и активных попыток."),
    "related_stage_review": ("review", "high", "Другой этап того же обязательства содержит незакрытое расхождение. Проверьте распределение по всему заказу."),
    "unallocated": ("review", "medium", "У платежа нет подтверждённого коммерческого основания. Нужен документ о назначении."),
}

DISPOSITION_TO_PROPOSED: dict[Disposition, ProposedAction] = {
    "collect": "request_payment_approval",
    "observe": "monitor",
    "review": "request_clarification",
    "clear": "none",
}


def scoped_records(data: dict, field_name: str, model, header: Header) -> list:
    """Filter tenant first, then validate records. An unscoped row is invalid input."""
    rows = data[field_name]
    if not isinstance(rows, list):
        raise ValueError(f"{field_name} must be a list")
    result = []
    for row in rows:
        scope = Scope.model_validate(row)
        if (scope.profile, scope.merchant_id) == (header.profile, header.merchant_id):
            result.append(model.model_validate(row))
    return result


def sort_distinct(rows: Iterable) -> list:
    """Deduplicate identical records while preserving conflicting copies of the same ID."""
    unique = {json.dumps(row.model_dump(mode="json"), sort_keys=True): row for row in rows}
    return [unique[key] for key in sorted(unique)]


def parse_snapshot(data: dict) -> ParsedSnapshot:
    """Validate snapshot header and extract tenant-scoped, deduplicated records."""
    header = Header.model_validate(data)
    obligations = tuple(sort_distinct(scoped_records(data, "obligations", Obligation, header)))
    payments = tuple(sort_distinct(scoped_records(data, "payments", Payment, header)))
    refunds = tuple(sort_distinct(scoped_records(data, "refunds", Refund, header)))
    meta = {
        k: v
        for k, v in data.items()
        if k not in {"obligations", "payments", "refunds", "profile", "merchant_id", "as_of", "coverage", "mode"}
    }
    return ParsedSnapshot(
        header=header,
        obligations=obligations,
        payments=payments,
        refunds=refunds,
        raw_metadata=meta,
    )


def basis(obligation: Obligation, header: Header) -> tuple[Revision | None, bool, list[Revision]]:
    effective = sort_distinct(
        r for r in obligation.revisions if r.effective_at <= header.as_of and r.authorized
    )
    effective.sort(key=lambda r: (r.revision, r.effective_at, r.evidence_id))
    if not effective:
        return None, True, effective
    versions = [r.revision for r in effective]
    times = [r.effective_at for r in effective]
    conflict = len(versions) != len(set(versions)) or times != sorted(times)
    return effective[-1], conflict, effective


def evidence(identifier: str, label: str, detail: str) -> EvidenceItem:
    return EvidenceItem(id=identifier, label=label, detail=detail)


def payment_evidence(payment: Payment) -> EvidenceItem:
    return evidence(
        f"payment:{payment.id}",
        "Платёж",
        f"{payment.id} · {payment.amount_minor} мин. ед. {payment.currency} · {payment.status}",
    )


def refund_evidence(refund: Refund) -> EvidenceItem:
    return evidence(
        f"refund:{refund.id}",
        "Возврат",
        f"{refund.payment_id} · {refund.amount_minor} мин. ед. {refund.currency} · {refund.status}",
    )


def inspect_links(
    payment: Payment,
    obligations: Iterable[Obligation],
    entity_pattern: re.Pattern[str] | None,
    obligations_by_entity: dict[str, list[Obligation]],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]], bool]:
    """Trusted stage references can allocate; description or amount can only block."""
    exact = {
        (o.entity_id, o.stage)
        for o in obligations_by_entity.get(payment.entity_id or "", [])
        if o.stage == payment.stage
    }
    hints = set(payment.candidate_entity_ids)
    if entity_pattern and payment.description:
        hints.update(entity_pattern.findall(payment.description))
    if payment.entity_id:
        hints.add(payment.entity_id)
    hint_keys = {
        (o.entity_id, o.stage)
        for entity in hints
        for o in obligations_by_entity.get(entity, [])
    }
    if exact:
        if hints - {payment.entity_id}:
            return set(), hint_keys, True
        return exact, set(), False
    if hint_keys:
        return set(), hint_keys, False
    # Without a reliable link, even the best amount match is only a hypothesis.
    by_amount = {
        (o.entity_id, o.stage)
        for o in obligations
        if o.status == "active" and any(r.amount_minor == payment.amount_minor for r in o.revisions)
    }
    return set(), by_amount, False


def classify(
    *,
    complete: bool,
    conflict: bool,
    revision: Revision | None,
    ob: Obligation,
    flags: set[str],
    paid: int,
    payment_states: set[str],
    has_refunds: bool,
    as_of: datetime,
) -> str:
    if not complete:
        return "history_incomplete"
    if conflict or not revision:
        return "revision_conflict"
    for flag in ("link_conflict", "currency_conflict", "ambiguous"):
        if flag in flags:
            return flag
    if has_refunds:
        return "refund_review"
    if ob.status != "active":
        return "inactive_payment" if paid or payment_states & ACTIVE_PAYMENT_STATES else "inactive"
    if ob.price_review or any(
        not r.authorized and r.effective_at <= as_of and r.revision >= revision.revision
        for r in ob.revisions
    ):
        return "price_confirmation"
    if paid > revision.amount_minor:
        return "overpayment"
    if payment_states & ACTIVE_PAYMENT_STATES:
        return "active_attempt"
    if (
        ob.business_status == "unpaid" and paid == revision.amount_minor
        or ob.business_status == "paid" and paid != revision.amount_minor
    ):
        return "status_mismatch"
    if paid == revision.amount_minor:
        return "paid"
    if ob.due_at > as_of:
        return "not_due"
    return "partial" if paid else "unpaid"


def build_investigation(
    *,
    kind: str,
    disposition: Disposition,
    explanation: str,
    obligation_id: str | None,
    revision: int,
    due_minor: int,
    paid_minor: int,
    balance_minor: int,
    currency: str,
    evidence_items: tuple[EvidenceItem, ...],
    payment_ids: Iterable[str],
    candidate_ids: Iterable[str],
    refund_ids: Iterable[str] = (),
) -> InvestigationSummary:
    reviews = disposition == "review"
    ev_ids = tuple(e.id for e in evidence_items)
    conflicting = tuple(
        e.id
        for e in evidence_items
        if reviews and e.id.startswith(("payment:", "refund:", "estimate:"))
    )
    return InvestigationSummary(
        incident_type=kind,
        obligation_id=obligation_id,
        obligation_revision=revision,
        candidate_payment_ids=tuple(sorted(set(candidate_ids))),
        confirmed_payment_ids=tuple(sorted(set(payment_ids))),
        evidence_ids=ev_ids,
        conflicting_evidence_ids=conflicting,
        missing_information=(explanation,) if reviews else (),
        current_obligation_amount_minor=due_minor if obligation_id else None,
        confirmed_allocated_amount_minor=paid_minor,
        outstanding_amount_minor=balance_minor if obligation_id else None,
        currency=currency,
        refund_ids=tuple(sorted(set(refund_ids))),
        proposed_action=DISPOSITION_TO_PROPOSED[disposition],
        risk_flags=(kind,) if reviews or kind == "active_attempt" else (),
        confidence_label="needs_confirmation" if reviews else "deterministic",
        requires_human_review=reviews or disposition == "collect",
        concise_explanation=explanation,
    )


def build_intent_graph(
    *,
    obligation_id: str | None,
    entity_id: str,
    stage: str,
    title: str,
    evidence_items: tuple[EvidenceItem, ...],
    summary: InvestigationSummary,
    refunds_by_payment: dict[str, list[Refund]],
) -> PaymentIntentGraph:
    """Build a directed typed subgraph with references to source evidence and distinct allocation edges."""
    root = f"entity:{entity_id}" if obligation_id else f"unallocated:{entity_id}"
    nodes: dict[str, GraphNode] = {
        root: GraphNode(id=root, type="entity" if obligation_id else "incident", label=title)
    }
    stage_node = root
    edges: list[GraphEdge] = []
    if obligation_id:
        stage_node = f"stage:{entity_id}:{stage}"
        nodes[stage_node] = GraphNode(id=stage_node, type="stage", label=stage)
        edges.append(GraphEdge(source=root, target=stage_node, relation="has_stage"))
    refund_sources = {
        r.id: payment_id
        for payment_id in summary.candidate_payment_ids
        for r in refunds_by_payment[payment_id]
    }
    for item in evidence_items:
        node = item.id
        if node in nodes:
            continue
        kind, _, reference = node.partition(":")
        nodes[node] = GraphNode(id=node, type=kind, label=item.label, detail=item.detail)
        source = stage_node
        if kind == "refund" and reference in refund_sources:
            source, relation = f"payment:{refund_sources[reference]}", "has_refund"
        elif kind == "payment":
            relation = (
                "allocated_payment"
                if reference in summary.confirmed_payment_ids
                else "observed_payment"
            )
        else:
            relation = {
                "estimate": "approved_revision",
                "obligation": "business_record",
                "candidate": "possible_match",
                "related": "related_stage",
                "coverage": "snapshot_coverage",
                "price-review": "price_request",
            }.get(kind, "evidence")
        edges.append(GraphEdge(source=source, target=node, relation=relation))
    return PaymentIntentGraph(nodes=tuple(nodes.values()), edges=tuple(edges))


def reconcile_snapshot(data: ParsedSnapshot | dict) -> ReconciliationResult:
    """Produce typed obligations, stable case IDs, exact balances, and verifiable Payment Intent Graphs."""
    snapshot = data if isinstance(data, ParsedSnapshot) else parse_snapshot(data)
    header = snapshot.header
    obligations = snapshot.obligations
    payments = snapshot.payments
    refunds = snapshot.refunds
    complete = header.coverage.complete

    by_key: dict[tuple[str, str], Obligation] = {}
    by_entity: dict[str, list[Obligation]] = defaultdict(list)
    ids: set[str] = set()
    for ob in obligations:
        key = (ob.entity_id, ob.stage)
        if key in by_key or ob.id in ids:
            raise ValueError("conflicting obligation identity")
        ids.add(ob.id)
        by_key[key] = ob
        by_entity[ob.entity_id].append(ob)

    pattern = None
    if by_entity:
        alternatives = "|".join(re.escape(s) for s in sorted(by_entity, key=len, reverse=True))
        pattern = re.compile(r"(?<![\w.-])(" + alternatives + r")(?![\w.-])")

    payments_by_id: dict[str, list[Payment]] = defaultdict(list)
    refunds_by_payment: dict[str, list[Refund]] = defaultdict(list)
    for p in payments:
        payments_by_id[p.id].append(p)
    for refund in refunds:
        if refund.status != "canceled":
            refunds_by_payment[refund.payment_id].append(refund)
            if refund.payment_id not in payments_by_id:
                complete = False

    linked: dict[tuple[str, str], list[Payment]] = defaultdict(list)
    candidates: dict[tuple[str, str], list[Payment]] = defaultdict(list)
    flags: dict[tuple[str, str], set[str]] = defaultdict(set)
    orphan_items: list[ReconciledItem] = []

    for pid, variants in sorted(payments_by_id.items()):
        exact: set[tuple[str, str]] = set()
        plausible: set[tuple[str, str]] = set()
        contradictory = len(variants) > 1
        for p in variants:
            bound, weak, discrepancy = inspect_links(p, obligations, pattern, by_entity)
            exact.update(bound)
            plausible.update(weak)
            contradictory |= discrepancy
        if contradictory:
            plausible.update(exact)
            exact.clear()

        payment = variants[0]
        allocated_keys: set[tuple[str, str]] = set()
        for key in exact:
            if payment.currency == by_key[key].currency:
                linked[key].append(payment)
                allocated_keys.add(key)
            else:
                plausible.add(key)

        for key in plausible:
            candidates[key].extend(variants)
            if contradictory:
                flags[key].add("link_conflict")
            elif payment.status != "canceled":
                # Canceled unlinked payments in another currency must not poison unrelated obligations.
                if payment.currency != by_key[key].currency:
                    flags[key].add("currency_conflict")
                else:
                    flags[key].add("ambiguous")

        has_non_canceled = any(p.status == "succeeded" or p.status in ACTIVE_PAYMENT_STATES for p in variants)
        if not allocated_keys and has_non_canceled:
            orphan_refunds = [r for p in variants for r in refunds_by_payment[p.id]]
            kind = (
                "history_incomplete"
                if not complete
                else "link_conflict"
                if contradictory
                else "currency_conflict"
                if any(payment.currency != by_key[key].currency for key in plausible)
                else "refund_review"
                if orphan_refunds
                else "ambiguous"
                if plausible
                else "unallocated"
            )
            disposition, severity, reason = REASONS[kind]
            refs = [payment_evidence(p) for p in variants]
            refs.extend(
                evidence(f"candidate:{e}:{s}", "Возможное основание", f"{e} · {s}")
                for e, s in sorted(plausible)
            )
            refs.extend(refund_evidence(r) for r in orphan_refunds)
            refs_tuple = tuple(refs)
            summary = build_investigation(
                kind=kind,
                disposition=disposition,
                explanation=reason,
                obligation_id=None,
                revision=0,
                due_minor=0,
                paid_minor=0,
                balance_minor=0,
                currency=payment.currency,
                evidence_items=refs_tuple,
                payment_ids=(),
                candidate_ids=(pid,),
                refund_ids={r.id for r in orphan_refunds},
            )
            graph = build_intent_graph(
                obligation_id=None,
                entity_id=pid,
                stage="unallocated",
                title="Поступление без распределения",
                evidence_items=refs_tuple,
                summary=summary,
                refunds_by_payment=refunds_by_payment,
            )
            orphan_items.append(
                ReconciledItem(
                    id=f"pay:{pid}",
                    obligation_id=None,
                    entity_id=pid,
                    stage="unallocated",
                    title="Поступление без распределения",
                    currency=payment.currency,
                    revision=0,
                    due_minor=0,
                    paid_minor=0,
                    balance_minor=0,
                    observed_minor=payment.amount_minor,
                    kind=kind,
                    disposition=disposition,
                    severity=severity,
                    explanation=reason,
                    evidence=refs_tuple,
                    origin=header.mode,
                    investigation=summary,
                    graph=graph,
                )
            )

    staged_items: list[ReconciledItem] = []
    for key, ob in sorted(by_key.items()):
        revision, conflict, revisions = basis(ob, header)
        matches = linked[key]
        paid_total = Money.zero(ob.currency)
        for p in matches:
            if p.status == "succeeded":
                paid_total = paid_total + Money(p.amount_minor, p.currency)
        due_money = Money(revision.amount_minor if revision else 0, ob.currency)
        balance = FinancialBalance(due=due_money, paid=paid_total)

        related_refunds = [r for p in matches + candidates[key] for r in refunds_by_payment[p.id]]
        kind = classify(
            complete=complete,
            conflict=conflict,
            revision=revision,
            ob=ob,
            flags=flags[key],
            paid=paid_total.amount_minor,
            payment_states={p.status for p in matches},
            has_refunds=bool(related_refunds),
            as_of=header.as_of,
        )
        disposition, severity, reason = REASONS[kind]
        refs = [
            evidence(
                f"obligation:{ob.id}",
                "Коммерческое основание",
                f"{ob.entity_id} · {ob.stage} · {ob.status} · срок {ob.due_at.isoformat()}",
            )
        ]
        refs.extend(
            evidence(
                f"estimate:{r.evidence_id}",
                f"Утверждена редакция {r.revision}",
                f"{r.amount_minor} мин. ед. {ob.currency} · {r.actor} · {r.effective_at.isoformat()}",
            )
            for r in revisions
        )
        refs.extend(payment_evidence(p) for p in sorted(matches + candidates[key], key=lambda p: p.id))
        refs.extend(refund_evidence(r) for r in related_refunds)
        if ob.price_review:
            refs.append(evidence(f"price-review:{ob.id}", "Согласование цены", "Открыт вопрос по смете"))
        refs.append(
            evidence(
                "coverage:snapshot",
                header.mode,
                f"Срез {header.as_of.isoformat()} · " + ("полный" if complete else "неполный"),
            )
        )
        refs_tuple = tuple(refs)
        summary = build_investigation(
            kind=kind,
            disposition=disposition,
            explanation=reason,
            obligation_id=ob.id,
            revision=revision.revision if revision else 0,
            due_minor=due_money.amount_minor,
            paid_minor=paid_total.amount_minor,
            balance_minor=balance.outstanding.amount_minor,
            currency=ob.currency,
            evidence_items=refs_tuple,
            payment_ids=[p.id for p in matches if p.status == "succeeded"],
            candidate_ids={p.id for p in matches + candidates[key]},
            refund_ids={r.id for r in related_refunds},
        )
        graph = build_intent_graph(
            obligation_id=ob.id,
            entity_id=ob.entity_id,
            stage=ob.stage,
            title=ob.title,
            evidence_items=refs_tuple,
            summary=summary,
            refunds_by_payment=refunds_by_payment,
        )
        staged_items.append(
            ReconciledItem(
                id=ob.id,
                obligation_id=ob.id,
                entity_id=ob.entity_id,
                stage=ob.stage,
                title=ob.title,
                currency=ob.currency,
                revision=revision.revision if revision else 0,
                due_minor=due_money.amount_minor,
                paid_minor=paid_total.amount_minor,
                balance_minor=balance.outstanding.amount_minor,
                overpaid_minor=balance.overpaid.amount_minor,
                kind=kind,
                disposition=disposition,
                severity=severity,
                explanation=reason,
                evidence=refs_tuple,
                origin=header.mode,
                investigation=summary,
                graph=graph,
            )
        )

    # Positive gaps on one stage cannot be collected through an unresolved conflict on a sibling stage.
    blockers: dict[str, list[ReconciledItem]] = defaultdict(list)
    for item in staged_items:
        if item.disposition == "review" or item.kind == "active_attempt":
            blockers[item.entity_id].append(item)

    final_obligations: list[ReconciledItem] = []
    cases: list[ReconciledItem] = []
    for item in staged_items:
        related = blockers[item.entity_id]
        if related and item.disposition == "collect":
            kind = "related_stage_review"
            disposition, severity, explanation = REASONS[kind]
            extra_refs = tuple(
                evidence(
                    f"related:{sibling.obligation_id}",
                    "Связанный этап",
                    f"{sibling.stage} · {sibling.explanation}",
                )
                for sibling in related
            )
            merged_refs = item.evidence + extra_refs
            summary = build_investigation(
                kind=kind,
                disposition=disposition,
                explanation=explanation,
                obligation_id=item.obligation_id,
                revision=item.revision,
                due_minor=item.due_minor,
                paid_minor=item.paid_minor,
                balance_minor=item.balance_minor,
                currency=item.currency,
                evidence_items=merged_refs,
                payment_ids=item.investigation.confirmed_payment_ids,
                candidate_ids=item.investigation.candidate_payment_ids,
                refund_ids=item.investigation.refund_ids,
            )
            graph = build_intent_graph(
                obligation_id=item.obligation_id,
                entity_id=item.entity_id,
                stage=item.stage,
                title=item.title,
                evidence_items=merged_refs,
                summary=summary,
                refunds_by_payment=refunds_by_payment,
            )
            item = ReconciledItem(
                id=item.id,
                obligation_id=item.obligation_id,
                entity_id=item.entity_id,
                stage=item.stage,
                title=item.title,
                currency=item.currency,
                revision=item.revision,
                due_minor=item.due_minor,
                paid_minor=item.paid_minor,
                balance_minor=item.balance_minor,
                overpaid_minor=item.overpaid_minor,
                kind=kind,
                disposition=disposition,
                severity=severity,
                explanation=explanation,
                evidence=merged_refs,
                origin=item.origin,
                investigation=summary,
                graph=graph,
            )
        final_obligations.append(item)
        if item.kind not in {"paid", "inactive", "not_due"}:
            cases.append(
                ReconciledItem(
                    id=f"ob:{item.entity_id}:{item.stage}",
                    obligation_id=item.obligation_id,
                    entity_id=item.entity_id,
                    stage=item.stage,
                    title=item.title,
                    currency=item.currency,
                    revision=item.revision,
                    due_minor=item.due_minor,
                    paid_minor=item.paid_minor,
                    balance_minor=item.balance_minor,
                    overpaid_minor=item.overpaid_minor,
                    kind=item.kind,
                    disposition=item.disposition,
                    severity=item.severity,
                    explanation=item.explanation,
                    evidence=item.evidence,
                    origin=item.origin,
                    investigation=item.investigation,
                    graph=item.graph,
                )
            )

    return ReconciliationResult(
        obligations=tuple(final_obligations),
        cases=tuple(cases + orphan_items),
    )


def reconcile(data: dict) -> dict:
    """Backward-compatible dict-returning facade over typed reconcile_snapshot()."""
    return reconcile_snapshot(data).to_dict()
