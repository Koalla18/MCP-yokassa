from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest

from backend.app.infrastructure.config import TestShopSettings
from backend.app.infrastructure.yookassa.live_gateway import YooKassaPaymentGateway
from backend.app.main import create_app

PROFILE = "studio"
BASE = "/api/workspace/studio"
SETTINGS = TestShopSettings(
    profile=PROFILE,
    shop_id="100001",
    history_start="2026-01-01T00:00:00Z",
    operator_password="synthetic-test-password",
)


class GatewayDouble:
    schemas = dict.fromkeys(["get_payment", "get_payments_list", "get_refunds_list", "create_payment"])

    def __init__(self):
        self.records = []
        self.writes = 0
        self.reads = 0
        self.returns = []
        self.fail = False

    async def payments(self, start, end):
        if self.fail:
            raise TimeoutError()
        return list(self.records)

    async def refunds(self, start, end):
        return list(self.returns)

    async def payment(self, id):
        self.reads += 1
        return next(r for r in self.records if r["id"] == id)

    async def create_claimed(self, claim):
        self.writes += 1
        assert claim.shop_id == SETTINGS.shop_id and datetime.now(timezone.utc) < claim.expires_at
        row = {
            "id": "test-pay-1",
            "amount_minor": claim.amount_minor,
            "status": "pending",
            "currency": "RUB",
            "correlation": claim.correlation,
            "confirmation_url": "https://yoomoney.ru/mock",
        }
        self.records.append(row)
        return row


@asynccontextmanager
async def mock_session(gateway, shop):
    assert shop == SETTINGS.shop_id
    yield gateway


def app(db_url, gw):
    return create_app(
        db_url,
        live=SETTINGS,
        monitoring=False,
        gateway_factory=lambda uow: YooKassaPaymentGateway(
            uow,
            SETTINGS,
            session_factory=lambda shop: mock_session(gw, shop),
        ),
    )


@pytest.fixture
def setup(pg_database_url):
    gateway = GatewayDouble()
    with TestClient(app(pg_database_url, gateway), base_url="http://localhost") as client:
        assert client.get("/api/health/live").status_code == 200
        assert client.get("/api/health/ready").status_code == 200
        assert client.get(BASE).status_code == 401
        client.auth = ("operator", SETTINGS.operator_password)
        data = client.get(BASE).json()
        assert data["mode"] == "LIVE MCP" and not data["cases"] and len(data["profiles"]) == 1
        assert data["policy"]["mode"] == "shadow"
        client.headers["X-CSRF-Token"] = data["csrf_token"]
        row = {
            "entity_id": "DEMO",
            "stage": "full",
            "title": "Тестовое основание",
            "amount_minor": 1000,
            "revision": 1,
            "currency": "RUB",
            "earliest_payment_at": "2026-01-01T01:00:00Z",
            "due_at": "2026-01-02T00:00:00Z",
        }
        assert client.post(BASE + "/import", json={"rows": [row]}).status_code == 200
        assert client.post(BASE + "/policy", json={"mode": "assisted", "limit_minor": 5000}).status_code == 200
        yield client, gateway


def authorize(client):
    return client.post(
        BASE + "/cases/ob:DEMO:full/approve",
        json={"revision": 1, "amount_minor": 1000, "currency": "RUB"},
    )


@pytest.mark.integration
@pytest.mark.postgres
def test_authenticated_shop_whole_journey_through_mock_transport(setup, monkeypatch):
    client, gateway = setup
    monkeypatch.delenv("PAYMENTOPS_TEST_WRITES", raising=False)
    assert authorize(client).status_code == 403
    monkeypatch.setenv("PAYMENTOPS_TEST_WRITES", "1")
    result = authorize(client)
    assert result.status_code == 200, result.text
    action = result.json()["actions"][0]["id"]
    route = BASE + "/actions/" + action
    result = client.post(route + "/execute", json={}).json()
    assert result["actions"][0]["status"] == "pending"
    assert result["actions"][0]["confirmation_url"] == "https://yoomoney.ru/mock"
    assert gateway.reads == gateway.writes == 1
    assert client.get("/api/workspace/workshop").status_code == 404
    assert client.post(route + "/fixture-settle", json={}).status_code == 404
    gateway.records[0].update(status="succeeded")
    result = client.post(route + "/verify", json={}).json()
    assert result["metrics"]["recovered_minor"] == 1000 and gateway.reads == 2
    assert "confirmation_url" not in result["actions"][0]
    client.post(route + "/execute", json={})
    assert gateway.writes == 1


@pytest.mark.integration
@pytest.mark.postgres
def test_external_race_and_failed_scan_block_writes(setup, monkeypatch):
    client, gateway = setup
    monkeypatch.setenv("PAYMENTOPS_TEST_WRITES", "1")
    a = authorize(client).json()["actions"][0]["id"]
    gateway.records.append({"id": "other", "amount_minor": 1200, "currency": "RUB", "status": "pending"})
    assert client.post(BASE + "/actions/" + a + "/execute", json={}).status_code == 409
    gateway.fail = True
    assert client.post(BASE + "/scan", json={}).status_code == 503
    result = client.get(BASE).json()
    assert result["metrics"]["recoverable_minor"] == 0 and gateway.writes == 0


@pytest.mark.integration
@pytest.mark.postgres
def test_shop_and_fixture_databases_cannot_be_reused(pg_database_url):
    with TestClient(create_app(pg_database_url, monitoring=False), base_url="http://localhost"):
        pass
    with pytest.raises(RuntimeError), TestClient(app(pg_database_url, GatewayDouble()), base_url="http://localhost"):
        pass


@pytest.mark.postgres
@pytest.mark.parametrize("regression", ["missing", "pending"])
def test_terminal_payment_survives_incomplete_provider_scan(setup, monkeypatch, regression):
    client, gateway = setup
    monkeypatch.setenv("PAYMENTOPS_TEST_WRITES", "1")
    a = authorize(client).json()["actions"][0]["id"]
    client.post(BASE + "/actions/" + a + "/execute", json={}).raise_for_status()
    gateway.records[0]["status"] = "succeeded"
    client.post(BASE + "/actions/" + a + "/verify", json={}).raise_for_status()
    if regression == "missing":
        gateway.records.clear()
    else:
        gateway.records[0]["status"] = "pending"
    assert client.post(BASE + "/scan", json={}).status_code == 409
    state = client.get(BASE).json()
    assert state["payments"][0]["status"] == "succeeded"


def test_live_configuration_requires_explicit_bounds_and_password(monkeypatch):
    monkeypatch.setenv("PAYMENTOPS_SOURCE", "LIVE_TEST")
    monkeypatch.setenv("PAYMENTOPS_PROFILE", "studio")
    monkeypatch.setenv("PAYMENTOPS_TEST_SHOP_ID", "100001")
    monkeypatch.setenv("PAYMENTOPS_TEST_HISTORY_START", "2026-01-01T00:00:00Z")
    monkeypatch.setenv("PAYMENTOPS_OPERATOR_PASSWORD", "short")
    monkeypatch.setenv("PAYMENTOPS_TEST_READS", "1")
    monkeypatch.setenv("PAYMENTOPS_DEDICATED_STORE_FULL_HISTORY", "1")
    with pytest.raises(ValueError):
        TestShopSettings.from_env()
