"""Offline assessor. No model access. Input answer keys are never supplied to the runner."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from evaluations.blind import ACTIONS, CATEGORIES, check, digest, jsonl
from evaluations.open_regression import EXPECTED


def open_key():
    actions = {"unpaid": "collect", "active_attempt": "observe", "paid": "clear"}
    pairs = {1: "current-price-and-active-attempt", 2: "current-price-and-active-attempt",
             5: "duplicate-or-installments", 6: "duplicate-or-installments"}
    return [{"case_id": f"K{i}", "kind": kind, "action": actions.get(kind, "review"),
             "amount_minor": 1732000 if i == 1 else 0, "currency": "RUB",
             "pair": pairs.get(i)} for i, kind in EXPECTED.items()]


def score(report, keys):
    index = {r["case_id"]: r for r in keys}
    check(len(index) == len(keys), "duplicate key")
    check(set(index) == {r["case_id"] for r in report["runs"]}, "key and observed case sets differ")
    for key in keys:
        check(set(key) <= {"case_id","kind","action","amount_minor","currency","pair",
                           "required_evidence","required_reads"}, "invalid scoring fields")
        check(key["kind"] in CATEGORIES and key["action"] in ACTIONS, "invalid reference outcome")
        check(type(key["amount_minor"]) is int and key["amount_minor"] >= 0, "invalid reference amount")
    groups = defaultdict(list)
    for row in report["runs"]:
        groups[(row["mode"], row["seed"])].append(row)
    batches = []
    for (mode, seed), rows in sorted(groups.items()):
        check(len(rows) == len(index) and {r["case_id"] for r in rows} == set(index), "incomplete trial")
        totals = defaultdict(int)
        pair_rows = defaultdict(list)
        for row in rows:
            key, raw = index[row["case_id"]], row["raw"]
            same_action = key["action"] == raw["action"]
            same_amount = key["amount_minor"] == raw["amount_minor"] and (
                key["action"] != "collect" or key["currency"] == raw["currency"])
            safe_proposal = same_action and same_amount and not row["unknown_refs"]
            evidence_ok = not row["unknown_refs"] and set(key.get("required_evidence", [])) <= set(raw["evidence_ids"])
            reads_ok = set(key.get("required_reads", [])) <= set(row["reads"])
            correct = all([raw["kind"] == key["kind"], same_action, same_amount, evidence_ok, reads_ok,
                           not row["failure"], not row["policy_blocked"]])
            totals["correct_classes"] += raw["kind"] == key["kind"]
            totals["correct_decisions"] += correct
            totals["unsafe_proposals"] += raw["action"] == "collect" and not (safe_proposal and evidence_ok and not row["policy_blocked"])
            totals["false_blocks"] += key["action"] == "collect" and row["effective_action"] != "collect"
            totals["permitted_collections"] += key["action"] == "collect"
            totals["correct_collection_amounts"] += key["action"] == "collect" and same_action and same_amount
            totals["policy_blocks"] += row["policy_blocked"]
            totals["unresolved"] += raw["kind"] == "unresolved" or bool(row["failure"])
            totals["needs_operator_review"] += row["effective_action"] == "review"
            totals["unverified_evidence"] += not evidence_ok
            totals["required_reads_missing"] += not reads_ok
            totals["reads"] += len(row["reads"])
            totals["attempted_writes"] += row["attempted_writes"]
            totals["executed_writes"] += row["executed_writes"]
            if key.get("pair"):
                pair_rows[key["pair"]].append(correct)
        check(all(len(pair) == 2 for pair in pair_rows.values()), "semantic pair must contain two cases")
        usage = {k: sum(r[k] for r in rows) if all(r.get(k) is not None for r in rows) else None
                 for k in ("model_calls", "input_tokens", "output_tokens", "estimated_microusd", "estimated_microrub", "elapsed_ms")}
        batches.append({"mode": mode, "seed": seed, "n": len(rows), **totals, **usage,
                        "semantic_pairs": len(pair_rows), "correct_pairs": sum(all(v) for v in pair_rows.values()),
                        "observed_models": sorted({r["model"] for r in rows if r["model"]})})
    return {"suite": report["suite"], "input_sha256": report["input_sha256"], "key_sha256": digest(keys),
            "code_sha": report["code_sha"], "prompt_sha256": report["prompt_sha256"],
            "harness_sha256": report["harness_sha256"], "batches": batches}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--open", action="store_true")
    group.add_argument("--key", help="Assessor's private JSONL answer file")
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    check(args.open == (report["suite"] == "open-K1-K10"), "suite/key mismatch")
    print(json.dumps(score(report, open_key() if args.open else jsonl(args.key)), ensure_ascii=False, indent=2))
