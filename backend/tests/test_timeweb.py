"""Timeweb AI Gateway wire contract, opt-in and native currency across the operator API on PostgreSQL."""

import json

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import text

from backend.app.application.ports import ModelError
from backend.app.infrastructure.clock import SystemClock
from backend.app.infrastructure.llm.budget import PostgresBudgetLedger
from backend.app.infrastructure.llm.providers import authorized_model
from backend.app.main import create_app

MODEL = "deepseek/deepseek-flash"  # An example of a namespaced ID supplied by the operator.
ROOT = "/api/workspace/studio"
PATH = ROOT + "/cases/ob:BR-1042:full/investigate"


@pytest.fixture
def config(monkeypatch, request):
    db_url = request.getfixturevalue("pg_database_url") if "pg_database_url" in request.fixturenames else "postgresql+psycopg://paymentops:paymentops@127.0.0.1:54329/paymentops_test"
    settings = {
        "DATABASE_URL": db_url,
        "PAYMENTOPS_AI_PROVIDER": "timeweb",
        "PAYMENTOPS_ALLOW_PAID_AI": "1",
        "TIMEWEB_AI_TOKEN": "synthetic-gateway-key",
        "TIMEWEB_MODEL": MODEL,
        "PAYMENTOPS_AI_ALLOCATION": "pilot",
        "PAYMENTOPS_AI_LIMIT_RUB": "50",
    }
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    for name in (
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "PAYMENTOPS_AI_DATABASE_URL",
        "PAYMENTOPS_AI_LIMIT_MICROUSD",
        "PAYMENTOPS_AI_INPUT_RUB_PER_MTOK",
        "PAYMENTOPS_AI_OUTPUT_RUB_PER_MTOK",
    ):
        monkeypatch.delenv(name, raising=False)
    return settings


@pytest.mark.integration
@pytest.mark.postgres
def test_timeweb_tool_round_trip_and_mixed_currency_history(pg_database_url, pg_engine, config):
    provider = authorized_model()
    assert provider is not None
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
    with TestClient(create_app(pg_database_url, model=provider, monitoring=False), base_url="http://localhost") as client:
        initial = client.get(ROOT).json()
        assert initial["mode"] == "FIXTURE"
        assert any("TIMEWEB" in item["detail"] for item in initial["integrations"])
        client.headers["X-CSRF-Token"] = initial["csrf_token"]
        with pg_engine.begin() as conn:
            legacy = {"usage": {"estimated_microusd": 99, "calls": 1}}
            conn.execute(
                text(
                    """INSERT INTO investigations
                       (profile, case_id, at, mode, billing_currency, model_calls, estimated_microusd, result_json)
                       VALUES (:profile, :case_id, :at, 'LLM', NULL, 1, 99, CAST(:res AS jsonb))"""
                ),
                {"profile": "studio", "case_id": "previous", "at": SystemClock().utc_iso(), "res": json.dumps(legacy)},
            )
        result = client.post(PATH, json={}).json()
        latest = result["investigations"][0]
        assert latest["failure"] is None and seen == ["user", "tool"]
        assert latest["usage"]["estimated_microrub"] == 113400
        assert latest["usage"]["estimated_microusd"] is None
        assert result["metrics"]["model_cost_by_currency"] == {"USD": 99, "RUB": 113400}
        assert result["actions"] == []
    with pg_engine.connect() as conn:
        rows = conn.execute(text("SELECT allocation, used_micro FROM llm_budget_allocations")).fetchall()
        assert rows == [("RUB:pilot", 113400)]
    PostgresBudgetLedger(pg_engine, "pilot", 1).debit(1)


@pytest.mark.integration
@pytest.mark.postgres
def test_timeweb_missing_tool_call_retains_ruble_reserve(pg_database_url, config, monkeypatch):
    # Request-bound reserve for this small payload is ~0.25 RUB, so 0.40 RUB allows 1 call and blocks the 2nd.
    monkeypatch.setenv("PAYMENTOPS_AI_LIMIT_RUB", "0.40")
    provider = authorized_model()
    assert provider is not None

    def plain_text(request):
        return httpx.Response(200, json={"model": MODEL, "choices": [{"message": {"content": "private-text"}}]})

    provider._transport = httpx.MockTransport(plain_text)
    with TestClient(create_app(pg_database_url, model=provider, monitoring=False), base_url="http://localhost") as client:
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
