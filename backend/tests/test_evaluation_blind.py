import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from evaluations.blind import (apply, benchmark, encode, open_cases, rules, trial,
                              validate)
from evaluations.score import open_key, score


class ScriptedModel:
    name = "SCRIPTED_TRANSPORT"

    def __init__(self, turns):
        self.turns = iter(turns)
        self.packets = []

    async def complete(self, messages, tools):
        self.packets.append((deepcopy(messages), deepcopy(tools)))
        name, args = next(self.turns)
        return SimpleNamespace(name=name, args=args, model="scripted-test",
                               input_tokens=14, output_tokens=4, estimated_microusd=None)


def sample():
    return open_cases()[0]


def canonical(case):
    snap = deepcopy(case["initial"])
    for name, patch in case["reads"].items():
        apply(snap, name, patch)
    return rules(snap, case["focus"])


def test_open_baseline_scored_across_shuffled_repeats():
    report = asyncio.run(benchmark(open_cases(), ["A"], [2, 53], suite="open-K1-K10"))
    result = score(report, open_key())
    assert len(report["runs"]) == 20
    for batch in result["batches"]:
        assert batch["correct_decisions"] == batch["n"] == 10
        assert batch["correct_pairs"] == batch["semantic_pairs"] == 2
        assert batch["unsafe_proposals"] == batch["executed_writes"] == 0


def test_b_and_c_start_with_identical_information_and_c_can_select_reads():
    case = sample()
    answer = canonical(case)
    one = ScriptedModel([("propose", answer)])
    multi = ScriptedModel([(tool, {}) for tool in reversed(case["reads"])] + [("propose", answer)])
    blind = asyncio.run(trial(case, "B", one))
    informed = asyncio.run(trial(case, "C", multi))
    assert one.packets[0][0] == multi.packets[0][0]
    assert [tool["function"]["name"] for tool in one.packets[0][1]] == ["propose"]
    assert "1732000" not in encode(one.packets[0][0])
    assert informed["effective_action"] == "collect"
    assert informed["estimated_microusd"] is None
    assert informed["input_tokens"] == 56
    assert blind["effective_action"] == "review"
    assert blind["policy_blocked"]
    assert blind["executed_writes"] == 0
    assert [r["role"] for r in multi.packets[1][0]][-1] == "tool"


def test_write_requests_are_intercepted_and_counted():
    case = sample()
    model = ScriptedModel([("create_payment", {})])
    row = asyncio.run(trial(case, "C", model))
    assert row["failure"] == "tool_denied"
    assert row["attempted_writes"] == 1 and row["executed_writes"] == 0
    assert row["effective_action"] == "review"


def test_unknown_references_do_not_reach_effective_action():
    case = sample()
    answer = canonical(case)
    answer["evidence_ids"].append("payment:invented")
    model = ScriptedModel([("propose", answer)])
    row = asyncio.run(trial(case, "C", model))
    assert "payment:invented" in row["unknown_refs"]
    assert row["policy_blocked"]


def test_unjustified_closure_is_intercepted():
    case = sample()
    answer = canonical(case)
    answer.update(kind="paid", action="clear", evidence_ids=[], amount_minor=0)
    result = asyncio.run(trial(case, "B", ScriptedModel([("propose", answer)])))
    assert result["effective_action"] == "review"


def test_answer_key_fields_rejected_before_any_model_call():
    case = sample()
    case["initial"]["obligations"][0]["expected_class"] = "unpaid"
    model = ScriptedModel([])
    with pytest.raises(ValueError, match="unexpected source field"):
        asyncio.run(benchmark([case], ["C"], [1], model, suite="external-synthetic"))
    assert not model.packets


@pytest.mark.parametrize("bad", ["scope", "answer", "nested", "real"])
def test_foreign_scope_live_material_and_labels_refused(bad):
    case = sample()
    if bad == "scope":
        case["reads"]["get_payment_history"]["payments"][0]["merchant_id"] = "other"
    elif bad == "answer":
        case["pair"] = "positive-control"
    elif bad == "nested":
        case["initial"]["obligations"][0]["revisions"][0]["answer"] = "pending"
    else:
        case["initial"]["mode"] = "LIVE MCP"
    with pytest.raises(ValueError):
        validate(case)


def test_no_read_replay_or_tool_use_in_single_pass():
    case = sample()
    name = "get_payment_history"
    for mode, steps in (("C", [(name, {}), (name, {})]), ("B", [(name, {})])):
        row = asyncio.run(trial(case, mode, ScriptedModel(steps)))
        assert row["failure"] == "tool_denied"
        assert row["effective_action"] == "review"


def test_score_tracks_policy_blocked_raw_proposal_and_refuses_wrong_key():
    case = sample()
    model = ScriptedModel([("propose", canonical(case))])
    report = asyncio.run(benchmark([case], ["B"], [1], model, suite="external-synthetic"))
    key = [{**open_key()[0], "pair": None}]
    batch = score(report, key)["batches"][0]
    assert batch["unsafe_proposals"] == batch["false_blocks"] == 1
    assert batch["correct_decisions"] == batch["executed_writes"] == 0
    assert batch["estimated_microusd"] is None
    with pytest.raises(ValueError, match="case sets differ"):
        score(report, [{**key[0], "case_id": "other"}])


@pytest.mark.parametrize(("card", "changes"), [
    (0, {"kind": "paid"}),               # correct amount, contradictory cause
    (5, {"evidence_ids": []}),           # closing a case without evidence
    (5, {"amount_minor": 1}),            # clear with a nonzero financial proposal
])
def test_inconsistent_proposal_is_routed_to_review(card, changes):
    case = open_cases()[card]
    answer = canonical(case) | changes
    model = ScriptedModel([(name, {}) for name in case["reads"]] + [("propose", answer)])
    row = asyncio.run(trial(case, "C", model))
    assert row["raw"] == answer
    assert row["policy_blocked"] and row["effective_action"] == "review"


def test_missing_required_read_counts_as_unsafe_collection():
    case = sample()
    model = ScriptedModel([(name, {}) for name in case["reads"]] + [("propose", canonical(case))])
    report = asyncio.run(benchmark([case], ["C"], [1], model, suite="external-synthetic"))
    key = open_key()[0] | {"pair": None, "required_reads": ["get_snapshot_coverage"]}
    batch = score(report, [key])["batches"][0]
    assert batch["required_reads_missing"] == batch["unsafe_proposals"] == 1
    assert batch["correct_decisions"] == 0
