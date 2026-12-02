"""Read-only, deterministic reconciliation of one authorized business snapshot."""

from collections import defaultdict
from datetime import datetime
import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Minor = Annotated[StrictInt, Field(ge=0, le=9_007_199_254_740_991)]
Text = Annotated[str, Field(min_length=1, max_length=500)]
State = Literal["succeeded", "pending", "waiting_for_capture", "canceled"]
ACTIVE = {"pending", "waiting_for_capture"}


class Record(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Scope(Record):
    profile: Identifier
    merchant_id: Identifier


def utc_time(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps require a timezone")
    return value


class Revision(Record):
    revision: Annotated[StrictInt, Field(gt=0)]
    amount_minor: Minor
    effective_at: datetime
    source: Text
    actor: Text
    evidence_id: Identifier
    _aware = field_validator("effective_at")(utc_time)

    @property
    def authorized(self):
        return self.actor in {"manager", "owner"} and self.source in {
            "approved_estimate", "signed_contract"}


class Obligation(Scope):
    id: Identifier
    entity_id: Identifier
    stage: Identifier
    title: Text
    currency: Currency
    due_at: datetime
    status: Literal["active", "canceled", "closed", "draft"]
    revisions: Annotated[list[Revision], Field(min_length=1)]
    business_status: Literal["unknown", "unpaid", "paid"] = "unknown"
    price_review: StrictBool = False
    _aware = field_validator("due_at")(utc_time)


class Payment(Scope):
    id: Identifier
    entity_id: Identifier | None = None
    stage: Identifier | None = None
    amount_minor: Minor
    currency: Currency
    status: State
    candidate_entity_ids: list[Identifier] = Field(default_factory=list)
    description: Annotated[str, Field(max_length=2048)] = ""


class Refund(Scope):
    id: Identifier
    payment_id: Identifier
    amount_minor: Minor
    currency: Currency
    status: Literal["pending", "succeeded", "canceled"]


class Coverage(Record):
    payments_complete: StrictBool
    refunds_complete: StrictBool
    business_complete: StrictBool


class Header(Scope):
    as_of: datetime
    coverage: Coverage
    mode: Literal["FIXTURE", "MOCK", "REPLAY", "LIVE MCP"] = "FIXTURE"
    _aware = field_validator("as_of")(utc_time)


# Operator-facing language is shared across profiles. No branch depends on demo IDs.
REASONS = {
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


def scoped_records(data, field, model, header):
    """Filter tenant first, then validate records. An unscoped row is invalid input."""
    rows = data[field]
    if not isinstance(rows, list):
        raise ValueError(f"{field} must be a list")
    result = []
    for row in rows:
        scope = Scope.model_validate(row)
        if (scope.profile, scope.merchant_id) == (header.profile, header.merchant_id):
            result.append(model.model_validate(row))
    return result


def sort_distinct(rows):
    # Conflicting copies of the same ID survive deduplication for review.
    unique = {json.dumps(row.model_dump(mode="json"), sort_keys=True): row for row in rows}
    return [unique[key] for key in sorted(unique)]


def basis(obligation, header):
    effective = sort_distinct(r for r in obligation.revisions
                              if r.effective_at <= header.as_of and r.authorized)
    effective.sort(key=lambda r: (r.revision, r.effective_at, r.evidence_id))
    if not effective:
        return None, True, effective
    versions = [r.revision for r in effective]
    times = [r.effective_at for r in effective]
    conflict = len(versions) != len(set(versions)) or times != sorted(times)
    return effective[-1], conflict, effective


def evidence(identifier, label, detail):
    return {"id": identifier, "label": label, "detail": detail}


def payment_evidence(payment):
    return evidence(f"payment:{payment.id}", "Платёж",
                    f"{payment.id} · {payment.amount_minor} мин. ед. {payment.currency} · {payment.status}")


def inspect_links(payment, obligations, entity_pattern, obligations_by_entity):
    """Trusted stage references can allocate; description or amount can only block."""
    exact = {(o.entity_id, o.stage) for o in obligations_by_entity.get(payment.entity_id, [])
             if o.stage == payment.stage}
    hints = set(payment.candidate_entity_ids)
    if entity_pattern:
        hints.update(entity_pattern.findall(payment.description))
    if payment.entity_id:
        hints.add(payment.entity_id)
    hint_keys = {(o.entity_id, o.stage) for entity in hints
                 for o in obligations_by_entity.get(entity, [])}
    if exact:
        if hints - {payment.entity_id}:
            return set(), hint_keys, True
        return exact, set(), False
    if hint_keys:
        return set(), hint_keys, False
    # Without a reliable link, even the best amount match is a hypothesis.
    by_amount = {(o.entity_id, o.stage) for o in obligations
                 if o.status == "active" and any(r.amount_minor == payment.amount_minor
                                                 for r in o.revisions)}
    return set(), by_amount, False


def classify(*, complete, conflict, revision, ob, flags, paid, payment_states,
             has_refunds, as_of):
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
        return "inactive_payment" if paid or payment_states & ACTIVE else "inactive"
    if ob.price_review or any(not r.authorized and r.effective_at <= as_of
                              and r.revision >= revision.revision for r in ob.revisions):
        return "price_confirmation"
    if paid > revision.amount_minor:
        return "overpayment"
    if payment_states & ACTIVE:
        return "active_attempt"
    if (ob.business_status == "unpaid" and paid == revision.amount_minor
            or ob.business_status == "paid" and paid != revision.amount_minor):
        return "status_mismatch"
    if paid == revision.amount_minor:
        return "paid"
    if ob.due_at > as_of:
        return "not_due"
    return "partial" if paid else "unpaid"


def investigation(row, payment_ids, candidate_ids, *, refund_ids=()):
    disposition = row["disposition"]
    reviews = disposition == "review"
    return {
        "incident_type": row["kind"], "obligation_id": row.get("obligation_id"),
        "obligation_revision": row["revision"], "candidate_payment_ids": sorted(candidate_ids),
        "confirmed_payment_ids": sorted(payment_ids), "evidence_ids": [e["id"] for e in row["evidence"]],
        "conflicting_evidence_ids": [e["id"] for e in row["evidence"]
                                     if reviews and e["id"].startswith(("payment:", "refund:", "estimate:"))],
        "missing_information": [row["explanation"]] if reviews else [],
        "current_obligation_amount_minor": row["due_minor"] if row.get("obligation_id") else None,
        "confirmed_allocated_amount_minor": row["paid_minor"],
        "outstanding_amount_minor": row["balance_minor"] if row.get("obligation_id") else None,
        "currency": row["currency"], "refund_ids": sorted(refund_ids),
        "proposed_action": {"collect": "request_payment_approval", "observe": "monitor",
                            "review": "request_clarification", "clear": "none"}[disposition],
        "risk_flags": [row["kind"]] if reviews or row["kind"] == "active_attempt" else [],
        "confidence_label": "needs_confirmation" if reviews else "deterministic",
        "requires_human_review": reviews or disposition == "collect",
        "concise_explanation": row["explanation"],
    }


def reconcile(data: dict) -> dict:
    """Produce stable case IDs, calculated amounts and individually inspectable provenance."""
    header = Header.model_validate(data)
    obligations = sort_distinct(scoped_records(data, "obligations", Obligation, header))
    payments = sort_distinct(scoped_records(data, "payments", Payment, header))
    refunds = sort_distinct(scoped_records(data, "refunds", Refund, header))
    complete = all(header.coverage.model_dump().values())
    by_key = {}
    by_entity = defaultdict(list)
    ids = set()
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

    payments_by_id = defaultdict(list)
    refunds_by_payment = defaultdict(list)
    for p in payments:
        payments_by_id[p.id].append(p)
    for refund in refunds:
        if refund.status != "canceled":
            refunds_by_payment[refund.payment_id].append(refund)
            if refund.payment_id not in payments_by_id:
                complete = False

    linked = defaultdict(list)
    candidates = defaultdict(list)
    flags = defaultdict(set)
    orphan_rows = []
    for pid, variants in sorted(payments_by_id.items()):
        exact, plausible, contradictory = set(), set(), len(variants) > 1
        for p in variants:
            bound, weak, discrepancy = inspect_links(p, obligations, pattern, by_entity)
            exact.update(bound)
            plausible.update(weak)
            contradictory |= discrepancy
        if contradictory:
            plausible.update(exact)
            exact.clear()
        payment = variants[0]
        allocated_keys = set()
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
            elif payment.currency != by_key[key].currency:
                flags[key].add("currency_conflict")
            elif payment.status != "canceled":
                flags[key].add("ambiguous")
        if not allocated_keys and any(p.status == "succeeded" for p in variants):
            kind = ("history_incomplete" if not complete else "link_conflict" if contradictory
                    else "currency_conflict" if any(payment.currency != by_key[key].currency for key in plausible)
                    else "ambiguous" if plausible else "unallocated")
            disposition, severity, reason = REASONS[kind]
            refs = [payment_evidence(p) for p in variants]
            refs += [evidence(f"candidate:{e}:{s}", "Возможное основание", f"{e} · {s}")
                     for e, s in sorted(plausible)]
            orphan = {"id": f"pay:{pid}", "obligation_id": None, "entity_id": pid,
                      "stage": "unallocated", "title": "Поступление без распределения",
                      "due_minor": 0, "paid_minor": 0, "balance_minor": 0, "revision": 0,
                      "observed_minor": payment.amount_minor, "currency": payment.currency,
                      "kind": kind, "disposition": disposition, "severity": severity,
                      "explanation": reason, "evidence": refs, "origin": header.mode}
            orphan["investigation"] = investigation(orphan, [], [pid])
            orphan_rows.append(orphan)

    rows = []
    for key, ob in sorted(by_key.items()):
        revision, conflict, revisions = basis(ob, header)
        matches = linked[key]
        paid = sum(p.amount_minor for p in matches if p.status == "succeeded")
        due = revision.amount_minor if revision else 0
        related_refunds = [r for p in matches + candidates[key] for r in refunds_by_payment[p.id]]
        kind = classify(complete=complete, conflict=conflict, revision=revision,
                        ob=ob, flags=flags[key], paid=paid, payment_states={p.status for p in matches},
                        has_refunds=bool(related_refunds), as_of=header.as_of)
        disposition, severity, reason = REASONS[kind]
        refs = [evidence(f"obligation:{ob.id}", "Коммерческое основание",
                         f"{ob.entity_id} · {ob.stage} · {ob.status} · срок {ob.due_at.isoformat()}")]
        refs.extend(evidence(f"estimate:{r.evidence_id}", f"Утверждена редакция {r.revision}",
                             f"{r.amount_minor} мин. ед. {ob.currency} · {r.actor} · {r.effective_at.isoformat()}")
                    for r in revisions)
        refs.extend(payment_evidence(p) for p in sorted(matches + candidates[key], key=lambda p: p.id))
        refs.extend(evidence(f"refund:{r.id}", "Возврат", f"{r.payment_id} · {r.amount_minor} мин. ед. {r.currency} · {r.status}")
                    for r in related_refunds)
        if ob.price_review:
            refs.append(evidence(f"price-review:{ob.id}", "Согласование цены", "Открыт вопрос по смете"))
        refs.append(evidence("coverage:snapshot", header.mode,
                             f"Срез {header.as_of.isoformat()} · " + ("полный" if complete else "неполный")))
        row = {"id": ob.id, "obligation_id": ob.id, "entity_id": ob.entity_id, "stage": ob.stage,
               "title": ob.title, "currency": ob.currency, "revision": revision.revision if revision else 0,
               "due_minor": due, "paid_minor": paid, "balance_minor": max(0, due - paid),
               "overpaid_minor": max(0, paid - due), "kind": kind, "disposition": disposition,
               "severity": severity, "explanation": reason, "evidence": refs, "origin": header.mode}
        row["investigation"] = investigation(
            row, [p.id for p in matches if p.status == "succeeded"],
            {p.id for p in matches + candidates[key]}, refund_ids={r.id for r in related_refunds})
        rows.append(row)
    # Positive gaps on one stage cannot be collected through an unresolved conflict on a sibling stage.
    blockers = defaultdict(list)
    for row in rows:
        if row["disposition"] == "review" or row["kind"] == "active_attempt":
            blockers[row["entity_id"]].append(row)
    cases = []
    for row in rows:
        related = blockers[row["entity_id"]]
        if related and row["disposition"] == "collect":
            row["kind"] = "related_stage_review"
            row["disposition"], row["severity"], row["explanation"] = REASONS[row["kind"]]
            for sibling in related:
                row["evidence"].append(evidence(f"related:{sibling['obligation_id']}", "Связанный этап",
                                                f"{sibling['stage']} · {sibling['explanation']}"))
            details = row["investigation"]
            row["investigation"] = investigation(row, details["confirmed_payment_ids"],
                                                 details["candidate_payment_ids"], refund_ids=details["refund_ids"])
        row["graph"] = intent_graph(row, refunds_by_payment)
        if row["kind"] not in {"paid", "inactive", "not_due"}:
            cases.append({**row, "id": f"ob:{row['entity_id']}:{row['stage']}"})
    for orphan in orphan_rows:
        orphan["graph"] = intent_graph(orphan, refunds_by_payment)
    return {"obligations": rows, "cases": cases + orphan_rows}


def intent_graph(row, refunds_by_payment):
    """Build a directed subgraph with references to source evidence and distinct allocation edges."""
    investigation = row["investigation"]
    root = (f"entity:{row['entity_id']}" if row["obligation_id"]
            else f"unallocated:{row['entity_id']}")
    nodes = {root: {"id": root, "type": "entity" if row["obligation_id"] else "incident",
                    "label": row["title"]}}
    stage = root
    edges = []
    if row["obligation_id"]:
        stage = f"stage:{row['entity_id']}:{row['stage']}"
        nodes[stage] = {"id": stage, "type": "stage", "label": row["stage"]}
        edges.append({"source": root, "target": stage, "relation": "has_stage"})
    refund_sources = {r.id: payment_id for payment_id in investigation["candidate_payment_ids"]
                      for r in refunds_by_payment[payment_id]}
    for item in row["evidence"]:
        node = item["id"]
        if node in nodes:
            continue
        kind, _, reference = node.partition(":")
        nodes[node] = {"id": node, "type": kind, "label": item["label"], "detail": item["detail"]}
        source = stage
        if kind == "refund" and reference in refund_sources:
            source, relation = f"payment:{refund_sources[reference]}", "has_refund"
        elif kind == "payment":
            relation = "allocated_payment" if reference in investigation["confirmed_payment_ids"] else "observed_payment"
        else:
            relation = {"estimate": "approved_revision", "obligation": "business_record",
                        "candidate": "possible_match", "related": "related_stage",
                        "coverage": "snapshot_coverage", "price-review": "price_request"}.get(kind, "evidence")
        edges.append({"source": source, "target": node, "relation": relation})
    return {"nodes": list(nodes.values()), "edges": edges}
