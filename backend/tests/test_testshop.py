from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi.testclient import TestClient
import pytest
from backend.app.main import create_app
from backend.app.live import TestShopLedger as StoreLedger, TestStore as Store

PROFILE = "studio"
BASE = "/api/workspace/studio"
SETTINGS = Store(PROFILE,"100001","2026-01-01T00:00:00Z","synthetic-test-password")

class GatewayDouble:
    schemas = dict.fromkeys(["get_payment","get_payments_list","get_refunds_list","create_payment"])
    def __init__(self):
        self.records = []
        self.writes = 0
        self.reads = 0
        self.returns = []
        self.fail = False
    async def payments(self,start,end):
        if self.fail:
            raise TimeoutError()
        return list(self.records)
    async def refunds(self,start,end):
        return list(self.returns)
    async def payment(self,id):
        self.reads += 1
        return next(r for r in self.records if r["id"] == id)
    async def create_claimed(self,claim):
        self.writes += 1
        assert claim.shop_id == SETTINGS.shop and datetime.now(timezone.utc) < claim.expires_at
        row = {"id":"test-pay-1","amount_minor":claim.amount_minor,"status":"pending","currency":"RUB",
               "correlation":claim.correlation,"confirmation_url":"https://yoomoney.ru/mock"}
        self.records.append(row)
        return row

@asynccontextmanager
async def mock_session(gateway,shop):
    assert shop == SETTINGS.shop
    yield gateway

def app(path,gw):
    return create_app(path,live=SETTINGS,monitoring=False,
        ledger_factory=lambda p:StoreLedger(p,SETTINGS,lambda shop:mock_session(gw,shop)))

@pytest.fixture
def setup(tmp_path):
    gateway = GatewayDouble()
    with TestClient(app(tmp_path/"live.sqlite",gateway),base_url="http://localhost") as client:
        assert client.get(BASE).status_code == 401
        client.auth = ("operator",SETTINGS.password)
        data = client.get(BASE).json()
        assert data["mode"] == "LIVE MCP" and not data["cases"] and len(data["profiles"]) == 1
        assert data["policy"]["mode"] == "shadow"
        client.headers["X-CSRF-Token"] = data["csrf_token"]
        row = {"entity_id":"DEMO","stage":"full","title":"Тестовое основание","amount_minor":1000,
               "revision":1,"currency":"RUB","earliest_payment_at":"2026-01-01T01:00:00Z","due_at":"2026-01-02T00:00:00Z"}
        assert client.post(BASE+"/import",json={"rows":[row]}).status_code == 200
        assert client.post(BASE+"/policy",json={"mode":"assisted","limit_minor":5000}).status_code == 200
        yield client,gateway

def authorize(client):
    return client.post(BASE+"/cases/ob:DEMO:full/approve",json={"revision":1,"amount_minor":1000,"currency":"RUB"})

def test_authenticated_shop_whole_journey_through_mock_transport(setup,monkeypatch):
    client,gateway = setup
    monkeypatch.delenv("PAYMENTOPS_TEST_WRITES",raising=False)
    assert authorize(client).status_code == 403
    monkeypatch.setenv("PAYMENTOPS_TEST_WRITES","1")
    result = authorize(client)
    assert result.status_code == 200,result.text
    action = result.json()["actions"][0]["id"]
    route = BASE+"/actions/"+action
    result = client.post(route+"/execute",json={}).json()
    assert result["actions"][0]["status"] == "pending"
    assert result["actions"][0]["confirmation_url"] == "https://yoomoney.ru/mock"
    assert gateway.reads == gateway.writes == 1
    assert client.get("/api/workspace/workshop").status_code == 404
    assert client.post(route+"/fixture-settle",json={}).status_code == 404
    gateway.records[0].update(status="succeeded")
    result = client.post(route+"/verify",json={}).json()
    assert result["metrics"]["recovered_minor"] == 1000 and gateway.reads == 2
    assert "confirmation_url" not in result["actions"][0]
    client.post(route+"/execute",json={})
    assert gateway.writes == 1

def test_external_race_and_failed_scan_block_writes(setup,monkeypatch):
    client,gateway = setup
    monkeypatch.setenv("PAYMENTOPS_TEST_WRITES","1")
    a = authorize(client).json()["actions"][0]["id"]
    gateway.records.append({"id":"other","amount_minor":1200,"currency":"RUB","status":"pending"})
    assert client.post(BASE+"/actions/"+a+"/execute",json={}).status_code == 409
    gateway.fail = True
    assert client.post(BASE+"/scan",json={}).status_code == 503
    result = client.get(BASE).json()
    assert result["metrics"]["recoverable_minor"] == 0 and gateway.writes == 0

def test_shop_and_fixture_databases_cannot_be_reused(tmp_path):
    path = tmp_path/"db.sqlite"
    with TestClient(create_app(path,monitoring=False),base_url="http://localhost"):
        pass
    with pytest.raises(RuntimeError),TestClient(app(path,GatewayDouble()),base_url="http://localhost"):
        pass

@pytest.mark.parametrize("regression",["missing","pending"])
def test_terminal_payment_survives_incomplete_provider_scan(setup,monkeypatch,regression):
    client,gateway = setup
    monkeypatch.setenv("PAYMENTOPS_TEST_WRITES","1")
    a = authorize(client).json()["actions"][0]["id"]
    client.post(BASE+"/actions/"+a+"/execute",json={}).raise_for_status()
    gateway.records[0]["status"] = "succeeded"
    client.post(BASE+"/actions/"+a+"/verify",json={}).raise_for_status()
    if regression == "missing":
        gateway.records.clear()
    else:
        gateway.records[0]["status"] = "pending"
    assert client.post(BASE+"/scan",json={}).status_code == 409
    state = client.get(BASE).json()
    assert state["payments"][0]["status"] == "succeeded"
    assert state["metrics"]["recovered_minor"] == 1000
    assert not any(c["disposition"]=="collect" for c in state["cases"])
    assert gateway.writes == 1

def test_refund_cannot_disappear_from_the_coverage_window(setup):
    client,gateway = setup
    gateway.records.append({"id":"external","amount_minor":2000,"currency":"RUB","status":"succeeded"})
    gateway.returns.append({"id":"refund1","payment_id":"external","amount_minor":1200,"currency":"RUB","status":"succeeded"})
    client.post(BASE+"/scan",json={}).raise_for_status()
    gateway.returns.clear()
    assert client.post(BASE+"/scan",json={}).status_code == 409
    assert client.get(BASE).json()["metrics"]["recoverable_minor"] == 0
