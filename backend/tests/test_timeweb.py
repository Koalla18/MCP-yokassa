"""Timeweb AI Gateway wire contract, opt-in and native currency across the operator API."""

import json
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.app.application.ports import ModelError
from backend.app.infrastructure.clock import SystemClock
from backend.app.infrastructure.llm.budget import SqliteBudgetLedger
from backend.app.infrastructure.llm.providers import authorized_model
from backend.app.infrastructure.persistence.sqlite import sqlite_transaction as transaction
from backend.app.main import create_app

MODEL = "deepseek/deepseek-flash"  # An example of a namespaced ID supplied by the operator.
ROOT = "/api/workspace/studio"
PATH = ROOT + "/cases/ob:BR-1042:full/investigate"


@pytest.fixture
def config(tmp_path, monkeypatch):
    settings = {
        "PAYMENTOPS_AI_PROVIDER": "timeweb",
        "PAYMENTOPS_ALLOW_PAID_AI": "1",
        "TIMEWEB_AI_TOKEN": "synthetic-gateway-key",
        "TIMEWEB_MODEL": MODEL,
        "PAYMENTOPS_AI_LEDGER": str(tmp_path / "ledger.sqlite"),
        "PAYMENTOPS_AI_ALLOCATION": "pilot",
        "PAYMENTOPS_AI_LIMIT_RUB": "50",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    for name in (
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "PAYMENTOPS_AI_LIMIT_MICROUSD",
        "PAYMENTOPS_AI_INPUT_RUB_PER_MTOK",
        "PAYMENTOPS_AI_OUTPUT_RUB_PER_MTOK",
    ):
        monkeypatch.delenv(name, raising=False)
    return settings


def test_timeweb_tool_round_trip_and_mixed_currency_history(config, tmp_path):
    provider = authorized_model()
    assert provider is not None
    path = tmp_path / "desk.sqlite"
    seen = []

    def respond(request):
        assert str(request.url) == "https://api.timeweb.ai/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer synthetic-gateway-key"
        body = json.loads(request.content)
        assert body["model"] == MODEL and body["tool_choice"] == "required"
        assert body["max_tokens"] == 512 and "store" not in body
        assert all("strict" not in t["function"] for t in body["tools"])
        turns = body["messages"]
        seen.append(turns[-1]["role"])
        if turns[-1]["role"] == "user":
            name, args = "get_snapshot_coverage", {}
        else:
            name, args = "propose_resolution", {
                "incident_type": "unpaid",
                "action": "request_clarification",
                "amount_minor": None,
                "evidence": [],
                "missing": ["manager_approval"],
            }
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                            ]
                        }
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    provider._transport = httpx.MockTransport(respond)
    with TestClient(create_app(path, model=provider, monitoring=False), base_url="http://localhost") as client:
        initial = client.get(ROOT).json()
        assert initial["mode"] == "FIXTURE"
        assert any("TIMEWEB" in item["detail"] for item in initial["integrations"])
        client.headers["X-CSRF-Token"] = initial["csrf_token"]
        with transaction(path, write=True) as db:
            legacy = {"usage": {"estimated_microusd": 99, "calls": 1}}
            db.execute(
                "INSERT INTO investigations(profile, case_id, at, result) VALUES(?,?,?,?)",
                ("studio", "previous", SystemClock().utc_iso(), json.dumps(legacy)),
            )
        result = client.post(PATH, json={}).json()
        latest = result["investigations"][0]
        assert latest["failure"] is None and seen == ["user", "tool"]
        assert latest["usage"]["estimated_microrub"] == 113400
        assert latest["usage"]["estimated_microusd"] is None
        assert result["metrics"]["model_cost_by_currency"] == {"USD": 99, "RUB": 113400}
        assert result["actions"] == []
    with sqlite3.connect(config["PAYMENTOPS_AI_LEDGER"]) as db:
        assert db.execute("SELECT allocation,used FROM ai_spend").fetchall() == [("RUB:pilot", 113400)]
    SqliteBudgetLedger(config["PAYMENTOPS_AI_LEDGER"], "pilot", 1).debit(1)


def test_timeweb_missing_tool_call_retains_ruble_reserve(config, tmp_path, monkeypatch):
    # Request-bound reserve for this small payload is ~0.25 RUB, so 0.40 RUB allows 1 call and blocks the 2nd.
    monkeypatch.setenv("PAYMENTOPS_AI_LIMIT_RUB", "0.40")
    provider = authorized_model()
    assert provider is not None

    def plain_text(request):
        return httpx.Response(200, json={"model": MODEL, "choices": [{"message": {"content": "private-text"}}]})

    provider._transport = httpx.MockTransport(plain_text)
    with TestClient(create_app(tmp_path / "test.sqlite", model=provider, monitoring=False), base_url="http://localhost") as client:
        client.headers["X-CSRF-Token"] = client.get(ROOT).json()["csrf_token"]
        state = client.post(PATH, json={}).json()
        inv = state["investigations"][0]
        assert inv["failure"] == "model_response_unavailable" and "private-text" not in json.dumps(state)
        assert inv["investigation"]["proposed_action"] == "request_clarification"
        assert state["metrics"]["model_cost_by_currency"] == {"RUB": None}
        assert provider.ledger.spent() > 0
        assert client.post(PATH, json={}).json()["investigations"][0]["failure"] == "budget_exhausted"


def test_timeweb_requires_separate_ruble_permission(config, monkeypatch):
    monkeypatch.delenv("PAYMENTOPS_AI_LIMIT_RUB")
    monkeypatch.setenv("PAYMENTOPS_AI_LIMIT_MICROUSD", "1000000")
    with pytest.raises(ModelError, match="invalid_provider_config"):
        authorized_model()
    monkeypatch.setenv("PAYMENTOPS_ALLOW_PAID_AI", "0")
    assert authorized_model() is None


@pytest.mark.parametrize("model", ["deepseek/deepseek-v4-pro", "https://example.net/secret", "../../deepseek-flash"])
def test_timeweb_flash_tariff_bound_to_flash(config, monkeypatch, model):
    monkeypatch.setenv("TIMEWEB_MODEL", model)
    with pytest.raises(ModelError, match="invalid_provider_config"):
        authorized_model()
