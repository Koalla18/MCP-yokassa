"""Headless Application Use Cases, MonitoringWorker, CLI, and P0-3 confirmation_url recovery tests on PostgreSQL."""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json

import pytest

from backend.app.application.dto import (
    ApproveActionCommand,
    ExecuteActionCommand,
    ImportBusinessDataCommand,
    ImportObligationRow,
    UpdatePolicyCommand,
)
from backend.app.bootstrap.container import AppContainer
from backend.app.bootstrap.worker import MonitoringWorker
from backend.app.infrastructure.clock import FrozenClock
from backend.app.infrastructure.config import AppSettings, TestShopSettings
from backend.app.infrastructure.yookassa.live_gateway import YooKassaPaymentGateway
from backend.app.presentation.cli import main as cli_main

pytestmark = [pytest.mark.application, pytest.mark.postgres]


def test_headless_full_recovery_lifecycle_without_fastapi(pg_database_url):
    clock = FrozenClock(datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC))
    container = AppContainer.build(database_url=pg_database_url, monitoring=False, clock=clock, env={})
    try:
        container.startup()

        overview = container.get_overview.execute("studio")
        br1042 = next(c for c in overview["cases"] if c["id"] == "ob:BR-1042:full")
        assert br1042["capabilities"] == {"can_approve": True, "can_investigate": True, "reason": None}

        inv = asyncio.run(container.investigate_incident.execute("studio", "ob:BR-1042:full"))
        assert inv["mode"] == "RULES"
        assert inv["investigation"]["proposed_action"] == "request_payment_approval"

        action_id = asyncio.run(
            container.approve_action.execute(
                ApproveActionCommand(
                    profile="studio",
                    case_id="ob:BR-1042:full",
                    revision=2,
                    amount_minor=690000,
                    currency="RUB",
                    principal="headless-operator",
                )
            )
        )
        asyncio.run(
            container.execute_action.execute(
                ExecuteActionCommand(profile="studio", action_id=action_id, principal="headless-operator")
            )
        )
        mid = container.get_overview.execute("studio")
        act = mid["actions"][0]
        assert act["status"] == "pending"
        assert act["capabilities"] == {"execute": False, "reject": False, "verify": True, "settle": True}

        asyncio.run(container.settle_fixture_payment.execute("studio", action_id))
        # Verify via MonitoringWorker polling instead of direct HTTP call!
        worker = MonitoringWorker(container, interval_seconds=1.0)
        processed = asyncio.run(worker.tick_once())
        assert processed == 2  # studio + workshop

        after = container.get_overview.execute("studio")
        assert after["metrics"]["recovered_minor"] == 690000
        assert after["actions"][0]["status"] == "succeeded"
        assert after["actions"][0]["capabilities"]["verify"] is False

        # Switch workshop to monitor mode and verify MonitoringWorker runs automatic scan
        container.update_policy.execute(UpdatePolicyCommand(profile="workshop", mode="monitor", limit_minor=5000000))
        asyncio.run(worker.tick_once())
        ws_after = container.get_overview.execute("workshop")
        assert ws_after["scanned_at"] is not None
        assert any(ev["kind"] == "scan" and "Мониторинг" in ev["message"] for ev in ws_after["activity"])
    finally:
        container.shutdown()


