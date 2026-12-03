"""Public synthetic cases checking exact balances under duplicate pages and merchant mixing."""

from copy import deepcopy
import random

import pytest

from backend.app.domain import reconcile_snapshot
from backend.app.infrastructure.fixture.sample_data import dataset


@pytest.mark.parametrize(("scenario", "kind", "decision"), [
    ("none", "unpaid", "collect"),
    ("declined", "unpaid", "collect"),
    ("deposit", "partial", "collect"),
    ("paid", "paid", "clear"),
    ("overpaid", "overpayment", "review"),
    ("pending", "active_attempt", "observe"),
    ("waiting_for_capture", "active_attempt", "observe"),
    ("refund", "refund_review", "review"),
    ("future_due", "not_due", "observe"),
    ("business_complete", "history_incomplete", "review"),
    ("payments_complete", "history_incomplete", "review"),
    ("refunds_complete", "history_incomplete", "review"),
])
def test_financial_matrix(scenario, kind, decision):
    for seed in range(32):
        rng = random.Random(seed)
        data = dataset("studio")
        order = data["obligations"][0]
        data.update(obligations=[order], payments=[], refunds=[])
        revision = order["revisions"][-1]
        due = revision["amount_minor"] = rng.randint(2, 100_000_000)
        partial = rng.randint(1, due - 1)
        paid = {"deposit": partial, "paid": due, "refund": due, "overpaid": due + 1}.get(scenario, 0)
        payment = {
            "id": f"p-{seed}", "merchant_id": order["merchant_id"], "profile": order["profile"],
            "entity_id": order["entity_id"], "stage": order["stage"], "currency": "RUB",
            "status": "succeeded", "amount_minor": paid or due,
        }
        if paid:
            data["payments"].append(payment)
        elif scenario in {"pending", "waiting_for_capture", "declined"}:
            status = "canceled" if scenario == "declined" else scenario
            data["payments"].append(payment | {"status": status})
        if scenario == "refund":
            data["refunds"].append({
                "profile": order["profile"], "merchant_id": order["merchant_id"], "id": f"r-{seed}",
                "payment_id": payment["id"], "amount_minor": partial, "status": "succeeded", "currency": "RUB",
            })
        if scenario in data["coverage"]:
            data["coverage"][scenario] = False
        if scenario == "future_due":
            order["due_at"] = "2099-01-01T00:00:00Z"

        result = reconcile_snapshot(data)
        item, = result.obligations
        assert (item.kind, item.disposition) == (kind, decision)
        assert (item.due_minor, item.paid_minor, item.balance_minor, item.overpaid_minor) == (
            due, paid, max(0, due - paid), max(0, paid - due),
        )
        # Repeat pages and introduce the same payment ID from another merchant.
        for rows in (data["obligations"], data["payments"], data["refunds"]):
            rows.extend(deepcopy(rows))
            rng.shuffle(rows)
        data["payments"].append(payment | {"merchant_id": "fixture-other"})
        assert reconcile_snapshot(data) == result
