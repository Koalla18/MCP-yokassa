"""Infrastructure adapter tests: PostgreSQL repositories, concurrency, Alembic, budget ledger, MCP, live gateway."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
import sqlite3
from types import SimpleNamespace

import httpx
import mcp
import mcp.client.streamable_http as streamable_http
import pytest
from sqlalchemy import text

from backend.app.application.ports import ModelError
from backend.app.domain.errors import ConflictError
from backend.app.domain.models import RecoveryAction
from backend.app.infrastructure.clock import FrozenClock
from backend.app.infrastructure.config import AppSettings, TestShopSettings, normalize_database_url
from backend.app.infrastructure.fixture.sample_data import dataset
from backend.app.infrastructure.llm.budget import InMemoryBudgetLedger, PostgresBudgetLedger
from backend.app.infrastructure.llm.providers import TimewebProvider
from backend.app.infrastructure.persistence.database import (
    get_current_revision,
    get_head_revision,
    run_migrations,
    seed_workspaces,
    verify_schema_current,
)
from backend.app.infrastructure.persistence.repositories import PostgresUnitOfWorkFactory
from backend.app.infrastructure.yookassa import mcp_client
from backend.app.infrastructure.yookassa.live_gateway import YooKassaPaymentGateway, correlation_marker
from backend.app.infrastructure.yookassa.mcp_client import GatewayError, yookassa_session
from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_postgres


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
    entity_id: str = "ORD-1",
) -> RecoveryAction:
    return RecoveryAction(
        id=action_id,
        profile="studio",
        case_id=f"ob:{entity_id}:full",
        entity_id=entity_id,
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


@pytest.mark.infrastructure
@pytest.mark.postgres
def test_postgres_budget_ledger_non_negative_release_and_currency_isolation(pg_engine):
    ledger = PostgresBudgetLedger(pg_engine, "alloc-1", 100_000, currency="RUB")
    ledger.debit(40_000)
    assert ledger.spent() == 40_000
    assert ledger.remaining() == 60_000

    # Release more than spent must clamp to 0, never negative
    ledger.release(90_000)
    assert ledger.spent() == 0
    assert ledger.remaining() == 100_000

    ledger.debit(100_000)
    with pytest.raises(ModelError, match="budget_exhausted"):
        ledger.debit(1)

    # USD allocation with same name is isolated from RUB allocation
    usd_ledger = PostgresBudgetLedger(pg_engine, "alloc-1", 50_000, currency="USD")
    usd_ledger.debit(10_000)
    assert usd_ledger.spent() == 10_000
    assert ledger.spent() == 100_000


@pytest.mark.unit
def test_timeweb_request_bound_reserve_holds_on_failure_and_accepts_overhead_tokens():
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
    probe_ledger = InMemoryBudgetLedger("p", 50_000_000, currency="RUB")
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
    tight_ledger = InMemoryBudgetLedger("t", int(reserve * 1.5), currency="RUB")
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

    ok_ledger = InMemoryBudgetLedger("ok", 5_000_000, currency="RUB")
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


@pytest.mark.unit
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


@pytest.mark.infrastructure
@pytest.mark.postgres
def test_live_gateway_read_payment_recovers_confirmation_url_and_detects_ambiguity(pg_engine):
    settings = _shop_settings()
    seed_workspaces(
        pg_engine,
        {"studio": "Студия"},
        lambda p: settings.seed(p, "2026-12-02T10:00:00Z"),
    )
    uow_factory = PostgresUnitOfWorkFactory(pg_engine)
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


@pytest.mark.infrastructure
@pytest.mark.postgres
def test_action_repository_updates_and_clears_confirmation_url(pg_engine):
    settings = _shop_settings()
    seed_workspaces(
        pg_engine,
        {"studio": "Студия"},
        lambda p: settings.seed(p, "2026-12-02T10:00:00Z"),
    )
    uow_factory = PostgresUnitOfWorkFactory(pg_engine)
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


@pytest.mark.infrastructure
@pytest.mark.postgres
def test_postgres_partial_unique_index_prevents_concurrent_open_actions(pg_engine):
    """PostgreSQL partial unique index guarantees at most one open recovery action per (profile, entity_id)."""
    seed_workspaces(pg_engine, {"studio": "Студия"}, dataset)
    uow_factory = PostgresUnitOfWorkFactory(pg_engine)

    def try_create(idx: int) -> bool:
        try:
            with uow_factory.begin(write=True) as uow:
                uow.actions.create(
                    _sample_action(
                        action_id=f"act_race_{idx}",
                        status="approved",
                        entity_id="BR-1042",
                    )
                )
            return True
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(try_create, range(8)))
    assert sum(results) == 1

    # Once expired, a new action for the same entity becomes allowed again
    with pg_engine.begin() as conn:
        conn.execute(text("UPDATE recovery_actions SET status='expired' WHERE entity_id='BR-1042'"))
    assert try_create(99) is True


@pytest.mark.infrastructure
@pytest.mark.postgres
def test_postgres_advisory_locked_migrations_are_idempotent_under_concurrency(pg_database_url, pg_engine):
    with ThreadPoolExecutor(max_workers=4) as pool:
        revisions = list(pool.map(lambda _: run_migrations(pg_database_url), range(4)))
    head = get_head_revision()
    assert revisions == [head] * 4
    assert get_current_revision(pg_engine) == head
    assert verify_schema_current(pg_engine) == head


@pytest.fixture
def legacy_files(tmp_path):
    legacy_db = tmp_path / "legacy.sqlite"
    budget_db = tmp_path / "legacy-budget.sqlite"
    src_data = dataset("studio")
    with sqlite3.connect(legacy_db) as db:
        db.executescript(
            """
            CREATE TABLE workspaces (
                profile TEXT PRIMARY KEY, source TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'assisted',
                limit_minor INTEGER NOT NULL DEFAULT 5000000, version INTEGER NOT NULL DEFAULT 1, scanned_at TEXT
            );
            CREATE TABLE actions (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, case_id TEXT NOT NULL, entity_id TEXT NOT NULL,
                stage TEXT NOT NULL, revision INTEGER NOT NULL, amount_minor INTEGER NOT NULL,
                currency TEXT NOT NULL, merchant_id TEXT NOT NULL, policy_version INTEGER NOT NULL,
                fingerprint TEXT NOT NULL, principal TEXT NOT NULL, created_at TEXT NOT NULL,
                expires REAL NOT NULL, status TEXT NOT NULL, provider_id TEXT, verified_at TEXT,
                claimed_at REAL, confirmation_url TEXT, last_polled REAL NOT NULL DEFAULT 0, model_tag TEXT
            );
            CREATE TABLE fixture_provider (
                id TEXT PRIMARY KEY, profile TEXT NOT NULL, correlation TEXT NOT NULL UNIQUE,
                merchant_id TEXT NOT NULL, entity_id TEXT NOT NULL, stage TEXT NOT NULL,
                amount_minor INTEGER NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE activity (
                id INTEGER PRIMARY KEY, profile TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
                message TEXT NOT NULL, subject TEXT
            );
            CREATE TABLE investigations (
                id INTEGER PRIMARY KEY, profile TEXT NOT NULL, case_id TEXT NOT NULL, at TEXT NOT NULL,
                result TEXT NOT NULL, fingerprint TEXT
            );
            """
        )
        db.execute(
            "INSERT INTO workspaces(profile, source, mode, limit_minor, version) VALUES (?, ?, ?, ?, ?)",
            ("studio", json.dumps(src_data), "monitor", 12345, 3),
        )
        db.executemany(
            "INSERT INTO investigations(profile,case_id,at,result) VALUES(?,?,?,?)",
            [("studio", "case-1", "2026-12-02T09:00:00Z", '{"mode":"RULES"}')] * 2,
        )
        db.execute(
            "INSERT INTO activity(profile, at, kind, message, subject) VALUES (?,?,?,?,?)",
            ("studio", "2026-12-02T09:00:00Z", "import", "Legacy audit row", None),
        )
        db.commit()
    with sqlite3.connect(budget_db) as db:
        db.execute("CREATE TABLE ai_spend (allocation TEXT PRIMARY KEY, used INTEGER NOT NULL)")
        db.execute("INSERT INTO ai_spend VALUES ('RUB:pilot', 12345)")
        db.commit()

    return legacy_db, budget_db


@pytest.mark.infrastructure
@pytest.mark.postgres
@pytest.mark.parametrize("seeded", [False, True])
def test_import_preserves_policy_and_distinct_history_on_concurrent_retry(legacy_files, pg_database_url, pg_engine, seeded):
    legacy_db, budget_db = legacy_files
    if seeded:
        seed_workspaces(pg_engine, {"studio": "Студия"}, dataset)
    before = legacy_db.read_bytes()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: migrate_sqlite_to_postgres(legacy_db, pg_database_url), range(2)))
    assert sorted(result["workspaces"] for result in results) == [0, 1]
    assert sum(result["audits"] for result in results) == 1
    assert sum(result["investigations"] for result in results) == 2
    assert legacy_db.read_bytes() == before
    with pg_engine.begin() as conn:
        policy = conn.execute(text("SELECT policy_mode, policy_limit_minor, policy_version FROM workspaces")).one()
        assert tuple(policy) == ("monitor", 12345, 3)
        assert conn.scalar(text("SELECT count(*) FROM obligations WHERE profile='studio'")) == 10
        assert conn.scalar(text("SELECT count(*) FROM investigations")) == 2
        assert conn.scalar(text("SELECT count(*) FROM audit_events WHERE message='Legacy audit row'")) == 1
        conn.execute(text("UPDATE workspaces SET policy_limit_minor=777"))

    stats = migrate_sqlite_to_postgres(legacy_db, pg_database_url, budget_sqlite_path=budget_db)
    assert stats["budgets"] == 1 and sum(stats.values()) == 1
    assert not any(migrate_sqlite_to_postgres(legacy_db, pg_database_url, budget_sqlite_path=budget_db).values())
    with pg_engine.connect() as conn:
        assert conn.scalar(text("SELECT policy_limit_minor FROM workspaces")) == 777
        assert conn.scalar(text("SELECT used_micro FROM llm_budget_allocations WHERE allocation='RUB:pilot'")) == 12345


@pytest.mark.postgres
@pytest.mark.parametrize("change", [
    "UPDATE workspaces SET policy_limit_minor=111",
    "UPDATE obligations SET title='Edited by operator'",
])
def test_import_refuses_existing_operator_data(legacy_files, pg_database_url, pg_engine, change):
    legacy_db, budget_db = legacy_files
    seed_workspaces(pg_engine, {"studio": "Студия"}, dataset)
    with pg_engine.begin() as conn:
        conn.execute(text(change))
    with pytest.raises(ValueError, match="already contains data"):
        migrate_sqlite_to_postgres(legacy_db, pg_database_url, budget_sqlite_path=budget_db)
    with pg_engine.connect() as conn:
        for table in ("legacy_imports", "investigations", "llm_budget_allocations"):
            assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
        assert conn.scalar(text("SELECT count(*) FROM audit_events")) == 1


@pytest.mark.postgres
@pytest.mark.parametrize("same_shop", [True, False])
def test_import_matches_an_unused_live_seed_to_its_shop(legacy_files, pg_database_url, pg_engine, same_shop):
    legacy_db, _ = legacy_files
    settings = _shop_settings()
    seed = settings.seed("studio", "2026-12-02T10:00:00Z")
    seed_workspaces(pg_engine, {"studio": "Studio"}, lambda _: seed)
    source = settings.seed("studio", "2026-12-01T10:00:00Z")
    if not same_shop:
        source["merchant_id"] = "different-fixture-shop"
    with sqlite3.connect(legacy_db) as db:
        db.execute("UPDATE workspaces SET source=?", (json.dumps(source),))
    if same_shop:
        assert migrate_sqlite_to_postgres(legacy_db, pg_database_url)["workspaces"] == 1
    else:
        with pytest.raises(ValueError, match="already contains data"):
            migrate_sqlite_to_postgres(legacy_db, pg_database_url)
    with pg_engine.connect() as conn:
        assert conn.scalar(text("SELECT merchant_id FROM workspaces")) == settings.shop_id
        assert conn.scalar(text("SELECT policy_limit_minor FROM workspaces")) == (12345 if same_shop else 5_000_000)


@pytest.mark.postgres
def test_budget_conflict_rolls_back_workspace_import(legacy_files, pg_database_url, pg_engine):
    legacy_db, budget_db = legacy_files
    with pg_engine.begin() as conn:
        conn.execute(text("INSERT INTO llm_budget_allocations VALUES ('RUB:pilot','RUB',888,now())"))
    with pytest.raises(ValueError, match="budget allocation"):
        migrate_sqlite_to_postgres(legacy_db, pg_database_url, budget_sqlite_path=budget_db)
    with pg_engine.connect() as conn:
        for table in ("legacy_imports", "workspaces", "audit_events", "investigations"):
            assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
        assert conn.scalar(text("SELECT used_micro FROM llm_budget_allocations")) == 888


@pytest.mark.unit
def test_app_settings_and_frozen_clock():
    settings = AppSettings.from_env(
        database_url="postgresql://user:pass@pg-host:5432/customdb",
        monitoring_enabled=False,
        env={"APP_ENV": "production", "APP_DOMAIN": "ops.example.com", "APP_ALLOWED_HOSTS": "backend"},
    )
    assert settings.database_url == "postgresql+psycopg://user:pass@pg-host:5432/customdb"
    assert settings.app_env == "production"
    assert "ops.example.com" in settings.allowed_hosts
    assert "backend" in settings.allowed_hosts
    assert settings.test_shop is None
    assert settings.model is None
    assert settings.monitoring_enabled is False
    assert set(settings.profiles) == {"studio", "workshop"}

    with pytest.raises(ValueError, match="Only PostgreSQL DATABASE_URL"):
        normalize_database_url("sqlite:///var/paymentops.sqlite")

    with pytest.raises(ValueError, match="Missing required LIVE_TEST setting"):
        AppSettings.from_env(env={"PAYMENTOPS_SOURCE": "LIVE_TEST"})

    clock = FrozenClock(datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC))
    assert clock.utc_iso() == "2026-12-02T12:00:00.000000+00:00"
    clock.advance(seconds=60)
    assert clock.utc_iso() == "2026-12-02T12:01:00.000000+00:00"


@pytest.mark.infrastructure
@pytest.mark.postgres
def test_multi_instance_concurrency_and_seed_idempotency(pg_database_url, pg_engine):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    from backend.app.application.dto import ApproveActionCommand, ExecuteActionCommand, UpdatePolicyCommand
    from backend.app.bootstrap.container import AppContainer
    from backend.app.domain.errors import ConflictError

    def make_instance() -> AppContainer:
        c = AppContainer(AppSettings.from_env(database_url=pg_database_url, monitoring_enabled=False, auto_migrate=False))
        c.startup()
        return c

    instances = [make_instance() for _ in range(4)]
    try:
        # Customize policy first and confirm re-running seed_workspaces preserves it
        instances[0].update_policy.execute(UpdatePolicyCommand(profile="studio", mode="assisted", limit_minor=1_234_500))
        seed_workspaces(pg_engine, {"studio": "Студия", "workshop": "Мастерская"}, dataset)
        with instances[0].uow_factory.begin(write=False) as uow:
            assert uow.workspaces.get("studio").policy.limit_minor == 1_234_500

        # Concurrent APPROVE across 4 independent engines/pools -> exactly 1 succeeds
        barrier_a = threading.Barrier(4)

        def _race_approve(idx: int):
            barrier_a.wait()
            try:
                aid = asyncio.run(
                    instances[idx].approve_action.execute(
                        ApproveActionCommand(
                            profile="studio",
                            case_id="ob:BR-1042:full",
                            revision=2,
                            amount_minor=690_000,
                            currency="RUB",
                            principal=f"multi-op-{idx}",
                        )
                    )
                )
                return ("ok", aid, idx)
            except ConflictError:
                return ("conflict", None, idx)

        with ThreadPoolExecutor(max_workers=4) as pool:
            res_a = list(pool.map(_race_approve, range(4)))
        oks = [r for r in res_a if r[0] == "ok"]
        assert len(oks) == 1
        action_id, winner_idx = oks[0][1], oks[0][2]

        # Concurrent EXECUTE across 4 independent engines/pools -> exactly 1 create_payment dispatch
        dispatch_lock = threading.Lock()
        dispatches = [0]
        for inst in instances:
            orig = inst.gateway.create_payment

            async def _counted(action, _orig=orig):
                with dispatch_lock:
                    dispatches[0] += 1
                return await _orig(action)

            inst.gateway.create_payment = _counted

        barrier_e = threading.Barrier(4)

        def _race_exec(idx: int):
            barrier_e.wait()
            asyncio.run(
                instances[idx].execute_action.execute(
                    ExecuteActionCommand(profile="studio", action_id=action_id, principal=f"multi-op-{winner_idx}")
                )
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(_race_exec, range(4)))

        assert dispatches[0] == 1
        with pg_engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM fixture_payments WHERE profile = 'studio'")).scalar() == 1
    finally:
        for inst in instances:
            inst.shutdown()



@pytest.mark.postgres
def test_workspace_read_sees_one_snapshot_across_a_concurrent_commit(pg_engine):
    seed_workspaces(pg_engine, {"studio": "Студия"}, dataset)
    factory = PostgresUnitOfWorkFactory(pg_engine)
    with factory.begin(write=False) as reader:
        before = reader.workspaces.get("studio")
        with factory.begin(write=True) as writer:
            writer.workspaces.update_policy("studio", "shadow", 12345)
        assert reader.workspaces.get("studio").policy == before.policy
    with factory.begin(write=False) as later:
        assert later.workspaces.get("studio").policy.limit_minor == 12345