def test_p0_3_verify_recovers_confirmation_url_after_uncertain_live_dispatch(pg_database_url):
    """If live MCP create_payment times out after creating a payment, verify recovers provider_id AND confirmation_url."""
    clock = FrozenClock(datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC))
    shop = TestShopSettings(
        profile="studio",
        shop_id="500001",
        history_start="2026-12-01T00:00:00Z",
        operator_password="very-strong-password-123",
        writes_enabled=True,
    )
    records: list[dict] = []

    class DropReplyAfterCreateSession:
        schemas = dict.fromkeys(["get_payment", "get_payments_list", "get_refunds_list", "create_payment"])

        async def payments(self, start, end):
            return list(records)

        async def refunds(self, start, end):
            return []

        async def payment(self, pid):
            return next(r for r in records if r["id"] == pid)

        async def create_claimed(self, claim):
            records.append(
                {
                    "id": "yk-lost-reply-1",
                    "status": "pending",
                    "amount_minor": claim.amount_minor,
                    "currency": claim.currency,
                    "correlation": claim.correlation,
                    "confirmation_url": "https://yookassa.ru/checkout/recovered-link",
                }
            )
            raise TimeoutError("simulated network drop after provider created payment")

    @asynccontextmanager
    async def session_factory(shop_id):
        yield DropReplyAfterCreateSession()

    settings = AppSettings(database_url=pg_database_url, test_shop=shop, monitoring_enabled=False)
    container = AppContainer(
        settings,
        clock=clock,
        gateway_factory=lambda uow: YooKassaPaymentGateway(
            uow,
            shop,
            session_factory=session_factory,
            clock=clock,
            writes_check=lambda: True,
        ),
    )
    try:
        container.startup()
        container.import_business_data.execute(
            ImportBusinessDataCommand(
                profile="studio",
                rows=(
                    ImportObligationRow(
                        entity_id="REC-1",
                        title="Восстановление ссылки",
                        stage="full",
                        amount_minor=15000,
                        currency="RUB",
                        due_at=datetime(2026, 12, 2, 9, 0, 0, tzinfo=UTC),
                        earliest_payment_at=datetime(2026, 12, 1, 1, 0, 0, tzinfo=UTC),
                        revision=1,
                    ),
                ),
                principal="op-1",
            )
        )
        container.update_policy.execute(UpdatePolicyCommand(profile="studio", mode="assisted", limit_minor=50000))

        action_id = asyncio.run(
            container.approve_action.execute(
                ApproveActionCommand(
                    profile="studio",
                    case_id="ob:REC-1:full",
                    revision=1,
                    amount_minor=15000,
                    currency="RUB",
                    principal="op-1",
                )
            )
        )
        asyncio.run(
            container.execute_action.execute(
                ExecuteActionCommand(profile="studio", action_id=action_id, principal="op-1")
            )
        )
        uncertain = container.get_overview.execute("studio")["actions"][0]
        assert uncertain["status"] == "uncertain"
        assert uncertain["provider_id"] is None
        assert "confirmation_url" not in uncertain

        # Independent verify recovers BOTH provider_id AND confirmation_url!
        asyncio.run(container.verify_payment.execute("studio", action_id))
        recovered = container.get_overview.execute("studio")["actions"][0]
        assert recovered["status"] == "pending"
        assert recovered["provider_id"] == "yk-lost-reply-1"
        assert recovered["confirmation_url"] == "https://yookassa.ru/checkout/recovered-link"

        # Once buyer completes payment, verify clears confirmation_url
        records[0]["status"] = "succeeded"
        asyncio.run(container.verify_payment.execute("studio", action_id))
        settled = container.get_overview.execute("studio")["actions"][0]
        assert settled["status"] == "succeeded"
        assert "confirmation_url" not in settled
    finally:
        container.shutdown()


def test_headless_cli_executes_full_workflow(pg_database_url, capsys):
    def run_cli(*args: str) -> dict:
        code = cli_main(["--database-url", pg_database_url, *args])
        assert code == 0
        out = capsys.readouterr().out
        return json.loads(out)

    migrated = run_cli("migrate")
    assert migrated["migrated"] is True

    seeded = run_cli("seed")
    assert seeded["seeded"] is True

    overview = run_cli("overview", "--profile", "studio")
    assert overview["profile"] == "studio"
    assert overview["metrics"]["recoverable_minor"] == 1180000

    scan = run_cli("scan", "--profile", "studio")
    assert scan["obligations_checked"] >= 10

    inv = run_cli("investigate", "--profile", "studio", "--case-id", "ob:BR-1042:full")
    assert inv["mode"] == "RULES"

    approved = run_cli(
        "approve",
        "--profile",
        "studio",
        "--case-id",
        "ob:BR-1042:full",
        "--revision",
        "2",
        "--amount-minor",
        "690000",
    )
    action_id = approved["action_id"]

    executed = run_cli("execute", "--profile", "studio", "--action-id", action_id)
    assert executed["action"]["status"] == "pending"

    settled = run_cli("settle", "--profile", "studio", "--action-id", action_id)
    assert settled["settled"] is True

    verified = run_cli("verify", "--profile", "studio", "--action-id", action_id)
    assert verified["action"]["status"] == "succeeded"
    assert verified["metrics"]["recovered_minor"] == 690000
