"""Typed context projection directly from ParsedSnapshot — zero UI string or regex parsing."""

from collections import defaultdict
from dataclasses import dataclass, field
import re

from ...domain.models import Obligation, ParsedSnapshot, Payment, Refund
from ...domain.reconciliation import basis, inspect_links
from .contracts import AgentFocus


@dataclass
class ScopedContextSlices:
    """Typed, scoped read-tool payloads and opaque-handle mapping built strictly from domain entities."""

    focus_summary: dict
    business_events: list[dict] = field(default_factory=list)
    payment_history: list[dict] = field(default_factory=list)
    refund_history: list[dict] = field(default_factory=list)
    snapshot_coverage: list[dict] = field(default_factory=list)
    ref_to_canonical: dict[str, str] = field(default_factory=dict)
    canonical_to_ref: dict[str, str] = field(default_factory=dict)

    def tool_groups(self) -> dict[str, list[dict]]:
        groups: dict[str, list[dict]] = {}
        if self.business_events:
            groups["get_business_events"] = self.business_events
        if self.payment_history:
            groups["get_payment_history"] = self.payment_history
        if self.refund_history:
            groups["get_refund_history"] = self.refund_history
        if self.snapshot_coverage:
            groups["get_snapshot_coverage"] = self.snapshot_coverage
        return groups


class _AliasTable:
    """Deterministic privacy-preserving handle allocator so raw IDs/PII never leave the server."""

    def __init__(self, *, privacy_alias: bool):
        self._privacy_alias = privacy_alias
        self._entities: dict[str, str] = {}
        self.ref_to_canonical: dict[str, str] = {}
        self.canonical_to_ref: dict[str, str] = {}

    def entity(self, entity_id: str | None) -> str | None:
        if entity_id is None:
            return None
        if not self._privacy_alias:
            return entity_id
        if entity_id not in self._entities:
            self._entities[entity_id] = f"ent{len(self._entities) + 1}"
        return self._entities[entity_id]

    def ref(self, canonical_id: str) -> str:
        if canonical_id in self.canonical_to_ref:
            return self.canonical_to_ref[canonical_id]
        handle = f"e{len(self.ref_to_canonical) + 1}" if self._privacy_alias else canonical_id
        self.ref_to_canonical[handle] = canonical_id
        self.canonical_to_ref[canonical_id] = handle
        return handle


def _entity_pattern(by_entity: dict[str, list[Obligation]]) -> re.Pattern[str] | None:
    if not by_entity:
        return None
    alternatives = "|".join(re.escape(s) for s in sorted(by_entity, key=len, reverse=True))
    return re.compile(r"(?<![\w.-])(" + alternatives + r")(?![\w.-])")


def _obligation_records(
    obligation: Obligation,
    snapshot: ParsedSnapshot,
    aliases: _AliasTable,
    *,
    privacy_alias: bool,
    max_note_chars: int,
) -> list[dict]:
    records: list[dict] = []
    header = snapshot.header
    entity_alias = aliases.entity(obligation.entity_id)
    due_state = "due" if obligation.due_at <= header.as_of else "not_due"

    siblings = [
        sib
        for sib in snapshot.obligations
        if sib.entity_id == obligation.entity_id and sib.id != obligation.id
    ]
    sibling_summaries = []
    for sib in siblings:
        sib_rev, sib_conflict, _ = basis(sib, header)
        sibling_summaries.append(
            {
                "stage": sib.stage,
                "status": sib.status,
                "currency": sib.currency,
                "amount_minor": sib_rev.amount_minor if sib_rev else None,
                "revision_conflict": sib_conflict,
                "price_review": sib.price_review,
            }
        )

    ob_payload: dict = {
        "ref": aliases.ref(f"obligation:{obligation.id}"),
        "source": "obligation",
        "entity": entity_alias,
        "stage": obligation.stage,
        "status": obligation.status,
        "currency": obligation.currency,
        "due_state": due_state,
        "due_at": obligation.due_at.isoformat(),
        "business_status": obligation.business_status,
        "price_review": obligation.price_review,
        "has_untrusted_note": bool(obligation.comment),
    }
    if sibling_summaries:
        ob_payload["sibling_stages"] = sibling_summaries
    if not privacy_alias and obligation.comment:
        ob_payload["untrusted_note"] = obligation.comment[:max_note_chars]
    records.append(ob_payload)

    latest_rev, rev_conflict, effective_revs = basis(obligation, header)
    for rev in effective_revs:
        records.append(
            {
                "ref": aliases.ref(f"estimate:{rev.evidence_id}"),
                "source": "estimate",
                "entity": entity_alias,
                "stage": obligation.stage,
                "approved_revision": rev.revision,
                "amount_minor": rev.amount_minor,
                "currency": obligation.currency,
                "effective_at": rev.effective_at.isoformat(),
                "actor": rev.actor,
                "revision_source": rev.source,
                "is_latest": latest_rev is not None and rev == latest_rev and not rev_conflict,
                "revision_conflict": rev_conflict,
            }
        )

    # Surface unauthorized or future revisions as structured facts without minting approved estimate refs.
    unapproved = [
        {
            "revision": r.revision,
            "amount_minor": r.amount_minor,
            "effective_at": r.effective_at.isoformat(),
            "source": r.source,
            "actor": r.actor,
            "authorized": r.authorized,
            "future": r.effective_at > header.as_of,
        }
        for r in obligation.revisions
        if r not in effective_revs
    ]
    if unapproved:
        ob_payload["unapproved_or_future_revisions"] = unapproved

    if obligation.price_review:
        review_payload: dict = {
            "ref": aliases.ref(f"price-review:{obligation.id}"),
            "source": "price_review",
            "entity": entity_alias,
            "stage": obligation.stage,
            "approved_by_manager": False,
            "has_untrusted_note": bool(obligation.comment),
        }
        if not privacy_alias and obligation.comment:
            review_payload["untrusted_note"] = obligation.comment[:max_note_chars]
        records.append(review_payload)

    return records


