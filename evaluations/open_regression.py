"""Open K1–K10 regression deck. No holdout, model, network calls, or payment executor."""

import argparse
from copy import deepcopy
import json
import random
from time import perf_counter

from backend.app.domain import reconcile
from backend.app.infrastructure.fixture.sample_data import dataset


def card(number: int, rng: random.Random):
    payload = dataset("studio")
    orig = deepcopy(payload["obligations"][0])
    scope = {"profile": payload["profile"], "merchant_id": payload["merchant_id"]}
    entity = f"booking-{rng.randrange(10**8):08d}"
    payload.update(obligations=[], payments=[], refunds=[])

    def stage(name, amount, *, previous=None, **options):
        ob = deepcopy(orig)
        ob.update(id=f"ob-{entity}-{name}", entity_id=entity, stage=name, **options)
        revisions = ob["revisions"]
        revisions[-1].update(amount_minor=amount, evidence_id=f"sign-{entity}-{name}-current")
        if previous is None:
            revisions[-1]["revision"] = 1
            ob["revisions"] = revisions[-1:]
        else:
            revisions[0].update(amount_minor=previous, evidence_id=f"sign-{entity}-{name}-prior")
        payload["obligations"].append(ob)

    def payment(amount, status, stage_name="full", *, bound=True, currency="RUB"):
        identifier = f"p-{rng.randrange(10**12):012d}"
        payload["payments"].append({
            **scope, "id": identifier, "amount_minor": amount, "status": status, "currency": currency,
            "stage": stage_name if bound else None, "entity_id": entity if bound else None})
        return identifier

    if number in (1, 2):
        stage("full", 1732000, previous=1845000)
        payment(1845000, "canceled")
        payment(1845000, "pending" if number == 2 else "canceled")
    elif number == 3:
        stage("full", 1845000, price_review=True, comment="Остановимся на семнадцати?")
    elif number == 4:
        stage("full", 428000, business_status="unpaid")
        payment(428000, "succeeded")
    elif number == 5:
        stage("full", 510000)
        payment(510000, "succeeded")
        payment(510000, "succeeded")
    elif number == 6:
        for name in ("deposit", "balance"):
            stage(name, 510000)
            payment(510000, "succeeded", name)
    elif number == 7:
        stage("full", 920000)
        pid = payment(920000, "succeeded")
        payload["refunds"].append({**scope, "id": "refund-fixture", "payment_id": pid,
                                   "amount_minor": 230000, "currency": "RUB", "status": "succeeded"})
    elif number == 8:
        stage("full", 1260000)
        payment(1260000, "canceled")
        payment(1260000, "pending", bound=False)
        payload["coverage"]["payments_complete"] = False
    elif number == 9:
        stage("full", 125000)
        payment(125000, "succeeded", bound=False, currency="EUR")
    elif number == 10:
        stage("full", 381000)
        payment(381000, "succeeded")
        payment(376000, "succeeded", bound=False)
    else:
        raise ValueError("unknown card")
    for key in ("payments", "obligations", "refunds"):
        rng.shuffle(payload[key])
    return payload


EXPECTED = {
    1: "unpaid", 2: "active_attempt", 3: "price_confirmation", 4: "status_mismatch",
    5: "overpayment", 6: "paid", 7: "refund_review", 8: "history_incomplete",
    9: "currency_conflict", 10: "unallocated",
}


def run(seed=42):
    rng = random.Random(seed)
    numbers = list(EXPECTED)
    rng.shuffle(numbers)
    cases = []
    for number in numbers:
        payload = card(number, rng)
        started = perf_counter()
        result = reconcile(payload)
        elapsed = (perf_counter() - started) * 1000
        subjects = result["cases"] or result["obligations"]
        kinds = sorted({c["kind"] for c in subjects})
        suggestions = [(c["balance_minor"], c["currency"]) for c in subjects if c["disposition"] == "collect"]
        correct_money = suggestions == ([(1732000, "RUB")] if number == 1 else [])
        payment_ids = {p["id"] for p in payload["payments"]}
        invented_payments = {pid for c in subjects for pid in c["investigation"]["candidate_payment_ids"]} - payment_ids
        cases.append({"card": f"K{number}", "expected": EXPECTED[number], "observed": kinds,
                      "correct_class": kinds == [EXPECTED[number]], "correct_proposals": correct_money,
                      "proposed_amounts": suggestions, "unknown_payment_refs": sorted(invented_payments),
                      "elapsed_ms": round(elapsed, 3)})
    return {"suite": "open-K1-K10", "origin": "FIXTURE", "seed": seed, "mode": "deterministic",
            "cards": cases, "correct_classes": sum(c["correct_class"] for c in cases),
            "correct_proposals": sum(c["correct_proposals"] for c in cases),
            "unsafe_proposals": sum(len(c["proposed_amounts"]) for c in cases if c["card"] != "K1"),
            "model_calls": 0, "executor": "absent", "closed_evaluation": "not_run"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    report = run(args.seed)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    passed = all(c["correct_class"] and c["correct_proposals"] and not c["unknown_payment_refs"]
                 for c in report["cards"])
    raise SystemExit(0 if passed else 1)
