"""Read-only benchmark runner using the unified AgentOrchestrator. Scoring keys live offline."""

import argparse
import asyncio
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import random
import subprocess

from backend.app.application.agent import (
    BENCHMARK_SYSTEM_PROMPT as SYSTEM,
    CANONICAL_ACTIONS as ACTIONS,  # noqa: F401
    INCIDENT_CATEGORIES as CATEGORIES,  # noqa: F401
    PROGRESSIVE_READ_PATCH_MAP as READS,
    AgentBudget,
    AgentFocus,
    AgentOrchestrator,
    ProgressiveCardDataSource,
    ToolRegistry,
    apply_progressive_patch as apply,
    canonical_json as encode,
    deterministic_benchmark_proposal,
    find_focused_item,
)
from backend.app.domain.reconciliation import reconcile, reconcile_snapshot

RESOLUTION = ToolRegistry("benchmark").finish_tool_schema()["function"]["parameters"]
ALLOWED = {
    "obligations": {
        "profile",
        "merchant_id",
        "id",
        "entity_id",
        "stage",
        "currency",
        "title",
        "status",
        "due_at",
        "revisions",
        "business_status",
        "price_review",
        "comment",
    },
    "payments": {
        "profile",
        "merchant_id",
        "id",
        "entity_id",
        "stage",
        "currency",
        "amount_minor",
        "status",
        "candidate_entity_ids",
        "description",
    },
    "refunds": {"profile", "merchant_id", "id", "payment_id", "amount_minor", "currency", "status"},
}
REV_FIELDS = {"revision", "effective_at", "source", "actor", "evidence_id", "amount_minor"}
BENCHMARK_BUDGET = AgentBudget(max_steps=4, timeout_seconds=30.0, max_evidence_items=256)
ORCHESTRATOR = AgentOrchestrator(budget=BENCHMARK_BUDGET)


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def jsonl(path):
    with Path(path).open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def check(condition, message):
    if not condition:
        raise ValueError(message)


def validate_records(records, collection, header):
    check(isinstance(records, list) and len(records) <= 64, "oversized case")
    for row in records:
        check(isinstance(row, dict) and set(row) <= ALLOWED[collection], "unexpected source field")
        check(all(row.get(k) == header[k] for k in ("profile", "merchant_id")), "foreign scope")
        if collection == "obligations":
            check(
                all(isinstance(r, dict) and set(r) <= REV_FIELDS for r in row["revisions"]),
                "unexpected revision field",
            )
        for field in ("title", "comment", "description"):
            if field in row:
                check(isinstance(row[field], str) and len(row[field]) <= 2048, "invalid source text")


def validate(case):
    check(set(case) == {"case_id", "initial", "reads", "focus"}, "case file may contain only raw inputs")
    check(isinstance(case["case_id"], str) and 0 < len(case["case_id"]) <= 128, "invalid case ID")
    check(len(encode(case).encode()) <= 120_000, "oversized case")
    snap = case["initial"]
    check(set(snap) == {"profile", "merchant_id", "mode", "as_of", "coverage", *ALLOWED}, "unexpected snapshot field")
    check(snap["mode"] in {"FIXTURE", "MOCK"}, "benchmark accepts synthetic inputs only")
    check(set(snap["coverage"]) == {flag for _, flag in READS.values()}, "unexpected coverage field")
    check(set(case["focus"]) in ({"entity_id", "stage"}, {"payment_id"}), "invalid focus")
    check(all(isinstance(v, str) and 0 < len(v) <= 100 for v in case["focus"].values()), "invalid focus value")
    check(set(case["reads"]) <= set(READS), "unknown read")
    for field in ALLOWED:
        validate_records(snap[field], field, snap)
    final = deepcopy(snap)
    for read, patch in case["reads"].items():
        field, flag = READS[read]
        check(set(patch) == {field, flag} and type(patch[flag]) is bool, "invalid source-read fields")
        validate_records(patch[field], field, snap)
        apply(final, read, patch)
    reconcile(snap)
    reconcile(final)