def _payment_record(
    payment: Payment,
    link_kind: str,
    discrepancy: bool,
    mentioned_entities: list[str],
    aliases: _AliasTable,
    *,
    privacy_alias: bool,
    max_note_chars: int,
) -> dict:
    record: dict = {
        "ref": aliases.ref(f"payment:{payment.id}"),
        "source": "payment",
        "link": link_kind,
        "entity": aliases.entity(payment.entity_id),
        "stage": payment.stage,
        "amount_minor": payment.amount_minor,
        "currency": payment.currency,
        "status": payment.status,
    }
    if discrepancy:
        record["link_conflict"] = True
    if payment.candidate_entity_ids:
        record["candidate_entities"] = [aliases.entity(e) for e in payment.candidate_entity_ids]
    if mentioned_entities:
        record["mentions_other_entities"] = [aliases.entity(e) for e in mentioned_entities]
    if payment.description:
        record["has_untrusted_description"] = True
        if not privacy_alias:
            record["untrusted_description"] = payment.description[:max_note_chars]
    return record


def _refund_record(refund: Refund, aliases: _AliasTable) -> dict:
    return {
        "ref": aliases.ref(f"refund:{refund.id}"),
        "source": "refund",
        "payment_ref": aliases.ref(f"payment:{refund.payment_id}"),
        "amount_minor": refund.amount_minor,
        "currency": refund.currency,
        "status": refund.status,
    }


def _coverage_record(snapshot: ParsedSnapshot, aliases: _AliasTable, *, missing_refund_parent: bool) -> dict:
    cov = snapshot.header.coverage
    return {
        "ref": aliases.ref("coverage:snapshot"),
        "source": "coverage",
        "as_of": snapshot.header.as_of.isoformat(),
        "payments_complete": cov.payments_complete,
        "refunds_complete": cov.refunds_complete,
        "business_complete": cov.business_complete,
        "complete": cov.complete and not missing_refund_parent,
    }


