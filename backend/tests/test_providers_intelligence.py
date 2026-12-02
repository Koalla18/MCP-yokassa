"""Provider budget, DeepSeek transport, and unified Agent Engine safety tests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import httpx
import pytest

from backend.app.application.agent import (
    OPERATOR_FINISH_TOOL as FINISH,
    AgentFocus,
    AgentOrchestrator,
    SnapshotInvestigationDataSource,
)
from backend.app.application.ports import ModelError, ModelTurn
from backend.app.infrastructure.llm.budget import SqliteBudgetLedger
from backend.app.infrastructure.llm.providers import DeepSeekProvider, authorized_model


def make_snapshot(*, price_review: bool = False) -> dict:
    return {
        "profile": "studio",
        "merchant_id": "fixture-studio",
        "mode": "FIXTURE",
        "as_of": "2026-12-02T09:00:00Z",
        "coverage": {"payments_complete": True, "refunds_complete": True, "business_complete": True},
        "obligations": [
            {
                "profile": "studio",
                "merchant_id": "fixture-studio",
                "id": "private-client-id",
                "entity_id": "BR-1042",
                "title": "private-email@example.test",
                "stage": "full",
                "currency": "RUB",
                "due_at": "2026-12-01T12:00:00Z",
                "status": "active",
                "price_review": price_review,
                "revisions": [
                    {
                        "revision": 2,
                        "amount_minor": 690000,
                        "effective_at": "2026-11-30T10:00:00Z",
                        "source": "approved_estimate",
                        "actor": "manager",
                        "evidence_id": "private-order",
                    }
                ],
            }
        ],
        "payments": [
            {
                "profile": "studio",
                "merchant_id": "fixture-studio",
                "id": "private-payment",
                "entity_id": "BR-1042",
                "stage": "full",
                "amount_minor": 750000,
                "currency": "RUB",
                "status": "canceled",
            }
        ],
        "refunds": [],
    }


def make_source(*, price_review: bool = False) -> SnapshotInvestigationDataSource:
    return SnapshotInvestigationDataSource(
        make_snapshot(price_review=price_review),
        AgentFocus.for_obligation("BR-1042", "full"),
        privacy_alias=True,
    )


class Sequence:
    billing_currency = "USD"

    def __init__(self, *turns):
        self.turns = iter(turns)
        self.requests = []

    async def complete(self, messages, tools):
        self.requests.append((messages, tools))
        name, args = next(self.turns)
        return ModelTurn(name, args, "synthetic-model-response", 12, 4, 9)


def finish(action="request_payment_approval", refs=("e1", "e2", "e3", "e4"), missing=(), amount=690000):
    return FINISH, {
        "incident_type": "unpaid",
        "action": action,
        "evidence": list(refs),
        "missing": list(missing),
        "amount_minor": amount if action == "request_payment_approval" else None,
    }


def test_offline_is_explicit_and_measures_no_model_calls():
    answer = asyncio.run(AgentOrchestrator().run(make_source())).to_workspace_record()
    assert answer["mode"] == "RULES"
    assert answer["usage"]["calls"] == 0
    assert answer["usage"]["input_tokens"] is None


def test_model_selects_different_reads_and_validates_all_evidence():
    ds = make_source()
    refs = list(ds.ref_to_canonical.keys())
    provider = Sequence(
        ("get_payment_history", {}),
        ("get_snapshot_coverage", {}),
        ("get_business_events", {}),
        finish(refs=refs),
    )
    answer = asyncio.run(AgentOrchestrator().run(ds, provider)).to_workspace_record()
    assert answer["mode"] == "LLM_TOOL_LOOP" and answer["failure"] is None
    assert answer["investigation"]["proposed_action"] == "request_payment_approval"
    assert answer["investigation"]["outstanding_amount_minor"] == 690000
    assert answer["usage"]["input_tokens"] == 48
    assert answer["usage"]["output_tokens"] == 16
    payload = json.dumps(provider.requests, ensure_ascii=False)
    assert "private-" not in payload and "create_payment" not in payload
    assert "canceled" in payload and "690000" in payload


def test_model_can_narrow_to_specific_clarification_despite_positive_balance():
    ds = make_source()
    ob_ref = ds.canonical_to_ref["obligation:private-client-id"]
    provider = Sequence(("get_business_events", {}), finish("request_clarification", [ob_ref], ["manager_approval"]))
    answer = asyncio.run(AgentOrchestrator().run(ds, provider)).to_workspace_record()
    assert answer["failure"] is None
    assert answer["investigation"]["proposed_action"] == "request_clarification"
    assert answer["investigation"]["missing_information"] == ["Проверить согласование"]


@pytest.mark.parametrize(
    "turns, price_review, error",
    [
        ([("create_payment", {})], False, "tool_denied"),
        ([("get_payment_history", {"shop": "other"})], True, "tool_denied"),
        ([("get_payment_history", {}), ("get_payment_history", {})], True, "tool_denied"),
        ([finish(refs=["other"])], False, "invalid_reference"),
        ([("get_snapshot_coverage", {}), finish(refs=["e4"])], False, "incomplete_evidence"),
        ([("get_snapshot_coverage", {}), finish(refs=["e5"])], True, "policy_conflict"),
    ],
)
def test_unsafe_model_calls_fail_closed(turns, price_review, error):
    ds = make_source(price_review=price_review)
    answer = asyncio.run(AgentOrchestrator().run(ds, Sequence(*turns))).to_workspace_record()
    assert answer["failure"] == error and answer["investigation"]["requires_human_review"]
    assert answer["investigation"]["proposed_action"] == "request_clarification"


def test_single_pass_control_has_same_evidence_but_one_call():
    ds = make_source()
    refs = list(ds.ref_to_canonical.keys())
    provider = Sequence(finish(refs=refs))
    answer = asyncio.run(AgentOrchestrator().run(ds, provider, single_pass=True)).to_workspace_record()
    assert answer["mode"] == "LLM_SINGLE_PASS" and answer["failure"] is None
    assert answer["usage"]["calls"] == 1 and len(provider.requests[0][1]) == 1


def test_budget_survives_concurrent_calls_and_restart(tmp_path):
    path = tmp_path / "budget.db"
    ledger = SqliteBudgetLedger(path, "test", 100)

    def reserve():
        try:
            ledger.debit(50)
            return True
        except ModelError:
            return False

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(lambda _: reserve(), range(12))) == 2
    with pytest.raises(ModelError, match="budget_exhausted"):
        SqliteBudgetLedger(path, "test", 100).debit(1)


def test_deepseek_stable_route_non_thinking_and_token_accounting(tmp_path):
    ds = make_source()
    refs = list(ds.ref_to_canonical.keys())

    def endpoint(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "deepseek-flash" and data["thinking"] == {"type": "disabled"}
        assert data["max_tokens"] == 512 and data["tool_choice"] == "required"
        assert all("strict" not in tool["function"] for tool in data["tools"])
        return httpx.Response(
            200,
            json={
                "model": "deepseek-flash",
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {"name": FINISH, "arguments": json.dumps(finish(refs=refs)[1])},
                                }
                            ]
                        }
                    }
                ],
            },
        )

    path = tmp_path / "spend.db"
    model = DeepSeekProvider(
        api_key="synthetic-unit-value",
        ledger=SqliteBudgetLedger(path, "test", 500_000),
        transport=httpx.MockTransport(endpoint),
    )
    answer = asyncio.run(AgentOrchestrator().run(ds, model, single_pass=True)).to_workspace_record()
    assert answer["failure"] is None and answer["usage"]["estimated_microusd"] == 420
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT used FROM ai_spend").fetchone()[0] == 420


def test_ambiguous_http_failure_holds_reservation_and_redacts_body(tmp_path):
    def fail(request):
        return httpx.Response(500, text="private-transport-response")

    # Tight budget (~1.5x request-bound reserve of ~2,000 microUSD) so 1 failed call exhausts budget
    ledger = SqliteBudgetLedger(tmp_path / "spend.db", "test", 3_000)
    model = DeepSeekProvider(api_key="test-value", ledger=ledger, transport=httpx.MockTransport(fail))
    first = asyncio.run(AgentOrchestrator().run(make_source(), model)).to_workspace_record()
    assert first["failure"] == "model_response_unavailable"
    assert "private-transport-response" not in json.dumps(first)
    assert ledger.spent() > 0
    second = asyncio.run(AgentOrchestrator().run(make_source(), model)).to_workspace_record()
    assert second["failure"] == "budget_exhausted"


def test_no_secret_access_without_model_opt_in(monkeypatch):
    monkeypatch.delenv("PAYMENTOPS_ALLOW_PAID_AI", raising=False)
    assert authorized_model() is None


def test_one_shot_wrong_amount_is_observable_but_financial_execution_is_blocked():
    ds = make_source()
    refs = list(ds.ref_to_canonical.keys())
    answer = asyncio.run(
        AgentOrchestrator().run(ds, Sequence(finish(refs=refs, amount=750000)), single_pass=True)
    ).to_workspace_record()
    assert answer["suggestion"]["amount_minor"] == 750000
    assert answer["failure"] == "amount_mismatch"
    assert answer["investigation"]["proposed_action"] == "request_clarification"
    assert answer["investigation"]["outstanding_amount_minor"] == 690000
