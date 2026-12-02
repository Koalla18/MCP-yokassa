"""Infrastructure adapter tests: budget ledger, LLM provider reserve, MCP error preservation, live gateway recovery."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import os
import stat
from types import SimpleNamespace

import httpx
import mcp
import mcp.client.streamable_http as streamable_http
import pytest

from backend.app.application.ports import ModelError
from backend.app.domain.models import RecoveryAction
from backend.app.infrastructure.clock import FrozenClock
from backend.app.infrastructure.config import AppSettings, TestShopSettings
from backend.app.infrastructure.llm.budget import SqliteBudgetLedger
from backend.app.infrastructure.llm.providers import TimewebProvider
from backend.app.infrastructure.persistence.repositories import SqliteUnitOfWorkFactory
from backend.app.infrastructure.persistence.sqlite import migrate_database
from backend.app.infrastructure.yookassa import mcp_client
from backend.app.infrastructure.yookassa.live_gateway import YooKassaPaymentGateway, correlation_marker
from backend.app.infrastructure.yookassa.mcp_client import GatewayError, yookassa_session


def _shop_settings() -> TestShopSettings:
    return TestShopSettings(
        profile="studio",
        shop_id="500001",
        history_start="2026-12-01T00:00:00Z",
        operator_password="very-strong-test-password",
        writes_enabled=True,
    )


def _sample_action(
    action_id: str = "act_abc123",
    provider_id: str | None = None,
    status: str = "uncertain",
) -> RecoveryAction:
    return RecoveryAction(
        id=action_id,
        profile="studio",
        case_id="case-1",
        entity_id="ORD-1",
        stage="full",
        revision=1,
        amount_minor=50000,
        currency="RUB",
        merchant_id="500001",
        policy_version=1,
        fingerprint="fp-1",
        principal="operator",
        created_at="2026-12-02T10:00:00Z",
        expires=1796200000.0,
        status=status,
        provider_id=provider_id,
    )


def test_budget_ledger_file_mode_wal_and_non_negative_release(tmp_path):
    db_path = tmp_path / "budget.sqlite3"
    ledger = SqliteBudgetLedger(db_path, "alloc-1", 100_000, currency="RUB")
    ledger.debit(40_000)
    assert ledger.spent() == 40_000
    assert ledger.remaining() == 60_000

    # Release more than spent must clamp to 0, never negative
    ledger.release(90_000)
    assert ledger.spent() == 0
    assert ledger.remaining() == 100_000

    if os.name != "nt":
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    ledger.debit(100_000)
    with pytest.raises(ModelError, match="budget_exhausted"):
        ledger.debit(1)


def test_timeweb_request_bound_reserve_holds_on_failure_and_accepts_overhead_tokens(tmp_path):
    messages = [{"role": "system", "content": "test"}, {"role": "user", "content": "{}"}]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "propose_resolution",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    probe_ledger = SqliteBudgetLedger(tmp_path / "probe.sqlite3", "p", 50_000_000, currency="RUB")
    probe = TimewebProvider(
        model="deepseek/deepseek-v4.1-flash",
        api_key="tok",
        ledger=probe_ledger,
        input_rate="40.5",
        output_rate="162",
        context_limit=1_048_576,
    )
    in_ceil, out_ceil, reserve = probe.estimate_request_ceiling(probe._body(messages, tools))
    # Request-bound ceiling must be orders of magnitude smaller than the old 1M-token (42.55 RUB) ceiling
    assert in_ceil < 5_000
    assert out_ceil == 640
    assert reserve < 1_000_000  # < 1 RUB

    # Failure holds the reserve so a tight budget of 1.5x reserve blocks the second call
    tight_ledger = SqliteBudgetLedger(tmp_path / "tight.sqlite3", "t", int(reserve * 1.5), currency="RUB")
    failing_provider = TimewebProvider(
        model="deepseek/deepseek-v4.1-flash",
        api_key="tok",
        ledger=tight_ledger,
        input_rate="40.5",
        output_rate="162",
        context_limit=1_048_576,
        transport=httpx.MockTransport(lambda req: httpx.Response(503, text="unavailable")),
    )
    with pytest.raises(ModelError, match="model_response_unavailable"):
        asyncio.run(failing_provider.complete(messages, tools))
    assert tight_ledger.spent() == reserve
    with pytest.raises(ModelError, match="budget_exhausted"):
        asyncio.run(failing_provider.complete(messages, tools))

    # Completion tokens slightly above 512 (e.g. 540 due to tool-call framing) must still reconcile cleanly
    def ok_handler(request):
        return httpx.Response(
            200,
            json={
                "model": "deepseek/deepseek-v4.1-flash",
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {"name": "propose_resolution", "arguments": "{}"},
                                }
                            ]
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 540},
            },
        )

    ok_ledger = SqliteBudgetLedger(tmp_path / "ok.sqlite3", "ok", 5_000_000, currency="RUB")
    ok_provider = TimewebProvider(
        model="deepseek/deepseek-v4.1-flash",
        api_key="tok",
        ledger=ok_ledger,
        input_rate="40.5",
        output_rate="162",
        context_limit=1_048_576,
        transport=httpx.MockTransport(ok_handler),
    )
    turn = asyncio.run(ok_provider.complete(messages, tools))
    assert turn.input_tokens == 120
    assert turn.output_tokens == 540
    assert turn.estimated_microrub is not None
    assert ok_ledger.spent() == turn.estimated_microrub


def test_yookassa_session_preserves_gateway_error_from_discover(monkeypatch):
    class DuplicateToolSession:
        async def initialize(self):
            return None

        async def list_tools(self, *args, **kwargs):
            tool = SimpleNamespace(name="get_payments_list", inputSchema={"type": "object", "properties": {}})
            return SimpleNamespace(tools=[tool, tool], nextCursor=None)

    @asynccontextmanager
    async def fake_transport(url, http_client=None):
        yield (None, None, None)

    @asynccontextmanager
    async def fake_client_session(read_stream, write_stream, **kwargs):
        yield DuplicateToolSession()

    monkeypatch.setattr(mcp_client, "read_mcp_env_authorization", lambda shop: ("tok-1", False))
    monkeypatch.setattr(streamable_http, "streamable_http_client", fake_transport)
    monkeypatch.setattr(mcp, "ClientSession", fake_client_session)

    async def _run():
        async with yookassa_session("500001"):
            pass

    with pytest.raises(GatewayError, match="^duplicate_tool$"):
        asyncio.run(_run())


def test_live_gateway_read_payment_recovers_confirmation_url_and_detects_ambiguity(tmp_path):
    db_path = tmp_path / "live.sqlite3"
    settings = _shop_settings()
    migrate_database(
        db_path,
        {"studio": "Студия"},
        lambda p: settings.seed(p, "2026-12-02T10:00:00Z"),
    )
    uow_factory = SqliteUnitOfWorkFactory(db_path)
    clock = FrozenClock(datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC))
    action = _sample_action(action_id="act_rec1", provider_id=None)
    marker = correlation_marker(action.id)

    class FakeSession:
        def __init__(self, history, detail):
            self._history = history
            self._detail = detail
            self.schemas = {}

        async def payments(self, start, end):
            return self._history

        async def payment(self, pid):
            return self._detail

        async def create_claimed(self, claim):
            return {
                "id": "pay-created",
                "status": "pending",
                "amount_minor": claim.amount_minor,
                "currency": claim.currency,
                "confirmation_url": "https://yookassa.ru/checkout/pay-created",
            }

    def factory(history, detail):
        @asynccontextmanager
        async def _open(shop):
            yield FakeSession(history, detail)

        return _open

    # 1 match -> recovers provider_id + confirmation_url
    gw_ok = YooKassaPaymentGateway(
        uow_factory,
        settings,
        session_factory=factory(
            [{"id": "pay-77", "correlation": marker}],
            {
                "id": "pay-77",
                "status": "pending",
                "amount_minor": 50000,
                "currency": "RUB",
                "correlation": marker,
                "confirmation_url": "https://yookassa.ru/checkout/pay-77",
            },
        ),
        clock=clock,
    )
    observed = asyncio.run(gw_ok.read_payment(action))
    assert observed is not None
    assert observed.id == "pay-77"
    assert observed.confirmation_url == "https://yookassa.ru/checkout/pay-77"

    # 0 matches -> None
    gw_none = YooKassaPaymentGateway(uow_factory, settings, session_factory=factory([], {}), clock=clock)
    assert asyncio.run(gw_none.read_payment(action)) is None

    # 2 matches -> ambiguous -> None
    gw_dup = YooKassaPaymentGateway(
        uow_factory,
        settings,
        session_factory=factory(
            [{"id": "pay-1", "correlation": marker}, {"id": "pay-2", "correlation": marker}],
            {},
        ),
        clock=clock,
    )
    assert asyncio.run(gw_dup.read_payment(action)) is None

    # Correlation mismatch -> GatewayError("identity_mismatch")
    gw_bad = YooKassaPaymentGateway(
        uow_factory,
        settings,
        session_factory=factory(
            [],
            {
                "id": "pay-99",
                "status": "pending",
                "amount_minor": 50000,
                "currency": "RUB",
                "correlation": "ops-someone-else",
            },
        ),
        clock=clock,
    )
    with pytest.raises(GatewayError, match="^identity_mismatch$"):
        asyncio.run(gw_bad.read_payment(_sample_action(action_id="act_rec1", provider_id="pay-99")))

    # create_payment returns confirmation_url without writing to DB
    created = asyncio.run(gw_ok.create_payment(action))
    assert created.id == "pay-created"
    assert created.confirmation_url == "https://yookassa.ru/checkout/pay-created"
    with uow_factory.begin(write=False) as uow:
        assert uow.actions.list_for_profile("studio") == []


def test_action_repository_updates_and_clears_confirmation_url(tmp_path):
    db_path = tmp_path / "repo.sqlite3"
    settings = _shop_settings()
    migrate_database(
        db_path,
        {"studio": "Студия"},
        lambda p: settings.seed(p, "2026-12-02T10:00:00Z"),
    )
    uow_factory = SqliteUnitOfWorkFactory(db_path)
    action = _sample_action(action_id="act_url1", provider_id=None, status="approved")
    with uow_factory.begin(write=True) as uow:
        uow.actions.create(action)
        uow.actions.mark_verified(
            "act_url1",
            status="pending",
            provider_id="pay-u1",
            verified_at="2026-12-02T10:00:00Z",
            confirmation_url="https://yookassa.ru/checkout/pay-u1",
        )
        pending = uow.actions.get("studio", "act_url1")
        assert pending.provider_id == "pay-u1"
        assert pending.confirmation_url == "https://yookassa.ru/checkout/pay-u1"

        # Terminal state clears confirmation_url automatically
        uow.actions.mark_verified(
            "act_url1",
            status="succeeded",
            provider_id="pay-u1",
            verified_at="2026-12-02T10:05:00Z",
            confirmation_url="https://yookassa.ru/checkout/pay-u1",
        )
        done = uow.actions.get("studio", "act_url1")
        assert done.status == "succeeded"
        assert done.confirmation_url is None


def test_app_settings_and_frozen_clock():
    settings = AppSettings.from_env(
        db_path="/tmp/custom.sqlite",
        monitoring_enabled=False,
        env={},
    )
    assert settings.db_path == "/tmp/custom.sqlite"
    assert settings.test_shop is None
    assert settings.model is None
    assert settings.monitoring_enabled is False
    assert set(settings.profiles) == {"studio", "workshop"}

    with pytest.raises(ValueError, match="Missing required LIVE_TEST setting"):
        AppSettings.from_env(env={"PAYMENTOPS_SOURCE": "LIVE_TEST"})

    clock = FrozenClock(datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC))
    assert clock.utc_iso() == "2026-12-02T12:00:00.000000+00:00"
    clock.advance(seconds=60)
    assert clock.utc_iso() == "2026-12-02T12:01:00.000000+00:00"