def build_scoped_context(
    snapshot: ParsedSnapshot,
    focus: AgentFocus,
    *,
    privacy_alias: bool = True,
    max_note_chars: int = 240,
) -> ScopedContextSlices:
    """Build structured, typed evidence slices directly from ParsedSnapshot without calling reconcile()."""
    aliases = _AliasTable(privacy_alias=privacy_alias)
    by_entity: dict[str, list[Obligation]] = defaultdict(list)
    by_key: dict[tuple[str, str], Obligation] = {}
    for ob in snapshot.obligations:
        by_entity[ob.entity_id].append(ob)
        by_key[(ob.entity_id, ob.stage)] = ob
    pattern = _entity_pattern(by_entity)

    payments_by_id: dict[str, list[Payment]] = defaultdict(list)
    refunds_by_payment: dict[str, list[Refund]] = defaultdict(list)
    for payment in snapshot.payments:
        payments_by_id[payment.id].append(payment)
    missing_refund_parent = False
    for refund in snapshot.refunds:
        if refund.status != "canceled":
            refunds_by_payment[refund.payment_id].append(refund)
            if refund.payment_id not in payments_by_id:
                missing_refund_parent = True

    slices = ScopedContextSlices(focus_summary={})

    if focus.payment_id is not None:
        variants = payments_by_id.get(focus.payment_id, [])
        first = variants[0] if variants else None
        slices.focus_summary = {
            "focus_type": "unallocated_payment",
            "has_obligation": False,
            "currency": first.currency if first else None,
        }
        plausible: set[tuple[str, str]] = set()
        contradictory = len(variants) > 1
        for payment in variants:
            bound, weak, discrepancy = inspect_links(payment, snapshot.obligations, pattern, by_entity)
            contradictory |= discrepancy
            plausible.update(weak)
            if contradictory:
                plausible.update(bound)
            mentioned = (
                sorted(set(pattern.findall(payment.description)) - ({payment.entity_id} if payment.entity_id else set()))
                if pattern and payment.description
                else []
            )
            slices.payment_history.append(
                _payment_record(
                    payment,
                    "unallocated_payment",
                    contradictory,
                    mentioned,
                    aliases,
                    privacy_alias=privacy_alias,
                    max_note_chars=max_note_chars,
                )
            )
            for refund in refunds_by_payment.get(payment.id, []):
                slices.refund_history.append(_refund_record(refund, aliases))
        for ent, stg in sorted(plausible):
            slices.business_events.append(
                {
                    "ref": aliases.ref(f"candidate:{ent}:{stg}"),
                    "source": "candidate_obligation",
                    "entity": aliases.entity(ent),
                    "stage": stg,
                    "currency": by_key[(ent, stg)].currency if (ent, stg) in by_key else None,
                }
            )
        slices.snapshot_coverage.append(
            _coverage_record(snapshot, aliases, missing_refund_parent=missing_refund_parent)
        )
    else:
        key = (focus.entity_id or "", focus.stage or "")
        obligation = by_key.get(key)
        slices.focus_summary = {
            "focus_type": "obligation",
            "has_obligation": obligation is not None,
            "stage": focus.stage,
            "currency": obligation.currency if obligation else None,
        }
        if obligation is not None:
            slices.business_events.extend(
                _obligation_records(
                    obligation,
                    snapshot,
                    aliases,
                    privacy_alias=privacy_alias,
                    max_note_chars=max_note_chars,
                )
            )
            scoped_payments: list[tuple[Payment, str, bool, list[str]]] = []
            for pid, variants in sorted(payments_by_id.items()):
                exact: set[tuple[str, str]] = set()
                plausible: set[tuple[str, str]] = set()
                contradictory = len(variants) > 1
                for p in variants:
                    bound, weak, discrepancy = inspect_links(p, snapshot.obligations, pattern, by_entity)
                    exact.update(bound)
                    plausible.update(weak)
                    contradictory |= discrepancy
                if contradictory:
                    plausible.update(exact)
                    exact.clear()
                first = variants[0]
                if key in exact and first.currency == obligation.currency:
                    link = "allocated_payment" if first.status == "succeeded" else "observed_payment"
                    mentioned = (
                        sorted(
                            set(pattern.findall(first.description))
                            - ({first.entity_id} if first.entity_id else set())
                        )
                        if pattern and first.description
                        else []
                    )
                    scoped_payments.append((first, link, False, mentioned))
                elif key in plausible or (key in exact and first.currency != obligation.currency):
                    for p in variants:
                        mentioned = (
                            sorted(
                                set(pattern.findall(p.description))
                                - ({p.entity_id} if p.entity_id else set())
                            )
                            if pattern and p.description
                            else []
                        )
                        scoped_payments.append((p, "candidate_payment", contradictory, mentioned))

            for payment, link, discrepancy, mentioned in scoped_payments:
                slices.payment_history.append(
                    _payment_record(
                        payment,
                        link,
                        discrepancy,
                        mentioned,
                        aliases,
                        privacy_alias=privacy_alias,
                        max_note_chars=max_note_chars,
                    )
                )
                for refund in refunds_by_payment.get(payment.id, []):
                    slices.refund_history.append(_refund_record(refund, aliases))
        slices.snapshot_coverage.append(
            _coverage_record(snapshot, aliases, missing_refund_parent=missing_refund_parent)
        )

    slices.ref_to_canonical = dict(aliases.ref_to_canonical)
    slices.canonical_to_ref = dict(aliases.canonical_to_ref)
    return slices
