"""Unit tests for pure domain Value Objects, PolicyEngine, and reconciliation edge cases."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from backend.app.domain import (
    BusinessPolicy,
    FinancialBalance,
    Money,
    PolicyViolationError,
    ProviderPayment,
    RecoveryAction,
    compute_case_capabilities,
    evaluate_collection_policy,
    reconcile_snapshot,
    verify_observed_payment,
)
from backend.app.infrastructure.fixture.sample_data import dataset


def test_money_rejects_floats_negatives_and_currency_mixing():
    rub = Money(1000, "RUB")
    eur = Money(1000, "EUR")
    assert (rub + Money(500, "RUB")) == Money(1500, "RUB")
    assert (rub - Money(400, "RUB")) == Money(600, "RUB")
    with pytest.raises(ValueError, match="different currencies"):
        _ = rub + eur
    with pytest.raises(ValueError, match="negative"):
        _ = rub - Money(1500, "RUB")
    for bad in (-1, 10.5, True, "100"):
        with pytest.raises(ValueError):
            Money(bad, "RUB")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Money(100, "rub")


def test_financial_balance_never_returns_negative_residual():
    balance = FinancialBalance(due=Money(510000, "RUB"), paid=Money(1020000, "RUB"))
    assert balance.outstanding == Money(0, "RUB")
    assert balance.overpaid == Money(510000, "RUB")
    assert balance.is_overpaid and not balance.is_settled


def test_canceled_unlinked_foreign_currency_payment_does_not_poison_rub_obligation():
    snap = dataset("studio")
    snap["payments"].append({
        "profile": "studio",
        "merchant_id": snap["merchant_id"],
        "id": "canceled-eur",
        "entity_id": None,
        "stage": None,
        "amount_minor": 690000,
        "currency": "EUR",
        "status": "canceled",
    })
    result = reconcile_snapshot(snap)
    br = next(o for o in result.obligations if o.entity_id == "BR-1042")
    assert br.kind == "unpaid"
    assert br.disposition == "collect"
    assert br.balance_minor == 690000


def test_refund_on_unallocated_payment_is_captured_in_evidence_and_graph():
    snap = dataset("studio")
    snap["refunds"].append({
        "profile": "studio",
        "merchant_id": snap["merchant_id"],
        "id": "r-orphan-599",
        "payment_id": "s-599",
        "amount_minor": 100000,
        "currency": "RUB",
        "status": "succeeded",
    })
    result = reconcile_snapshot(snap)
    orphan = result.case_by_id("pay:s-599")
    assert orphan is not None
    assert orphan.kind == "refund_review"
    assert orphan.investigation.refund_ids == ("r-orphan-599",)
    assert any(e.id == "refund:r-orphan-599" for e in orphan.evidence)
    assert any(
        edge.source == "payment:s-599" and edge.target == "refund:r-orphan-599" and edge.relation == "has_refund"
        for edge in orphan.graph.edges
    )


def test_unallocated_pending_payment_surfaces_for_review():
    snap = dataset("studio")
    snap["payments"].append({
        "profile": "studio",
        "merchant_id": snap["merchant_id"],
        "id": "p-orphan-pending",
        "entity_id": None,
        "stage": None,
        "amount_minor": 123456,
        "currency": "RUB",
        "status": "pending",
    })
    result = reconcile_snapshot(snap)
    orphan = result.case_by_id("pay:p-orphan-pending")
    assert orphan is not None
    assert orphan.kind == "unallocated"
    assert orphan.disposition == "review"
    assert orphan.observed_minor == 123456


def test_pure_policy_engine_evaluates_without_http_or_db():
    snap = dataset("studio")
    policy = BusinessPolicy(mode="assisted", limit_minor=5_000_000, currency="RUB", version=1)
    now_ts = datetime(2026, 12, 2, 9, 0, tzinfo=UTC).timestamp()

    evaluation = evaluate_collection_policy(
        profile="studio",
        source=snap,
        policy=policy,
        case_id="ob:BR-1042:full",
        revision=2,
        amount_minor=690000,
        currency="RUB",
        now_timestamp=now_ts,
    )
    assert evaluation.case.balance_minor == 690000
    assert len(evaluation.fingerprint) == 64

    with pytest.raises(PolicyViolationError) as exc:
        evaluate_collection_policy(
            profile="studio",
            source=snap,
            policy=BusinessPolicy(mode="shadow", limit_minor=5_000_000),
            case_id="ob:BR-1042:full",
            revision=2,
            amount_minor=690000,
            currency="RUB",
            now_timestamp=now_ts,
        )
    assert exc.value.code == "mode_forbids_execution"

    with pytest.raises(PolicyViolationError) as exc_model:
        evaluate_collection_policy(
            profile="studio",
            source=snap,
            policy=policy,
            case_id="ob:BR-1042:full",
            revision=2,
            amount_minor=690000,
            currency="RUB",
            now_timestamp=now_ts,
            model_tag="TIMEWEB/deepseek-flash/investigator-v2",
            latest_investigation=None,
        )
    assert exc_model.value.code == "model_investigation_required"


def test_case_capabilities_reflect_entity_level_lock_consistently():
    snap = dataset("workshop")
    result = reconcile_snapshot(snap)
    wo702 = result.case_by_id("ob:WO-702:balance")
    assert wo702 is not None
    policy = BusinessPolicy(mode="assisted", limit_minor=5_000_000)

    open_cap = compute_case_capabilities(case=wo702, source=snap, policy=policy, actions=[])
    assert open_cap.can_approve is True

    sibling_action = RecoveryAction(
        id="act_1",
        profile="workshop",
        case_id="ob:WO-702:deposit",
        entity_id="WO-702",
        stage="deposit",
        revision=1,
        amount_minor=320000,
        currency="RUB",
        merchant_id=snap["merchant_id"],
        policy_version=1,
        fingerprint="fp",
        principal="op",
        created_at="2026-12-02T09:00:00+00:00",
        expires=9999999999.0,
        status="approved",
    )
    locked_cap = compute_case_capabilities(case=wo702, source=snap, policy=policy, actions=[sibling_action])
    assert locked_cap.can_approve is False


def test_verify_observed_payment_checks_all_identity_and_money_fields():
    action = RecoveryAction(
        id="act_abc",
        profile="studio",
        case_id="ob:BR-1042:full",
        entity_id="BR-1042",
        stage="full",
        revision=2,
        amount_minor=690000,
        currency="RUB",
        merchant_id="fixture-studio",
        policy_version=1,
        fingerprint="fp",
        principal="op",
        created_at="2026-12-02T09:00:00+00:00",
        expires=9999999999.0,
        status="executing",
    )
    good = ProviderPayment(
        id="pay_1",
        status="pending",
        amount_minor=690000,
        currency="RUB",
        profile="studio",
        merchant_id="fixture-studio",
        entity_id="BR-1042",
        stage="full",
        correlation="act_abc",
    )
    assert verify_observed_payment(action, good) is True
    assert verify_observed_payment(action, ProviderPayment(**{**good.to_dict(), "amount_minor": 690001})) is False
    assert verify_observed_payment(action, ProviderPayment(**{**good.to_dict(), "correlation": "other"})) is False
