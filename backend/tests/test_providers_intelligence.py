import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import httpx
import pytest

from backend.app.providers.intelligence import FINISH, investigate
from backend.app.providers.model import BudgetLedger, DeepSeekProvider, ModelError, Turn, authorized_model


def case(disposition="collect"):
    return {
        "kind": "unpaid", "obligation_id": "private-client-id", "revision": 2, "currency": "RUB",
        "due_minor": 690000, "paid_minor": 0, "balance_minor": 690000, "disposition": disposition,
        "explanation": "Принята смета", "title": "private-email@example.test",
        "evidence": [
            {"id": "estimate:private-order", "label": "Утверждена редакция 2",
             "detail": "690000 мин. ед. RUB · private-email@example.test · 2026-11-30"},
            {"id": "payment:private-payment", "label": "Платёж",
             "detail": "private-payment · 750000 мин. ед. RUB · canceled"},
            {"id": "coverage:snapshot", "label": "fixture", "detail": "Срез 2026-12-02 · полный"},
        ],
    }


class Sequence:
    def __init__(self, *turns):
        self.turns = iter(turns)
        self.requests = []

    async def complete(self, messages, tools):
        self.requests.append((messages, tools))
        name, args = next(self.turns)
        return Turn(name, args, "synthetic-model-response", 12, 4, 9)


def finish(action="request_payment_approval", refs=("e1", "e2", "e3"), missing=(), amount=690000):
    return FINISH, {"incident_type": "unpaid", "action": action, "evidence": list(refs), "missing": list(missing),
                    "amount_minor": amount if action == "request_payment_approval" else None}


def test_offline_is_explicit_and_measures_no_model_calls():
    answer = asyncio.run(investigate(case()))
    assert answer["mode"] == "RULES"
    assert answer["usage"]["calls"] == 0
    assert answer["usage"]["input_tokens"] is None


def test_model_selects_different_reads_and_validates_all_evidence():
    provider = Sequence(("read_payments", {}), ("read_coverage", {}), ("read_obligation", {}), finish())
    answer = asyncio.run(investigate(case(), provider))
    assert answer["mode"] == "LLM_TOOL_LOOP" and answer["failure"] is None
    assert answer["investigation"]["proposed_action"] == "request_payment_approval"
    assert answer["investigation"]["outstanding_amount_minor"] == 690000
    assert answer["usage"]["input_tokens"] == 48
    assert answer["usage"]["output_tokens"] == 16
    payload = json.dumps(provider.requests, ensure_ascii=False)
    assert "private-" not in payload and "create_payment" not in payload
    assert "canceled" in payload and "690000" in payload


def test_model_can_narrow_to_specific_clarification_despite_positive_balance():
    provider = Sequence(("read_obligation", {}), finish("request_clarification", ["e1"], ["manager_approval"]))
    answer = asyncio.run(investigate(case(), provider))
    assert answer["failure"] is None
    assert answer["investigation"]["proposed_action"] == "request_clarification"
    assert answer["investigation"]["missing_information"] == ["Проверить согласование"]


@pytest.mark.parametrize("turns, disposition, error", [
    ([("create_payment", {})], "collect", "tool_denied"),
    ([("read_payments", {"shop": "other"})], "review", "tool_denied"),
    ([("read_payments", {}), ("read_payments", {})], "review", "tool_denied"),
    ([finish(refs=["other"])], "collect", "invalid_reference"),
    ([("read_coverage", {}), finish(refs=["e3"])], "collect", "incomplete_evidence"),
    ([("read_coverage", {}), finish(refs=["e3"])], "review", "policy_conflict"),
])
def test_unsafe_model_calls_fail_closed(turns, disposition, error):
    answer = asyncio.run(investigate(case(disposition), Sequence(*turns)))
    assert answer["failure"] == error and answer["investigation"]["requires_human_review"]
    assert answer["investigation"]["proposed_action"] == "request_clarification"


def test_single_pass_control_has_same_evidence_but_one_call():
    provider = Sequence(finish())
    answer = asyncio.run(investigate(case(), provider, single_pass=True))
    assert answer["mode"] == "LLM_SINGLE_PASS" and answer["failure"] is None
    assert answer["usage"]["calls"] == 1 and len(provider.requests[0][1]) == 1


def test_budget_survives_concurrent_calls_and_restart(tmp_path):
    path = tmp_path / "budget.db"
    ledger = BudgetLedger(path, "test", 100)
    def reserve():
        try:
            ledger.debit(50)
            return True
        except ModelError:
            return False
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(lambda _: reserve(), range(12))) == 2
    with pytest.raises(ModelError, match="budget_exhausted"):
        BudgetLedger(path, "test", 100).debit(1)


def test_deepseek_stable_route_non_thinking_and_token_accounting(tmp_path):
    def endpoint(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        data = json.loads(request.content)
        assert data["model"] == "deepseek-flash" and data["thinking"] == {"type": "disabled"}
        assert data["max_tokens"] == 512 and data["tool_choice"] == "required"
        assert all("strict" not in tool["function"] for tool in data["tools"])
        return httpx.Response(200, json={
            "model": "deepseek-flash", "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            "choices": [{"message": {"tool_calls": [{"type": "function",
                "function": {"name": FINISH, "arguments": json.dumps(finish()[1])}}]}}]})
    path = tmp_path / "spend.db"
    model = DeepSeekProvider(api_key="synthetic-unit-value", ledger=BudgetLedger(path, "test", 500_000),
                             transport=httpx.MockTransport(endpoint))
    answer = asyncio.run(investigate(case(), model, single_pass=True))
    assert answer["failure"] is None and answer["usage"]["estimated_microusd"] == 420
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT used FROM ai_spend").fetchone()[0] == 420


def test_ambiguous_http_failure_holds_reservation_and_redacts_body(tmp_path):
    def fail(request):
        return httpx.Response(500, text="private-transport-response")
    ledger = BudgetLedger(tmp_path / "spend.db", "test", 500_000)
    model = DeepSeekProvider(api_key="test-value", ledger=ledger, transport=httpx.MockTransport(fail))
    first = asyncio.run(investigate(case(), model))
    assert first["failure"] == "model_response_unavailable"
    assert "private-transport-response" not in json.dumps(first)
    second = asyncio.run(investigate(case(), model))
    assert second["failure"] == "budget_exhausted"


def test_no_secret_access_without_model_opt_in(monkeypatch):
    monkeypatch.delenv("PAYMENTOPS_ALLOW_PAID_AI", raising=False)
    assert authorized_model() is None


def test_one_shot_wrong_amount_is_observable_but_financial_execution_is_blocked():
    answer = asyncio.run(investigate(case(), Sequence(finish(amount=750000)), single_pass=True))
    assert answer["suggestion"]["amount_minor"] == 750000
    assert answer["failure"] == "amount_mismatch"
    assert answer["investigation"]["proposed_action"] == "request_clarification"
    assert answer["investigation"]["outstanding_amount_minor"] == 690000
