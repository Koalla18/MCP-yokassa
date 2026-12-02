import asyncio
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace as NS

import pytest
from backend.app.domain.models import ClaimedPayment
from backend.app.infrastructure.yookassa.mcp_client import (
    ExecutionUncertain,
    Gateway,
    GatewayError,
    yookassa_session,
)

START, END = "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"
AMOUNT = {"value": "69.00", "currency": "RUB"}
CORRELATION = "ops-" + "f" * 32
RECORD = {"id": "fixture-1", "status": "pending", "amount": AMOUNT, "description": CORRELATION}
SCHEMAS = {
    "get_payments_list": ("created_at_gte", "created_at_lte", "limit", "next_cursor"),
    "get_payment": ("id",), "get_refunds_list": ("created_at_gte", "created_at_lte", "limit", "next_cursor"),
    "get_refund": ("id",), "create_payment": ("amount", "description"),
}


class Session:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    async def list_tools(self, *, cursor):
        def tool(n):
            return NS(name=n, inputSchema={"type": "object", "properties": {k: {} for k in SCHEMAS[n]}})

        return NS(tools=[tool(n) for n in SCHEMAS], nextCursor=None)

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        item = next(self.responses)
        if isinstance(item, Exception):
            raise item
        return NS(isError=False, structuredContent=None, content=[NS(type="text", text=json.dumps(item))])


def test_complete_window_then_independent_reads():
    async def scenario():
        session = Session([{"items": [RECORD], "next_cursor": "opaque"}, {"items": []}, RECORD,
                           {"items": [{**RECORD, "payment_id": "original"}]}, {**RECORD, "payment_id": "original"}])
        gate = Gateway(session, "shop")
        assert "get_payment" in await gate.discover()
        history = await gate.payments(START, END)
        assert history[0]["amount_minor"] == 6900
        assert (await gate.payment(history[0]["id"]))["status"] == "pending"
        assert (await gate.refunds(START, END))[0]["payment_id"] == "original"
        assert (await gate.refund(RECORD["id"]))["payment_id"] == "original"
        assert session.calls[1][1] == {**session.calls[0][1], "next_cursor": "opaque"}
        assert session.calls[2] == ("get_payment", {"id": RECORD["id"]})
    asyncio.run(scenario())


@pytest.mark.parametrize("bad,code", [
    ({"status": "future_state"}, "unknown_status"), ({"amount": {"value": "0.001", "currency": "RUB"}}, "invalid_amount"),
    ({"id": "wrong"}, "identity_mismatch"), ({"test": False}, "shop_mode_mismatch"),
    ({"confirmation_url": "https://yoomoney.ru.bad/link"}, "invalid_confirmation_origin"),
])
def test_provider_records_fail_closed(bad, code):
    async def scenario():
        gate = Gateway(Session([{**RECORD, **bad}]), "shop")
        await gate.discover()
        with pytest.raises(GatewayError, match=code):
            await gate.payment(RECORD["id"])
    asyncio.run(scenario())


def test_schema_and_cursors_block_partial_histories():
    async def scenario():
        gate = Gateway(Session([{"items": [], "next_cursor": "repeat"}] * 2), "shop")
        await gate.discover()
        with pytest.raises(GatewayError, match="incomplete_history"):
            await gate.payments(START, END)
        gate.schemas["get_payment"]["required"] = ["gateway_id"]
        with pytest.raises(GatewayError, match="schema_mismatch"):
            await gate.payment("id")
    asyncio.run(scenario())


def test_disabled_and_expired_claims_do_not_send():
    async def scenario():
        session = Session([])
        claim = ClaimedPayment("s", CORRELATION, 6900, "RUB", datetime.now(UTC))
        gate = Gateway(session, "s")
        await gate.discover()
        with pytest.raises(GatewayError, match="write_scope_denied"):
            await gate.create_claimed(claim)
        gate = Gateway(session, "s", write_enabled=True)
        await gate.discover()
        with pytest.raises(GatewayError, match="approval_expired"):
            await gate.create_claimed(claim)
        assert not session.calls
    asyncio.run(scenario())


@pytest.mark.parametrize("raw", [TimeoutError("private transport data"), {**RECORD, "description": "wrong"}, {}])
def test_dispatch_uncertain_once(raw):
    async def scenario():
        session = Session([raw])
        gate = Gateway(session, "shop", write_enabled=True)
        await gate.discover()
        claim = ClaimedPayment("shop", CORRELATION, 6900, "RUB", datetime.now(UTC) + timedelta(minutes=1))
        with pytest.raises(ExecutionUncertain, match="^execution_uncertain$"):
            await gate.create_claimed(claim)
        assert session.calls == [("create_payment", {"description": CORRELATION, "amount": AMOUNT})]
    asyncio.run(scenario())


def test_create_and_independent_lookup():
    async def scenario():
        session = Session([RECORD, {**RECORD, "status": "succeeded"}])
        gate = Gateway(session, "shop", write_enabled=True)
        await gate.discover()
        claim = ClaimedPayment("shop", CORRELATION, 6900, "RUB", datetime.now(UTC) + timedelta(minutes=1))
        sent = await gate.create_claimed(claim)
        assert sent["status"] == "pending"
        assert (await gate.payment(sent["id"]))["status"] == "succeeded"
    asyncio.run(scenario())


def test_unconfigured_session_fails_before_secret_read(monkeypatch):
    monkeypatch.delenv("PAYMENTOPS_TEST_READS", raising=False)
    async def scenario():
        with pytest.raises(GatewayError, match="test_shop_not_authorized"):
            async with yookassa_session("shop"):
                pytest.fail("opened unauthorized session")
    asyncio.run(scenario())


def test_official_sdk_local_wire_contract():
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session
    from pydantic import BaseModel

    class Payment(BaseModel):
        id: str
        status: str
        amount: dict[str, str]

    server = FastMCP("synthetic-test")

    @server.tool()
    def get_payment(id: str) -> Payment:
        return Payment(id=id, status="pending", amount=AMOUNT)

    async def scenario():
        async with create_connected_server_and_client_session(server) as session:
            gate = Gateway(session, "local")
            await gate.discover()
            assert (await gate.payment("synthetic"))["amount_minor"] == 6900
    asyncio.run(scenario())