def rules(snapshot, focus):
    data_source = ProgressiveCardDataSource(snapshot, {}, AgentFocus.from_dict(focus))
    item = find_focused_item(reconcile_snapshot(data_source.current_snapshot()), data_source)
    return deterministic_benchmark_proposal(item)


async def trial(case, mode, provider):
    check(mode in {"A", "B", "C"}, "invalid trial mode")
    if mode in {"B", "C"}:
        check(provider is not None, "a model is required for B and C")
    data_source = ProgressiveCardDataSource(
        case["initial"],
        case["reads"],
        AgentFocus.from_dict(case["focus"]),
    )
    result = await ORCHESTRATOR.run(
        data_source,
        provider=None if mode == "A" else provider,
        single_pass=(mode == "B"),
        proposal_style="benchmark",
        budget=BENCHMARK_BUDGET,
    )
    return result.to_eval_row(case["case_id"], mode)


def open_cases():
    from evaluations.open_regression import card

    records = []
    rng = random.Random(111)
    for i in range(1, 11):
        initial = card(i, rng)
        focus = {k: initial["obligations"][0][k] for k in ("entity_id", "stage")}
        if i == 10:
            focus = {"payment_id": next(p["id"] for p in initial["payments"] if not p["entity_id"])}
        reads = {}
        for name, (field, flag) in READS.items():
            source = deepcopy(initial[field])
            reads[name] = {field: source, flag: initial["coverage"][flag]}
            initial["coverage"][flag] = False
            if field == "obligations":
                # Initial business cards show earliest known quote, not the hidden signed revision.
                initial[field] = [{**ob, "revisions": ob["revisions"][:1]} for ob in source]
            else:
                initial[field] = []
        records.append({"case_id": f"K{i}", "focus": focus, "initial": initial, "reads": reads})
    return records


async def benchmark(cases, modes, seeds, provider=None, *, suite):
    ids = set()
    for case in cases:
        validate(case)
        check(case["case_id"] not in ids, "duplicate case ID")
        ids.add(case["case_id"])
    check(ids, "empty suite")
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parents[1],
    ).stdout.strip()
    check(len(seeds) == len(set(seeds)) and len(modes) == len(set(modes)), "duplicate trial configuration")
    runs = []
    for seed in seeds:
        order = list(cases)
        random.Random(seed).shuffle(order)
        for case in order:
            for mode in modes:
                row = await trial(case, mode, provider)
                row["seed"] = seed
                runs.append(row)
    return {
        "suite": suite,
        "code_sha": sha,
        "harness_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "prompt_sha256": digest({"system": SYSTEM, "resolution": RESOLUTION}),
        "input_sha256": digest(cases),
        "provider": getattr(provider, "name", None),
        "step_cap": BENCHMARK_BUDGET.max_steps,
        "timeout_seconds": int(BENCHMARK_BUDGET.timeout_seconds),
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--open", action="store_true")
    source.add_argument("--inputs", help="External assessor's synthetic input JSONL; no answer fields")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seeds", type=int, nargs="+", default=[17, 23, 41])
    parser.add_argument("--modes", nargs="+", choices=list("ABC"), default=["A"])
    parser.add_argument(
        "--allow-model-data",
        action="store_true",
        help="Use explicitly authorized provider/budget and send these synthetic inputs",
    )
    args = parser.parse_args()
    provider = None
    if any(x in {"B", "C"} for x in args.modes):
        check(args.allow_model_data, "model egress requires explicit authorization")
        from backend.app.infrastructure.llm.providers import authorized_model

        provider = authorized_model()
        check(provider is not None, "authorized model configuration required")
    check(not args.output.exists(), "output must be a new file")
    cases = open_cases() if args.open else jsonl(args.inputs)
    result = asyncio.run(
        benchmark(
            cases,
            args.modes,
            args.seeds,
            provider,
            suite="open-K1-K10" if args.open else "external-synthetic",
        )
    )
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
        f.write("\n")


if __name__ == "__main__":
    main()
